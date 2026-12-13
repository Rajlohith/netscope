"""Sandbox check: real Locust + the project's locustfile, supervised by DemoRunner,
against a local dummy HTTP server and the fake cluster. Usage: real_locust_check.py LOCUST_BIN"""
import sys
import time

from helpers import Env, DEMO
from netscope_demo import runner as R

env = Env()
r = env.runner
r.locust_bin = sys.argv[1]
r.locustfile = str(DEMO.parent / "load-testing" / "locustfile.py")
r.start({"users": 20, "spawn_rate": 10, "duration": 30, "max_replicas": 3, "cpu_target": 40})
end = time.time() + 40
seen_users = 0
while time.time() < end:
    s = r.snapshot()
    seen_users = max(seen_users, s["load"]["users"])
    if s["load"]["total_requests"] > 300:
        break
    time.sleep(0.5)
print("live:", s["status"], s["load"])
assert s["load"]["total_requests"] > 300 and seen_users >= 10, "no live stats from real Locust"
r.stop()
end = time.time() + 60
while time.time() < end and r.status != R.COMPLETED:
    time.sleep(0.5)
print("final:", r.status, r.error)
print("results:", r.results)
assert r.status == R.COMPLETED and r.results["hpa_restored"]
print("log tail:\n" + r._locust_tail(12))
env.close()
print("REAL LOCUST OK")
