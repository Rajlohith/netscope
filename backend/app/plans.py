"""Centralized Free and Pro plan definitions and resource limits.

NetScope intentionally supports exactly two plans: ``free`` and ``pro``.
All quota checks, API representations, and scheduling priorities read from here
so limits are never scattered across the codebase.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

MB = 1024 * 1024
GB = 1024 * 1024 * 1024
MIB = 1024 * 1024
GIB = 1024 * 1024 * 1024


class UserPlan(str, Enum):
    FREE = "free"
    PRO = "pro"


@dataclass(frozen=True)
class PlanLimits:
    plan: UserPlan
    storage_quota_bytes: int
    max_concurrent_analyses: int
    memory_limit_bytes: int
    cpu_limit: float
    priority: str
    # Kombu Redis/Valkey priority steps default to [0, 3, 6, 9], where lower numeric
    # values are dequeued first when queue_order_strategy="priority".
    celery_priority: int

    def to_dict(self) -> dict:
        return {
            "plan": self.plan.value,
            "storage_quota_bytes": self.storage_quota_bytes,
            "max_concurrent_analyses": self.max_concurrent_analyses,
            "memory_limit_bytes": self.memory_limit_bytes,
            "cpu_limit": self.cpu_limit,
            "priority": self.priority,
            "celery_priority": self.celery_priority,
        }


PLAN_LIMITS: dict[UserPlan, PlanLimits] = {
    UserPlan.FREE: PlanLimits(
        plan=UserPlan.FREE,
        storage_quota_bytes=500 * MB,
        max_concurrent_analyses=1,
        memory_limit_bytes=512 * MIB,
        cpu_limit=0.5,
        priority="normal",
        celery_priority=6,
    ),
    UserPlan.PRO: PlanLimits(
        plan=UserPlan.PRO,
        storage_quota_bytes=2 * GB,
        max_concurrent_analyses=2,
        memory_limit_bytes=1 * GIB,
        cpu_limit=1.0,
        priority="high",
        celery_priority=0,
    ),
}

CELERY_PRIORITY_STEPS: tuple[int, ...] = (0, 3, 6, 9)


def get_plan_limits(plan: UserPlan | str | None) -> PlanLimits:
    """Return the ``PlanLimits`` for *plan* (accepting a ``UserPlan`` or lowercase string)."""
    if isinstance(plan, UserPlan):
        resolved = plan
    elif isinstance(plan, str):
        resolved = UserPlan(plan.strip().lower())
    else:
        resolved = UserPlan.FREE
    return PLAN_LIMITS[resolved]
