import uuid
from pathlib import Path

from app.extensions import db
from app.models.capture import CaptureStatus
from app.orm import CaptureRecord, User
from app.plans import (
    CELERY_PRIORITY_STEPS,
    GB,
    GIB,
    MB,
    MIB,
    PLAN_LIMITS,
    UserPlan,
    get_plan_limits,
)
from app.services.resource_service import set_user_plan
from tests.conftest import register, upload


def _seed_capture(owner_id: uuid.UUID, size_bytes: int, status: CaptureStatus) -> CaptureRecord:
    cid = uuid.uuid4()
    record = CaptureRecord(
        id=cid,
        owner_id=owner_id,
        original_filename=f"{cid}.pcap",
        file_format="pcap",
        file_size_bytes=size_bytes,
        sha256="0" * 64,
        storage_path=f"{owner_id}/{cid}.pcap",
        status=status,
    )
    db.session.add(record)
    db.session.commit()
    return record


def test_only_free_and_pro_plans_exist_with_expected_limits():
    assert set(PLAN_LIMITS.keys()) == {UserPlan.FREE, UserPlan.PRO}
    assert {p.value for p in UserPlan} == {"free", "pro"}

    free = get_plan_limits(UserPlan.FREE)
    assert free.storage_quota_bytes == 500 * MB
    assert free.max_concurrent_analyses == 1
    assert free.memory_limit_bytes == 512 * MIB
    assert free.cpu_limit == 0.5
    assert free.priority == "normal"

    pro = get_plan_limits(UserPlan.PRO)
    assert pro.storage_quota_bytes == 2 * GB
    assert pro.max_concurrent_analyses == 2
    assert pro.memory_limit_bytes == 1 * GIB
    assert pro.cpu_limit == 1.0
    assert pro.priority == "high"
    # Lower numeric priority is dequeued first by Kombu Redis/Valkey transport.
    assert pro.celery_priority < free.celery_priority


def test_celery_priority_queue_strategy_configured(app):
    opts = app.config["CELERY"]["broker_transport_options"]
    assert opts["queue_order_strategy"] == "priority"
    assert opts["priority_steps"] == list(CELERY_PRIORITY_STEPS)


def test_new_users_default_to_free_even_if_pro_requested(client):
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": "freebie@example.com",
            "password": "Tr0ub4dor&Horse!",
            "plan": "pro",
        },
    )
    assert resp.status_code == 201
    user = resp.get_json()["user"]
    assert user["plan"] == "free"
    assert user["limits"] == get_plan_limits(UserPlan.FREE).to_dict()

    me = client.get("/api/v1/auth/me").get_json()
    assert me["user"]["plan"] == "free"
    assert me["resources"]["plan"] == "free"
    assert me["resources"]["limits"]["storage_quota_bytes"] == 500 * MB
    assert me["resources"]["limits"]["max_concurrent_analyses"] == 1
    assert me["resources"]["usage"] == {
        "storage_used_bytes": 0,
        "storage_remaining_bytes": 500 * MB,
        "active_analyses": 0,
        "queued_analyses": 0,
        "processing_analyses": 0,
    }


def test_free_and_pro_storage_quotas_enforced_without_leftover_files(
    auth_client, pcap_bytes, app
):
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    free_quota = get_plan_limits(UserPlan.FREE).storage_quota_bytes
    pro_quota = get_plan_limits(UserPlan.PRO).storage_quota_bytes

    # Leave fewer bytes remaining than pcap_bytes -> rejected while streaming.
    _seed_capture(alice.id, free_quota - len(pcap_bytes) + 1, CaptureStatus.COMPLETED)

    rejected = upload(auth_client, pcap_bytes, "too-big-for-quota.pcap")
    assert rejected.status_code == 413
    err = rejected.get_json()["error"]
    assert err["reason"] == "storage_quota_exceeded"
    assert err["plan"] == "free"
    assert err["storage_quota_bytes"] == free_quota
    # No temporary incoming files left behind.
    leftovers = [p for p in Path(app.config["UPLOAD_FOLDER"]).rglob("*") if p.is_file()]
    assert leftovers == []

    # Promoting Alice to Pro allows the upload immediately.
    set_user_plan("alice@example.com", "pro")
    ok = upload(auth_client, pcap_bytes, "now-fits.pcap", analyze="false")
    assert ok.status_code == 201

    # Filling Pro storage to exact quota blocks the next upload cleanly.
    used_now = auth_client.get("/api/v1/auth/me").get_json()["resources"]["usage"]["storage_used_bytes"]
    _seed_capture(alice.id, pro_quota - used_now, CaptureStatus.UPLOADED)
    pro_rejected = upload(auth_client, pcap_bytes, "over-pro.pcap", analyze="false")
    assert pro_rejected.status_code == 413
    assert pro_rejected.get_json()["error"]["plan"] == "pro"
    assert pro_rejected.get_json()["error"]["storage_quota_bytes"] == pro_quota


def test_free_concurrent_analysis_limit_on_auto_and_manual_analysis(
    auth_client, pcap_bytes, monkeypatch
):
    from app.workers.tasks import analyze_capture

    queued_priorities: list[int] = []
    monkeypatch.setattr(
        analyze_capture,
        "apply_async",
        lambda *args, **kwargs: queued_priorities.append(kwargs.get("priority")),
    )

    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()

    # First upload with automatic analysis succeeds (status becomes PENDING).
    first = upload(auth_client, pcap_bytes, "first.pcap")
    assert first.status_code == 201
    first_id = first.get_json()["capture"]["id"]
    assert first.get_json()["capture"]["status"] == "pending"
    assert queued_priorities == [get_plan_limits(UserPlan.FREE).celery_priority]

    # Second upload with automatic analysis is rejected with 429, while keeping the file saved.
    second = upload(auth_client, pcap_bytes, "second.pcap")
    assert second.status_code == 429
    err = second.get_json()["error"]
    assert err["reason"] == "concurrency_limit_exceeded"
    assert err["plan"] == "free"
    assert err["active_analyses"] == 1
    assert err["max_concurrent_analyses"] == 1
    second_id = err["capture"]["id"]
    assert err["capture"]["status"] == "uploaded"

    # Manual analysis trigger while the first job is PROCESSING also returns 429.
    first_rec = db.session.get(CaptureRecord, uuid.UUID(first_id))
    first_rec.status = CaptureStatus.PROCESSING
    db.session.commit()

    manual = auth_client.post(f"/api/v1/captures/{second_id}/analyze")
    assert manual.status_code == 429
    assert manual.get_json()["error"]["reason"] == "concurrency_limit_exceeded"

    # Completing the first job frees the slot so manual analysis succeeds.
    first_rec.status = CaptureStatus.COMPLETED
    db.session.commit()
    retried = auth_client.post(f"/api/v1/captures/{second_id}/analyze")
    assert retried.status_code == 202
    assert retried.get_json()["capture"]["status"] == "pending"

    # Active analysis on Alice does not count after marking failed (retry still works).
    second_rec = db.session.get(CaptureRecord, uuid.UUID(second_id))
    second_rec.status = CaptureStatus.FAILED
    db.session.commit()
    retry_failed = auth_client.post(f"/api/v1/captures/{second_id}/analyze")
    assert retry_failed.status_code == 202
    assert db.session.get(CaptureRecord, uuid.UUID(first_id)).owner_id == alice.id


def test_pro_allows_two_concurrent_analyses_and_uses_higher_priority(
    auth_client, pcap_bytes, monkeypatch
):
    from app.workers.tasks import analyze_capture

    queued_priorities: list[int] = []
    monkeypatch.setattr(
        analyze_capture,
        "apply_async",
        lambda *args, **kwargs: queued_priorities.append(kwargs.get("priority")),
    )

    set_user_plan("alice@example.com", "pro")

    c1 = upload(auth_client, pcap_bytes, "p1.pcap")
    c2 = upload(auth_client, pcap_bytes, "p2.pcap")
    assert c1.status_code == 201
    assert c2.status_code == 201
    assert queued_priorities == [
        get_plan_limits(UserPlan.PRO).celery_priority,
        get_plan_limits(UserPlan.PRO).celery_priority,
    ]

    # Third concurrent analysis hits the Pro limit (2).
    c3 = upload(auth_client, pcap_bytes, "p3.pcap")
    assert c3.status_code == 429
    err = c3.get_json()["error"]
    assert err["plan"] == "pro"
    assert err["active_analyses"] == 2
    assert err["max_concurrent_analyses"] == 2

    # Resource summary reports Alice's exact Pro usage.
    res = auth_client.get("/api/v1/auth/me").get_json()["resources"]
    assert res["plan"] == "pro"
    assert res["usage"]["active_analyses"] == 2
    assert res["usage"]["storage_used_bytes"] == 3 * len(pcap_bytes)


def test_resource_isolation_and_cross_user_access_blocked(
    auth_client, make_client, pcap_bytes, monkeypatch
):
    from app.workers.tasks import analyze_capture

    monkeypatch.setattr(analyze_capture, "apply_async", lambda *args, **kwargs: None)

    bob = make_client()
    assert register(bob, "bob@example.com").status_code == 201

    # Alice fills her Free concurrency slot (1 active).
    alice_cap = upload(auth_client, pcap_bytes, "alice.pcap")
    assert alice_cap.status_code == 201
    alice_cap_id = alice_cap.get_json()["capture"]["id"]

    # Bob's /auth/me must NOT expose Alice's storage or active analyses.
    bob_me = bob.get("/api/v1/auth/me").get_json()
    assert bob_me["resources"]["usage"]["storage_used_bytes"] == 0
    assert bob_me["resources"]["usage"]["active_analyses"] == 0

    # Bob has his own independent slot and cannot touch Alice's capture.
    assert bob.get(f"/api/v1/captures/{alice_cap_id}").status_code == 404
    assert bob.post(f"/api/v1/captures/{alice_cap_id}/analyze").status_code == 404
    assert bob.delete(f"/api/v1/captures/{alice_cap_id}").status_code == 404
    assert upload(bob, pcap_bytes, "bob.pcap").status_code == 201


def test_set_plan_cli_promotes_and_demotes_demo_account(app, client):
    register(client, "demo@example.com")
    runner = app.test_cli_runner()

    promoted = runner.invoke(args=["set-plan", "DEMO@Example.com", "pro"])
    assert promoted.exit_code == 0
    assert "pro" in promoted.output
    assert client.get("/api/v1/auth/me").get_json()["user"]["plan"] == "pro"

    demoted = runner.invoke(args=["set-plan", "demo@example.com", "free"])
    assert demoted.exit_code == 0
    assert "free" in demoted.output
    assert client.get("/api/v1/auth/me").get_json()["user"]["plan"] == "free"

    # Non-existent user fails cleanly.
    missing = runner.invoke(args=["set-plan", "nobody@example.com", "pro"])
    assert missing.exit_code != 0

    # Unsupported plan (e.g. admin) is rejected by Click choice validation.
    bad_plan = runner.invoke(args=["set-plan", "demo@example.com", "admin"])
    assert bad_plan.exit_code != 0
