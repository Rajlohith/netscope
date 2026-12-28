from datetime import datetime, timedelta, timezone

from app.extensions import db
from app.orm import EmailVerificationToken, User
from app.services.auth_service import hash_verification_token
from app.services.email_service import EmailDeliveryError
from app.services.rate_limiter import rate_limiter
from tests.conftest import extract_verification_token, register


def test_register_creates_unverified_user_hashes_password_and_sends_email(client, email_backend):
    response = register(
        client, "Alice@Example.com", "Tr0ub4dor&Horse!", verify_and_login=False
    )

    assert response.status_code == 202
    body = response.get_json()
    assert body["verification_required"] is True
    assert body["email"] == "alice@example.com"
    assert "user" not in body

    stored = db.session.execute(db.select(User)).scalar_one()
    assert stored.email == "alice@example.com"
    assert stored.email_verified is False
    assert stored.verification_required is True
    assert stored.password_hash != "Tr0ub4dor&Horse!"
    assert stored.password_hash.startswith("scrypt:32768:8:1$")

    # Unverified user is NOT logged in after registration.
    assert client.get("/api/v1/auth/me").status_code == 401

    # Verification email was sent with a raw token whose hash (not raw value) is stored.
    assert len(email_backend.sent) == 1
    raw_token = extract_verification_token(email_backend.sent[0].text_body)
    token_row = db.session.execute(db.select(EmailVerificationToken)).scalar_one()
    assert token_row.token_hash != raw_token
    assert token_row.token_hash == hash_verification_token(raw_token)


def test_register_rejects_invalid_input(client):
    response = register(client, "not-an-email", "short", verify_and_login=False)

    assert response.status_code == 400
    errors = response.get_json()["error"]["errors"]
    assert set(errors) == {"email", "password"}


def test_register_rejects_non_json_body(client):
    response = client.post("/api/v1/auth/register", data="email=a@b.co")
    assert response.status_code == 400


def test_register_rejects_overlong_password(client):
    assert register(client, "a@b.co", "x" * 129, verify_and_login=False).status_code == 400


def test_duplicate_email_is_enumeration_safe(client, make_client, email_backend):
    first = register(client, "bob@example.com", verify_and_login=True)
    assert first.status_code == 202

    # Second registration returns the exact same generic 202 response (no 409 enumeration leak).
    second = register(make_client(), "BOB@example.com", verify_and_login=False)
    assert second.status_code == 202
    assert second.get_json() == first.get_json()

    # Still only one user in the database.
    users = db.session.execute(db.select(User)).scalars().all()
    assert len(users) == 1


def test_unverified_user_cannot_login_until_verified(client, email_backend):
    register(client, "eve@example.com", "Tr0ub4dor&Horse!", verify_and_login=False)

    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "eve@example.com", "password": "Tr0ub4dor&Horse!"},
    )
    assert blocked.status_code == 403
    assert blocked.get_json()["error"]["reason"] == "email_not_verified"
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/captures").status_code == 401

    raw_token = extract_verification_token(email_backend.sent[-1].text_body)
    verified = client.post("/api/v1/auth/verify-email", json={"token": raw_token})
    assert verified.status_code == 200
    assert verified.get_json()["user"]["email_verified"] is True

    ok = client.post(
        "/api/v1/auth/login",
        json={"email": "eve@example.com", "password": "Tr0ub4dor&Horse!"},
    )
    assert ok.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200


def test_verification_token_invalid_expired_and_reused(client, email_backend):
    # Invalid token
    bad = client.post("/api/v1/auth/verify-email", json={"token": "not-a-real-token"})
    assert bad.status_code == 400
    assert bad.get_json()["error"]["reason"] == "invalid"

    # Empty token
    empty = client.post("/api/v1/auth/verify-email", json={"token": ""})
    assert empty.status_code == 400
    assert empty.get_json()["error"]["reason"] == "invalid"

    # Expired token
    register(client, "exp@example.com", "Tr0ub4dor&Horse!", verify_and_login=False)
    exp_token = extract_verification_token(email_backend.sent[-1].text_body)
    record = db.session.execute(
        db.select(EmailVerificationToken).filter_by(token_hash=hash_verification_token(exp_token))
    ).scalar_one()
    record.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.session.commit()

    expired = client.post("/api/v1/auth/verify-email", json={"token": exp_token})
    assert expired.status_code == 400
    assert expired.get_json()["error"]["reason"] == "expired"

    # Resend generates a fresh valid token; verifying twice rejects reuse.
    resend = client.post("/api/v1/auth/resend-verification", json={"email": "exp@example.com"})
    assert resend.status_code == 202
    fresh_token = extract_verification_token(email_backend.sent[-1].text_body)
    assert fresh_token != exp_token

    ok = client.post("/api/v1/auth/verify-email", json={"token": fresh_token})
    assert ok.status_code == 200

    reused = client.post("/api/v1/auth/verify-email", json={"token": fresh_token})
    assert reused.status_code == 400
    assert reused.get_json()["error"]["reason"] == "used"


def test_resend_verification_revokes_previous_token_and_is_enumeration_safe(client, email_backend):
    unknown_resp = client.post("/api/v1/auth/resend-verification", json={"email": "nobody@example.com"})
    assert unknown_resp.status_code == 202
    assert len(email_backend.sent) == 0

    register(client, "resend@example.com", "Tr0ub4dor&Horse!", verify_and_login=False)
    first_token = extract_verification_token(email_backend.sent[-1].text_body)

    known_resp = client.post("/api/v1/auth/resend-verification", json={"email": "resend@example.com"})
    assert known_resp.status_code == 202
    assert known_resp.get_json() == unknown_resp.get_json()

    second_token = extract_verification_token(email_backend.sent[-1].text_body)
    assert second_token != first_token

    # Old token is revoked and can no longer be used.
    old_attempt = client.post("/api/v1/auth/verify-email", json={"token": first_token})
    assert old_attempt.status_code == 400
    assert old_attempt.get_json()["error"]["reason"] == "invalid"

    # New token succeeds.
    assert client.post("/api/v1/auth/verify-email", json={"token": second_token}).status_code == 200


def test_email_delivery_failure_rolls_back_registration(app, client):
    class FailingBackend:
        def send(self, _message):
            raise EmailDeliveryError("SMTP down")

    app.extensions["email_backend"] = FailingBackend()
    resp = register(client, "fail@example.com", "Tr0ub4dor&Horse!", verify_and_login=False)
    assert resp.status_code == 503
    assert resp.get_json()["error"]["reason"] == "email_delivery_failed"
    assert db.session.execute(db.select(User).filter_by(email="fail@example.com")).first() is None


def test_legacy_unverified_user_can_still_login(client):
    from werkzeug.security import generate_password_hash

    legacy = User(
        email="legacy@example.com",
        password_hash=generate_password_hash("Tr0ub4dor&Horse!"),
        email_verified=False,
        verification_required=False,
    )
    db.session.add(legacy)
    db.session.commit()

    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "legacy@example.com", "password": "Tr0ub4dor&Horse!"},
    )
    assert resp.status_code == 200
    user = resp.get_json()["user"]
    assert user["email_verified"] is False
    assert user["verification_required"] is False


def test_rate_limiting_register_and_resend(app, client):
    app.config["RATE_LIMIT_ENABLED"] = True
    app.config["REGISTER_RATE_LIMIT_IP"] = 2
    app.config["REGISTER_RATE_LIMIT_EMAIL"] = 2
    app.config["RESEND_RATE_LIMIT_IP"] = 1
    rate_limiter.reset()

    assert register(client, "r1@example.com", verify_and_login=False).status_code == 202
    assert register(client, "r2@example.com", verify_and_login=False).status_code == 202
    blocked = register(client, "r3@example.com", verify_and_login=False)
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers

    assert client.post("/api/v1/auth/resend-verification", json={"email": "r1@example.com"}).status_code == 202
    resend_blocked = client.post("/api/v1/auth/resend-verification", json={"email": "r1@example.com"})
    assert resend_blocked.status_code == 429
    assert "Retry-After" in resend_blocked.headers


def test_login_logout_cycle(client, make_client):
    register(make_client(), "carol@example.com", "Tr0ub4dor&Horse!")

    bad = client.post("/api/v1/auth/login", json={"email": "carol@example.com", "password": "wrong-password"})
    assert bad.status_code == 401

    ok = client.post("/api/v1/auth/login", json={"email": "carol@example.com", "password": "Tr0ub4dor&Horse!"})
    assert ok.status_code == 200
    assert client.get("/api/v1/auth/me").get_json()["user"]["email"] == "carol@example.com"

    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_login_unknown_user_gives_same_error_as_wrong_password(client, auth_client, make_client):
    other = make_client()
    unknown = other.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "whatever-123"})
    wrong = other.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": "whatever-123"})

    assert unknown.status_code == wrong.status_code == 401
    assert unknown.get_json() == wrong.get_json()


def test_protected_api_routes_require_login(client):
    for method, path in [
        ("get", "/api/v1/auth/me"),
        ("get", "/api/v1/captures"),
        ("post", "/api/v1/captures"),
        ("get", "/api/v1/captures/00000000-0000-0000-0000-000000000000"),
        ("delete", "/api/v1/captures/00000000-0000-0000-0000-000000000000"),
        ("post", "/api/v1/captures/00000000-0000-0000-0000-000000000000/analyze"),
    ]:
        response = getattr(client, method)(path)
        assert response.status_code == 401, path
        assert response.get_json()["error"]["code"] == 401


def test_csrf_enforced_when_enabled(app, make_client):
    app.config["WTF_CSRF_ENABLED"] = True
    client = make_client()
    payload = {"email": "dave@example.com", "password": "Tr0ub4dor&Horse!"}

    assert client.post("/api/v1/auth/register", json=payload).status_code == 400

    token = client.get("/api/v1/auth/csrf").get_json()["csrf_token"]
    ok = client.post("/api/v1/auth/register", json=payload, headers={"X-CSRFToken": token})
    assert ok.status_code == 202
