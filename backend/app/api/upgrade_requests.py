from uuid import UUID

from flask import Blueprint, jsonify, request, send_file
from flask_login import current_user, login_required

from app.api import api_error
from app.services import evidence_storage, upgrade_service
from app.services.evidence_storage import EvidenceRejected
from app.services.upgrade_service import (
    UpgradeRequestConflict,
    UpgradeRequestValidationError,
)

bp = Blueprint("api_upgrade_requests", __name__)


@bp.get("/payment-info")
@login_required
def payment_info():
    """Return configured manual UPI payment instructions and upload constraints."""
    return jsonify({"payment_info": upgrade_service.get_payment_info()})


@bp.get("/payment-info/qr")
@login_required
def payment_qr():
    """Stream the configured payment QR image (authenticated only)."""
    found = upgrade_service.get_payment_qr_file()
    if found is None:
        return api_error(404, "Payment QR code is not configured.")
    path, mimetype = found
    response = send_file(path, mimetype=mimetype, as_attachment=False)
    response.headers["Cache-Control"] = "private, max-age=300"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@bp.get("")
@login_required
def list_requests():
    items = upgrade_service.list_user_requests(current_user)
    return jsonify({
        "items": [r.to_dict() for r in items],
        "payment_info": upgrade_service.get_payment_info(),
    })


@bp.post("")
@login_required
def create_request():
    # Support both multipart/form-data (with optional screenshot) and JSON (UTR only / empty).
    if request.content_type and "multipart/form-data" in request.content_type:
        utr = request.form.get("transaction_reference")
        evidence_file = request.files.get("evidence")
    else:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return api_error(400, "Invalid request body.")
        utr = data.get("transaction_reference")
        evidence_file = None

    # Never accept client-supplied status or requested_plan.
    try:
        req = upgrade_service.create_upgrade_request(
            current_user,
            transaction_reference=utr,
            evidence_file=evidence_file,
        )
    except UpgradeRequestValidationError as exc:
        return api_error(400, str(exc), reason="invalid_upgrade_request")
    except EvidenceRejected as exc:
        return api_error(exc.status_code, str(exc), reason="invalid_evidence")
    except UpgradeRequestConflict as exc:
        return api_error(409, str(exc), reason="upgrade_request_conflict")

    return jsonify({"request": req.to_dict()}), 201


@bp.get("/<uuid:request_id>")
@login_required
def get_request(request_id: UUID):
    req = upgrade_service.get_owned_request(current_user, request_id)
    if req is None:
        return api_error(404, "Upgrade request not found.")
    return jsonify({"request": req.to_dict()})


@bp.get("/<uuid:request_id>/evidence")
@login_required
def get_evidence(request_id: UUID):
    """Serve payment evidence strictly to the owning authenticated user."""
    req = upgrade_service.get_owned_request(current_user, request_id)
    if req is None or not req.evidence_path:
        return api_error(404, "Payment evidence not found.")

    try:
        path = evidence_storage.resolve_evidence_path(req.evidence_path)
    except ValueError:
        return api_error(404, "Payment evidence not found.")

    if not path.is_file():
        return api_error(404, "Payment evidence file is missing.")

    as_attachment = request.args.get("download", "").strip().lower() in ("1", "true", "yes")
    response = send_file(
        path,
        mimetype=req.evidence_content_type or "application/octet-stream",
        as_attachment=as_attachment,
        download_name=req.evidence_filename or path.name,
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response

