"""Persistent per-user activity events for the live dashboard terminal."""

import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.orm.user import iso_utc, utcnow


class ActivityEvent(db.Model):
    __tablename__ = "activity_events"
    __table_args__ = (
        db.Index("ix_activity_events_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(db.Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        db.Uuid, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capture_id: Mapped[uuid.UUID | None] = mapped_column(
        db.Uuid, db.ForeignKey("captures.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(db.String(48), nullable=False)
    level: Mapped[str] = mapped_column(db.String(16), nullable=False, default="info")
    message: Mapped[str] = mapped_column(db.String(256), nullable=False)
    details: Mapped[dict | None] = mapped_column(db.JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, default=utcnow
    )

    def to_dict(self) -> dict:
        created = self.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return {
            "id": str(self.id),
            "capture_id": str(self.capture_id) if self.capture_id else None,
            "event_type": self.event_type,
            "level": self.level,
            "message": self.message,
            "details": self.details or {},
            "created_at": iso_utc(created),
        }
