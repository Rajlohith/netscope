import uuid
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.plans import PlanLimits, UserPlan, get_plan_limits


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _plan_enum():
    # Stored as VARCHAR holding lowercase values: portable across PostgreSQL and SQLite.
    return db.Enum(
        UserPlan,
        native_enum=False,
        length=16,
        create_constraint=False,
        values_callable=lambda e: [member.value for member in e],
    )


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(db.Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(db.String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(db.String(256))
    plan: Mapped[UserPlan] = mapped_column(
        _plan_enum(), nullable=False, default=UserPlan.FREE
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utcnow
    )

    captures = db.relationship(
        "CaptureRecord", back_populates="owner", cascade="all, delete-orphan"
    )

    @property
    def limits(self) -> PlanLimits:
        return get_plan_limits(self.plan)

    def get_id(self) -> str:
        return str(self.id)

    def to_dict(self) -> dict:
        limits = self.limits
        return {
            "id": str(self.id),
            "email": self.email,
            "plan": limits.plan.value,
            "limits": limits.to_dict(),
            "created_at": iso_utc(self.created_at),
        }


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:  # SQLite drops tzinfo; values are always stored as UTC
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()
