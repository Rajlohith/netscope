"""Best-effort per-user activity event logging (DB + stdout Python logger).

Failures while persisting an activity event are logged and swallowed so they never
interrupt uploads, analysis jobs, deletions, or authentication requests.
"""

from __future__ import annotations

import logging
import sys
import uuid
from typing import Any

from app.extensions import db
from app.orm import ActivityEvent, User

DEFAULT_EVENT_LIMIT = 50
MAX_EVENT_LIMIT = 100
MAX_RETAINED_EVENTS_PER_USER = 500
MAX_MESSAGE_LENGTH = 256

_LEVEL_MAP = {
    "info": logging.INFO,
    "success": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

activity_logger = logging.getLogger("netscope.activity")
if not activity_logger.handlers and not logging.getLogger().handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [netscope.activity] %(message)s")
    )
    activity_logger.addHandler(_handler)
activity_logger.setLevel(logging.INFO)

_internal_logger = logging.getLogger(__name__)


def _sanitize_message(message: str) -> str:
    cleaned = " ".join(str(message).replace("\r", " ").replace("\n", " ").split())
    return cleaned[:MAX_MESSAGE_LENGTH]


def _sanitize_details(details: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(details, dict):
        return None
    safe: dict[str, Any] = {}
    for key, value in details.items():
        if not isinstance(key, str):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            safe[key[:48]] = value[:128] if isinstance(value, str) else value
    return safe or None


def record_event(
    owner_id: uuid.UUID,
    event_type: str,
    message: str,
    *,
    level: str = "info",
    capture_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> ActivityEvent | None:
    """Persist a safe activity event for *owner_id* and emit it to stdout logging.

    Never raises: any persistence failure is logged as a warning and swallowed.
    """
    safe_level = level if level in _LEVEL_MAP else "info"
    safe_type = str(event_type)[:48]
    safe_message = _sanitize_message(message)
    safe_details = _sanitize_details(details)

    # Emit to stdout logger using a non-PII short user ID prefix.
    capture_part = f" capture={str(capture_id)[:8]}" if capture_id else ""
    activity_logger.log(
        _LEVEL_MAP[safe_level],
        "[%s] %s (user=%s%s)",
        safe_type,
        safe_message,
        str(owner_id)[:8],
        capture_part,
    )

    try:
        with db.session.begin_nested():
            event = ActivityEvent(
                owner_id=owner_id,
                capture_id=capture_id,
                event_type=safe_type,
                level=safe_level,
                message=safe_message,
                details=safe_details,
            )
            db.session.add(event)
            db.session.flush()
            _prune_old_events(owner_id)
        db.session.commit()
        return event
    except Exception:
        db.session.rollback()
        _internal_logger.warning(
            "Failed to persist activity event %s for user %s",
            safe_type,
            str(owner_id)[:8],
            exc_info=True,
        )
        return None


def _prune_old_events(owner_id: uuid.UUID) -> None:
    """Keep at most ``MAX_RETAINED_EVENTS_PER_USER`` recent rows per user."""
    stale_ids = (
        db.session.execute(
            db.select(ActivityEvent.id)
            .where(ActivityEvent.owner_id == owner_id)
            .order_by(ActivityEvent.created_at.desc(), ActivityEvent.id.desc())
            .offset(MAX_RETAINED_EVENTS_PER_USER)
        )
        .scalars()
        .all()
    )
    if stale_ids:
        db.session.execute(
            db.delete(ActivityEvent).where(ActivityEvent.id.in_(stale_ids))
        )


def list_events(user: User, *, limit: int = DEFAULT_EVENT_LIMIT) -> list[ActivityEvent]:
    """Return the most recent *limit* events for *user*, ordered oldest to newest."""
    clamped = max(1, min(int(limit), MAX_EVENT_LIMIT))
    rows = (
        db.session.execute(
            db.select(ActivityEvent)
            .where(ActivityEvent.owner_id == user.id)
            .order_by(ActivityEvent.created_at.desc(), ActivityEvent.id.desc())
            .limit(clamped)
        )
        .scalars()
        .all()
    )
    rows.reverse()
    return rows


def get_owned_event(user: User, event_id: uuid.UUID) -> ActivityEvent | None:
    return db.session.execute(
        db.select(ActivityEvent).where(
            ActivityEvent.id == event_id, ActivityEvent.owner_id == user.id
        )
    ).scalar_one_or_none()
