"""Centralized Free and Pro plan definitions and resource limits.

NetScope intentionally supports exactly two plans: ``free`` and ``pro``.
All quota checks, API representations, Kubernetes worker Pod resources, and
scheduling priorities read from here so limits are never duplicated.
"""

from __future__ import annotations

import uuid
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
    # Modest Kubernetes requests let multiple user worker Pods schedule on small
    # clusters (such as Minikube) while limits strictly enforce plan caps.
    cpu_request_millicores: int
    memory_request_bytes: int
    priority: str
    # Kombu Redis/Valkey priority steps default to [0, 3, 6, 9], where lower numeric
    # values are dequeued first when queue_order_strategy="priority".
    celery_priority: int

    @property
    def cpu_request_k8s(self) -> str:
        return f"{self.cpu_request_millicores}m"

    @property
    def cpu_limit_k8s(self) -> str:
        return f"{int(round(self.cpu_limit * 1000))}m"

    @property
    def memory_request_k8s(self) -> str:
        return f"{self.memory_request_bytes // MIB}Mi"

    @property
    def memory_limit_k8s(self) -> str:
        if self.memory_limit_bytes % GIB == 0:
            return f"{self.memory_limit_bytes // GIB}Gi"
        return f"{self.memory_limit_bytes // MIB}Mi"

    def to_dict(self) -> dict:
        return {
            "plan": self.plan.value,
            "storage_quota_bytes": self.storage_quota_bytes,
            "max_concurrent_analyses": self.max_concurrent_analyses,
            "memory_limit_bytes": self.memory_limit_bytes,
            "memory_request_bytes": self.memory_request_bytes,
            "cpu_limit": self.cpu_limit,
            "cpu_request": self.cpu_request_millicores / 1000.0,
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
        cpu_request_millicores=100,
        memory_request_bytes=192 * MIB,
        priority="normal",
        celery_priority=6,
    ),
    UserPlan.PRO: PlanLimits(
        plan=UserPlan.PRO,
        storage_quota_bytes=2 * GB,
        max_concurrent_analyses=2,
        memory_limit_bytes=1 * GIB,
        cpu_limit=1.0,
        cpu_request_millicores=200,
        memory_request_bytes=256 * MIB,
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


def validate_user_uuid(user_id: uuid.UUID | str) -> uuid.UUID:
    """Strictly parse and validate a user UUID before using it in K8s or queue names."""
    if isinstance(user_id, uuid.UUID):
        return user_id
    return uuid.UUID(str(user_id).strip())


def user_queue_name(user_id: uuid.UUID | str) -> str:
    """Deterministic Celery queue name isolated to a single user UUID."""
    uid = validate_user_uuid(user_id)
    return f"netscope.user.{str(uid).lower()}"


def user_worker_pod_name(user_id: uuid.UUID | str) -> str:
    """Deterministic, RFC 1123-safe Kubernetes Pod name (52 chars <= 63)."""
    uid = validate_user_uuid(user_id)
    return f"netscope-worker-{str(uid).lower()}"
