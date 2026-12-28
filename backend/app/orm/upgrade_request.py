"""Persistent Free-to-Pro upgrade requests with optional manual payment evidence."""

import uuid
from datetime import datetime
from enum import Enum

from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db
from app.orm.user import iso_utc, utcnow
from app.plans import UserPlan


class UpgradeRequestStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


def _str_enum(enum_cls):
    return db.Enum(
        enum_cls,
        native_enum=False,
        length=16,
        create_constraint=False,
        values_callable=lambda e: [member.value for member in e],
    )


class UpgradeRequest(db.Model):
    __tablename__ = "upgrade_requests"
    __table_args__ = (
        db.Index("ix_upgrade_requests_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(db.Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        db.Uuid, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    requested_plan: Mapped[UserPlan] = mapped_column(
        _str_enum(UserPlan), nullable=False, default=UserPlan.PRO
    )
    status: Mapped[UpgradeRequestStatus] = mapped_column(
        _str_enum(UpgradeRequestStatus),
        nullable=False,
        default=UpgradeRequestStatus.PENDING,
        index=True,
    )
    transaction_reference: Mapped[str | None] = mapped_column(db.String(128), nullable=True)

    # Evidence metadata — stored outside any public static directory; never exposed via public URL.
    evidence_path: Mapped[str | None] = mapped_column(db.String(512), nullable=True)
    evidence_filename: Mapped[str | None] = mapped_column(db.String(255), nullable=True)
    evidence_content_type: Mapped[str | None] = mapped_column(db.String(64), nullable=True)
    evidence_size_bytes: Mapped[int | None] = mapped_column(db.Integer, nullable=True)
    evidence_sha256: Mapped[str | None] = mapped_column(db.String(64), nullable=True)

    rejection_reason: Mapped[str | None] = mapped_column(db.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, default=utcnow
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), nullable=True
    )

    owner = db.relationship("User")

    @property
    def has_evidence(self) -> bool:
        return bool(self.evidence_path)

    def to_dict(self) -> dict:
        has_ev = self.has_evidence
        return {
            "id": str(self.id),
            "requested_plan": self.requested_plan.value,
            "status": self.status.value,
            "transaction_reference": self.transaction_reference,
            "has_evidence": has_ev,
            "evidence_filename": self.evidence_filename if has_ev else None,
            "evidence_content_type": self.evidence_content_type if has_ev else None,
            "evidence_size_bytes": self.evidence_size_bytes if has_ev else None,
            "evidence_url": f"/api/v1/upgrade-requests/{self.id}/evidence" if has_ev else None,
            "rejection_reason": self.rejection_reason,
            "created_at": iso_utc(self.created_at),
            "reviewed_at": iso_utc(self.reviewed_at),
        }

