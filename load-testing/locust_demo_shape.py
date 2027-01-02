"""Gradual ramp-up / peak / ramp-down LoadTestShape for ./full-demo.sh.

Reuses ``NetScopeUser`` verbatim from ``locustfile.py`` inside a single
continuous Locust process (no restarts between stages):

  0–10s    Initial         10 users
  10–20s   Ramp-up         10 -> 50 users
  20–30s   Ramp-up         50 -> 100 users
  30–40s   Ramp-up         100 -> 150 users
  40–50s   Ramp-up         150 -> 200 users
  50–110s  Peak load       200 users (60s)
  110–120s Ramp-down       200 -> 150 users
  120–130s Ramp-down       150 -> 100 users
  130–140s Ramp-down       100 -> 50 users
  140–150s Ramp-down       50 -> 0 users
  >=150s   Stop cleanly
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from locust import LoadTestShape

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

# Reuse the existing NetScopeUser tasks and progress reporter unchanged.
from locustfile import NetScopeUser  # noqa: E402, F401

# (duration_seconds, start_users, end_users, stage_label)
STAGES: tuple[tuple[int, int, int, str], ...] = (
    (10, 10, 10, "Initial (10)"),
    (10, 10, 50, "Ramp-up (10->50)"),
    (10, 50, 100, "Ramp-up (50->100)"),
    (10, 100, 150, "Ramp-up (100->150)"),
    (10, 150, 200, "Ramp-up (150->200)"),
    (60, 200, 200, "Peak load (200)"),
    (10, 200, 150, "Ramp-down (200->150)"),
    (10, 150, 100, "Ramp-down (150->100)"),
    (10, 100, 50, "Ramp-down (100->50)"),
    (10, 50, 0, "Ramp-down (50->0)"),
)

TOTAL_DURATION_S: int = sum(duration for duration, _, _, _ in STAGES)
MAX_USERS: int = 200
STAGE_FILE: str | None = os.environ.get("NETSCOPE_LOCUST_STAGE_FILE")


def evaluate_stage(run_time_s: float) -> tuple[int, float, str] | None:
    """Return ``(target_users, spawn_rate, stage_label)`` for *run_time_s*, or ``None`` to stop."""
    if run_time_s < 0:
        run_time_s = 0.0
    elapsed = 0.0
    for duration, start_u, end_u, label in STAGES:
        stage_end = elapsed + duration
        if run_time_s < stage_end:
            if start_u == end_u:
                target = start_u
                rate = 10.0
            else:
                progress = (run_time_s - elapsed) / duration
                target = round(start_u + (end_u - start_u) * progress)
                rate = max(10.0, abs(end_u - start_u) / duration * 2.0)
            target = max(0, min(MAX_USERS, int(target)))
            return target, rate, label
        elapsed = stage_end
    return None


def _write_stage_snapshot(stage: str, target_users: int, run_time_s: float) -> None:
    if not STAGE_FILE:
        return
    payload = {
        "stage": stage,
        "target_users": target_users,
        "run_time_s": round(run_time_s, 1),
    }
    tmp = f"{STAGE_FILE}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, STAGE_FILE)
    except OSError:
        pass


class DemoRampShape(LoadTestShape):
    """Single-process Locust shape driving the gradual 150s ramp profile."""

    def tick(self) -> tuple[int, float] | None:
        run_time = self.get_run_time()
        step = evaluate_stage(run_time)
        if step is None:
            _write_stage_snapshot("Completed", 0, run_time)
            return None
        target_users, spawn_rate, label = step
        _write_stage_snapshot(label, target_users, run_time)
        return (target_users, spawn_rate)
