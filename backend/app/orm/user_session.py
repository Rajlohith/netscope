"""Server-managed per-tab authentication sessions."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.orm.user import utcnow


class UserSession(db.Model):
    """One independent authenticated session (typically one browser tab).

    Only the SHA-256 hash of the opaque bearer token is persisted; raw tokens are returned
    once at login/registration and never stored or logged on the server.
    """

    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(db.Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        db.Uuid,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(
        db.String(64), nullable=False, unique=True, index=True
    )
    csrf_token: Mapped[str] = mapped_column(db.String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, index=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), nullable=True, index=True
    )
    user_agent: Mapped[str | None] = mapped_column(db.String(256), nullable=True)

    user = db.relationship("User")
