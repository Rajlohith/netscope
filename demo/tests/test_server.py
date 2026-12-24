import http.client
import json
import re
import socket
import threading
import unittest
from pathlib import Path

from helpers import DEMO, Env
from netscope_demo.server import PanelServer
from test_runner import P, wait_for


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.port = free_port()
        self.srv = PanelServer(self.port, self.env.runner, {"grafana": "http://g", "netscope": "http://n"})
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.env.close()

    def req(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, (bytes, str)) else json.dumps(body)
        c.request(method, path, data, h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw), r
        except ValueError:
            return r.status, raw, r

    J = {"Content-Type": "application/json"}

    def test_listens_on_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_static_files_and_security_headers(self):
        for path, marker in (("/", b"<title>NetScope Demo Control Panel"), ("/static/app.js", b"use strict"), ("/static/style.css", b"--bg")):
            st, body, r = self.req("GET", path)
            self.assertEqual(st, 200)
            self.assertIn(marker, body)
            self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
            self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(self.req("GET", "/static/../server.py")[0], 404)
        self.assertEqual(self.req("GET", "/nope")[0], 404)

    def test_config_endpoint_matches_spec(self):
        st, body, _ = self.req("GET", "/api/config")
        self.assertEqual(st, 200)
        self.assertEqual([p["key"] for p in body["params"]], ["users", "spawn_rate", "duration", "min_replicas", "max_replicas", "cpu_target"])
        self.assertEqual(body["defaults"]["duration"], 120)

    def test_state_has_all_display_fields(self):
        st, body, _ = self.req("GET", "/api/state")
        self.assertEqual(st, 200)
        for k in ("status", "load", "cluster", "can_start", "can_stop", "events", "error"):
            self.assertIn(k, body)
        for k in ("users", "rps", "total_requests", "failed_requests", "elapsed_s"):
            self.assertIn(k, body["load"])
        for k in ("hpa_current", "hpa_desired", "available_replicas"):
            self.assertIn(k, body["cluster"])
        self.assertEqual(body["status"], "Idle")

    def test_foreign_host_header_rejected(self):
        self.assertEqual(self.req("GET", "/api/state", host="evil.example:8765")[0], 403)
        self.assertEqual(self.req("GET", "/api/state", host=f"localhost:{self.port}")[0], 200)

    def test_post_requires_json_and_same_origin(self):
        body = json.dumps(P)
        self.assertEqual(self.req("POST", "/api/start", body, {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.req("POST", "/api/start", body, {**self.J, "Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/start", body)[0], 403)  # no content type
        self.assertEqual(self.env.calls(), [])

    def test_validation_errors_are_400_with_field_messages(self):
        st, body, _ = self.req("POST", "/api/start", {**P, "users": 500, "cpu_target": 5}, self.J)
        self.assertEqual(st, 400)
        self.assertEqual(set(body["fields"]), {"users", "cpu_target"})
        self.assertEqual(self.req("POST", "/api/start", "not json", self.J)[0], 400)
        self.assertEqual(self.req("POST", "/api/start", "[]", self.J)[0], 400)
        self.assertEqual(self.req("POST", "/api/start", b"x" * 5000, self.J)[0], 413)
        self.assertEqual(self.env.calls(), [])

    def test_start_busy_and_stop_over_http(self):
        origin = {**self.J, "Origin": f"http://127.0.0.1:{self.port}"}
        self.assertEqual(self.req("POST", "/api/stop", {}, origin)[0], 409)
        st, body, _ = self.req("POST", "/api/start", P, origin)
        self.assertEqual(st, 202)
        self.assertEqual(body["config"], {"min_replicas": 1, **P})
        wait_for(lambda: self.env.runner.snapshot()["load"]["total_requests"] > 50)
        st, body, _ = self.req("GET", "/api/state")
        self.assertTrue(body["busy"])
        self.assertFalse(body["can_start"])
        self.assertEqual(self.req("POST", "/api/start", P, origin)[0], 409)
        self.assertEqual(self.req("POST", "/api/stop", {}, origin)[0], 200)
        wait_for(lambda: self.req("GET", "/api/state")[1]["status"] == "Completed")


class StaticChecks(unittest.TestCase):
    def test_html_ids_used_by_js_exist(self):
        html = (DEMO / "static/index.html").read_text()
        js = (DEMO / "static/app.js").read_text()
        ids = set(re.findall(r'id="([^"]+)"', html))
        used = set(re.findall(r'\$\("([a-z0-9-]+)"\)', js))
        self.assertFalse(used - ids, f"ids used by app.js but missing in HTML: {used - ids}")
        for tag in ("section", "main", "header", "dl", "ol"):
            self.assertEqual(len(re.findall(f"<{tag}[ >]", html)), len(re.findall(f"</{tag}>", html)), tag)

    def test_no_external_resources_or_inline_script(self):
        html = (DEMO / "static/index.html").read_text()
        self.assertNotRegex(html, r'(src|href)="https?://')
        self.assertNotRegex(html, r"<script(?![^>]*src=)")
        self.assertNotIn("style=", html)

    def test_buttons_present(self):
        html = (DEMO / "static/index.html").read_text()
        for label in ("Start Demo", "Stop Load Test", "Restore Default Settings", "Light", "Normal", "Heavy"):
            self.assertIn(label, html)


class NoManualScaling(unittest.TestCase):
    def test_sources_never_scale_the_deployment(self):
        for f in list((DEMO / "netscope_demo").glob("*.py")) + [DEMO / "control_panel.py", DEMO / "../demo.sh"]:
            text = Path(f).read_text()
            code = "\n".join(l for l in text.splitlines() if not l.strip().startswith("#"))
            self.assertNotRegex(code, r"kubectl[^\n]*\bscale\b", f)
            self.assertNotRegex(code, r'run\(\s*"scale"', f)
            self.assertNotRegex(code, r'"scale"\s*,', f)


if __name__ == "__main__":
    unittest.main()
