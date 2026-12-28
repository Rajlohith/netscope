import logging

from app.extensions import db
from app.orm import ActivityEvent, User
from app.services import activity_service
from app.services.resource_service import set_user_plan
from tests.conftest import register, upload


def test_events_endpoint_requires_authentication(client):
    assert client.get("/api/v1/events").status_code == 401
    assert client.get("/api/v1/events/00000000-0000-0000-0000-000000000000").status_code == 401


def test_lifecycle_events_recorded_and_logged_to_python_logger(auth_client, pcap_bytes, caplog):
    caplog.set_level(logging.INFO, logger="netscope.activity")

    cap_id = upload(auth_client, pcap_bytes, "secret-private-name.pcap").get_json()["capture"]["id"]
    assert auth_client.delete(f"/api/v1/captures/{cap_id}").status_code == 204

    resp = auth_client.get("/api/v1/events?limit=50")
    assert resp.status_code == 200
    body = resp.get_json()
    event_types = [e["event_type"] for e in body["items"]]

    for expected in (
        "auth.register",
        "quota.storage_checked",
        "capture.uploaded",
        "resource.updated",
        "analysis.submitted",
        "job.queued",
        "analysis.started",
        "analysis.completed",
        "capture.deleted",
    ):
        assert expected in event_types, f"Missing {expected} in {event_types}"

    # Verify private client filename and user email are NOT leaked into terminal messages or logs.
    joined_messages = " ".join(e["message"] for e in body["items"])
    assert "secret-private-name" not in joined_messages
    assert "alice@example.com" not in joined_messages

    activity_log_text = " ".join(r.getMessage() for r in caplog.records if r.name == "netscope.activity")
    assert "capture.uploaded" in activity_log_text
    assert "job.queued" in activity_log_text
    assert "analysis.completed" in activity_log_text
    assert "alice@example.com" not in activity_log_text


def test_event_isolation_between_users(auth_client, make_client, pcap_bytes):
    upload(auth_client, pcap_bytes, "alice-only.pcap")
    alice_events = auth_client.get("/api/v1/events").get_json()["items"]
    assert alice_events
    alice_event_id = alice_events[0]["id"]

    bob = make_client()
    register(bob, "bob@example.com")

    bob_events = bob.get("/api/v1/events").get_json()["items"]
    # Bob sees only his own registration event, never Alice's events.
    assert [e["event_type"] for e in bob_events] == ["auth.register"]
    assert bob.get(f"/api/v1/events/{alice_event_id}").status_code == 404


def test_event_limit_validation(auth_client):
    assert auth_client.get("/api/v1/events?limit=0").status_code == 400
    assert auth_client.get("/api/v1/events?limit=101").status_code == 400
    assert auth_client.get("/api/v1/events?limit=abc").status_code == 400


def test_event_logging_failure_does_not_break_primary_operation(auth_client, pcap_bytes, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated DB failure")

    # Even if persisting an event fails inside begin_nested(), upload & analysis must still succeed.
    monkeypatch.setattr(activity_service, "_prune_old_events", boom)
    uploaded = upload(auth_client, pcap_bytes, "still-works.pcap")
    assert uploaded.status_code == 201
    capture = uploaded.get_json()["capture"]
    assert capture["status"] == "completed"

    # Promoting a user plan also succeeds despite event persistence failure.
    promoted = set_user_plan("alice@example.com", "pro")
    assert promoted.plan.value == "pro"


def test_events_retained_per_user_and_ordered_chronologically(app, auth_client):
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    for i in range(5):
        activity_service.record_event(alice.id, "test.seq", f"event-{i}", level="info")

    items = auth_client.get("/api/v1/events?limit=3").get_json()["items"]
    assert [e["message"] for e in items] == ["event-2", "event-3", "event-4"]
    assert db.session.execute(db.select(ActivityEvent).filter_by(owner_id=alice.id)).scalars().all()


def test_queued_and_processing_counts_exposed_on_auth_me(auth_client, pcap_bytes, monkeypatch):
    from app.workers.tasks import analyze_capture

    monkeypatch.setattr(analyze_capture, "apply_async", lambda *a, **k: None)
    upload(auth_client, pcap_bytes, "q.pcap")

    usage = auth_client.get("/api/v1/auth/me").get_json()["resources"]["usage"]
    assert usage["active_analyses"] == 1
    assert usage["queued_analyses"] == 1
    assert usage["processing_analyses"] == 0
