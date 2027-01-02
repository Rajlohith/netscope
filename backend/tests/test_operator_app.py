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


def test_user_search_handles_wildcards_user_id_and_plan_case(app, auth_client, make_client):
    backend = operator_app.OperatorBackend(app)

    u1 = make_client()
    assert register(u1, "john_doe@example.com").status_code == 201
    u2 = make_client()
    assert register(u2, "johnxdoe@example.com").status_code == 201
    backend.change_user_plan("john_doe@example.com", "pro")

    # Underscore must match literally, not as a SQL single-char wildcard.
    assert [u.email for u in backend.list_users(search="john_doe")] == ["john_doe@example.com"]
    assert [u.email for u in backend.list_users(search="  JOHN_DOE@  ")] == ["john_doe@example.com"]
    # Percent sign must match literally (no users contain '%').
    assert backend.list_users(search="%") == []

    # Search by User ID full UUID and 8-char prefix shown in the UI table.
    john = db.session.execute(db.select(User).filter_by(email="john_doe@example.com")).scalar_one()
    assert [u.email for u in backend.list_users(search=str(john.id))] == ["john_doe@example.com"]
    assert [u.email for u in backend.list_users(search=str(john.id)[:8].upper())] == ["john_doe@example.com"]

    # Plan filter normalization.
    assert [u.email for u in backend.list_users(plan_filter="  PRO ")] == ["john_doe@example.com"]
    assert len(backend.list_users(plan_filter="ALL")) == 3
    assert len(backend.list_users(plan_filter="")) == 3


def test_safe_db_target_redacts_credentials():
    target = operator_app._safe_db_target(
        "postgresql+psycopg://netscope:supersecretpass@127.0.0.1:5433/netscope"
    )
    assert "supersecretpass" not in target
    assert target == "127.0.0.1:5433/netscope"
    assert "sqlite" in operator_app._safe_db_target("sqlite:///:memory:")


def test_minikube_bridge_connects_encodes_password_and_stops(monkeypatch):
    import base64
    import subprocess

    pw = "p@ss:word/123"
    encoded_b64 = base64.b64encode(pw.encode()).decode()

    class FakeProc:
        def __init__(self):
            self.terminated = False
            self.stderr = io.BytesIO()

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminated = True

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_proc = FakeProc()
    monkeypatch.setattr(operator_app.shutil, "which", lambda _cmd: "/usr/bin/kubectl")
    monkeypatch.setattr(operator_app, "_find_free_loopback_port", lambda: 54321)
    monkeypatch.setattr(operator_app.socket, "create_connection", lambda *a, **k: FakeConn())
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: fake_proc)

    bridge = operator_app._MinikubePostgresBridge()

    def fake_kubectl(args, timeout=5.0):
        if args[:2] == ["config", "current-context"]:
            return subprocess.CompletedProcess(args, 0, stdout="minikube\n", stderr="")
        if args[:3] == ["get", "svc", "postgres"]:
            return subprocess.CompletedProcess(args, 0, stdout="service/postgres\n", stderr="")
        if args[:3] == ["get", "secret", "netscope-secrets"]:
            return subprocess.CompletedProcess(args, 0, stdout=encoded_b64, stderr="")
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="unexpected")

    monkeypatch.setattr(bridge, "_run_kubectl", fake_kubectl)
    uri = bridge.start()
    assert uri is not None
    assert "p%40ss%3Aword%2F123" in uri
    assert "@127.0.0.1:54321/netscope" in uri
    assert bridge.local_port == 54321
    assert "p@ss:word/123" not in operator_app._safe_db_target(uri)

    bridge.stop()
    assert fake_proc.terminated is True
    assert bridge.local_port is None


def test_minikube_bridge_returns_none_when_context_not_minikube(monkeypatch):
    import subprocess

    monkeypatch.setattr(operator_app.shutil, "which", lambda _cmd: "/usr/bin/kubectl")
    bridge = operator_app._MinikubePostgresBridge()
    monkeypatch.setattr(
        bridge,
        "_run_kubectl",
        lambda args, timeout=8.0: subprocess.CompletedProcess(args, 0, stdout="other-ctx\n", stderr=""),
    )
    assert bridge.start() is None
    assert bridge.last_error and "other-ctx" in bridge.last_error


def test_should_auto_connect_minikube():
    # No explicit URL or stale sourced .env default -> auto-connect to Minikube.
    assert operator_app._should_auto_connect_minikube(None, use_local=False) is True
    assert (
        operator_app._should_auto_connect_minikube(
            "postgresql+psycopg://netscope:netscope@localhost:5432/netscope", use_local=False
        )
        is True
    )
    assert (
        operator_app._should_auto_connect_minikube(
            "postgresql+psycopg://netscope:netscope@127.0.0.1:5432/netscope", use_local=False
        )
        is True
    )
    # Explicit --local or custom port/host -> respect caller override.
    assert operator_app._should_auto_connect_minikube(None, use_local=True) is False
    assert (
        operator_app._should_auto_connect_minikube(
            "postgresql+psycopg://netscope:pass@127.0.0.1:5433/netscope", use_local=False
        )
        is False
    )
    assert (
        operator_app._should_auto_connect_minikube("sqlite:///:memory:", use_local=False) is False
    )


def test_validate_relative_evidence_and_capture_paths():
    uid = str(uuid.uuid4())
    rid = str(uuid.uuid4())
    assert operator_app._validate_relative_evidence_path(f"{uid}/{rid}.png") == f"{uid}/{rid}.png"
    assert operator_app._validate_relative_evidence_path(f"{uid}/{rid}.jpg") == f"{uid}/{rid}.jpg"

    for bad in (
        None,
        "",
        "../secret.png",
        f"{uid}/../{rid}.png",
        f"/{uid}/{rid}.png",
        f"{uid}/{rid}.gif",
        f"{uid}/{rid}.jpeg",
        f"{uid}/nested/{rid}.png",
        "not-a-uuid/also-bad.png",
        f"{uid}/{rid}.png\x00.txt",
    ):
        with pytest.raises(ValueError):
            operator_app._validate_relative_evidence_path(bad)

    assert operator_app._validate_relative_capture_path(f"{uid}/{rid}.pcap") == f"{uid}/{rid}.pcap"
    assert operator_app._validate_relative_capture_path(f"{uid}/{rid}.pcapng") == f"{uid}/{rid}.pcapng"
    with pytest.raises(ValueError):
        operator_app._validate_relative_capture_path(f"{uid}/../evil.pcap")


def test_minikube_evidence_retrieval_preview_full_missing_corrupt_and_failures(app, auth_client, monkeypatch):
    import json
    import subprocess

    raw_png = _png_bytes(size=(240, 160))
    created = auth_client.post(
        "/api/v1/upgrade-requests",
        data={
            "transaction_reference": "UTR-MK-001",
            "evidence": (io.BytesIO(raw_png), "receipt.png", "image/png"),
        },
        content_type="multipart/form-data",
    )
    assert created.status_code == 201
    req_id = created.get_json()["request"]["id"]

    backend = operator_app.OperatorBackend(app, source_label="minikube")
    assert backend.is_minikube is True
    snap = next(r for r in backend.list_requests("pending") if r.id == req_id)
    assert snap.evidence_path is None  # Minikube mode does not rely on host path
    assert snap.evidence_relative_path is not None

    ready_pods_json = json.dumps(
        {
            "items": [
                {
                    "metadata": {"name": "netscope-web-term", "deletionTimestamp": "2027-01-01T00:00:00Z"},
                    "status": {
                        "phase": "Running",
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "containerStatuses": [{"name": "web", "ready": True}],
                    },
                },
                {
                    "metadata": {"name": "netscope-web-ok"},
                    "status": {
                        "phase": "Running",
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "containerStatuses": [{"name": "web", "ready": True}],
                    },
                },
            ]
        }
    )

    monkeypatch.setattr(operator_app.shutil, "which", lambda _cmd: "/usr/bin/kubectl")

    def make_fake_run(exec_rc=0, exec_stdout=b"", exec_stderr=b"", pods_stdout=ready_pods_json, pods_rc=0):
        def fake_run(argv, **kwargs):
            if argv[:3] == ["kubectl", "get", "pods"]:
                return subprocess.CompletedProcess(argv, pods_rc, stdout=pods_stdout, stderr="boom" if pods_rc else "")
            if argv[:3] == ["kubectl", "exec", "-i"]:
                assert "netscope-web-ok" in argv
                return subprocess.CompletedProcess(argv, exec_rc, stdout=exec_stdout, stderr=exec_stderr)
            raise AssertionError(f"Unexpected command: {argv}")

        return fake_run

    # Valid PNG preview & full size
    monkeypatch.setattr(subprocess, "run", make_fake_run(0, raw_png))
    thumb, err = backend.load_evidence_for_request(snap, max_size=(80, 80))
    assert err is None and thumb is not None and thumb.width <= 80 and thumb.height <= 80
    full, err = backend.load_evidence_for_request(snap)
    assert err is None and full is not None and full.size == (240, 160)

    # Missing file inside cluster storage (rc=44)
    monkeypatch.setattr(subprocess, "run", make_fake_run(44))
    img, err = backend.load_evidence_for_request(snap)
    assert img is None and "missing" in err.lower()

    # Corrupt bytes returned from cluster
    monkeypatch.setattr(subprocess, "run", make_fake_run(0, b"not-an-image"))
    img, err = backend.load_evidence_for_request(snap)
    assert img is None and "valid" in err.lower()

    # kubectl exec failure
    monkeypatch.setattr(subprocess, "run", make_fake_run(1, b"", b"exec denied"))
    img, err = backend.load_evidence_for_request(snap)
    assert img is None and "exec denied" in err

    # No Ready netscope-web Pod
    monkeypatch.setattr(subprocess, "run", make_fake_run(pods_stdout=json.dumps({"items": []})))
    img, err = backend.load_evidence_for_request(snap)
    assert img is None and "no ready" in err.lower()

    # Path traversal rejected before invoking kubectl
    bad_snap = operator_app.RequestSnapshot(**{**snap.__dict__, "evidence_relative_path": "../etc/passwd"})
    img, err = backend.load_evidence_for_request(bad_snap)
    assert img is None and "invalid" in err.lower()


def test_minikube_delete_user_cleans_cluster_and_reports_errors(app, auth_client, pcap_bytes, monkeypatch):
    import json
    import subprocess

    upload(auth_client, pcap_bytes, "mk.pcap")
    auth_client.post(
        "/api/v1/upgrade-requests",
        data={
            "transaction_reference": "UTR-MK-DEL",
            "evidence": (io.BytesIO(_png_bytes()), "del.png", "image/png"),
        },
        content_type="multipart/form-data",
    )
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    alice_id = str(alice.id)
    host_ev_dir = Path(app.config["EVIDENCE_FOLDER"]) / alice_id
    assert host_ev_dir.exists()

    backend = operator_app.OperatorBackend(app, source_label="minikube")
    monkeypatch.setattr(operator_app.shutil, "which", lambda _cmd: "/usr/bin/kubectl")
    captured = {}

    def fake_ok_run(argv, **kwargs):
        if argv[:3] == ["kubectl", "get", "pods"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {"name": "netscope-web-ok"},
                                "status": {
                                    "phase": "Running",
                                    "conditions": [{"type": "Ready", "status": "True"}],
                                    "containerStatuses": [{"name": "web", "ready": True}],
                                },
                            }
                        ]
                    }
                ),
                stderr="",
            )
        if argv[:3] == ["kubectl", "exec", "-i"]:
            captured["payload"] = json.loads(kwargs["input"].decode("utf-8"))
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=json.dumps(
                    {"deleted_capture_files": 1, "deleted_evidence_files": 1, "errors": []}
                ).encode("utf-8"),
                stderr=b"",
            )
        raise AssertionError(f"Unexpected command: {argv}")

    monkeypatch.setattr(subprocess, "run", fake_ok_run)
    res = backend.delete_user_safely(alice_id, "alice@example.com")
    assert res.deleted_capture_files == 1
    assert res.deleted_evidence_files == 1
    assert res.cleanup_errors == []
    assert captured["payload"]["user_id"] == alice_id
    assert len(captured["payload"]["evidence_paths"]) == 1
    # Host-local directory must NOT have been touched in Minikube mode.
    assert host_ev_dir.exists()

    # Now verify failure raises UserDeletionCleanupError instead of claiming success.
    bob = auth_client
    assert register(bob, "bob@example.com").status_code == 201
    bob_user = db.session.execute(db.select(User).filter_by(email="bob@example.com")).scalar_one()
    monkeypatch.setattr(
        operator_app,
        "_find_ready_web_pod",
        lambda namespace="netscope": (None, "No Ready netscope-web Pod"),
    )
    with pytest.raises(operator_app.UserDeletionCleanupError, match="No Ready netscope-web Pod"):
        backend.delete_user_safely(str(bob_user.id), "bob@example.com")


def test_embedded_cluster_scripts_execute_safely(tmp_path):
    import json
    import subprocess
    import sys

    uid = str(uuid.uuid4())
    rid = str(uuid.uuid4())
    cid = str(uuid.uuid4())
    ev_root = tmp_path / "evidence"
    up_root = tmp_path / "uploads"
    (ev_root / uid).mkdir(parents=True)
    (up_root / uid).mkdir(parents=True)
    raw = _png_bytes()
    (ev_root / uid / f"{rid}.png").write_bytes(raw)
    (up_root / uid / f"{cid}.pcap").write_bytes(b"pcap")

    env = {
        **os.environ,
        "NETSCOPE_EVIDENCE_FOLDER": str(ev_root),
        "NETSCOPE_UPLOAD_FOLDER": str(up_root),
    }

    # Read valid evidence
    r = subprocess.run(
        [sys.executable, "-c", operator_app._CLUSTER_READ_EVIDENCE_CODE],
        input=json.dumps({"relative_path": f"{uid}/{rid}.png", "max_bytes": 1024 * 1024}).encode(),
        capture_output=True,
        env=env,
    )
    assert r.returncode == 0 and r.stdout == raw

    # Missing file -> rc=44
    r_miss = subprocess.run(
        [sys.executable, "-c", operator_app._CLUSTER_READ_EVIDENCE_CODE],
        input=json.dumps({"relative_path": f"{uid}/{uuid.uuid4()}.png", "max_bytes": 1024 * 1024}).encode(),
        capture_output=True,
        env=env,
    )
    assert r_miss.returncode == operator_app._CLUSTER_EVIDENCE_MISSING_RC

    # Delete user files leaves sibling user intact
    other_uid = str(uuid.uuid4())
    (ev_root / other_uid).mkdir(parents=True)
    sibling = ev_root / other_uid / f"{uuid.uuid4()}.png"
    sibling.write_bytes(raw)

    r_del = subprocess.run(
        [sys.executable, "-c", operator_app._CLUSTER_DELETE_USER_FILES_CODE],
        input=json.dumps(
            {
                "user_id": uid,
                "capture_paths": [f"{uid}/{cid}.pcap"],
                "evidence_paths": [f"{uid}/{rid}.png"],
            }
        ).encode(),
        capture_output=True,
        env=env,
    )
    assert r_del.returncode == 0
    out = json.loads(r_del.stdout.decode())
    assert out == {"deleted_capture_files": 1, "deleted_evidence_files": 1, "errors": []}
    assert not (ev_root / uid).exists()
    assert not (up_root / uid).exists()
    assert sibling.exists()


def test_evidence_storage_config_alignment():
    storage_text = (REPO_ROOT / "k8s" / "storage.yaml").read_text()
    configmap_text = (REPO_ROOT / "k8s" / "configmap.yaml").read_text()
    web_text = (REPO_ROOT / "k8s" / "web.yaml").read_text()
    worker_text = (REPO_ROOT / "k8s" / "worker.yaml").read_text()
    worker_mgr_text = (REPO_ROOT / "backend" / "app" / "services" / "k8s_worker_manager.py").read_text()
    compose_text = (REPO_ROOT / "compose.yaml").read_text()

    assert "name: evidence-pvc" in storage_text
    assert 'NETSCOPE_EVIDENCE_FOLDER: "/data/payment_evidence"' in configmap_text
    assert "NETSCOPE_PRO_UPI_ID:" in configmap_text
    assert "NETSCOPE_PRO_PRICE_LABEL:" in configmap_text
    assert "NETSCOPE_PRO_PAYMENT_INSTRUCTIONS:" in configmap_text
    assert "claimName: evidence-pvc" in web_text
    assert "mountPath: /data/payment_evidence" in web_text

    # Payment evidence must NEVER be mounted into shared or per-user worker Pods.
    assert "evidence-pvc" not in worker_text
    assert "payment_evidence" not in worker_text
    assert "evidence-pvc" not in worker_mgr_text
    assert "payment_evidence" not in worker_mgr_text

    # Docker Compose parity on web only.
    assert "NETSCOPE_EVIDENCE_FOLDER: /data/payment_evidence" in compose_text
    assert "evidence:/data/payment_evidence" in compose_text
    assert "evidence:" in compose_text.split("volumes:", 2)[-1]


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
