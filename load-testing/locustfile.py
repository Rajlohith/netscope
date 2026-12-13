import json
import os

import gevent
from locust import HttpUser, between, events, task

# When NETSCOPE_LOCUST_PROGRESS_FILE is set (the demo control panel sets it), a
# JSON snapshot of the live statistics is written there once per second so the
# browser can show users, requests per second and failures. Without the variable
# this file behaves exactly like a plain Locust test.
PROGRESS_FILE = os.environ.get("NETSCOPE_LOCUST_PROGRESS_FILE")


def _write_progress(environment, state):
    runner = environment.runner
    if not PROGRESS_FILE or runner is None:
        return
    total = runner.stats.total
    payload = {
        "state": state,
        "user_count": runner.user_count,
        "rps": total.current_rps,
        "total_requests": total.num_requests,
        "failed_requests": total.num_failures,
    }
    tmp = PROGRESS_FILE + ".tmp"
    try:
        with open(tmp, "w") as fh:
            json.dump(payload, fh)
        os.replace(tmp, PROGRESS_FILE)
    except OSError:
        pass


@events.init.add_listener
def _start_progress_reporter(environment, **kwargs):
    if not PROGRESS_FILE:
        return

    def loop():
        while True:
            _write_progress(environment, "running")
            gevent.sleep(1)

    gevent.spawn(loop)


@events.quitting.add_listener
def _final_progress(environment, **kwargs):
    _write_progress(environment, "finished")


class NetScopeUser(HttpUser):
    wait_time = between(0.1, 0.5)

    @task
    def health_check(self):
        self.client.get("/api/v1/health")
