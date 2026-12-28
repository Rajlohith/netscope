import io
from pathlib import Path

from PIL import Image

from app.extensions import db
from app.orm import ActivityEvent, User
from app.plans import UserPlan
from app.services.resource_service import set_user_plan
from tests.conftest import register


def _make_image_bytes(fmt: str = "PNG", size=(16, 16)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=(37, 99, 235))
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_payment_info_requires_auth_and_exposes_config_without_paths(app, make_client, auth_client, tmp_path):
    anon = make_client()
    assert anon.get("/api/v1/upgrade-requests/payment-info").status_code == 401
    assert anon.get("/api/v1/upgrade-requests/payment-info/qr").status_code == 401

    qr_file = tmp_path / "upi-qr.png"
    qr_file.write_bytes(_make_image_bytes("PNG"))
    app.config["PRO_UPI_ID"] = "netscope-demo@upi"
    app.config["PRO_PRICE_LABEL"] = "INR 299 / month"
    app.config["PRO_PAYMENT_QR_PATH"] = str(qr_file)

    info_resp = auth_client.get("/api/v1/upgrade-requests/payment-info")
    assert info_resp.status_code == 200
    info = info_resp.get_json()["payment_info"]
    assert info["upi_id"] == "netscope-demo@upi"
    assert info["price_label"] == "INR 299 / month"
    assert info["has_qr_image"] is True
    assert info["qr_url"] == "/api/v1/upgrade-requests/payment-info/qr"
    assert str(qr_file) not in str(info)

    qr_resp = auth_client.get(info["qr_url"])
    assert qr_resp.status_code == 200
    assert qr_resp.mimetype == "image/png"
    assert qr_resp.headers["X-Content-Type-Options"] == "nosniff"


def test_submit_upgrade_request_with_png_and_jpeg_evidence(auth_client, app):
    png_bytes = _make_image_bytes("PNG")
    resp = auth_client.post(
        "/api/v1/upgrade-requests",
        data={
            "transaction_reference": "UTR436212345678",
            "status": "approved",  # MUST be ignored
            "requested_plan": "free",  # MUST be ignored
            "evidence": (io.BytesIO(png_bytes), "payment.png", "image/png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201
    req = resp.get_json()["request"]
    assert req["status"] == "pending"
    assert req["requested_plan"] == "pro"
    assert req["transaction_reference"] == "UTR436212345678"
    assert req["has_evidence"] is True
    assert req["evidence_content_type"] == "image/png"
    assert req["evidence_size_bytes"] == len(png_bytes)
    assert req["evidence_url"] == f"/api/v1/upgrade-requests/{req['id']}/evidence"
    assert app.config["EVIDENCE_FOLDER"] not in str(req)

    # Duplicate pending request blocked with 409.
    dup = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"transaction_reference": "ANOTHER-UTR"},
        content_type="multipart/form-data",
    )
    assert dup.status_code == 409

    # Owner can fetch their own evidence image with private, no-store headers.
    ev = auth_client.get(req["evidence_url"])
    assert ev.status_code == 200
    assert ev.data == png_bytes
    assert ev.mimetype == "image/png"
    assert "no-store" in ev.headers["Cache-Control"]
    assert ev.headers["X-Content-Type-Options"] == "nosniff"

    # Stored file lives outside frontend/dist and upload folder.
    stored_files = [p for p in Path(app.config["EVIDENCE_FOLDER"]).rglob("*") if p.is_file()]
    assert len(stored_files) == 1
    assert app.config["FRONTEND_DIST_DIR"] not in str(stored_files[0])


def test_evidence_validation_rejects_bad_ext_mime_content_and_size(auth_client, app):
    png_bytes = _make_image_bytes("PNG")
    jpg_bytes = _make_image_bytes("JPEG")

    # Wrong extension
    r1 = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"evidence": (io.BytesIO(png_bytes), "evil.svg", "image/svg+xml")},
        content_type="multipart/form-data",
    )
    assert r1.status_code == 400

    # Wrong MIME type
    r2 = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"evidence": (io.BytesIO(png_bytes), "shot.png", "application/octet-stream")},
        content_type="multipart/form-data",
    )
    assert r2.status_code == 400

    # Mismatched extension vs MIME
    r3 = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"evidence": (io.BytesIO(jpg_bytes), "shot.png", "image/jpeg")},
        content_type="multipart/form-data",
    )
    assert r3.status_code == 400

    # Fake content disguised as PNG (magic bytes & Pillow reject it)
    r4 = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"evidence": (io.BytesIO(b"<html>not an image</html>"), "fake.png", "image/png")},
        content_type="multipart/form-data",
    )
    assert r4.status_code == 400

    # JPEG content disguised as PNG
    r5 = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"evidence": (io.BytesIO(jpg_bytes), "disguised.png", "image/png")},
        content_type="multipart/form-data",
    )
    assert r5.status_code == 400

    # Exceeds 5 MB limit
    app.config["MAX_PAYMENT_EVIDENCE_BYTES"] = 64
    r6 = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"evidence": (io.BytesIO(png_bytes), "large.png", "image/png")},
        content_type="multipart/form-data",
    )
    assert r6.status_code == 413

    # No temporary files left behind on any rejection.
    leftovers = [p for p in Path(app.config["EVIDENCE_FOLDER"]).rglob("*") if p.is_file()]
    assert leftovers == []


def test_evidence_isolation_blocks_other_users_and_guests(auth_client, make_client):
    jpg_bytes = _make_image_bytes("JPEG")
    created = auth_client.post(
        "/api/v1/upgrade-requests",
        data={"evidence": (io.BytesIO(jpg_bytes), "receipt.jpeg", "image/jpeg")},
        content_type="multipart/form-data",
    )
    assert created.status_code == 201
    req = created.get_json()["request"]

    # Unauthenticated visitor blocked.
    anon = make_client()
    assert anon.get(req["evidence_url"]).status_code == 401
    assert anon.get(f"/api/v1/upgrade-requests/{req['id']}").status_code == 401

    # Another authenticated user gets 404 (never sees Alice's request or screenshot).
    bob = make_client()
    assert register(bob, "bob@example.com").status_code == 201
    assert bob.get("/api/v1/upgrade-requests").get_json()["items"] == []
    assert bob.get(f"/api/v1/upgrade-requests/{req['id']}").status_code == 404
    assert bob.get(req["evidence_url"]).status_code == 404


def test_cli_review_approve_promotes_to_pro_and_logs_event(app, auth_client):
    png_bytes = _make_image_bytes("PNG")
    created = auth_client.post(
        "/api/v1/upgrade-requests",
        data={
            "transaction_reference": "UTR-APPROVE-01",
            "evidence": (io.BytesIO(png_bytes), "pay.png", "image/png"),
        },
        content_type="multipart/form-data",
    )
    req_id = created.get_json()["request"]["id"]

    runner = app.test_cli_runner()
    listing = runner.invoke(args=["upgrade-requests", "--status", "pending"])
    assert listing.exit_code == 0
    assert req_id in listing.output
    assert "UTR-APPROVE-01" in listing.output

    approved = runner.invoke(args=["approve-upgrade", req_id])
    assert approved.exit_code == 0
    assert "promoted to Pro" in approved.output

    # Approving twice fails cleanly.
    again = runner.invoke(args=["approve-upgrade", req_id])
    assert again.exit_code != 0

    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    assert alice.plan == UserPlan.PRO

    event_types = [
        e.event_type
        for e in db.session.execute(db.select(ActivityEvent).filter_by(owner_id=alice.id)).scalars().all()
    ]
    assert "upgrade.requested" in event_types
    assert "upgrade.approved" in event_types
    assert "plan.changed" in event_types

    # Pro user cannot submit a new upgrade request.
    after_pro = auth_client.post("/api/v1/upgrade-requests", json={"transaction_reference": "X"})
    assert after_pro.status_code == 409


def test_cli_reject_preserves_reason_and_allows_resubmission(app, auth_client):
    first = auth_client.post("/api/v1/upgrade-requests", json={"transaction_reference": "BAD-UTR"})
    assert first.status_code == 201
    first_id = first.get_json()["request"]["id"]

    runner = app.test_cli_runner()
    rejected = runner.invoke(
        args=["reject-upgrade", first_id, "--reason", "Transaction reference could not be matched."]
    )
    assert rejected.exit_code == 0

    history = auth_client.get("/api/v1/upgrade-requests").get_json()["items"]
    assert history[0]["status"] == "rejected"
    assert history[0]["rejection_reason"] == "Transaction reference could not be matched."

    # User stays Free and can submit a new request after rejection.
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    assert alice.plan == UserPlan.FREE

    second = auth_client.post("/api/v1/upgrade-requests", json={"transaction_reference": "GOOD-UTR"})
    assert second.status_code == 201
    assert second.get_json()["request"]["status"] == "pending"

    # Also ensure existing set-plan helper remains intact.
    set_user_plan("alice@example.com", "pro")
    db.session.refresh(alice)
    assert alice.plan == UserPlan.PRO

