import pytest
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.orm import User
from app.services.password_validation import (
    assess_password_strength,
    contains_email_portion,
    is_common_password,
    load_offline_blocklist,
    validate_password_policy,
)
from app.services.rate_limiter import rate_limiter
from tests.conftest import register


def test_valid_exactly_eight_character_password_accepted():
    pw_err, confirm_err = validate_password_policy(
        "Zx9!mQ2#",
        email="alice@example.com",
        confirm_password="Zx9!mQ2#",
        require_confirm=True,
    )
    assert pw_err is None
    assert confirm_err is None


@pytest.mark.parametrize(
    "bad_password,expected_fragment",
    [
        ("", "required"),
        ("Ab1!xyz", "at least 8"),
        ("A" + "b" * 125 + "1!z", "at most 128"),
        ("lowercase1!x", "uppercase"),
        ("UPPERCASE1!X", "lowercase"),
        ("NoDigitsHere!", "number"),
        ("NoSpecial123", "special"),
        (" Leading1!Valid", "spaces"),
        ("Trailing1!Valid ", "spaces"),
        ("  Both1!Valid  ", "spaces"),
    ],
)
def test_password_policy_rejects_invalid_passwords(bad_password, expected_fragment):
    pw_err, _ = validate_password_policy(bad_password, email="alice@example.com")
    assert pw_err is not None
    assert expected_fragment in pw_err.lower()


@pytest.mark.parametrize(
    "common",
    [
        "password",
        "password123",
        "123456",
        "12345678",
        "qwerty123",
        "admin123",
        "letmein",
        "welcome123",
        "iloveyou",
        "abc123",
        "Password1!",
        "P@ssw0rd1!",
        "Admin@123",
        "Welcome123!",
    ],
)
def test_common_and_compromised_passwords_rejected(common):
    assert is_common_password(common) is True


def test_offline_blocklist_file_support(tmp_path):
    blocklist_file = tmp_path / "pwned.txt"
    blocklist_file.write_text("# comment\nCustomLeaked99!\nAnotherWeak#1\n", encoding="utf-8")
    extra = load_offline_blocklist(str(blocklist_file))
    assert "customleaked99!" in extra
    pw_err, _ = validate_password_policy("CustomLeaked99!", extra_blocklist=extra)
    assert pw_err is not None
    assert "common" in pw_err.lower() or "breach" in pw_err.lower()


@pytest.mark.parametrize(
    "password,email",
    [
        ("Alice@2026!Strong", "alice@example.com"),
        ("MyPass1_alice@example.com!", "alice@example.com"),
        ("Secure!Rvce.edu.in1", "student@rvce.edu.in"),
        ("John#Strong99!", "john.doe@company.org"),
    ],
)
def test_email_derived_passwords_rejected(password, email):
    assert contains_email_portion(password, email) is True
    pw_err, _ = validate_password_policy(password, email=email)
    assert pw_err is not None
    assert "email" in pw_err.lower()


def test_password_confirmation_mismatch_rejected_on_api(client):
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": "confirm@example.com",
            "password": "Tr0ub4dor&Horse!",
            "password_confirm": "Different&Horse!1",
        },
    )
    assert resp.status_code == 400
    assert "password_confirm" in resp.get_json()["error"]["errors"]


def test_password_strength_levels_weak_fair_good_strong():
    # Fails rules -> Weak
    assert assess_password_strength("").label == "Weak"
    assert assess_password_strength("short").label == "Weak"
    assert assess_password_strength("Password1!").label == "Weak"

    # Meets mandatory 8-char complexity ONLY -> Fair (NOT Strong!)
    fair = assess_password_strength("Zx9!mQ2#")
    assert fair.label == "Fair"
    assert fair.score == 2
    assert all(r.met for r in fair.requirements)

    # 12–13 chars with good variety -> Good
    good = assess_password_strength("M7!pQ9#rL2@k")
    assert good.label == "Good"
    assert good.score == 3

    # 16+ chars with high diversity and no patterns -> Strong
    strong = assess_password_strength("T9$mK2!vP7#xL4@qR8")
    assert strong.label == "Strong"
    assert strong.score == 4
    assert strong.suggestions == []


def test_legacy_pbkdf2_hash_verifies_and_upgrades_on_login(client):
    legacy_hash = generate_password_hash("LegacyPass!99", method="pbkdf2:sha256:600000")
    assert legacy_hash.startswith("pbkdf2:")

    user = User(
        email="legacyhash@example.com",
        password_hash=legacy_hash,
        email_verified=True,
        verification_required=True,
    )
    db.session.add(user)
    db.session.commit()

    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "legacyhash@example.com", "password": "LegacyPass!99"},
    )
    assert resp.status_code == 200

    db.session.refresh(user)
    assert user.password_hash.startswith("scrypt:32768:8:1$")


def test_login_rate_limiting_without_permanent_lockout(app, client):
    app.config["RATE_LIMIT_ENABLED"] = True
    app.config["LOGIN_RATE_LIMIT_IP"] = 10
    app.config["LOGIN_RATE_LIMIT_EMAIL"] = 3
    app.config["LOGIN_RATE_WINDOW_SECONDS"] = 900
    rate_limiter.reset()

    register(client, "bruteforce@example.com", "Tr0ub4dor&Horse!")
    client.post("/api/v1/auth/logout")
    rate_limiter.reset()

    for _ in range(3):
        r = client.post(
            "/api/v1/auth/login",
            json={"email": "bruteforce@example.com", "password": "WrongPassword!9"},
        )
        assert r.status_code == 401

    limited = client.post(
        "/api/v1/auth/login",
        json={"email": "bruteforce@example.com", "password": "Tr0ub4dor&Horse!"},
    )
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
