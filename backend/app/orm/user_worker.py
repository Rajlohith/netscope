"""Persistence model tracking each user's dedicated Kubernetes worker Pod state."""

import uuid
from datetime import datetime
from enum import Enum

from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.orm.user import iso_utc, utcnow
from app.plans import UserPlan


class WorkerStatus(str, Enum):
    STARTING = "starting"
    READY = "ready"
    STOPPING = "stopping"
    UNAVAILABLE = "unavailable"


def _str_enum(enum_cls):
    return db.Enum(
        enum_cls,
        native_enum=False,
        length=24,
        create_constraint=False,
        values_callable=lambda e: [member.value for member in e],
    )


class UserWorker(db.Model):
    __tablename__ = "user_workers"

    user_id: Mapped[uuid.UUID] = mapped_column(
        db.Uuid, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    pod_name: Mapped[str | None] = mapped_column(db.String(63), unique=True, nullable=True)
    queue_name: Mapped[str | None] = mapped_column(db.String(80), unique=True, nullable=True)
    plan: Mapped[UserPlan | None] = mapped_column(_str_enum(UserPlan), nullable=True)
    status: Mapped[WorkerStatus] = mapped_column(
        _str_enum(WorkerStatus), nullable=False, default=WorkerStatus.UNAVAILABLE, index=True
    )
    cpu_request: Mapped[str | None] = mapped_column(db.String(16), nullable=True)
    cpu_limit: Mapped[str | None] = mapped_column(db.String(16), nullable=True)
    memory_request: Mapped[str | None] = mapped_column(db.String(16), nullable=True)
    memory_limit: Mapped[str | None] = mapped_column(db.String(16), nullable=True)
    concurrency: Mapped[int | None] = mapped_column(db.Integer, nullable=True)
    last_activity_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), nullable=True, index=True
    )
    last_error: Mapped[str | None] = mapped_column(db.String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    def to_public_dict(self) -> dict:
        """User-safe representation (no K8s credentials, URLs, or internal details)."""
        return {
            "status": self.status.value,
            "plan": self.plan.value if self.plan else None,
            "cpu_request": self.cpu_request,
            "cpu_limit": self.cpu_limit,
            "memory_request": self.memory_request,
            "memory_limit": self.memory_limit,
            "concurrency": self.concurrency,
            "last_activity_at": iso_utc(self.last_activity_at),
            "error": self.last_error,
        }
