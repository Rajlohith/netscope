"""Gradual ramp-up / sustained peak / ramp-down LoadTestShape for ./full-demo.sh.

Reuses ``NetScopeUser`` verbatim from ``locustfile.py`` inside a single
continuous Locust process (no restarts between stages):

  0–30s    Initial load     10 users
  30–60s   Ramp-up 1        10 -> 50 users
  60–90s   Ramp-up 2        50 -> 100 users
  90–120s  Ramp-up 3        100 -> 150 users
  120–150s Ramp-up 4        150 -> 200 users
  150–195s Peak load        200 users (45s)
  195–225s Ramp-down 1      200 -> 150 users
  225–255s Ramp-down 2      150 -> 100 users
  255–285s Ramp-down 3      100 -> 50 users
  285–315s Ramp-down 4      50 -> 10 users
  315–330s Final reduction  10 -> 0 users
  >=330s   Stop cleanly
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
    (30, 10, 10, "Initial load (10)"),
    (30, 10, 50, "Ramp-up 1 (10->50)"),
    (30, 50, 100, "Ramp-up 2 (50->100)"),
    (30, 100, 150, "Ramp-up 3 (100->150)"),
    (30, 150, 200, "Ramp-up 4 (150->200)"),
    (45, 200, 200, "Peak load (200)"),
    (30, 200, 150, "Ramp-down 1 (200->150)"),
    (30, 150, 100, "Ramp-down 2 (150->100)"),
    (30, 100, 50, "Ramp-down 3 (100->50)"),
    (30, 50, 10, "Ramp-down 4 (50->10)"),
    (15, 10, 0, "Final reduction (10->0)"),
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
                rate = max(1.0, abs(end_u - start_u) / duration * 2.0)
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
    """Single-process Locust shape driving the gradual 330s ramp profile."""

    def tick(self) -> tuple[int, float] | None:
        run_time = self.get_run_time()
        step = evaluate_stage(run_time)
        if step is None:
            _write_stage_snapshot("Completed", 0, run_time)
            return None
        target_users, spawn_rate, label = step
        _write_stage_snapshot(label, target_users, run_time)
        return (target_users, spawn_rate)
