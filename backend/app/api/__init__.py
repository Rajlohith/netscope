"""REST API blueprints, all mounted under /api/v1."""

from flask import Flask, jsonify

API_PREFIX = "/api/v1"
EXPECTED_USER_HEADER = "X-Expected-User"
AUTH_MODE_HEADER = "X-Auth-Mode"
CSRF_HEADER = "X-CSRFToken"
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_EXPECTED_USER_EXEMPT_PATHS = frozenset({
    f"{API_PREFIX}/auth/login",
    f"{API_PREFIX}/auth/register",
    f"{API_PREFIX}/auth/logout",
    f"{API_PREFIX}/auth/validate-email",
    f"{API_PREFIX}/auth/me",
    f"{API_PREFIX}/auth/csrf",
})
_TOKEN_LOGIN_EXEMPT_PATHS = frozenset({
    f"{API_PREFIX}/auth/login",
    f"{API_PREFIX}/auth/register",
    f"{API_PREFIX}/auth/validate-email",
})


def api_error(code: int, message: str, name: str | None = None, **extra):
    """Build a response in the shared JSON error envelope."""
    from werkzeug.exceptions import default_exceptions

    if name is None:
        name = default_exceptions[code]().name if code in default_exceptions else "Error"
    body = {"code": code, "name": name, "message": message, **extra}
    return jsonify({"error": body}), code


def register_api(app: Flask) -> None:
    from app.api.advanced import bp as advanced_bp
    from app.api.analysis import bp as analysis_bp
    from app.api.auth import bp as auth_bp
    from app.api.captures import bp as captures_bp
    from app.api.dashboard import bp as dashboard_bp
    from app.api.events import bp as events_bp
    from app.api.health import bp as health_bp
    from app.api.reports import bp as reports_bp
    from app.api.upgrade_requests import bp as upgrade_requests_bp
    from app.extensions import login_manager

    app.register_blueprint(health_bp, url_prefix=API_PREFIX)
    app.register_blueprint(auth_bp, url_prefix=f"{API_PREFIX}/auth")
    app.register_blueprint(captures_bp, url_prefix=f"{API_PREFIX}/captures")
    app.register_blueprint(analysis_bp, url_prefix=f"{API_PREFIX}/captures")
    app.register_blueprint(advanced_bp, url_prefix=f"{API_PREFIX}/captures")
    app.register_blueprint(dashboard_bp, url_prefix=API_PREFIX)
    app.register_blueprint(events_bp, url_prefix=f"{API_PREFIX}/events")
    app.register_blueprint(upgrade_requests_bp, url_prefix=f"{API_PREFIX}/upgrade-requests")
    app.register_blueprint(reports_bp, url_prefix=f"{API_PREFIX}/captures")
    _register_error_handlers(app)

    from urllib.parse import urlencode

    from flask import current_app, g, redirect, request
    from flask_login import AnonymousUserMixin, current_user

    from app.extensions import csrf
    from app.services import session_service

    @app.before_request
    def authenticate_and_protect():
        """Resolve per-tab Bearer auth (precedence over cookies), enforce CSRF, and verify identity."""
        if not request.path.startswith(f"{API_PREFIX}/"):
            return None

        g.netscope_session = None
        g.netscope_auth_mode = "cookie"
        g.netscope_token_auth_failed = False

        # 1. Per-tab Bearer session authentication takes absolute precedence over cookies.
        if "Authorization" in request.headers:
            g.netscope_auth_mode = "token"
            raw_token = session_service.extract_bearer_token(request.headers.get("Authorization"))
            session_row = session_service.resolve_session(raw_token)
            if session_row is not None and session_row.user is not None:
                g.netscope_session = session_row
                g._login_user = session_row.user
            else:
                g.netscope_token_auth_failed = True
                g._login_user = AnonymousUserMixin()
                if request.path not in _TOKEN_LOGIN_EXEMPT_PATHS:
                    return api_error(401, "Authentication required.")

        # 2. Enforce CSRF protection for both auth modes (never disabled).
        if request.method in _STATE_CHANGING_METHODS and current_app.config.get("WTF_CSRF_ENABLED", True):
            if g.netscope_auth_mode == "token" and g.netscope_session is not None:
                provided = request.headers.get(CSRF_HEADER) or request.form.get("csrf_token")
                if not provided or not provided.strip():
                    return api_error(400, "The CSRF token is missing.")
                if not session_service.verify_session_csrf(g.netscope_session, provided):
                    return api_error(400, "The CSRF token does not match.")
            elif g.netscope_auth_mode == "cookie":
                csrf.protect()

        # 3. Defense-in-depth identity check when X-Expected-User is supplied.
        if request.path in _EXPECTED_USER_EXEMPT_PATHS:
            return None
        expected = (request.headers.get(EXPECTED_USER_HEADER) or "").strip()
        if not expected:
            return None
        if not current_user.is_authenticated:
            return None
        if expected != str(current_user.id):
            return api_error(
                409,
                "Your session changed to a different account in another tab. "
                "Please reload this page and try again.",
                reason="session_user_changed",
            )
        return None

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith(API_PREFIX):
            return api_error(401, "Authentication required.")
        # Anything else that needs a login is a page of the single-page app.
        return redirect("/login?" + urlencode({"next": request.path}))

    from app.services.auth_service import load_user

    login_manager.user_loader(load_user)


def _register_error_handlers(app: Flask) -> None:
    from werkzeug.exceptions import HTTPException

    @app.errorhandler(HTTPException)
    def handle_http_error(error: HTTPException):
        # Consistent JSON error envelope for API paths.
        from flask import request

        if request.path.startswith(API_PREFIX):
            return api_error(error.code, error.description, name=error.name)
        return error
