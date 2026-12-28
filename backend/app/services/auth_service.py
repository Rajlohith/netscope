"""User registration and authentication."""

from __future__ import annotations

import hashlib
import uuid

from flask import current_app
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.orm import User
from app.services.email_validation import (
    DnsQueryFn,
    EmailValidationResult,
    TypoSuggestion,
    normalize_email,
    validate_email,
)
from app.services.password_validation import (
    MAX_PASSWORD_LENGTH,
    load_offline_blocklist,
    validate_password_policy,
)

DEFAULT_PASSWORD_HASH_METHOD = "scrypt:32768:8:1"
_dummy_hash: str | None = None


class ValidationError(Exception):
    def __init__(self, errors: dict[str, str], *, code: str = "validation_failed"):
        super().__init__("; ".join(errors.values()))
        self.errors = errors
        self.code = code


class EmailTypoError(Exception):
    def __init__(self, suggestion: TypoSuggestion):
        super().__init__(f"Did you mean {suggestion.suggested_email}?")
        self.suggestion = suggestion


class DnsTemporaryFailureError(Exception):
    def __init__(self, message: str):
        super().__init__(message)


class DuplicateUserError(Exception):
    pass


def hash_rate_limit_key(value: str) -> str:
    """Return a SHA-256 hex digest so emails are not stored raw in rate-limit keys."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _password_hash_method() -> str:
    try:
        method = current_app.config.get("PASSWORD_HASH_METHOD")
    except RuntimeError:
        return DEFAULT_PASSWORD_HASH_METHOD
    return str(method) if method else DEFAULT_PASSWORD_HASH_METHOD


def hash_password(password: str) -> str:
    """Hash a plaintext password using the configured modern Werkzeug KDF."""
    return generate_password_hash(password, method=_password_hash_method())


def needs_password_rehash(stored_hash: str) -> bool:
    """Return True if *stored_hash* uses a weaker/older method than currently configured."""
    target_method = _password_hash_method()
    return not stored_hash.startswith(f"{target_method}$")


def _extra_blocklist() -> frozenset[str]:
    try:
        path = current_app.config.get("PASSWORD_BLOCKLIST_FILE")
    except RuntimeError:
        return frozenset()
    return load_offline_blocklist(path)


def _dns_settings() -> tuple[bool, float]:
    try:
        enabled = bool(current_app.config.get("DNS_CHECK_ENABLED", False))
        timeout = float(current_app.config.get("DNS_CHECK_TIMEOUT_SECONDS", 3.0))
        return enabled, timeout
    except RuntimeError:
        return False, 3.0


def validate_password(
    password: str | None,
    *,
    email: str | None = None,
    confirm_password: str | None = None,
    require_confirm: bool = False,
) -> tuple[str | None, str | None]:
    return validate_password_policy(
        password,
        email=email,
        confirm_password=confirm_password,
        require_confirm=require_confirm,
        extra_blocklist=_extra_blocklist(),
    )


def validate_registration(
    email: str | None,
    password: str | None,
    *,
    password_confirm: str | None = None,
    confirm_provided: bool = False,
    allow_typo: bool = False,
    check_dns: bool | None = None,
    dns_query_fn: DnsQueryFn | None = None,
) -> EmailValidationResult:
    """Validate email and password for registration.

    Raises ``ValidationError``, ``EmailTypoError``, or ``DnsTemporaryFailureError`` on failure.
    Returns the ``EmailValidationResult`` when everything passes.
    """
    errors: dict[str, str] = {}

    cfg_dns_enabled, dns_timeout = _dns_settings()
    run_dns = cfg_dns_enabled if check_dns is None else check_dns

    # Validate email without DNS first so syntax / disposable / typo errors report alongside
    # password errors cleanly without wasting DNS queries.
    email_result = validate_email(email, check_dns=False, allow_typo=allow_typo)
    pw_error, confirm_error = validate_password(
        password,
        email=email_result.normalized or email,
        confirm_password=password_confirm,
        require_confirm=confirm_provided,
    )
    if pw_error:
        errors["password"] = pw_error
    if confirm_error:
        errors["password_confirm"] = confirm_error

    if not email_result.valid_syntax or email_result.is_disposable:
        errors["email"] = email_result.error or "Enter a valid email address."
        raise ValidationError(errors, code=email_result.error_code or "validation_failed")

    if email_result.error_code == "typo_suggestion" and email_result.typo_suggestion is not None:
        if errors:
            errors["email"] = email_result.error or "Check your email address for typos."
            raise ValidationError(errors, code="validation_failed")
        raise EmailTypoError(email_result.typo_suggestion)

    if errors:
        raise ValidationError(errors)

    if run_dns:
        dns_checked = validate_email(
            email_result.normalized,
            check_dns=True,
            dns_timeout=dns_timeout,
            dns_query_fn=dns_query_fn,
            allow_typo=True,
        )
        if dns_checked.error_code == "dns_temporary_failure":
            raise DnsTemporaryFailureError(
                dns_checked.error
                or "Unable to verify email domain right now due to a temporary DNS issue. Please try again."
            )
        if dns_checked.error_code == "invalid_domain":
            raise ValidationError(
                {"email": dns_checked.error or "Enter an email address with a valid mail domain."},
                code="invalid_domain",
            )
        return dns_checked

    return email_result


def register_user(
    email: str | None,
    password: str | None,
    *,
    password_confirm: str | None = None,
    confirm_provided: bool = False,
    accept_email_typo: bool = False,
    check_dns: bool | None = None,
    dns_query_fn: DnsQueryFn | None = None,
) -> User:
    """Validate and immediately create a new user account."""
    validation = validate_registration(
        email,
        password,
        password_confirm=password_confirm,
        confirm_provided=confirm_provided,
        allow_typo=accept_email_typo,
        check_dns=check_dns,
        dns_query_fn=dns_query_fn,
    )
    normalized = validation.normalized

    if db.session.execute(db.select(User.id).filter_by(email=normalized)).first():
        raise DuplicateUserError(normalized)

    user = User(email=normalized, password_hash=hash_password(password))
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError as exc:  # concurrent registration of the same email
        db.session.rollback()
        raise DuplicateUserError(normalized) from exc
    return user


def authenticate(email: str | None, password: str | None) -> User | None:
    """Authenticate email/password credentials (timing-equalized)."""
    user = db.session.execute(
        db.select(User).filter_by(email=normalize_email(email))
    ).scalar_one_or_none()
    candidate = password if isinstance(password, str) else ""
    if user is None:
        # Spend comparable time so response timing does not reveal valid emails.
        global _dummy_hash
        if _dummy_hash is None:
            _dummy_hash = hash_password("netscope-dummy-timing-guard")
        check_password_hash(_dummy_hash, candidate[:MAX_PASSWORD_LENGTH])
        return None
    if not check_password_hash(user.password_hash, candidate[:MAX_PASSWORD_LENGTH]):
        return None
    # Safely upgrade legacy hashes (e.g. older pbkdf2 or weaker scrypt parameters) on login.
    if needs_password_rehash(user.password_hash):
        user.password_hash = hash_password(candidate)
        db.session.commit()
    return user


def load_user(user_id: str) -> User | None:
    try:
        return db.session.get(User, uuid.UUID(user_id))
    except (ValueError, TypeError):
        return None
