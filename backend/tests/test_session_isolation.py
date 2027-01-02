"""Tests for cross-tab session identity guard (X-Expected-User & CSRF user_id)."""

import io
from pathlib import Path

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.orm import CaptureRecord, UpgradeRequest
from app.services import auth_service


PASSWORD = "Tr0ub4dor&Horse!"
MINIMAL_PCAP = (
    b"\xd4\xc3\xb2\xa1\x02\x00\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\xff\xff\x00\x00\x01\x00\x00\x00"
)


def _seed_user(email: str, password: str = PASSWORD):
    return auth_service.register_user(email, password, password_confirm=password, confirm_provided=True)


def test_csrf_endpoint_includes_user_id_and_no_store(app, make_client):
    _seed_user("alice@example.com")
    client = make_client()

    anon = client.get("/api/v1/auth/csrf")
    assert anon.status_code == 200
    assert anon.headers.get("Cache-Control") == "no-store"
    assert anon.get_json()["user_id"] is None
    assert anon.get_json()["csrf_token"]

    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": PASSWORD},
    )
    assert login_res.status_code == 200
    alice_id = login_res.get_json()["user"]["id"]

    authed = client.get("/api/v1/auth/csrf")
    assert authed.status_code == 200
    assert authed.headers.get("Cache-Control") == "no-store"
    assert authed.get_json()["user_id"] == alice_id


def test_expected_user_matching_and_omitted_allowed(app, make_client):
    alice = _seed_user("alice@example.com")
    client = make_client()
    assert client.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD}).status_code == 200

    # Matching header passes.
    res = client.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "UTR-MATCH"},
        headers={"X-Expected-User": str(alice.id)},
    )
    assert res.status_code == 201
    assert res.get_json()["request"]["transaction_reference"] == "UTR-MATCH"
    stored = db.session.execute(db.select(UpgradeRequest)).scalar_one()
    assert stored.owner_id == alice.id

    # Omitted header preserves existing behaviour.
    listing = client.get("/api/v1/upgrade-requests")
    assert listing.status_code == 200
    assert len(listing.get_json()["items"]) == 1


def test_cross_tab_login_blocks_transaction_submission_and_capture_upload(app, make_client):
    alice = _seed_user("alice@example.com")
    bob = _seed_user("bob@example.com")

    with app.test_client() as browser:
        # Tab 1 logs in as Alice.
        r1 = browser.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD})
        assert r1.status_code == 200
        assert r1.get_json()["user"]["id"] == str(alice.id)

        # Tab 2 logs in as Bob in the same browser cookie jar.
        r2 = browser.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": PASSWORD})
        assert r2.status_code == 200
        assert r2.get_json()["user"]["id"] == str(bob.id)

        # Tab 1 submits an upgrade request expecting Alice -> 409, nothing created under Bob.
        tx_res = browser.post(
            "/api/v1/upgrade-requests",
            data={"transaction_reference": "UTR-FROM-TAB1"},
            headers={"X-Expected-User": str(alice.id)},
        )
        assert tx_res.status_code == 409
        tx_err = tx_res.get_json()["error"]
        assert tx_err["code"] == 409
        assert tx_err["reason"] == "session_user_changed"
        assert db.session.execute(db.select(UpgradeRequest)).scalars().all() == []

        # Tab 1 uploads a PCAP capture expecting Alice -> 409, nothing saved under Bob.
        up_res = browser.post(
            "/api/v1/captures",
            data={"file": (io.BytesIO(MINIMAL_PCAP), "alice.pcap"), "analyze": "false"},
            content_type="multipart/form-data",
            headers={"X-Expected-User": str(alice.id)},
        )
        assert up_res.status_code == 409
        assert up_res.get_json()["error"]["reason"] == "session_user_changed"
        assert db.session.execute(db.select(CaptureRecord)).scalars().all() == []
        bob_dir = Path(app.config["UPLOAD_FOLDER"]) / str(bob.id)
        assert not bob_dir.exists() or list(bob_dir.iterdir()) == []


def test_cross_tab_login_blocks_polling_but_allows_auth_me(app, make_client):
    alice = _seed_user("alice@example.com")
    bob = _seed_user("bob@example.com")

    with app.test_client() as browser:
        browser.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD})
        browser.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": PASSWORD})

        # Polling endpoints reject stale identity so Bob's data never leaks into Alice's tab.
        for path in ("/api/v1/events", "/api/v1/dashboard", "/api/v1/captures"):
            res = browser.get(path, headers={"X-Expected-User": str(alice.id)})
            assert res.status_code == 409, path
            assert res.get_json()["error"]["reason"] == "session_user_changed"

        # /auth/me remains exempt so the frontend can detect the user mismatch directly.
        me_res = browser.get("/api/v1/auth/me", headers={"X-Expected-User": str(alice.id)})
        assert me_res.status_code == 200
        assert me_res.get_json()["user"]["id"] == str(bob.id)

        # /auth/csrf remains exempt so the client can detect session user change before retrying.
        csrf_res = browser.get("/api/v1/auth/csrf", headers={"X-Expected-User": str(alice.id)})
        assert csrf_res.status_code == 200
        assert csrf_res.get_json()["user_id"] == str(bob.id)


def test_cross_tab_csrf_enabled_never_creates_under_wrong_account(tmp_path):
    class CsrfConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'csrf.sqlite'}"
        WTF_CSRF_ENABLED = True
        UPLOAD_FOLDER = str(tmp_path / "uploads")
        EVIDENCE_FOLDER = str(tmp_path / "evidence")

    csrf_app = create_app(CsrfConfig)
    with csrf_app.app_context():
        db.create_all()
        alice = _seed_user("alice@example.com")
        bob = _seed_user("bob@example.com")
        alice_id, bob_id = str(alice.id), str(bob.id)

    # No outer app_context() held across requests -> each request gets a fresh Flask `g`,
    # matching production HTTP requests while sharing the browser cookie jar.
    browser = csrf_app.test_client()

    # Tab 1 logs in as Alice and caches Alice's CSRF token.
    pre_csrf = browser.get("/api/v1/auth/csrf").get_json()["csrf_token"]
    r_alice = browser.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": PASSWORD},
        headers={"X-CSRFToken": pre_csrf},
    )
    assert r_alice.status_code == 200
    alice_csrf = browser.get("/api/v1/auth/csrf").get_json()["csrf_token"]

    # Tab 2 logs in as Bob.
    bob_login_csrf = browser.get("/api/v1/auth/csrf").get_json()["csrf_token"]
    r_bob = browser.post(
        "/api/v1/auth/login",
        json={"email": "bob@example.com", "password": PASSWORD},
        headers={"X-CSRFToken": bob_login_csrf},
    )
    assert r_bob.status_code == 200

    # First attempt with Alice's stale CSRF fails with 400 (CSRF runs first: no oracle).
    stale_res = browser.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "UTR-STALE"},
        headers={"X-CSRFToken": alice_csrf, "X-Expected-User": alice_id},
    )
    assert stale_res.status_code == 400

    # Refreshing CSRF reveals Bob's user_id != Alice's.
    csrf_info = browser.get("/api/v1/auth/csrf").get_json()
    assert csrf_info["user_id"] == bob_id
    assert csrf_info["user_id"] != alice_id

    # Even if a race submits Bob's fresh CSRF token with Alice's X-Expected-User, backend returns 409.
    race_res = browser.post(
        "/api/v1/upgrade-requests",
        json={"transaction_reference": "UTR-RACE"},
        headers={"X-CSRFToken": csrf_info["csrf_token"], "X-Expected-User": alice_id},
    )
    assert race_res.status_code == 409
    assert race_res.get_json()["error"]["reason"] == "session_user_changed"
    with csrf_app.app_context():
        assert db.session.execute(db.select(UpgradeRequest)).scalars().all() == []


def test_malformed_expected_user_header_returns_409_not_500(app, make_client):
    _seed_user("alice@example.com")
    client = make_client()
    client.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD})

    res = client.post(
        "/api/v1/upgrade-requests",
        data={"transaction_reference": "UTR-BAD-HDR"},
        headers={"X-Expected-User": "not-a-uuid"},
    )
    assert res.status_code == 409
    assert res.get_json()["error"]["reason"] == "session_user_changed"
    assert db.session.execute(db.select(UpgradeRequest)).scalars().all() == []


def test_auth_lifecycle_exempt_and_logout_clears_session_cookie_flags(app, make_client):
    alice = _seed_user("alice@example.com")
    _seed_user("bob@example.com")

    with app.test_client() as browser:
        login_res = browser.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD})
        assert login_res.status_code == 200
        set_cookie = login_res.headers.get("Set-Cookie", "")
        assert "HttpOnly" in set_cookie
        assert "SameSite=Lax" in set_cookie

        # Switching accounts via /login or signing out via /logout is never blocked by X-Expected-User.
        switch_res = browser.post(
            "/api/v1/auth/login",
            json={"email": "bob@example.com", "password": PASSWORD},
            headers={"X-Expected-User": str(alice.id)},
        )
        assert switch_res.status_code == 200

        logout_res = browser.post("/api/v1/auth/logout", headers={"X-Expected-User": str(alice.id)})
        assert logout_res.status_code == 200
        assert browser.get("/api/v1/auth/me").status_code == 401
        assert browser.get("/api/v1/auth/csrf").get_json()["user_id"] is None


def test_session_fixation_protection_preserved(app, make_client):
    _seed_user("alice@example.com")
    client = make_client()

    with client.session_transaction() as sess:
        sess["pre_login_marker"] = "attacker-controlled"

    res = client.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD})
    assert res.status_code == 200

    with client.session_transaction() as sess:
        assert "pre_login_marker" not in sess


def test_multi_replica_identity_guard(tmp_path):
    db_file = tmp_path / "shared.sqlite"

    class SharedReplicaConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_file}"
        SECRET_KEY = "shared-replica-secret"
        UPLOAD_FOLDER = str(tmp_path / "uploads")
        EVIDENCE_FOLDER = str(tmp_path / "evidence")

    replica_1 = create_app(SharedReplicaConfig)
    replica_2 = create_app(SharedReplicaConfig)

    with replica_1.app_context():
        db.create_all()
        alice = _seed_user("alice@example.com")
        bob = _seed_user("bob@example.com")
        alice_id, bob_id = str(alice.id), str(bob.id)

    c1 = replica_1.test_client()
    c2 = replica_2.test_client()

    # Tab 1 logs in as Alice on replica 1.
    r1 = c1.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD})
    assert r1.status_code == 200
    alice_cookie = c1.get_cookie("session").value

    # Tab 2 (same browser cookie jar) sends Alice's cookie to replica 2 and logs in as Bob.
    c2.set_cookie("session", alice_cookie)
    r2 = c2.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": PASSWORD})
    assert r2.status_code == 200
    bob_cookie = c2.get_cookie("session").value

    # Browser now sends Bob's cookie back to replica 1 alongside Tab 1's X-Expected-User: Alice.
    c1.set_cookie("session", bob_cookie)

    assert c1.get("/api/v1/auth/me", headers={"X-Expected-User": alice_id}).get_json()["user"]["id"] == bob_id

    for path in ("/api/v1/events", "/api/v1/dashboard", "/api/v1/captures"):
        poll_res = c1.get(path, headers={"X-Expected-User": alice_id})
        assert poll_res.status_code == 409
        assert poll_res.get_json()["error"]["reason"] == "session_user_changed"

    tx_res = c1.post(
        "/api/v1/upgrade-requests",
        data={"transaction_reference": "UTR-REPLICA"},
        headers={"X-Expected-User": alice_id},
    )
    assert tx_res.status_code == 409
    assert tx_res.get_json()["error"]["reason"] == "session_user_changed"

    up_res = c1.post(
        "/api/v1/captures",
        data={"file": (io.BytesIO(MINIMAL_PCAP), "replica.pcap"), "analyze": "false"},
        content_type="multipart/form-data",
        headers={"X-Expected-User": alice_id},
    )
    assert up_res.status_code == 409
    assert up_res.get_json()["error"]["reason"] == "session_user_changed"

    with replica_2.app_context():
        assert db.session.execute(db.select(UpgradeRequest)).scalars().all() == []
        assert db.session.execute(db.select(CaptureRecord)).scalars().all() == []
