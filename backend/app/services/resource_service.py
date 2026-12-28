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


def get_user_resource_summary(user: User) -> dict:
    """Return plan, limits, and current usage strictly scoped to *user*."""
    limits: PlanLimits = get_plan_limits(user.plan)
    storage_used = get_storage_used_bytes(user.id)
    active_analyses = get_active_analysis_count(user.id)
    return {
        "plan": limits.plan.value,
        "limits": limits.to_dict(),
        "usage": {
            "storage_used_bytes": storage_used,
            "storage_remaining_bytes": max(0, limits.storage_quota_bytes - storage_used),
            "active_analyses": active_analyses,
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
    user.plan = resolved_plan
    db.session.commit()
    return user
