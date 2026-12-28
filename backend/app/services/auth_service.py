"""User registration, email verification, and authentication."""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import current_app
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.orm import EmailVerificationToken, User
from app.services.email_service import (
    EmailDeliveryError,
    build_verification_url,
    send_verification_email,
)
from app.services.email_validation import (
    DnsQueryFn,
    EmailValidationResult,
    TypoSuggestion,
    normalize_email,
    validate_email,
)
from app.services.password_validation import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    load_offline_blocklist,
    validate_password_policy,
)

logger = logging.getLogger(__name__)

DEFAULT_PASSWORD_HASH_METHOD = "scrypt:32768:8:1"
_dummy_hash: str | None = None

GENERIC_REGISTER_MESSAGE = (
    "If this email address is eligible for registration, we have sent a verification link to your inbox."
)
GENERIC_RESEND_MESSAGE = (
    "If an unverified account exists for this email address, a new verification link has been sent."
)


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


class EmailNotVerifiedError(Exception):
    def __init__(self, email: str):
        super().__init__("Please verify your email address before signing in.")
        self.email = email


class VerificationTokenError(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


class DuplicateUserError(Exception):
    pass


@dataclass(frozen=True)
class RegistrationResult:
    user: User | None
    normalized_email: str
    is_new: bool
    message: str = GENERIC_REGISTER_MESSAGE


def hash_verification_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of a raw verification token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:  # SQLite drops tzinfo; timestamps are always stored as UTC
        return value.replace(tzinfo=timezone.utc)
    return value


def _token_ttl_hours() -> int:
    try:
        hours = int(current_app.config.get("VERIFICATION_TOKEN_TTL_HOURS", 24))
    except RuntimeError:
        return 24
    return max(1, hours)


def _dns_settings() -> tuple[bool, float]:
    try:
        enabled = bool(current_app.config.get("DNS_CHECK_ENABLED", False))
        timeout = float(current_app.config.get("DNS_CHECK_TIMEOUT_SECONDS", 3.0))
        return enabled, timeout
    except RuntimeError:
        return False, 3.0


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


def _revoke_active_tokens(user_id: uuid.UUID, now: datetime) -> None:
    db.session.execute(
        db.update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == user_id,
            EmailVerificationToken.used_at.is_(None),
            EmailVerificationToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )


def create_verification_token(user: User, *, ttl_hours: int | None = None) -> tuple[EmailVerificationToken, str]:
    """Revoke any prior active tokens for *user* and persist a new hashed single-use token."""
    now = _utcnow()
    hours = ttl_hours if ttl_hours is not None else _token_ttl_hours()
    _revoke_active_tokens(user.id, now)
    raw_token = secrets.token_urlsafe(32)
    record = EmailVerificationToken(
        user_id=user.id,
        token_hash=hash_verification_token(raw_token),
        created_at=now,
        expires_at=now + timedelta(hours=hours),
    )
    db.session.add(record)
    return record, raw_token


def register_user(
    email: str | None,
    password: str | None,
    *,
    password_confirm: str | None = None,
    confirm_provided: bool = False,
    accept_email_typo: bool = False,
    check_dns: bool | None = None,
    dns_query_fn: DnsQueryFn | None = None,
) -> RegistrationResult:
    """Register a new unverified user and send a verification email.

    Protects against account enumeration by returning the same generic
    ``RegistrationResult`` when an email address is already registered.
    """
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

    existing = db.session.execute(
        db.select(User).filter_by(email=normalized)
    ).scalar_one_or_none()
    if existing is not None:
        # Enumeration protection: return the same response as a new registration.
        # If the existing account is still unverified, issue a fresh verification link silently.
        if existing.verification_required and not existing.email_verified:
            ttl_hours = _token_ttl_hours()
            _, raw_token = create_verification_token(existing, ttl_hours=ttl_hours)
            try:
                url = build_verification_url(raw_token)
                send_verification_email(existing.email, url, expires_in_hours=ttl_hours)
                db.session.commit()
            except EmailDeliveryError:
                db.session.rollback()
                logger.warning("Failed to send verification email during duplicate registration")
        return RegistrationResult(user=None, normalized_email=normalized, is_new=False)

    user = User(
        email=normalized,
        password_hash=hash_password(password),
        email_verified=False,
        email_verified_at=None,
        verification_required=True,
    )
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        return RegistrationResult(user=None, normalized_email=normalized, is_new=False)

    ttl_hours = _token_ttl_hours()
    _, raw_token = create_verification_token(user, ttl_hours=ttl_hours)
    url = build_verification_url(raw_token)

    try:
        send_verification_email(user.email, url, expires_in_hours=ttl_hours)
        db.session.commit()
    except EmailDeliveryError:
        db.session.rollback()
        raise

    return RegistrationResult(user=user, normalized_email=normalized, is_new=True)


def verify_email_token(raw_token: str | None) -> User:
    """Validate and consume a single-use email verification token."""
    if not isinstance(raw_token, str) or not raw_token.strip():
        raise VerificationTokenError("invalid", "This verification link is invalid or incomplete.")

    token_hash = hash_verification_token(raw_token.strip())
    record = db.session.execute(
        db.select(EmailVerificationToken).filter_by(token_hash=token_hash)
    ).scalar_one_or_none()

    if record is None:
        raise VerificationTokenError("invalid", "This verification link is invalid.")

    if record.used_at is not None:
        raise VerificationTokenError("used", "This verification link has already been used.")

    if record.revoked_at is not None:
        raise VerificationTokenError(
            "invalid",
            "This verification link is no longer valid. Please request a new one.",
        )

    now = _utcnow()
    if _as_utc(record.expires_at) <= now:
        raise VerificationTokenError(
            "expired",
            "This verification link has expired. Please request a new verification email.",
        )

    user = db.session.get(User, record.user_id)
    if user is None:
        raise VerificationTokenError("invalid", "This verification link is invalid.")

    record.used_at = now
    user.email_verified = True
    user.email_verified_at = now
    _revoke_active_tokens(user.id, now)
    db.session.commit()
    return user


def resend_verification_email(email: str | None) -> str:
    """Send a fresh verification email if an unverified account exists.

    Always returns the same generic message to prevent account enumeration.
    """
    check = validate_email(email, check_dns=False, allow_typo=True)
    if not check.valid_syntax:
        raise ValidationError({"email": check.error or "Enter a valid email address."})

    user = db.session.execute(
        db.select(User).filter_by(email=check.normalized)
    ).scalar_one_or_none()

    if user is None or user.email_verified:
        return GENERIC_RESEND_MESSAGE

    ttl_hours = _token_ttl_hours()
    _, raw_token = create_verification_token(user, ttl_hours=ttl_hours)
    url = build_verification_url(raw_token)

    try:
        send_verification_email(user.email, url, expires_in_hours=ttl_hours)
        db.session.commit()
    except EmailDeliveryError:
        db.session.rollback()
        raise

    return GENERIC_RESEND_MESSAGE


def authenticate(email: str | None, password: str | None) -> User | None:
    """Authenticate email/password credentials.

    Returns ``None`` on invalid email or password (timing-equalized).
    Raises ``EmailNotVerifiedError`` only after the password matches and the
    account requires email verification.
    """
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
    if not user.can_login:
        raise EmailNotVerifiedError(user.email)
    # Safely upgrade legacy hashes (e.g. older pbkdf2 or weaker scrypt parameters) on login.
    if needs_password_rehash(user.password_hash):
        user.password_hash = hash_password(candidate)
        db.session.commit()
    return user


def load_user(user_id: str) -> User | None:
    try:
        user = db.session.get(User, uuid.UUID(user_id))
    except (ValueError, TypeError):
        return None
    # Unverified users who require verification must never hold an active session.
    if user is not None and not user.can_login:
        return None
    return user
