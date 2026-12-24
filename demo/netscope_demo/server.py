"""Local HTTP server for the Demo Control Panel (127.0.0.1 only, standard library)."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config, metrics
from .config import ValidationError
from .runner import Busy, DemoRunner

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/data": ("data.html", "text/html; charset=utf-8"),
    "/static/data.js": ("data.js", "text/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_BODY = 4096

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
}


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int, runner: DemoRunner, links: dict[str, str]):
        self.runner = runner
        self.links = links
        self.port = port
        super().__init__(("127.0.0.1", port), PanelHandler)  # loopback only, never 0.0.0.0

    @property
    def allowed_hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    @property
    def allowed_origins(self) -> set[str]:
        return {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}


class PanelHandler(BaseHTTPRequestHandler):
    server: PanelServer
    server_version = "NetScopeDemo"
    sys_version = ""

    def log_message(self, fmt: str, *args) -> None:  # keep the terminal readable
        return

    # -- helpers
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        # Rejecting unknown Host headers blocks DNS-rebinding attacks on this local server.
        if self.headers.get("Host", "") in self.server.allowed_hosts:
            return True
        self._json(403, {"error": "Forbidden host."})
        return False

    # -- routes
    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return
        path = self.path.split("?", 1)[0]
        if path in STATIC_FILES:
            name, ctype = STATIC_FILES[path]
            try:
                self._send(200, (STATIC_DIR / name).read_bytes(), ctype)
            except OSError:
                self._json(500, {"error": f"Missing static file {name}."})
        elif path == "/api/state":
            self._json(200, self.server.runner.snapshot())
        elif path == "/api/metrics":
            self._json(200, metrics.collect())
        elif path == "/api/config":
            self._json(
                200,
                {
                    "params": config.describe(),
                    "presets": config.PRESETS,
                    "defaults": config.defaults(),
                    "links": self.server.links,
                    "scale_down_timeout_s": self.server.runner.scale_down_timeout,
                },
            )
        else:
            self._json(404, {"error": "Not found."})

    def do_POST(self) -> None:  # noqa: N802
        if not self._host_ok():
            return
        # A cross-site form or fetch cannot send application/json without a CORS
        # preflight, which this server never grants; the Origin check is a second guard.
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        origin = self.headers.get("Origin")
        if ctype != "application/json" or (origin and origin not in self.server.allowed_origins):
            self._json(403, {"error": "Forbidden."})
            return
        path = self.path.split("?", 1)[0]
        if path not in ("/api/start", "/api/stop"):
            self._json(404, {"error": "Not found."})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._json(413, {"error": "Request body too large."})
            return
        raw = self.rfile.read(length) if length else b""
        runner = self.server.runner
        try:
            if path == "/api/start":
                try:
                    body = json.loads(raw or b"null")
                except ValueError:
                    self._json(400, {"error": "Request body is not valid JSON."})
                    return
                self._json(202, runner.start(body))
            else:
                self._json(200, runner.stop())
        except ValidationError as exc:
            self._json(400, {"error": "Invalid settings.", "fields": exc.errors})
        except Busy as exc:
            self._json(409, {"error": str(exc)})
