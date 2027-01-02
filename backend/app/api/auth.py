from flask import Blueprint, current_app, g, jsonify, request, session
from flask_login import current_user, login_required, login_user, logout_user
from flask_wtf.csrf import generate_csrf

from app.api import AUTH_MODE_HEADER, api_error
from app.orm.user import iso_utc
from app.services import activity_service, auth_service, k8s_worker_manager, session_service
from app.services.auth_service import (
    DnsTemporaryFailureError,
    DuplicateUserError,
    EmailTypoError,
    ValidationError,
)
from app.services.email_validation import normalize_email, validate_email
from app.services.rate_limiter import rate_limiter
from app.services.resource_service import get_user_resource_summary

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
                f"{scope}:email:{auth_service.hash_rate_limit_key(norm)}",
                limit=limit_email,
                window_seconds=window,
            )
            if not em_res.allowed:
                return _rate_limit_response(em_res.retry_after_seconds)
    return None


def _is_token_mode_request() -> bool:
    return (request.headers.get(AUTH_MODE_HEADER) or "").strip().lower() == "token"


def _issue_auth_response(user, *, status_code: int = 200):
    """Issue a server-managed per-tab session without overwriting cookies in token mode."""
    token_mode = _is_token_mode_request()
    if not token_mode:
        session.clear()  # drop any pre-login cookie session state (session-fixation protection)
        login_user(user)

    session_row, raw_token = session_service.create_session(
        user,
        user_agent=request.user_agent.string if request.user_agent else None,
    )
    payload = {
        "user": user.to_dict(),
        "session_token": raw_token,
        "csrf_token": session_row.csrf_token,
        "expires_at": iso_utc(session_row.expires_at),
        "auth_mode": "token" if token_mode else "cookie",
    }
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response, status_code


@bp.get("/csrf")
def csrf_token():
    """Token that clients send as the X-CSRFToken header (per-session in token mode)."""
    active_session = getattr(g, "netscope_session", None)
    if active_session is not None:
        response = jsonify({
            "csrf_token": active_session.csrf_token,
            "user_id": str(active_session.user_id),
            "auth_mode": "token",
        })
    else:
        response = jsonify({
            "csrf_token": generate_csrf(),
            "user_id": str(current_user.id) if current_user.is_authenticated else None,
            "auth_mode": "cookie",
        })
    response.headers["Cache-Control"] = "no-store"
    return response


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
        user = auth_service.register_user(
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
    except DuplicateUserError:
        return api_error(409, "An account with this email already exists.")

    activity_service.record_event(
        user.id,
        "auth.register",
        f"Account created (plan: {user.plan.value})",
        level="success",
        details={"plan": user.plan.value},
    )
    k8s_worker_manager.ensure_user_worker(user)
    return _issue_auth_response(user, status_code=201)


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

    user = auth_service.authenticate(email, password)
    if user is None:
        return api_error(401, "Invalid email or password.")
    activity_service.record_event(
        user.id,
        "auth.login",
        f"User logged in (plan: {user.plan.value})",
        level="info",
        details={"plan": user.plan.value},
    )
    k8s_worker_manager.ensure_user_worker(user)
    return _issue_auth_response(user, status_code=200)


@bp.post("/logout")
def logout():
    if getattr(g, "netscope_auth_mode", "cookie") == "token":
        active_session = getattr(g, "netscope_session", None)
        if active_session is not None:
            session_service.revoke_session(active_session)
        return jsonify({"status": "logged_out"})

    logout_user()
    session.clear()
    return jsonify({"status": "logged_out"})


@bp.get("/me")
@login_required
def me():
    resources = get_user_resource_summary(current_user)
    resources["worker"] = k8s_worker_manager.get_worker_status(current_user, refresh=True)
    response = jsonify({
        "user": current_user.to_dict(),
        "resources": resources,
        "auth_mode": getattr(g, "netscope_auth_mode", "cookie"),
    })
    response.headers["Cache-Control"] = "no-store"
    return response
