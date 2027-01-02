"""Comprehensive tests for true independent per-tab multi-account authentication."""

import io
from datetime import timedelta
from pathlib import Path

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.orm import CaptureRecord, UpgradeRequest, UserSession
from app.orm.user import utcnow
from app.plans import UserPlan
from app.services import auth_service, resource_service, session_service


PASSWORD = "Tr0ub4dor&Horse!"
MINIMAL_PCAP = (
    b"\xd4\xc3\xb2\xa1\x02\x00\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\xff\xff\x00\x00\x01\x00\x00\x00"
)
def _png_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(10, 120, 240)).save(buf, format="PNG")
    return buf.getvalue()


def _seed_user(email: str, *, plan: UserPlan | None = None):
    user = auth_service.register_user(email, PASSWORD, password_confirm=PASSWORD, confirm_provided=True)
    if plan == UserPlan.PRO:
        user = resource_service.set_user_plan(email, "pro")
    return user


def _login_tab(client, email: str, *, csrf_enabled: bool = False) -> dict:
    headers = {"X-Auth-Mode": "token"}
    if csrf_enabled:
        csrf = client.get("/api/v1/auth/csrf").get_json()["csrf_token"]
        headers["X-CSRFToken"] = csrf
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": PASSWORD},
        headers=headers,
    )
    assert res.status_code == 200, res.get_json()
    assert res.headers.get("Cache-Control") == "no-store"
    body = res.get_json()
    assert body["auth_mode"] == "token"
    assert body["session_token"]
    assert body["csrf_token"]
    return body


def _tab_headers(tab: dict, *, include_csrf: bool = False) -> dict:
    headers = {
        "Authorization": f"Bearer {tab['session_token']}",
        "X-Expected-User": tab["user"]["id"],
    }
    if include_csrf:
        headers["X-CSRFToken"] = tab["csrf_token"]
    return headers


def test_two_tabs_same_browser_stay_independently_authenticated(app, make_client):
    alice = _seed_user("alice@example.com", plan=UserPlan.FREE)
    bob = _seed_user("bob@example.com", plan=UserPlan.PRO)

    # Single cookie jar representing one browser profile with two tabs.
    browser = make_client()
    tab1 = _login_tab(browser, "alice@example.com")
    tab2 = _login_tab(browser, "bob@example.com")

    assert tab1["session_token"] != tab2["session_token"]
    assert tab1["csrf_token"] != tab2["csrf_token"]

    # Token login must not write any user into the shared browser cookie.
    with browser.session_transaction() as sess:
        assert "_user_id" not in sess

    # Both tabs independently resolve their own identity and Free/Pro plans.
    me1 = browser.get("/api/v1/auth/me", headers=_tab_headers(tab1))
    me2 = browser.get("/api/v1/auth/me", headers=_tab_headers(tab2))
    assert me1.status_code == 200
    assert me2.status_code == 200
    assert me1.get_json()["user"]["id"] == str(alice.id)
    assert me1.get_json()["resources"]["plan"] == "free"
    assert me2.get_json()["user"]["id"] == str(bob.id)
    assert me2.get_json()["resources"]["plan"] == "pro"

    # Original reproduction scenario: Tab 1 submits an upgrade request AFTER Tab 2 logs in as B.
    tx1 = browser.post(
        "/api/v1/upgrade-requests",
        data={
            "transaction_reference": "UTR-FROM-TAB1-ALICE",
            "evidence": (io.BytesIO(_png_bytes()), "alice-proof.png"),
        },
        content_type="multipart/form-data",
        headers=_tab_headers(tab1),
    )
    assert tx1.status_code == 201
    req1_id = tx1.get_json()["request"]["id"]

    # Tab 2 (Bob, already Pro) is rejected by Pro plan business rules — proving Tab 2 executes as Bob.
    tx2 = browser.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "UTR-FROM-TAB2-BOB"},
        headers=_tab_headers(tab2),
    )
    assert tx2.status_code == 409
    assert tx2.get_json()["error"]["reason"] == "upgrade_request_conflict"

    # Simultaneous uploads belong strictly to each tab's own account.
    up1 = browser.post(
        "/api/v1/captures",
        data={"file": (io.BytesIO(MINIMAL_PCAP), "alice.pcap"), "analyze": "false"},
        content_type="multipart/form-data",
        headers=_tab_headers(tab1),
    )
    up2 = browser.post(
        "/api/v1/captures",
        data={"file": (io.BytesIO(MINIMAL_PCAP), "bob.pcap"), "analyze": "false"},
        content_type="multipart/form-data",
        headers=_tab_headers(tab2),
    )
    assert up1.status_code == 201
    assert up2.status_code == 201

    # Polling isolates captures, events, and evidence strictly per tab.
    caps1 = [c["original_filename"] for c in browser.get("/api/v1/captures", headers=_tab_headers(tab1)).get_json()["items"]]
    caps2 = [c["original_filename"] for c in browser.get("/api/v1/captures", headers=_tab_headers(tab2)).get_json()["items"]]
    assert caps1 == ["alice.pcap"]
    assert caps2 == ["bob.pcap"]

    # Evidence download works for Tab 1 (Alice) and is hidden from Tab 2 (Bob).
    ev_own = browser.get(f"/api/v1/upgrade-requests/{req1_id}/evidence", headers=_tab_headers(tab1))
    ev_other = browser.get(f"/api/v1/upgrade-requests/{req1_id}/evidence", headers=_tab_headers(tab2))
    assert ev_own.status_code == 200
    assert ev_other.status_code == 404

    # Verify DB ownership explicitly.
    reqs = db.session.execute(db.select(UpgradeRequest)).scalars().all()
    assert [(r.transaction_reference, r.owner_id) for r in reqs] == [("UTR-FROM-TAB1-ALICE", alice.id)]

    caps = db.session.execute(db.select(CaptureRecord)).scalars().all()
    by_name = {c.original_filename: c.owner_id for c in caps}
    assert by_name["alice.pcap"] == alice.id
    assert by_name["bob.pcap"] == bob.id


def test_logout_tab1_does_not_affect_tab2_and_revokes_only_tab1(app, make_client):
    alice = _seed_user("alice@example.com")
    bob = _seed_user("bob@example.com")
    browser = make_client()

    tab1 = _login_tab(browser, "alice@example.com")
    tab2 = _login_tab(browser, "bob@example.com")

    logout1 = browser.post("/api/v1/auth/logout", headers=_tab_headers(tab1))
    assert logout1.status_code == 200

    # Tab 1 token is revoked everywhere (including /auth/csrf).
    assert browser.get("/api/v1/auth/me", headers=_tab_headers(tab1)).status_code == 401
    assert browser.get("/api/v1/auth/csrf", headers=_tab_headers(tab1)).status_code == 401
    assert browser.get("/api/v1/captures", headers=_tab_headers(tab1)).status_code == 401

    # Tab 2 remains completely unaffected.
    me2 = browser.get("/api/v1/auth/me", headers=_tab_headers(tab2))
    assert me2.status_code == 200
    assert me2.get_json()["user"]["id"] == str(bob.id)
    assert browser.get("/api/v1/captures", headers=_tab_headers(tab2)).status_code == 200

    # Raw token is never stored in the database; only SHA-256 hash is stored.
    rows = db.session.execute(db.select(UserSession)).scalars().all()
    assert len(rows) == 2
    for row in rows:
        assert row.token_hash != tab1["session_token"]
        assert row.token_hash != tab2["session_token"]
        assert len(row.token_hash) == 64
    alice_row = next(r for r in rows if r.user_id == alice.id)
    bob_row = next(r for r in rows if r.user_id == bob.id)
    assert alice_row.revoked_at is not None
    assert bob_row.revoked_at is None


def test_expired_or_idle_session_does_not_affect_other_tab_or_fall_back_to_cookie(app, make_client):
    alice = _seed_user("alice@example.com")
    bob = _seed_user("bob@example.com")
    browser = make_client()

    # Put a legacy Bob cookie into the jar as well to prove invalid Bearer never falls back.
    assert browser.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": PASSWORD}).status_code == 200
    tab1 = _login_tab(browser, "alice@example.com")
    tab2 = _login_tab(browser, "bob@example.com")

    # Expire Tab 1's session row directly.
    alice_row = db.session.execute(
        db.select(UserSession).filter_by(token_hash=session_service.hash_session_token(tab1["session_token"]))
    ).scalar_one()
    alice_row.expires_at = utcnow() - timedelta(seconds=5)
    db.session.commit()

    assert browser.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tab1['session_token']}"}).status_code == 401
    assert browser.get("/api/v1/auth/me", headers=_tab_headers(tab2)).get_json()["user"]["id"] == str(bob.id)

    # Idle timeout on Tab 1 (re-activate absolute expiry, push last_seen_at into the past).
    alice_row.expires_at = utcnow() + timedelta(hours=1)
    alice_row.last_seen_at = utcnow() - timedelta(seconds=session_service.session_idle_timeout_seconds() + 60)
    db.session.commit()

    assert browser.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tab1['session_token']}"}).status_code == 401
    assert browser.get("/api/v1/auth/me", headers=_tab_headers(tab2)).get_json()["user"]["id"] == str(bob.id)

    # cleanup_expired_sessions removes expired rows without touching active Tab 2.
    alice_row.expires_at = utcnow() - timedelta(seconds=1)
    db.session.commit()
    assert session_service.cleanup_expired_sessions() == 1
    assert session_service.resolve_session(tab2["session_token"]) is not None
    assert db.session.execute(db.select(UserSession).filter_by(user_id=alice.id)).scalars().all() == []


def test_per_session_csrf_blocks_cross_session_forgery(tmp_path):
    class CsrfCfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'csrf_tabs.sqlite'}"
        WTF_CSRF_ENABLED = True
        UPLOAD_FOLDER = str(tmp_path / "uploads")
        EVIDENCE_FOLDER = str(tmp_path / "evidence")

    csrf_app = create_app(CsrfCfg)
    with csrf_app.app_context():
        db.create_all()
        alice = _seed_user("alice@example.com")
        bob = _seed_user("bob@example.com")
        alice_id, bob_id = str(alice.id), str(bob.id)

    browser = csrf_app.test_client()

    # Anonymous login without cookie CSRF is rejected.
    assert browser.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": PASSWORD},
        headers={"X-Auth-Mode": "token"},
    ).status_code == 400

    tab1 = _login_tab(browser, "alice@example.com", csrf_enabled=True)
    tab2 = _login_tab(browser, "bob@example.com", csrf_enabled=True)

    # Tab 1 missing CSRF token -> 400.
    assert browser.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "NO-CSRF"},
        headers={"Authorization": f"Bearer {tab1['session_token']}"},
    ).status_code == 400

    # Cross-session CSRF forgery: Tab 1's CSRF token paired with Tab 2's Bearer token -> 400!
    forged = browser.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "FORGED"},
        headers={
            "Authorization": f"Bearer {tab2['session_token']}",
            "X-CSRFToken": tab1["csrf_token"],
        },
    )
    assert forged.status_code == 400
    assert "csrf" in forged.get_json()["error"]["message"].lower()

    # Legitimate per-session CSRF succeeds independently for both tabs.
    ok1 = browser.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "LEGIT-ALICE"},
        headers=_tab_headers(tab1, include_csrf=True),
    )
    ok2 = browser.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "LEGIT-BOB"},
        headers=_tab_headers(tab2, include_csrf=True),
    )
    assert ok1.status_code == 201
    assert ok2.status_code == 201

    with csrf_app.app_context():
        reqs = db.session.execute(db.select(UpgradeRequest)).scalars().all()
        by_utr = {r.transaction_reference: str(r.owner_id) for r in reqs}
        assert by_utr == {"LEGIT-ALICE": alice_id, "LEGIT-BOB": bob_id}


def test_multi_replica_per_tab_sessions(tmp_path):
    db_file = tmp_path / "replicas.sqlite"

    class ReplicaCfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_file}"
        SECRET_KEY = "shared-replica-secret"
        UPLOAD_FOLDER = str(tmp_path / "uploads")
        EVIDENCE_FOLDER = str(tmp_path / "evidence")

    replica_1 = create_app(ReplicaCfg)
    replica_2 = create_app(ReplicaCfg)

    with replica_1.app_context():
        db.create_all()
        alice = _seed_user("alice@example.com")
        bob = _seed_user("bob@example.com")
        alice_id, bob_id = str(alice.id), str(bob.id)

    c1 = replica_1.test_client()
    c2 = replica_2.test_client()

    # Tab 1 logs in on replica 1; Tab 2 logs in on replica 2.
    tab1 = _login_tab(c1, "alice@example.com")
    tab2 = _login_tab(c2, "bob@example.com")

    # Both replicas validate both sessions independently.
    assert c2.get("/api/v1/auth/me", headers=_tab_headers(tab1)).get_json()["user"]["id"] == alice_id
    assert c1.get("/api/v1/auth/me", headers=_tab_headers(tab2)).get_json()["user"]["id"] == bob_id

    # Revoking Tab 1 on replica 2 immediately invalidates Tab 1 on replica 1.
    assert c2.post("/api/v1/auth/logout", headers=_tab_headers(tab1)).status_code == 200
    assert c1.get("/api/v1/auth/me", headers=_tab_headers(tab1)).status_code == 401
    # Tab 2 remains valid on both replicas.
    assert c1.get("/api/v1/auth/me", headers=_tab_headers(tab2)).status_code == 200
    assert c2.get("/api/v1/auth/me", headers=_tab_headers(tab2)).status_code == 200
