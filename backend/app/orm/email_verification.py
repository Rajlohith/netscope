"""Persistence model for single-use, expiring email verification tokens.

Only the SHA-256 hex digest of each raw token is stored; raw tokens are sent solely
inside the verification email link.
"""

import uuid
from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.orm.user import utcnow


class EmailVerificationToken(db.Model):
    __tablename__ = "email_verification_tokens"

    id: Mapped[uuid.UUID] = mapped_column(db.Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        db.Uuid, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(db.String(64), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, index=True
    )
    used_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), nullable=True
    )

    user = db.relationship("User", back_populates="verification_tokens")
