import uuid
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(db.Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(db.String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(db.String(256))
    email_verified: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), nullable=True
    )
    # Explicit migration policy: pre-existing accounts created before mandatory
    # verification are grandfathered with verification_required=False so they are
    # neither silently locked out nor falsely marked email_verified=True.
    verification_required: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utcnow
    )

    captures = db.relationship(
        "CaptureRecord", back_populates="owner", cascade="all, delete-orphan"
    )
    verification_tokens = db.relationship(
        "EmailVerificationToken", back_populates="user", cascade="all, delete-orphan"
    )

    @property
    def can_login(self) -> bool:
        return self.email_verified or not self.verification_required

    def get_id(self) -> str:
        return str(self.id)

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "email": self.email,
            "email_verified": self.email_verified,
            "email_verified_at": iso_utc(self.email_verified_at),
            "verification_required": self.verification_required,
            "created_at": iso_utc(self.created_at),
        }


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:  # SQLite drops tzinfo; values are always stored as UTC
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()
