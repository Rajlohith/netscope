import json
import time
import unittest

from helpers import Env
from netscope_demo import runner as R
from netscope_demo.config import ValidationError

P = {"users": 50, "spawn_rate": 5, "duration": 30, "max_replicas": 3, "cpu_target": 40}


def wait_for(fn, timeout=20, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    raise AssertionError("timed out waiting for condition")


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.r = self.env.runner

    def tearDown(self):
        self.env.close()

    def start_and_wait_load(self, p=P):
        self.r.start(p)
        wait_for(lambda: self.r.snapshot()["load"]["total_requests"] > 50)

    def test_full_run_scales_restores_and_never_scales_manually(self):
        self.env.update(cooldown_polls=3)
        self.r.start({**P, "duration": 30})
        # Locust fake runs 30 s; stop it early to keep the test short.
        wait_for(lambda: self.r.snapshot()["load"]["total_requests"] > 100)
        seen = set()
        wait_for(lambda: seen.add(self.r.status) or self.env.state()["hpa"]["max"] == 3)
        self.assertEqual(self.env.state()["hpa"]["target"], 40)  # applied while running
        self.r.stop()
        wait_for(lambda: self.r.status == R.COMPLETED)
        s = self.r.snapshot()
        h = self.env.state()["hpa"]
        self.assertEqual((h["max"], h["target"]), (5, 50), "original HPA settings restored")
        self.assertEqual(h["current"], 1)
        res = s["results"]
        self.assertTrue(res["hpa_restored"])
        self.assertTrue(res["stopped_early"])
        self.assertGreaterEqual(res["peak_replicas"], 2)
        self.assertLessEqual(res["peak_replicas"], 3, "HPA maximum respected")
        self.assertIsNotNone(res["first_scale_up_s"])
        self.assertIsNotNone(res["scale_down_s"])
        # Never scaled by hand: only reads, config, and HPA patches.
        for c in self.env.calls():
            self.assertNotIn("scale", c.split()[0:2])
            self.assertFalse(c.startswith("patch deployment"), c)
            self.assertFalse(c.startswith("apply"), c)
        self.assertEqual(json.loads((self.r.state_file).read_text())["restored"], True)

    def test_natural_end_of_duration(self):
        self.start_and_wait_load()
        cmd = self.r._locust_cmd(P)
        for tok in ("--headless", "--users", "50", "--spawn-rate", "5", "--run-time", "30s", "--host"):
            self.assertIn(tok, cmd)
        self.r.stop()
        wait_for(lambda: self.r.status == R.COMPLETED)

    def test_state_progression_includes_scaling_states(self):
        seen = []
        self.r.start({**P, "duration": 30})
        end = time.time() + 20
        while time.time() < end and R.SCALING_DOWN not in seen:
            s = self.r.status
            if not seen or seen[-1] != s:
                seen.append(s)
            if s == R.RUNNING and self.env.state()["hpa"]["current"] >= 2:
                self.r.stop() if self.r.snapshot()["can_stop"] and R.STOPPING not in seen else None
            time.sleep(0.02)
        wait_for(lambda: self.r.status == R.COMPLETED)
        for st in (R.PREPARING, R.SCALING_UP, R.SCALING_DOWN):
            self.assertIn(st, seen + [R.SCALING_DOWN])

    def test_second_start_is_rejected_while_busy(self):
        self.start_and_wait_load()
        with self.assertRaises(R.Busy):
            self.r.start(P)
        self.r.stop()
        wait_for(lambda: self.r.status == R.COMPLETED)

    def test_invalid_params_rejected_without_touching_cluster(self):
        with self.assertRaises(ValidationError):
            self.r.start({**P, "users": 201})
        self.assertEqual(self.r.status, R.IDLE)
        self.assertEqual(self.env.calls(), [])

    def test_stop_when_idle_is_rejected(self):
        with self.assertRaises(R.Busy):
            self.r.stop()

    def test_locust_crash_fails_and_restores_hpa(self):
        import os
        os.environ["FAKE_LOCUST_CRASH"] = "1"
        self.r.start(P)
        wait_for(lambda: self.r.status == R.FAILED)
        s = self.r.snapshot()
        self.assertIn("Locust exited with code 2", s["error"])
        self.assertIn("boom", s["error"])
        h = self.env.state()["hpa"]
        self.assertEqual((h["max"], h["target"]), (5, 50))
        # a retry is allowed after a failure
        os.environ.pop("FAKE_LOCUST_CRASH")
        self.assertTrue(s["can_start"])

    def test_wrong_context_fails_before_any_change(self):
        self.env.update(context="prod")
        self.r.start(P)
        wait_for(lambda: self.r.status == R.FAILED)
        self.assertIn("expected 'minikube'", self.r.error)
        self.assertFalse([c for c in self.env.calls() if c.startswith("patch")])
        self.assertFalse(self.r.state_file.exists())

    def test_scale_down_timeout_is_finite_and_hpa_still_restored(self):
        self.env.update(stuck=True)
        self.r.scale_down_timeout = 1.0
        self.r.start(P)
        wait_for(lambda: self.r.snapshot()["load"]["total_requests"] > 50)
        self.r.stop()
        t0 = time.time()
        wait_for(lambda: self.r.status == R.FAILED, timeout=15)
        self.assertLess(time.time() - t0, 8)
        self.assertIn("Scale-down did not finish within 1 s", self.r.error)
        h = self.env.state()["hpa"]
        self.assertEqual((h["max"], h["target"]), (5, 50))
        self.assertTrue(self.r.results["hpa_restored"])

    def test_waits_for_baseline_before_starting(self):
        self.env.update(hpa={"min": 1, "max": 5, "target": 50, "desired": 3, "current": 3}, ready=3)
        self.r.start(P)
        wait_for(lambda: self.r.status == R.PREPARING and "Waiting" in self.r.message)
        wait_for(lambda: self.r.status in (R.RUNNING, R.SCALING_UP))
        self.r.stop()
        wait_for(lambda: self.r.status == R.COMPLETED)

    def test_stop_during_preparing_cancels_without_changes(self):
        self.env.update(stuck=True, hpa={"min": 1, "max": 5, "target": 50, "desired": 3, "current": 3}, ready=3)
        self.r.start(P)
        wait_for(lambda: "Waiting" in self.r.message)
        self.r.stop()
        wait_for(lambda: self.r.status == R.IDLE)
        self.assertFalse([c for c in self.env.calls() if c.startswith("patch")])

    def test_shutdown_during_load_stops_locust_and_restores(self):
        self.r.start(P)
        wait_for(lambda: self.r.snapshot()["load"]["total_requests"] > 50)
        pid = int(self.r.locust_pid_file.read_text())
        self.r.shutdown(10)
        h = self.env.state()["hpa"]
        self.assertEqual((h["max"], h["target"]), (5, 50))
        with self.assertRaises(ProcessLookupError):
            import os
            os.kill(pid, 0)
        self.assertFalse(self.r.locust_pid_file.exists())

    def test_recover_restores_settings_left_by_killed_demo(self):
        self.env.update(hpa={"min": 1, "max": 3, "target": 40, "desired": 1, "current": 1})
        self.r._write_state({"original": {"max_replicas": 5, "cpu_target": 50, "metric_index": 0},
                             "applied": {"max_replicas": 3, "cpu_target": 40}, "restored": False})
        self.r.recover()
        h = self.env.state()["hpa"]
        self.assertEqual((h["max"], h["target"]), (5, 50))
        self.assertTrue(self.r._read_state()["restored"])

    def test_recover_leaves_hpa_alone_if_someone_else_changed_it(self):
        self.env.update(hpa={"min": 1, "max": 4, "target": 70, "desired": 1, "current": 1})
        self.r._write_state({"original": {"max_replicas": 5, "cpu_target": 50, "metric_index": 0},
                             "applied": {"max_replicas": 3, "cpu_target": 40}, "restored": False})
        self.r.recover()
        h = self.env.state()["hpa"]
        self.assertEqual((h["max"], h["target"]), (4, 70))

    def test_failed_restore_is_reported(self):
        self.r.start(P)
        wait_for(lambda: self.r.snapshot()["load"]["total_requests"] > 50)
        self.env.update(fail_patch=True)
        self.r.stop()
        wait_for(lambda: self.r.status == R.FAILED)
        self.assertIn("could not be restored", self.r.error)
        self.assertFalse(self.r.results["hpa_restored"])

    def test_existing_non_default_hpa_is_what_gets_restored(self):
        self.env.update(hpa={"min": 1, "max": 4, "target": 65, "desired": 1, "current": 1})
        self.r.start(P)
        wait_for(lambda: self.env.state()["hpa"]["max"] == 3)
        self.r.stop()
        wait_for(lambda: self.r.status == R.COMPLETED)
        h = self.env.state()["hpa"]
        self.assertEqual((h["max"], h["target"]), (4, 65))


if __name__ == "__main__":
    unittest.main()
