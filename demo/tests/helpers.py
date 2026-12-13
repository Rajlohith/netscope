import http.server
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEMO = HERE.parent
sys.path.insert(0, str(DEMO))

from netscope_demo.kube import Kubectl  # noqa: E402
from netscope_demo.runner import DemoRunner  # noqa: E402


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class Env:
    """Temp dir with fake kubectl state, a fake NetScope health endpoint and a runner."""

    def __init__(self, **runner_kw):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.state_path = t / "state.json"
        self.flag = str(t / "load.flag")
        self.write_state({
            "calls": [], "context": "minikube", "load_flag": self.flag, "cooldown_polls": 3,
            "hpa": {"min": 1, "max": 5, "target": 50, "desired": 1, "current": 1}, "ready": 1,
        })
        os.environ["FAKE_KUBE_STATE"] = str(self.state_path)
        os.environ["FAKE_LOAD_FLAG"] = self.flag
        os.environ.pop("FAKE_LOCUST_CRASH", None)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        kw = dict(poll_interval=0.05, scale_down_timeout=10, baseline_timeout=5, exit_grace=0)
        kw.update(runner_kw)
        self.runner = DemoRunner(
            Kubectl(str(HERE / "fake_kubectl.py")),
            f"http://127.0.0.1:{self.httpd.server_address[1]}",
            t / "rt", str(HERE / "fake_locust.py"), "unused.py", **kw,
        )

    def state(self):
        return json.loads(self.state_path.read_text())

    def write_state(self, d):
        self.state_path.write_text(json.dumps(d))

    def update(self, **kw):
        s = self.state()
        s.update(kw)
        self.write_state(s)

    def calls(self):
        return [" ".join(c) for c in self.state()["calls"]]

    def close(self):
        self.runner.shutdown(5)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()
