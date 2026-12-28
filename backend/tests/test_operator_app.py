import io
import os
import sys
import uuid
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import operator_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models.capture import CaptureStatus  # noqa: E402
from app.orm import ActivityEvent, AnalysisResult, CaptureRecord, UpgradeRequest, User  # noqa: E402
from app.plans import GB, MB, UserPlan  # noqa: E402
from tests.conftest import register, upload  # noqa: E402


def _png_bytes(size=(120, 80)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=(37, 99, 235)).save(buf, format="PNG")
    return buf.getvalue()


def test_operator_backend_lists_details_approves_and_rejects(app, auth_client, make_client):
    backend = operator_app.OperatorBackend(app)

    created_a = auth_client.post(
        "/api/v1/upgrade-requests",
        data={
            "transaction_reference": "UTR-OP-001",
            "evidence": (io.BytesIO(_png_bytes()), "alice-receipt.png", "image/png"),
        },
        content_type="multipart/form-data",
    )
    assert created_a.status_code == 201
    req_a_id = created_a.get_json()["request"]["id"]

    bob = make_client()
    assert register(bob, "bob@example.com").status_code == 201
    created_b = bob.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "UTR-OP-002"},
    )
    assert created_b.status_code == 201
    req_b_id = created_b.get_json()["request"]["id"]

    pending = backend.list_requests("pending")
    assert {r.id for r in pending} == {req_a_id, req_b_id}
    snap_a = next(r for r in pending if r.id == req_a_id)
    assert snap_a.owner_email == "alice@example.com"
    assert snap_a.current_plan == "free"
    assert snap_a.requested_plan == "pro"
    assert snap_a.transaction_reference == "UTR-OP-001"
    assert snap_a.has_evidence is True
    assert snap_a.evidence_path is not None

    preview, err = operator_app.load_evidence_image(snap_a.evidence_path, max_size=(60, 60))
    assert err is None
    assert preview is not None
    assert preview.width <= 60 and preview.height <= 60

    approved = backend.approve_request(req_a_id)
    assert approved.status == "approved"
    assert approved.current_plan == "pro"

    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    assert alice.plan == UserPlan.PRO
    event_types = [
        e.event_type
        for e in db.session.execute(db.select(ActivityEvent).filter_by(owner_id=alice.id)).scalars().all()
    ]
    assert "upgrade.approved" in event_types
    assert "plan.changed" in event_types

    rejected = backend.reject_request(req_b_id, "Payment not received in bank statement.")
    assert rejected.status == "rejected"
    assert rejected.rejection_reason == "Payment not received in bank statement."
    assert rejected.current_plan == "free"

    bob_user = db.session.execute(db.select(User).filter_by(email="bob@example.com")).scalar_one()
    assert bob_user.plan == UserPlan.FREE

    assert backend.list_requests("pending") == []
    assert [r.id for r in backend.list_requests("approved")] == [req_a_id]
    assert [r.id for r in backend.list_requests("rejected")] == [req_b_id]


def test_dashboard_stats_reflect_live_database(app, auth_client, make_client, pcap_bytes, monkeypatch):
    from app.workers.tasks import analyze_capture

    monkeypatch.setattr(analyze_capture, "apply_async", lambda *a, **k: None)
    backend = operator_app.OperatorBackend(app)

    bob = make_client()
    assert register(bob, "bob@example.com").status_code == 201
    carol = make_client()
    assert register(carol, "carol@example.com").status_code == 201

    # Promote Carol to Pro
    backend.change_user_plan("carol@example.com", "pro")

    # Alice uploads one queued job; Bob uploads one processing job.
    upload(auth_client, pcap_bytes, "a.pcap")
    bob_cap = upload(bob, pcap_bytes, "b.pcap").get_json()["capture"]["id"]
    bob_rec = db.session.get(CaptureRecord, uuid.UUID(bob_cap))
    bob_rec.status = CaptureStatus.PROCESSING
    db.session.commit()

    # One pending request and one rejected request.
    auth_client.post("/api/v1/upgrade-requests", json={"transaction_reference": "P1"})
    r2 = bob.post("/api/v1/upgrade-requests", json={"transaction_reference": "R1"}).get_json()["request"]["id"]
    backend.reject_request(r2, "Mismatch")

    stats = backend.get_dashboard_stats()
    assert stats.total_users == 3
    assert stats.free_users == 2
    assert stats.pro_users == 1
    assert stats.pending_requests == 1
    assert stats.approved_requests == 0
    assert stats.rejected_requests == 1
    assert stats.total_storage_bytes == 2 * len(pcap_bytes)
    assert stats.queued_analyses == 1
    assert stats.processing_analyses == 1


def test_user_listing_search_detail_and_plan_changes(app, auth_client, make_client, pcap_bytes):
    backend = operator_app.OperatorBackend(app)

    bob = make_client()
    assert register(bob, "bob@rvce.edu.in").status_code == 201
    upload(auth_client, pcap_bytes, "alice.pcap")

    all_users = backend.list_users()
    assert {u.email for u in all_users} == {"alice@example.com", "bob@rvce.edu.in"}

    rvce_only = backend.list_users(search="rvce.edu")
    assert [u.email for u in rvce_only] == ["bob@rvce.edu.in"]

    # Upgrade Alice Free -> Pro
    upgraded = backend.change_user_plan("alice@example.com", "pro")
    assert upgraded.plan == "pro"
    assert upgraded.storage_quota_bytes == 2 * GB
    assert [u.email for u in backend.list_users(plan_filter="pro")] == ["alice@example.com"]
    assert [u.email for u in backend.list_users(plan_filter="free")] == ["bob@rvce.edu.in"]

    # Detail retrieval includes live usage and counts.
    detail = backend.get_user_detail(upgraded.id)
    assert detail.capture_count == 1
    assert detail.storage_used_bytes == len(pcap_bytes)
    assert detail.activity_event_count >= 1

    # Downgrade Alice Pro -> Free
    downgraded = backend.change_user_plan("alice@example.com", "free")
    assert downgraded.plan == "free"
    assert downgraded.storage_quota_bytes == 500 * MB

    alice = db.session.get(User, uuid.UUID(upgraded.id))
    events = [
        e.event_type
        for e in db.session.execute(db.select(ActivityEvent).filter_by(owner_id=alice.id)).scalars().all()
    ]
    assert events.count("plan.changed") == 2


def test_safe_user_deletion_cleans_records_and_files_preserving_others(app, auth_client, make_client, pcap_bytes):
    backend = operator_app.OperatorBackend(app)

    # Alice has a completed capture (with analysis rows), an upgrade request with screenshot, and events.
    alice_cap_id = upload(auth_client, pcap_bytes, "alice.pcap").get_json()["capture"]["id"]
    alice_req = auth_client.post(
        "/api/v1/upgrade-requests",
        data={
            "transaction_reference": "UTR-DEL",
            "evidence": (io.BytesIO(_png_bytes()), "del.png", "image/png"),
        },
        content_type="multipart/form-data",
    ).get_json()["request"]

    # Bob has his own capture that MUST remain completely untouched.
    bob = make_client()
    assert register(bob, "bob@example.com").status_code == 201
    bob_cap_id = upload(bob, pcap_bytes, "bob.pcap").get_json()["capture"]["id"]

    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    alice_id = str(alice.id)
    alice_upload_dir = Path(app.config["UPLOAD_FOLDER"]) / alice_id
    alice_evidence_dir = Path(app.config["EVIDENCE_FOLDER"]) / alice_id
    assert alice_upload_dir.exists()
    assert alice_evidence_dir.exists()

    # Wrong confirmation email refused.
    with pytest.raises(ValueError, match="Confirmation email"):
        backend.delete_user_safely(alice_id, "wrong@example.com")
    assert db.session.get(User, uuid.UUID(alice_id)) is not None

    # Exact confirmation email deletes Alice + all cascaded DB rows + her files/dirs.
    result = backend.delete_user_safely(alice_id, "alice@example.com")
    assert result.deleted_captures == 1
    assert result.deleted_upgrade_requests == 1
    assert result.deleted_capture_files == 1
    assert result.deleted_evidence_files == 1
    assert result.deleted_activity_events >= 1
    assert result.cleanup_errors == []

    db.session.expire_all()
    assert db.session.get(User, uuid.UUID(alice_id)) is None
    assert db.session.get(CaptureRecord, uuid.UUID(alice_cap_id)) is None
    assert db.session.get(AnalysisResult, uuid.UUID(alice_cap_id)) is None
    assert db.session.get(UpgradeRequest, uuid.UUID(alice_req["id"])) is None
    assert db.session.execute(db.select(ActivityEvent).filter_by(owner_id=uuid.UUID(alice_id))).first() is None
    assert not alice_upload_dir.exists()
    assert not alice_evidence_dir.exists()

    # Bob's data and files are completely intact.
    assert bob.get(f"/api/v1/captures/{bob_cap_id}").status_code == 200
    bob_user = db.session.execute(db.select(User).filter_by(email="bob@example.com")).scalar_one()
    assert (Path(app.config["UPLOAD_FOLDER"]) / str(bob_user.id)).exists()


def test_user_deletion_refused_when_active_jobs_exist(app, auth_client, pcap_bytes, monkeypatch):
    from app.workers.tasks import analyze_capture

    monkeypatch.setattr(analyze_capture, "apply_async", lambda *a, **k: None)
    backend = operator_app.OperatorBackend(app)

    cap_id = upload(auth_client, pcap_bytes, "queued.pcap").get_json()["capture"]["id"]
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    alice_id = str(alice.id)

    # Pending job blocks deletion.
    with pytest.raises(operator_app.ActiveJobsError, match="1 queued"):
        backend.delete_user_safely(alice_id, "alice@example.com")
    assert db.session.get(User, uuid.UUID(alice_id)) is not None

    # Processing job also blocks deletion.
    rec = db.session.get(CaptureRecord, uuid.UUID(cap_id))
    rec.status = CaptureStatus.PROCESSING
    db.session.commit()
    with pytest.raises(operator_app.ActiveJobsError, match="1 processing"):
        backend.delete_user_safely(alice_id, "alice@example.com")
    assert db.session.get(User, uuid.UUID(alice_id)) is not None
    assert (Path(app.config["UPLOAD_FOLDER"]) / alice_id).exists()


def test_load_evidence_image_handles_missing_and_invalid_files(tmp_path):
    img, err = operator_app.load_evidence_image(None)
    assert img is None and err is not None

    img, err = operator_app.load_evidence_image(str(tmp_path / "does-not-exist.png"))
    assert img is None and "missing" in err.lower()

    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not a real png")
    img, err = operator_app.load_evidence_image(str(corrupt))
    assert img is None and "valid" in err.lower()


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="No X11 DISPLAY available")
def test_operator_tkinter_window_constructs(app):
    import tkinter as tk

    backend = operator_app.OperatorBackend(app)
    root = tk.Tk()
    root.withdraw()
    try:
        ui = operator_app.OperatorApp(root, backend)
        root.update()
        assert ui is not None
    finally:
        root.destroy()
