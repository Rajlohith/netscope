"""Server-managed per-tab authentication session lifecycle."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from flask import current_app

from app.extensions import db
from app.orm import User, UserSession
from app.orm.user import utcnow

_TOUCH_INTERVAL_SECONDS = 60
_DEFAULT_SESSION_LIFETIME_SECONDS = 7 * 24 * 3600
_DEFAULT_IDLE_TIMEOUT_SECONDS = 24 * 3600


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def hash_session_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of an opaque bearer session token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def extract_bearer_token(header_value: str | None) -> str | None:
    """Parse ``Authorization: Bearer <token>``. Returns None if missing or malformed."""
    if not header_value or not isinstance(header_value, str):
        return None
    parts = header_value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def session_lifetime_seconds() -> int:
    try:
        return int(current_app.config.get("TAB_SESSION_LIFETIME_SECONDS", _DEFAULT_SESSION_LIFETIME_SECONDS))
    except RuntimeError:
        return _DEFAULT_SESSION_LIFETIME_SECONDS


def session_idle_timeout_seconds() -> int:
    try:
        return int(current_app.config.get("TAB_SESSION_IDLE_TIMEOUT_SECONDS", _DEFAULT_IDLE_TIMEOUT_SECONDS))
    except RuntimeError:
        return _DEFAULT_IDLE_TIMEOUT_SECONDS


def create_session(user: User, *, user_agent: str | None = None) -> tuple[UserSession, str]:
    """Create a brand-new independent session for *user*.

    Returns ``(session_row, raw_bearer_token)``. Only the SHA-256 hash is persisted.
    """
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    now = utcnow()
    lifetime = max(1, session_lifetime_seconds())
    clean_ua = (user_agent or "").strip()[:256] or None

    row = UserSession(
        user_id=user.id,
        token_hash=hash_session_token(raw_token),
        csrf_token=csrf_token,
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(seconds=lifetime),
        user_agent=clean_ua,
    )
    db.session.add(row)
    db.session.commit()
    return row, raw_token


def is_session_active(row: UserSession | None, *, now: datetime | None = None) -> bool:
    if row is None or row.revoked_at is not None:
        return False
    current = now or utcnow()
    if _ensure_utc(row.expires_at) <= current:
        return False
    idle = session_idle_timeout_seconds()
    if idle > 0 and (_ensure_utc(row.last_seen_at) + timedelta(seconds=idle)) <= current:
        return False
    return True


def resolve_session(raw_token: str | None, *, touch: bool = True) -> UserSession | None:
    """Resolve an active ``UserSession`` from a raw bearer token, or return None."""
    if not raw_token:
        return None
    digest = hash_session_token(raw_token)
    row = db.session.execute(
        db.select(UserSession).filter_by(token_hash=digest)
    ).scalar_one_or_none()
    now = utcnow()
    if not is_session_active(row, now=now):
        return None
    # Refresh last_seen_at lazily so high-frequency polling does not write on every request.
    if touch and (now - _ensure_utc(row.last_seen_at)).total_seconds() >= _TOUCH_INTERVAL_SECONDS:
        row.last_seen_at = now
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
    return row


def verify_session_csrf(row: UserSession | None, provided_token: str | None) -> bool:
    """Constant-time validation of a CSRF token bound to *row*."""
    if row is None or not provided_token or not isinstance(provided_token, str):
        return False
    return hmac.compare_digest(row.csrf_token, provided_token.strip())


def revoke_session(row: UserSession | None) -> bool:
    """Revoke exactly one session row without affecting any other sessions."""
    if row is None or row.revoked_at is not None:
        return False
    row.revoked_at = utcnow()
    db.session.commit()
    return True


def revoke_token(raw_token: str | None) -> bool:
    if not raw_token:
        return False
    digest = hash_session_token(raw_token)
    row = db.session.execute(
        db.select(UserSession).filter_by(token_hash=digest)
    ).scalar_one_or_none()
    return revoke_session(row)


def revoke_all_user_sessions(user_id: uuid.UUID) -> int:
    """Revoke every active session owned by *user_id* (e.g. password reset / account removal)."""
    now = utcnow()
    result = db.session.execute(
        db.update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    db.session.commit()
    return int(result.rowcount or 0)


def cleanup_expired_sessions(*, retention_days: int = 7) -> int:
    """Delete expired or long-revoked session rows."""
    now = utcnow()
    cutoff = now - timedelta(days=max(0, retention_days))
    result = db.session.execute(
        db.delete(UserSession).where(
            db.or_(
                UserSession.expires_at <= now,
                db.and_(UserSession.revoked_at.is_not(None), UserSession.revoked_at <= cutoff),
            )
        )
    )
    db.session.commit()
    return int(result.rowcount or 0)
