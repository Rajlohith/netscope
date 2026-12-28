"""Free-to-Pro manual upgrade request lifecycle and operator review."""

from __future__ import annotations

import uuid
from pathlib import Path

from flask import current_app
from werkzeug.datastructures import FileStorage

from app.extensions import db
from app.orm import UpgradeRequest, UpgradeRequestStatus, User
from app.orm.user import utcnow
from app.plans import UserPlan
from app.services import activity_service, evidence_storage
from app.services.evidence_storage import EvidenceRejected

MAX_UTR_LENGTH = 128
MAX_REJECTION_REASON_LENGTH = 500


class UpgradeRequestConflict(Exception):
    """Raised when an upgrade request cannot be created or reviewed in the current state."""


class UpgradeRequestValidationError(Exception):
    """Raised on invalid transaction reference or rejection reason."""


def _sanitize_utr(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(str(value).strip().split())
    if not cleaned:
        return None
    if len(cleaned) > MAX_UTR_LENGTH:
        raise UpgradeRequestValidationError(
            f"Transaction reference / UTR must be at most {MAX_UTR_LENGTH} characters."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise UpgradeRequestValidationError("Transaction reference contains invalid characters.")
    return cleaned


def _configured_qr_file() -> tuple[Path, str] | None:
    raw_path = current_app.config.get("PRO_PAYMENT_QR_PATH")
    if not raw_path:
        return None
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file():
        return None
    suffix = path.suffix.lower()
    if suffix == ".png":
        return path, "image/png"
    if suffix in (".jpg", ".jpeg"):
        return path, "image/jpeg"
    return None


def get_payment_info() -> dict:
    """Return configured manual UPI payment instructions without exposing filesystem paths."""
    qr_file = _configured_qr_file()
    qr_url_cfg = current_app.config.get("PRO_PAYMENT_QR_URL")
    qr_url = None
    if qr_file is not None:
        qr_url = "/api/v1/upgrade-requests/payment-info/qr"
    elif qr_url_cfg:
        qr_url = qr_url_cfg

    return {
        "upi_id": current_app.config.get("PRO_UPI_ID") or "",
        "price_label": current_app.config.get("PRO_PRICE_LABEL") or "",
        "instructions": current_app.config.get("PRO_PAYMENT_INSTRUCTIONS") or "",
        "has_qr_image": bool(qr_url),
        "qr_url": qr_url,
        "max_evidence_bytes": int(current_app.config["MAX_PAYMENT_EVIDENCE_BYTES"]),
        "allowed_extensions": list(current_app.config["ALLOWED_EVIDENCE_EXTENSIONS"]),
        "allowed_mime_types": list(current_app.config["ALLOWED_EVIDENCE_MIME_TYPES"]),
    }


def get_payment_qr_file() -> tuple[Path, str] | None:
    return _configured_qr_file()


def create_upgrade_request(
    user: User,
    *,
    transaction_reference: str | None = None,
    evidence_file: FileStorage | None = None,
) -> UpgradeRequest:
    """Create a pending Free-to-Pro upgrade request with optional UTR and payment screenshot."""
    utr = _sanitize_utr(transaction_reference)

    # Lock owner row on PostgreSQL to prevent duplicate concurrent pending requests.
    locked_user = db.session.execute(
        db.select(User).where(User.id == user.id).with_for_update()
    ).scalar_one()

    if locked_user.plan == UserPlan.PRO:
        db.session.rollback()
        raise UpgradeRequestConflict("Your account is already on the Pro plan.")

    existing_pending = db.session.execute(
        db.select(UpgradeRequest.id).where(
            UpgradeRequest.owner_id == locked_user.id,
            UpgradeRequest.status == UpgradeRequestStatus.PENDING,
        )
    ).first()
    if existing_pending is not None:
        db.session.rollback()
        raise UpgradeRequestConflict(
            "You already have a pending upgrade request awaiting review."
        )

    request_id = uuid.uuid4()
    stored_evidence = None
    if evidence_file is not None and evidence_file.filename:
        try:
            stored_evidence = evidence_storage.save_evidence(
                evidence_file, locked_user.id, request_id
            )
        except EvidenceRejected:
            db.session.rollback()
            raise

    req = UpgradeRequest(
        id=request_id,
        owner_id=locked_user.id,
        requested_plan=UserPlan.PRO,
        status=UpgradeRequestStatus.PENDING,
        transaction_reference=utr,
        evidence_path=stored_evidence.relative_path if stored_evidence else None,
        evidence_filename=stored_evidence.display_filename if stored_evidence else None,
        evidence_content_type=stored_evidence.content_type if stored_evidence else None,
        evidence_size_bytes=stored_evidence.size_bytes if stored_evidence else None,
        evidence_sha256=stored_evidence.sha256 if stored_evidence else None,
    )
    db.session.add(req)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        if stored_evidence is not None:
            evidence_storage.delete_evidence_file(stored_evidence.relative_path)
        raise

    short_id = str(req.id)[:8]
    evidence_note = "with screenshot" if stored_evidence else "without screenshot"
    activity_service.record_event(
        locked_user.id,
        "upgrade.requested",
        f"Pro upgrade request submitted ({short_id}, {evidence_note})",
        level="info",
        details={
            "request_id": short_id,
            "has_utr": bool(utr),
            "has_evidence": bool(stored_evidence),
        },
    )
    return req


def list_user_requests(user: User) -> list[UpgradeRequest]:
    return (
        db.session.execute(
            db.select(UpgradeRequest)
            .where(UpgradeRequest.owner_id == user.id)
            .order_by(UpgradeRequest.created_at.desc(), UpgradeRequest.id.desc())
        )
        .scalars()
        .all()
    )


def get_owned_request(user: User, request_id: uuid.UUID) -> UpgradeRequest | None:
    return db.session.execute(
        db.select(UpgradeRequest).where(
            UpgradeRequest.id == request_id,
            UpgradeRequest.owner_id == user.id,
        )
    ).scalar_one_or_none()


def list_requests_for_review(status: UpgradeRequestStatus | str | None = None) -> list[UpgradeRequest]:
    stmt = db.select(UpgradeRequest).order_by(UpgradeRequest.created_at.desc())
    if status is not None:
        resolved = status if isinstance(status, UpgradeRequestStatus) else UpgradeRequestStatus(status.lower())
        stmt = stmt.where(UpgradeRequest.status == resolved)
    return db.session.execute(stmt).scalars().all()


def approve_request(request_id: uuid.UUID | str) -> UpgradeRequest:
    rid = request_id if isinstance(request_id, uuid.UUID) else uuid.UUID(str(request_id))
    req = db.session.get(UpgradeRequest, rid)
    if req is None:
        raise LookupError(f"Upgrade request {rid} not found.")
    if req.status != UpgradeRequestStatus.PENDING:
        raise UpgradeRequestConflict(
            f"Upgrade request {rid} is already {req.status.value}."
        )

    owner = db.session.get(User, req.owner_id)
    if owner is None:
        raise LookupError("Owning user not found.")

    old_plan = owner.plan.value
    req.status = UpgradeRequestStatus.APPROVED
    req.reviewed_at = utcnow()
    req.rejection_reason = None
    owner.plan = UserPlan.PRO
    db.session.commit()

    short_id = str(req.id)[:8]
    activity_service.record_event(
        owner.id,
        "upgrade.approved",
        f"Pro upgrade request approved ({short_id})",
        level="success",
        details={"request_id": short_id, "plan": UserPlan.PRO.value},
    )
    activity_service.record_event(
        owner.id,
        "plan.changed",
        f"Plan updated from {old_plan} to {UserPlan.PRO.value}",
        level="success",
        details={"old_plan": old_plan, "plan": UserPlan.PRO.value},
    )
    from app.services import k8s_worker_manager

    k8s_worker_manager.sync_worker_for_user(owner)
    return req


def reject_request(request_id: uuid.UUID | str, reason: str) -> UpgradeRequest:
    rid = request_id if isinstance(request_id, uuid.UUID) else uuid.UUID(str(request_id))
    cleaned_reason = " ".join((reason or "").strip().split())
    if not cleaned_reason:
        raise UpgradeRequestValidationError("A rejection reason is required.")
    cleaned_reason = cleaned_reason[:MAX_REJECTION_REASON_LENGTH]

    req = db.session.get(UpgradeRequest, rid)
    if req is None:
        raise LookupError(f"Upgrade request {rid} not found.")
    if req.status != UpgradeRequestStatus.PENDING:
        raise UpgradeRequestConflict(
            f"Upgrade request {rid} is already {req.status.value}."
        )

    req.status = UpgradeRequestStatus.REJECTED
    req.rejection_reason = cleaned_reason
    req.reviewed_at = utcnow()
    db.session.commit()

    short_id = str(req.id)[:8]
    activity_service.record_event(
        req.owner_id,
        "upgrade.rejected",
        f"Pro upgrade request rejected ({short_id}): {cleaned_reason}",
        level="warning",
        details={"request_id": short_id},
    )
    return req

