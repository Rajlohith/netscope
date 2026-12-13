"""Serve the real panel on a fixed port with the fake cluster, for ui_check.mjs."""
import sys, time, threading
from helpers import Env
from netscope_demo.server import PanelServer
env = Env(exit_grace=60)
srv = PanelServer(int(sys.argv[1]), env.runner, {"grafana": "http://localhost:3000/", "netscope": "http://127.0.0.1"})
threading.Thread(target=srv.serve_forever, daemon=True).start()
print("ready", flush=True)
time.sleep(float(sys.argv[2]))
