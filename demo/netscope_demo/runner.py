"""Supervises one autoscaling demo run: HPA settings, Locust, scale-down, restore."""

from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config
from .config import validate_params
from .kube import ClusterState, Kubectl, KubectlError

IDLE = "Idle"
PREPARING = "Preparing"
RUNNING = "Running"
SCALING_UP = "Scaling Up"
SCALING_DOWN = "Scaling Down"
STOPPING = "Stopping"
COMPLETED = "Completed"
FAILED = "Failed"

BUSY_STATES = {PREPARING, RUNNING, SCALING_UP, SCALING_DOWN, STOPPING}
LOAD_STATES = {RUNNING, SCALING_UP}  # Scaling Down can also occur during load


class Busy(RuntimeError):
    """A run is already in progress."""


class DemoError(RuntimeError):
    """A run failed for a reason worth showing to the person."""


class _Cancelled(Exception):
    """The person (or Ctrl+C) cancelled the run."""


def _now_label() -> str:
    return time.strftime("%H:%M:%S")


class DemoRunner:
    def __init__(
        self,
        kube: Kubectl,
        app_url: str,
        runtime_dir: str | os.PathLike,
        locust_bin: str,
        locustfile: str,
        *,
        poll_interval: float = 2.0,
        scale_down_timeout: float = config.SCALE_DOWN_TIMEOUT_S,
        baseline_timeout: float = config.BASELINE_TIMEOUT_S,
        exit_grace: float = 30.0,
        max_kube_failures: int = 6,
    ):
        self.kube = kube
        self.app_url = app_url.rstrip("/")
        self.runtime = Path(runtime_dir)
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.locust_bin = locust_bin
        self.locustfile = locustfile
        self.poll = poll_interval
        self.scale_down_timeout = scale_down_timeout
        self.baseline_timeout = baseline_timeout
        self.exit_grace = exit_grace
        self.max_kube_failures = max_kube_failures

        self.state_file = self.runtime / "hpa-original.json"
        self.progress_file = self.runtime / "locust-progress.json"
        self.locust_log = self.runtime / "locust.log"
        self.locust_pid_file = self.runtime / "locust.pid"
        self.result_file = self.runtime / "last-result.json"

        self._lock = threading.RLock()
        self._cluster_lock = threading.Lock()
        self._cluster_cache: tuple[float, ClusterState | None, str | None] = (0.0, None, None)
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._stop_requested = threading.Event()
        self._abort = threading.Event()

        self.status = IDLE
        self.message = "Choose a configuration and press Start Demo."
        self.error: str | None = None
        self.params: dict | None = None
        self.results: dict | None = None
        self.completed_at: float | None = None
        self.events: collections.deque = collections.deque(maxlen=60)
        self._load = self._empty_load()
        self._load_started: float | None = None
        self._load_ended: float | None = None
        self._phase_started: float | None = None
        self._phase_timeout: float | None = None

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _empty_load() -> dict:
        return {"users": 0, "rps": 0.0, "total_requests": 0, "failed_requests": 0}

    def _event(self, msg: str) -> None:
        with self._lock:
            self.events.append({"t": _now_label(), "msg": msg})
        print(f"[panel] {msg}", flush=True)

    def _set(self, status: str | None = None, message: str | None = None) -> None:
        with self._lock:
            if status is not None and status != self.status:
                self.status = status
                self._event(f"Status: {status}")
            if message is not None:
                self.message = message

    def _begin_phase(self, timeout: float | None = None) -> None:
        with self._lock:
            self._phase_started = time.monotonic()
            self._phase_timeout = timeout

    def _cluster(self, max_age: float = 1.5) -> ClusterState:
        """Read the HPA and Deployment, sharing one kubectl call between callers."""
        with self._cluster_lock:
            ts, state, err = self._cluster_cache
            if max_age and state is not None and time.monotonic() - ts < max_age:
                return state
            try:
                state = self.kube.read_cluster()
            except KubectlError as exc:
                self._cluster_cache = (time.monotonic(), None, str(exc))
                raise
            self._cluster_cache = (time.monotonic(), state, None)
            return state

    def _read_progress(self) -> None:
        try:
            data = json.loads(self.progress_file.read_text())
        except (OSError, ValueError):
            return
        with self._lock:
            self._load = {
                "users": int(data.get("user_count", 0) or 0),
                "rps": round(float(data.get("rps", 0) or 0), 1),
                "total_requests": int(data.get("total_requests", 0) or 0),
                "failed_requests": int(data.get("failed_requests", 0) or 0),
            }

    # ----------------------------------------------------------------- snapshot

    def snapshot(self) -> dict:
        try:
            cluster = self._cluster().as_dict()
            cluster_error = None
        except KubectlError as exc:
            cluster, cluster_error = None, str(exc)
        with self._lock:
            now = time.monotonic()
            if self._load_started is None:
                elapsed = 0.0
            else:
                elapsed = (self._load_ended or now) - self._load_started
            phase_elapsed = None
            if self._phase_started is not None and self.status in BUSY_STATES:
                phase_elapsed = now - self._phase_started
            closing = None
            if self.status == COMPLETED and self.completed_at is not None and self.exit_grace > 0:
                closing = max(0.0, self.exit_grace - (now - self.completed_at))
            busy = self.status in BUSY_STATES
            return {
                "status": self.status,
                "message": self.message,
                "error": self.error,
                "busy": busy,
                "can_start": not busy,
                "can_stop": self.status in LOAD_STATES or (
                    self.status == SCALING_DOWN and self._proc_alive()
                ),
                "config": dict(self.params) if self.params else None,
                "load": {
                    **self._load,
                    "elapsed_s": round(elapsed, 1),
                    "duration_s": (self.params or {}).get("duration"),
                },
                "cluster": cluster,
                "cluster_error": cluster_error,
                "phase_elapsed_s": None if phase_elapsed is None else round(phase_elapsed, 1),
                "phase_timeout_s": self._phase_timeout if busy else None,
                "results": self.results,
                "closing_in_s": None if closing is None else round(closing, 1),
                "events": list(self.events)[-25:],
            }

    def _proc_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def should_exit(self) -> bool:
        """True once a run completed and the grace period for reading results is over."""
        with self._lock:
            return (
                self.status == COMPLETED
                and self.exit_grace > 0
                and self.completed_at is not None
                and time.monotonic() - self.completed_at >= self.exit_grace
            )

    # ------------------------------------------------------------- HPA settings

    def _write_state(self, data: dict) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, self.state_file)

    def _read_state(self) -> dict | None:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return None

    def _save_and_apply_hpa(self, current: ClusterState, params: dict) -> None:
        if current.metric_index is None or current.cpu_target is None:
            raise DemoError("The HPA has no CPU utilisation metric, so the target cannot be set.")
        # Save the existing settings BEFORE changing anything, on disk, so a crash
        # or kill -9 can still be repaired on the next start.
        state = {
            "original": {
                "min_replicas": current.hpa_min,
                "max_replicas": current.hpa_max,
                "cpu_target": current.cpu_target,
                "metric_index": current.metric_index,
            },
            "applied": {
                "min_replicas": params["min_replicas"],
                "max_replicas": params["max_replicas"],
                "cpu_target": params["cpu_target"],
            },
            "restored": False,
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self._write_state(state)
        self._event(
            f"Saved HPA settings (max {current.hpa_max}, CPU target {current.cpu_target}%); "
            f"applying max {params['max_replicas']}, CPU target {params['cpu_target']}%"
        )
        self.kube.patch_hpa(
            params["max_replicas"], params["cpu_target"], current.metric_index, params["min_replicas"]
        )
        live = self._cluster(0)
        if live.hpa_min != params["min_replicas"] or live.hpa_max != params["max_replicas"] or live.cpu_target != params["cpu_target"]:
            raise DemoError("The HPA did not accept the selected settings.")

    def restore_hpa(self, *, only_if_unchanged: bool = False) -> bool | None:
        """Put the saved HPA settings back. Returns True when restored (or nothing to
        restore), False on failure, None when skipped because someone else changed it."""
        state = self._read_state()
        if not state or state.get("restored"):
            return True
        orig, applied = state["original"], state["applied"]
        try:
            live = self._cluster(0)
        except KubectlError as exc:
            self._event(f"Could not read the HPA to restore it: {exc}")
            return False
        orig_min = orig.get("min_replicas", live.hpa_min)
        applied_min = applied.get("min_replicas", live.hpa_min)
        already = live.hpa_min == orig_min and live.hpa_max == orig["max_replicas"] and live.cpu_target == orig["cpu_target"]
        if not already:
            if only_if_unchanged and (
                live.hpa_min != applied_min or live.hpa_max != applied["max_replicas"] or live.cpu_target != applied["cpu_target"]
            ):
                self._event("HPA settings were changed by someone else; leaving them alone.")
                state["restored"] = True
                self._write_state(state)
                return None
            idx = live.metric_index if live.metric_index is not None else orig["metric_index"]
            try:
                self.kube.patch_hpa(orig["max_replicas"], orig["cpu_target"], idx, orig_min)
                live = self._cluster(0)
            except KubectlError as exc:
                self._event(f"HPA restore failed: {exc}")
                return False
            if live.hpa_min != orig_min or live.hpa_max != orig["max_replicas"] or live.cpu_target != orig["cpu_target"]:
                self._event("HPA restore could not be verified.")
                return False
        state["restored"] = True
        self._write_state(state)
        self._event(
            f"Restored HPA settings (max {orig['max_replicas']}, CPU target {orig['cpu_target']}%)"
        )
        return True

    def recover(self) -> None:
        """Repair HPA settings left behind by an interrupted earlier demo."""
        state = self._read_state()
        if state and not state.get("restored"):
            self._event("Found HPA settings from an interrupted demo; restoring them.")
            self.restore_hpa(only_if_unchanged=True)

    # ------------------------------------------------------------------- Locust

    def _locust_cmd(self, p: dict) -> list[str]:
        return [
            self.locust_bin,
            "-f", self.locustfile,
            "--host", self.app_url,
            "--headless",
            "--users", str(p["users"]),
            "--spawn-rate", str(p["spawn_rate"]),
            "--run-time", f"{p['duration']}s",
            "--exit-code-on-error", "0",
            "--only-summary",
        ]

    def _start_locust(self, p: dict) -> None:
        self.progress_file.unlink(missing_ok=True)
        env = dict(os.environ, NETSCOPE_LOCUST_PROGRESS_FILE=str(self.progress_file))
        log = open(self.locust_log, "wb")  # noqa: SIM115 - handed to the child
        try:
            self._proc = subprocess.Popen(
                self._locust_cmd(p),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                start_new_session=True,  # own process group: Ctrl+C in the terminal can't orphan it
            )
        except OSError as exc:
            raise DemoError(f"Could not start Locust ({self.locust_bin}): {exc}") from exc
        finally:
            log.close()
        self.locust_pid_file.write_text(str(self._proc.pid))
        self._event(f"Locust started (pid {self._proc.pid})")

    def _stop_locust(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            for sig, wait in ((signal.SIGINT, 15), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
                try:
                    os.killpg(proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                try:
                    proc.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        # The group leader is gone; make sure nothing in its group survives.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.locust_pid_file.unlink(missing_ok=True)

    def _locust_tail(self, n: int = 6) -> str:
        try:
            lines = self.locust_log.read_text(errors="replace").strip().splitlines()
        except OSError:
            return ""
        return "\n".join(lines[-n:])

    # ------------------------------------------------------------------ control

    def start(self, raw_params: object) -> dict:
        params = validate_params(raw_params)  # raises ValidationError
        with self._lock:
            if self.status in BUSY_STATES:
                raise Busy(f"A demo is already running (state: {self.status}).")
            self.params = params
            self.results = None
            self.error = None
            self.completed_at = None
            self._load = self._empty_load()
            self._load_started = self._load_ended = None
            self._stop_requested.clear()
            self._abort.clear()
            self.status = PREPARING
            self.message = "Checking the cluster and the application."
            self._begin_phase()
            self._event(
                "Start requested: {users} users, {spawn_rate}/s, {duration}s, "
                "max {max_replicas} pods, CPU target {cpu_target}%".format(**params)
            )
            self._thread = threading.Thread(target=self._run, args=(params,), daemon=True)
            self._thread.start()
        return self.snapshot()

    def stop(self) -> dict:
        with self._lock:
            if self.status == PREPARING:
                self._stop_requested.set()
                self.message = "Cancelling before the load starts."
            elif self.status in LOAD_STATES or (self.status == SCALING_DOWN and self._proc_alive()):
                self._stop_requested.set()
                self._event("Stop requested: stopping Locust")
            else:
                raise Busy("No load test is running.")
        return self.snapshot()

    def shutdown(self, timeout: float = 60.0) -> None:
        """Ctrl+C / SIGTERM path: stop Locust, restore the HPA, end the run thread."""
        self._abort.set()
        self._stop_requested.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        self._stop_locust()
        if self._read_state() and not (self._read_state() or {}).get("restored"):
            self.restore_hpa(only_if_unchanged=True)

    # ---------------------------------------------------------------- run thread

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self._abort.is_set():
                raise _Cancelled()
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))

    def _check_cancel(self, *, allow_stop: bool = False) -> None:
        if self._abort.is_set():
            raise _Cancelled()
        if allow_stop and self._stop_requested.is_set():
            raise _Cancelled()

    def _fresh_cluster(self, failures: list[int]) -> ClusterState | None:
        """One fresh read; tolerates short kubectl hiccups, gives up after several."""
        try:
            state = self._cluster(0)
            failures[0] = 0
            return state
        except KubectlError as exc:
            failures[0] += 1
            if failures[0] >= self.max_kube_failures:
                raise DemoError(f"Lost contact with the cluster: {exc}") from exc
            return None

    def _wait_until_settled(self, timeout: float, what: str, *, cancellable: bool,
                            replicas: int = config.BASELINE_REPLICAS) -> float:
        """Wait for desired == current == ready == 1. Returns seconds waited; raises
        DemoError on timeout. Never waits longer than `timeout`."""
        started = time.monotonic()
        failures = [0]
        self._begin_phase(timeout)
        while True:
            self._check_cancel(allow_stop=cancellable)
            state = self._fresh_cluster(failures)
            waited = time.monotonic() - started
            if state is not None and state.settled_at(replicas):
                return waited
            if waited >= timeout:
                seen = (
                    f"desired {state.hpa_desired}, current {state.hpa_current}, "
                    f"ready {state.ready_replicas}"
                    if state
                    else "no cluster data"
                )
                raise DemoError(
                    f"{what} did not finish within {int(timeout)} s ({seen}). "
                    "The HPA settings were restored; check the HPA and pods."
                )
            self._sleep(self.poll)

    def _app_healthy(self) -> None:
        url = self.app_url + config.HEALTH_PATH
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310 - fixed local URL
                if resp.status != 200:
                    raise DemoError(f"NetScope health check returned HTTP {resp.status}.")
        except urllib.error.URLError as exc:
            raise DemoError(f"NetScope is not reachable at {url}: {exc.reason}") from exc
        except OSError as exc:
            raise DemoError(f"NetScope is not reachable at {url}: {exc}") from exc

    def _run(self, params: dict) -> None:
        outcome = "completed"
        error: str | None = None
        stats = {
            "peak_replicas": 0,
            "peak_rps": 0.0,
            "peak_users": 0,
            "peak_cpu": 0,
            "first_scale_up_s": None,
            "load_started_mono": None,
        }
        scale_down_s: float | None = None
        applied = False
        try:
            # 1. Preconditions (nothing is changed yet).
            self.kube.require_context()
            current = self._cluster(0)
            self._app_healthy()
            self._event("Cluster and application are reachable")

            # 2. Begin from one replica, so the scale-up is visible. The HPA does this itself.
            if (not current.settled_at(config.BASELINE_REPLICAS)
                    and current.hpa_current > params["min_replicas"]):
                self._set(
                    PREPARING,
                    "Waiting for the HPA to return to 1 replica before the test "
                    f"(currently {current.hpa_current}).",
                )
                self._wait_until_settled(self.baseline_timeout, "Returning to 1 replica", cancellable=True)
                current = self._cluster(0)
            self._check_cancel(allow_stop=True)

            # 3. Save, then apply, the selected HPA settings. The Deployment is never scaled by hand.
            self._save_and_apply_hpa(current, params)
            applied = True

            # 4. Load.
            self._start_locust(params)
            stats["load_started_mono"] = time.monotonic()
            with self._lock:
                self._load_started = stats["load_started_mono"]
                self._load_ended = None
            self._set(RUNNING, "Load test running.")
            self._begin_phase(params["duration"])
            self._monitor_load(params, stats)

            # 5. Load is over: the HPA scales down by itself.
            with self._lock:
                self._load_ended = time.monotonic()
            self._read_progress()
            self._set(
                SCALING_DOWN,
                "Load stopped. Waiting for the HPA to return to the minimum pod count "
                "(scale-down starts after about 30 seconds of low CPU).",
            )
            scale_down_s = self._wait_until_settled(
                self.scale_down_timeout, "Scale-down", cancellable=False, replicas=params["min_replicas"]
            )
            self._event(f"Scale-down complete after {int(scale_down_s)} s")
        except _Cancelled:
            outcome = "cancelled"
        except (DemoError, KubectlError) as exc:
            outcome, error = "failed", str(exc)
        except Exception as exc:  # noqa: BLE001 - surface anything unexpected in the browser
            outcome, error = "failed", f"Unexpected error: {exc}"
        finally:
            self._finish(params, stats, outcome, error, scale_down_s, applied)

    def _monitor_load(self, params: dict, stats: dict) -> None:
        deadline = time.monotonic() + params["duration"] + config.LOCUST_EXIT_MARGIN_S
        failures = [0]
        proc = self._proc
        assert proc is not None
        while True:
            self._check_cancel()
            self._read_progress()
            state = self._fresh_cluster(failures)
            with self._lock:
                load = dict(self._load)
            stats["peak_users"] = max(stats["peak_users"], load["users"])
            stats["peak_rps"] = max(stats["peak_rps"], load["rps"])
            if state is not None:
                stats["peak_replicas"] = max(stats["peak_replicas"], state.hpa_current, state.ready_replicas)
                stats["peak_cpu"] = max(stats["peak_cpu"], state.cpu_utilization or 0)
                if state.hpa_desired > params["min_replicas"] and stats["first_scale_up_s"] is None:
                    stats["first_scale_up_s"] = round(time.monotonic() - stats["load_started_mono"], 1)
                    self._event(f"HPA scaling up: desired {state.hpa_desired}")
                if state.hpa_desired < state.hpa_current:
                    self._set(SCALING_DOWN, f"HPA is scaling down ({state.hpa_current} to {state.hpa_desired}).")
                elif state.hpa_desired > state.hpa_current or state.ready_replicas < state.hpa_desired:
                    self._set(
                        SCALING_UP,
                        f"HPA scaling up: {state.hpa_current} of {state.hpa_desired} replicas "
                        f"({state.ready_replicas} ready).",
                    )
                else:
                    self._set(
                        RUNNING,
                        f"Load test running: {load['users']} users, {load['rps']} requests/s, "
                        f"{state.hpa_current} replica(s).",
                    )
            rc = proc.poll()
            if rc is not None:
                self._read_progress()
                if rc != 0 and not self._stop_requested.is_set():
                    tail = self._locust_tail()
                    raise DemoError(f"Locust exited with code {rc}." + (f"\n{tail}" if tail else ""))
                return
            if self._stop_requested.is_set():
                self._set(STOPPING, "Stopping Locust.")
                self._stop_locust()
                self._read_progress()
                return
            if time.monotonic() > deadline:
                self._event("Locust did not exit in time; stopping it")
                self._stop_locust()
                self._read_progress()
                return
            self._sleep(self.poll)

    def _finish(self, params, stats, outcome, error, scale_down_s, applied) -> None:
        """Always runs: Locust is stopped and the saved HPA settings are restored."""
        self._stop_locust()
        self._read_progress()
        restored: bool | None = True
        if applied or (self._read_state() or {}).get("restored") is False:
            restored = self.restore_hpa(only_if_unchanged=True)
        if restored is False:
            outcome = "failed"
            error = (error + " " if error else "") + (
                "The original HPA settings could not be restored; see the terminal."
            )
        with self._lock:
            load = dict(self._load)
            started, ended = self._load_started, self._load_ended
            load_s = round((ended or time.monotonic()) - started, 1) if started else 0.0
            total, failed = load["total_requests"], load["failed_requests"]
            results = {
                "stopped_early": self._stop_requested.is_set() and outcome != "failed",
                "load_duration_s": load_s,
                "total_requests": total,
                "failed_requests": failed,
                "failure_rate_pct": round(100 * failed / total, 2) if total else 0.0,
                "average_rps": round(total / load_s, 1) if load_s else 0.0,
                "peak_rps": stats["peak_rps"],
                "peak_users": stats["peak_users"],
                "peak_replicas": stats["peak_replicas"],
                "peak_cpu_pct": stats["peak_cpu"],
                "first_scale_up_s": stats["first_scale_up_s"],
                "scale_down_s": None if scale_down_s is None else round(scale_down_s, 1),
                "hpa_restored": restored is not False,
                "settings": params,
            }
            if outcome == "completed":
                self.results = results
                self.error = None
                self.completed_at = time.monotonic()
                self.message = "Demo completed: NetScope load test and scale-down finished."
                self.status = COMPLETED
                self._event("Status: Completed")
                try:
                    self.result_file.write_text(json.dumps(results, indent=2))
                except OSError:
                    pass
            elif outcome == "failed":
                self.results = results
                self.error = error
                self.message = "The demo failed. Fix the problem below and press Start Demo to try again."
                self.status = FAILED
                self._event(f"Status: Failed - {(error or '').splitlines()[0] if error else ''}")
            else:  # cancelled before the load started, or Ctrl+C
                self.results = None
                self.error = None
                self.message = "Cancelled before the load started. Nothing was changed."
                self.status = IDLE
                self._event("Cancelled")
            self._proc = None
