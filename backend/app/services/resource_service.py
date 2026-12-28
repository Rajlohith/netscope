"""Per-user resource usage calculation and plan management helpers."""

from __future__ import annotations

import uuid

from sqlalchemy import func

from app.extensions import db
from app.models.capture import CaptureStatus
from app.orm import CaptureRecord, User
from app.plans import PlanLimits, UserPlan, get_plan_limits
from app.services.email_validation import normalize_email

ACTIVE_ANALYSIS_STATUSES: tuple[CaptureStatus, ...] = (
    CaptureStatus.PENDING,
    CaptureStatus.PROCESSING,
)


def get_storage_used_bytes(user_id: uuid.UUID) -> int:
    """Total bytes occupied by all existing capture records owned by *user_id*."""
    total = db.session.execute(
        db.select(func.coalesce(func.sum(CaptureRecord.file_size_bytes), 0)).where(
            CaptureRecord.owner_id == user_id
        )
    ).scalar_one()
    return int(total)


def get_active_analysis_count(user_id: uuid.UUID) -> int:
    """Count captures owned by *user_id* currently in ``pending`` or ``processing`` state."""
    count = db.session.execute(
        db.select(func.count(CaptureRecord.id)).where(
            CaptureRecord.owner_id == user_id,
            CaptureRecord.status.in_(ACTIVE_ANALYSIS_STATUSES),
        )
    ).scalar_one()
    return int(count)


def get_active_analysis_counts(user_id: uuid.UUID) -> tuple[int, int]:
    """Return ``(queued_count, processing_count)`` for *user_id*."""
    rows = db.session.execute(
        db.select(CaptureRecord.status, func.count(CaptureRecord.id))
        .where(
            CaptureRecord.owner_id == user_id,
            CaptureRecord.status.in_(ACTIVE_ANALYSIS_STATUSES),
        )
        .group_by(CaptureRecord.status)
    ).all()
    counts = {status: int(cnt) for status, cnt in rows}
    return counts.get(CaptureStatus.PENDING, 0), counts.get(CaptureStatus.PROCESSING, 0)


def get_user_resource_summary(user: User) -> dict:
    """Return plan, limits, and current usage strictly scoped to *user*."""
    limits: PlanLimits = get_plan_limits(user.plan)
    storage_used = get_storage_used_bytes(user.id)
    queued, processing = get_active_analysis_counts(user.id)
    return {
        "plan": limits.plan.value,
        "limits": limits.to_dict(),
        "usage": {
            "storage_used_bytes": storage_used,
            "storage_remaining_bytes": max(0, limits.storage_quota_bytes - storage_used),
            "active_analyses": queued + processing,
            "queued_analyses": queued,
            "processing_analyses": processing,
        },
    }


def set_user_plan(email: str, plan: UserPlan | str) -> User:
    """Update an existing user's plan (``free`` or ``pro``)."""
    resolved_plan = plan if isinstance(plan, UserPlan) else UserPlan(plan.strip().lower())
    normalized = normalize_email(email)
    user = db.session.execute(
        db.select(User).filter_by(email=normalized)
    ).scalar_one_or_none()
    if user is None:
        raise LookupError(f"No user found with email {normalized!r}.")
    old_plan = user.plan.value if isinstance(user.plan, UserPlan) else str(user.plan)
    user.plan = resolved_plan
    db.session.commit()
    from app.services.activity_service import record_event
    from app.services import k8s_worker_manager

    record_event(
        user.id,
        "plan.changed",
        f"Plan updated from {old_plan} to {resolved_plan.value}",
        level="info",
        details={"old_plan": old_plan, "plan": resolved_plan.value},
    )
    # Always reconcile so repeated calls are idempotent and heal any drifted UserWorker.
    k8s_worker_manager.sync_worker_for_user(user)
    return user
