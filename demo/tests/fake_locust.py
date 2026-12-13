#!/usr/bin/env python3
"""Fake `locust` that mimics the flags and progress file the demo relies on."""
import json
import os
import signal
import sys
import time

a = sys.argv[1:]
if a[:1] == ["--version"]:
    print("locust 0.0-fake")
    sys.exit(0)
get = lambda f: a[a.index(f) + 1]
users, duration = int(get("--users")), int(get("--run-time").rstrip("s"))
if os.environ.get("FAKE_LOCUST_CRASH"):
    print("boom: cannot connect", file=sys.stderr)
    sys.exit(2)
flag = os.environ["FAKE_LOAD_FLAG"]
prog = os.environ["NETSCOPE_LOCUST_PROGRESS_FILE"]
open(flag, "w").close()
stop = []
signal.signal(signal.SIGINT, lambda *_: stop.append(1))
signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
t0, n = time.time(), 0
while time.time() - t0 < duration and not stop:
    n += 50
    json.dump({"user_count": min(users, n // 5), "rps": 40.5, "total_requests": n, "failed_requests": n // 50}, open(prog, "w"))
    time.sleep(0.2)
os.unlink(flag)
sys.exit(0)
