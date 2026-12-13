#!/usr/bin/env python3
"""Fake Grafana for the sandbox. Usage: fake_grafana.py PORT MODE  (MODE: viewer|login|editor)."""
import base64
import http.server
import json
import sys

PORT, MODE = int(sys.argv[1]), sys.argv[2]
ADMIN = "Basic " + base64.b64encode(b"admin:s3cret").decode()
UID = "netscope-autoscaling"


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body="", headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        data = body.encode() if isinstance(body, str) else body
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def admin(self):
        return self.headers.get("Authorization") == ADMIN

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/health":
            return self.send(200, json.dumps({"database": "ok"}))
        if p == "/login":
            return self.send(200, "<html>login</html>")
        if p.startswith("/d/"):
            if MODE == "login" and not self.admin():
                return self.send(302, "", {"Location": "/login?redirect=" + p})
            return self.send(200, "<html>dash</html>")
        if p == f"/api/dashboards/uid/{UID}":
            if MODE == "login" and not self.admin():
                return self.send(401, "{}")
            edit = MODE == "editor"
            return self.send(200, json.dumps({"dashboard": {"uid": UID}, "meta": {"canEdit": edit, "canAdmin": edit}}))
        if p == "/api/admin/settings":
            return self.send(200 if (self.admin() or MODE == "editor") else 403, "{}")
        if p == "/api/user":
            return self.send(200, json.dumps({"isGrafanaAdmin": True})) if self.admin() else self.send(401, "{}")
        self.send(404, "{}")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/api/dashboards/db":
            return self.send(400 if MODE == "editor" else 403, "{}")
        self.send(404, "{}")


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
