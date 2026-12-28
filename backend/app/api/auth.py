from flask import Blueprint, current_app, jsonify, request, session
from flask_login import current_user, login_required, login_user, logout_user
from flask_wtf.csrf import generate_csrf

from app.api import api_error
from app.services import auth_service
from app.services.auth_service import (
    DnsTemporaryFailureError,
    EmailNotVerifiedError,
    EmailTypoError,
    ValidationError,
    VerificationTokenError,
)
from app.services.email_service import EmailDeliveryError
from app.services.email_validation import normalize_email, validate_email
from app.services.rate_limiter import rate_limiter

bp = Blueprint("api_auth", __name__)


def _json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _client_ip() -> str:
    return request.remote_addr or "unknown"


def _rate_limit_response(retry_after: int):
    response, status = api_error(
        429,
        "Too many attempts. Please wait a moment and try again.",
        reason="rate_limited",
        retry_after=retry_after,
    )
    response.headers["Retry-After"] = str(retry_after)
    return response, status


def _check_rate_limit(scope: str, *, email: str | None = None, limit_ip: int, limit_email: int = 0, window: int):
    if not current_app.config.get("RATE_LIMIT_ENABLED", True):
        return None
    ip_res = rate_limiter.check(f"{scope}:ip:{_client_ip()}", limit=limit_ip, window_seconds=window)
    if not ip_res.allowed:
        return _rate_limit_response(ip_res.retry_after_seconds)
    if email and limit_email > 0:
        norm = normalize_email(email)
        if norm:
            em_res = rate_limiter.check(
                f"{scope}:email:{auth_service.hash_verification_token(norm)}",
                limit=limit_email,
                window_seconds=window,
            )
            if not em_res.allowed:
                return _rate_limit_response(em_res.retry_after_seconds)
    return None


@bp.get("/csrf")
def csrf_token():
    """Token that session-authenticated clients send as the X-CSRFToken header."""
    return jsonify({"csrf_token": generate_csrf()})


@bp.post("/validate-email")
def validate_email_endpoint():
    """Lightweight syntax, disposable-domain, and typo check (no blocking DNS lookup)."""
    limited = _check_rate_limit(
        "validate_email",
        limit_ip=int(current_app.config.get("VALIDATE_EMAIL_RATE_LIMIT_IP", 60)),
        window=int(current_app.config.get("VALIDATE_EMAIL_RATE_WINDOW_SECONDS", 60)),
    )
    if limited is not None:
        return limited

    data = _json_body()
    raw_email = data.get("email")
    result = validate_email(raw_email, check_dns=False, allow_typo=False)
    payload = {
        "normalized_email": result.normalized,
        "valid_syntax": result.valid_syntax,
        "is_disposable": result.is_disposable,
        "domain_category": result.domain_category,
        "error": result.error if result.error_code != "typo_suggestion" else None,
        "error_code": result.error_code if result.error_code != "typo_suggestion" else None,
        "suggestion": result.typo_suggestion.to_dict() if result.typo_suggestion else None,
    }
    return jsonify(payload), 200


@bp.post("/register")
def register():
    data = _json_body()
    email = data.get("email")
    password = data.get("password")
    confirm_provided = "password_confirm" in data or "confirm_password" in data
    password_confirm = data.get("password_confirm") if "password_confirm" in data else data.get("confirm_password")
    accept_typo = bool(data.get("accept_email_typo", False))

    limited = _check_rate_limit(
        "register",
        email=email if isinstance(email, str) else None,
        limit_ip=int(current_app.config.get("REGISTER_RATE_LIMIT_IP", 10)),
        limit_email=int(current_app.config.get("REGISTER_RATE_LIMIT_EMAIL", 5)),
        window=int(current_app.config.get("REGISTER_RATE_WINDOW_SECONDS", 900)),
    )
    if limited is not None:
        return limited

    try:
        result = auth_service.register_user(
            email,
            password,
            password_confirm=password_confirm,
            confirm_provided=confirm_provided,
            accept_email_typo=accept_typo,
        )
    except ValidationError as exc:
        return api_error(400, "Validation failed.", errors=exc.errors, reason=exc.code)
    except EmailTypoError as exc:
        return api_error(
            422,
            str(exc),
            reason="typo_suggestion",
            suggestion=exc.suggestion.to_dict(),
        )
    except DnsTemporaryFailureError as exc:
        return api_error(503, str(exc), reason="dns_temporary_failure")
    except EmailDeliveryError:
        return api_error(
            503,
            "Unable to send the verification email right now. Please try again shortly.",
            reason="email_delivery_failed",
        )

    # Never log in unverified accounts; return a generic 202 response to prevent enumeration.
    return jsonify({
        "status": "verification_required",
        "verification_required": True,
        "email": result.normalized_email,
        "message": result.message,
    }), 202


@bp.post("/verify-email")
def verify_email():
    data = _json_body()
    token = data.get("token")
    try:
        user = auth_service.verify_email_token(token)
    except VerificationTokenError as exc:
        return api_error(400, str(exc), reason=exc.status)
    return jsonify({
        "status": "verified",
        "message": "Your email address has been verified. You can now sign in.",
        "user": user.to_dict(),
    }), 200


@bp.post("/resend-verification")
def resend_verification():
    data = _json_body()
    email = data.get("email")

    limited = _check_rate_limit(
        "resend_verification",
        email=email if isinstance(email, str) else None,
        limit_ip=int(current_app.config.get("RESEND_RATE_LIMIT_IP", 10)),
        limit_email=int(current_app.config.get("RESEND_RATE_LIMIT_EMAIL", 3)),
        window=int(current_app.config.get("RESEND_RATE_WINDOW_SECONDS", 900)),
    )
    if limited is not None:
        return limited

    try:
        message = auth_service.resend_verification_email(email)
    except ValidationError as exc:
        return api_error(400, "Validation failed.", errors=exc.errors, reason=exc.code)
    except EmailDeliveryError:
        return api_error(
            503,
            "Unable to send the verification email right now. Please try again shortly.",
            reason="email_delivery_failed",
        )

    return jsonify({"status": "sent", "message": message}), 202


@bp.post("/login")
def login():
    data = _json_body()
    email = data.get("email")
    password = data.get("password")

    # Sliding-window rate limiting prevents brute-force attacks without permanently
    # locking out legitimate accounts (no DoS lockout vector).
    limited = _check_rate_limit(
        "login",
        email=email if isinstance(email, str) else None,
        limit_ip=int(current_app.config.get("LOGIN_RATE_LIMIT_IP", 20)),
        limit_email=int(current_app.config.get("LOGIN_RATE_LIMIT_EMAIL", 8)),
        window=int(current_app.config.get("LOGIN_RATE_WINDOW_SECONDS", 900)),
    )
    if limited is not None:
        return limited

    try:
        user = auth_service.authenticate(email, password)
    except EmailNotVerifiedError as exc:
        return api_error(
            403,
            str(exc),
            reason="email_not_verified",
            email=exc.email,
        )
    if user is None:
        return api_error(401, "Invalid email or password.")
    session.clear()  # drop any pre-login session state
    login_user(user)
    return jsonify({"user": user.to_dict()})


@bp.post("/logout")
def logout():
    logout_user()
    session.clear()
    return jsonify({"status": "logged_out"})


@bp.get("/me")
@login_required
def me():
    return jsonify({"user": current_user.to_dict()})
