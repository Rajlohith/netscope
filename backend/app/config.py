"""Environment-based application configuration."""

import json
import os
import tempfile
from pathlib import Path


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc


def _json_env(name: str) -> dict | None:
    raw = os.environ.get(name)
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a JSON object, got {raw!r}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{name} must be a JSON object, got {raw!r}")
    return value


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be positive, got {raw!r}")
    return value


class Config:
    ENV_NAME = "base"
    DEBUG = False
    TESTING = False

    SECRET_KEY = os.environ.get("NETSCOPE_SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "NETSCOPE_DATABASE_URL",
        "postgresql+psycopg://netscope:netscope@localhost:5432/netscope",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Uploaded captures live outside any publicly served directory.
    UPLOAD_FOLDER = os.environ.get(
        "NETSCOPE_UPLOAD_FOLDER",
        str(Path(__file__).resolve().parent.parent / "instance" / "uploads"),
    )
    MAX_UPLOAD_BYTES = _int_env("NETSCOPE_MAX_UPLOAD_BYTES", 200 * 1024 * 1024)
    MAX_CONTENT_LENGTH = MAX_UPLOAD_BYTES
    MAX_PACKETS_PER_CAPTURE = _int_env("NETSCOPE_MAX_PACKETS", 2_000_000)
    PACKET_BATCH_SIZE = _int_env("NETSCOPE_PACKET_BATCH_SIZE", 5000)

    # Phase 4: rule thresholds (JSON object of overrides, see services/analytics/anomalies.py)
    # and how long a DNS query must go unanswered, with the capture still running, before it is
    # reported as an *inferred* timeout.
    ANOMALY_THRESHOLDS = _json_env("NETSCOPE_ANOMALY_THRESHOLDS")
    DNS_TIMEOUT_SECONDS = _float_env("NETSCOPE_DNS_TIMEOUT_SECONDS", 5.0)

    CELERY_BROKER_URL = os.environ.get(
        "NETSCOPE_REDIS_URL", "redis://localhost:6379/0"
    )
    CELERY_RESULT_BACKEND = os.environ.get(
        "NETSCOPE_REDIS_URL", "redis://localhost:6379/0"
    )

    # The production Vue build (`npm --prefix frontend run build`) that Flask serves.
    FRONTEND_DIST_DIR = os.environ.get(
        "NETSCOPE_FRONTEND_DIST",
        str(Path(__file__).resolve().parents[2] / "frontend" / "dist"),
    )

    ALLOWED_CAPTURE_EXTENSIONS = (".pcap", ".pcapng", ".cap")

    # Celery runs in a worker process; set CELERY_ALWAYS_EAGER to run inline.
    CELERY_ALWAYS_EAGER = False

    # CSRF tokens are tied to the session, so they do not expire on their own.
    WTF_CSRF_TIME_LIMIT = None
    # CSRF is enforced explicitly in app.api so per-tab Bearer sessions validate against their
    # own server-side CSRF token while cookie/anonymous requests still run csrf.protect().
    WTF_CSRF_CHECK_DEFAULT = False

    # Server-managed per-tab session lifetimes (stored hashed in PostgreSQL).
    TAB_SESSION_LIFETIME_SECONDS = _int_env("NETSCOPE_SESSION_LIFETIME_SECONDS", 7 * 24 * 3600)
    TAB_SESSION_IDLE_TIMEOUT_SECONDS = _int_env("NETSCOPE_SESSION_IDLE_TIMEOUT_SECONDS", 24 * 3600)

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # Set to "false" only when serving over plain HTTP (the local Minikube demo).
    SESSION_COOKIE_SECURE = os.environ.get("NETSCOPE_COOKIE_SECURE", "true").lower() != "false"

    # Email validation settings (syntax, domain, typo, disposable, optional DNS MX/A/AAAA).
    DNS_CHECK_ENABLED = os.environ.get("NETSCOPE_DNS_CHECK_ENABLED", "true").lower() not in ("false", "0", "no")
    DNS_CHECK_TIMEOUT_SECONDS = _float_env("NETSCOPE_DNS_CHECK_TIMEOUT_SECONDS", 3.0)

    # Rate limits for registration / login / live email validation.
    RATE_LIMIT_ENABLED = os.environ.get("NETSCOPE_RATE_LIMIT_ENABLED", "true").lower() not in ("false", "0", "no")
    REGISTER_RATE_LIMIT_IP = _int_env("NETSCOPE_REGISTER_RATE_LIMIT_IP", 10)
    REGISTER_RATE_LIMIT_EMAIL = _int_env("NETSCOPE_REGISTER_RATE_LIMIT_EMAIL", 5)
    REGISTER_RATE_WINDOW_SECONDS = _int_env("NETSCOPE_REGISTER_RATE_WINDOW_SECONDS", 900)
    LOGIN_RATE_LIMIT_IP = _int_env("NETSCOPE_LOGIN_RATE_LIMIT_IP", 20)
    LOGIN_RATE_LIMIT_EMAIL = _int_env("NETSCOPE_LOGIN_RATE_LIMIT_EMAIL", 8)
    LOGIN_RATE_WINDOW_SECONDS = _int_env("NETSCOPE_LOGIN_RATE_WINDOW_SECONDS", 900)
    VALIDATE_EMAIL_RATE_LIMIT_IP = _int_env("NETSCOPE_VALIDATE_EMAIL_RATE_LIMIT_IP", 60)
    VALIDATE_EMAIL_RATE_WINDOW_SECONDS = _int_env("NETSCOPE_VALIDATE_EMAIL_RATE_WINDOW_SECONDS", 60)

    # Password hashing & optional offline compromised-password blocklist.
    PASSWORD_HASH_METHOD = os.environ.get("NETSCOPE_PASSWORD_HASH_METHOD", "scrypt:32768:8:1")
    PASSWORD_BLOCKLIST_FILE = os.environ.get("NETSCOPE_PASSWORD_BLOCKLIST_FILE") or None

    # Manual Free-to-Pro upgrade request settings (no payment gateway, no secrets).
    EVIDENCE_FOLDER = os.environ.get(
        "NETSCOPE_EVIDENCE_FOLDER",
        str(Path(__file__).resolve().parent.parent / "instance" / "payment_evidence"),
    )
    MAX_PAYMENT_EVIDENCE_BYTES = _int_env("NETSCOPE_MAX_PAYMENT_EVIDENCE_BYTES", 5 * 1024 * 1024)
    ALLOWED_EVIDENCE_EXTENSIONS = (".png", ".jpg", ".jpeg")
    ALLOWED_EVIDENCE_MIME_TYPES = ("image/png", "image/jpeg")
    PRO_UPI_ID = os.environ.get("NETSCOPE_PRO_UPI_ID", "").strip()
    PRO_PRICE_LABEL = os.environ.get("NETSCOPE_PRO_PRICE_LABEL", "").strip()
    PRO_PAYMENT_INSTRUCTIONS = os.environ.get(
        "NETSCOPE_PRO_PAYMENT_INSTRUCTIONS",
        "Complete the transfer using the UPI ID or QR code above, then submit your optional UTR/transaction reference and payment screenshot for manual review.",
    ).strip()
    PRO_PAYMENT_QR_PATH = os.environ.get("NETSCOPE_PRO_PAYMENT_QR_PATH", "").strip() or None
    PRO_PAYMENT_QR_URL = os.environ.get("NETSCOPE_PRO_PAYMENT_QR_URL", "").strip() or None

    # Per-user dedicated Kubernetes worker Pods (disabled outside K8s by default).
    PER_USER_WORKERS_ENABLED = os.environ.get("NETSCOPE_PER_USER_WORKERS_ENABLED", "false").lower() in ("true", "1", "yes")
    USE_USER_QUEUES = os.environ.get("NETSCOPE_USE_USER_QUEUES", "false").lower() in ("true", "1", "yes")
    FALLBACK_SHARED_QUEUE = os.environ.get("NETSCOPE_FALLBACK_SHARED_QUEUE", "celery").strip() or "celery"
    K8S_NAMESPACE = os.environ.get("NETSCOPE_K8S_NAMESPACE", "netscope").strip() or "netscope"
    K8S_API_URL = os.environ.get("NETSCOPE_K8S_API_URL", "").strip() or None
    K8S_API_TIMEOUT_SECONDS = _float_env("NETSCOPE_K8S_API_TIMEOUT_SECONDS", 5.0)
    WORKER_IMAGE = os.environ.get("NETSCOPE_WORKER_IMAGE", "netscope:local").strip() or "netscope:local"
    WORKER_IMAGE_PULL_POLICY = os.environ.get("NETSCOPE_WORKER_IMAGE_PULL_POLICY", "IfNotPresent").strip() or "IfNotPresent"
    WORKER_PVC_NAME = os.environ.get("NETSCOPE_WORKER_PVC_NAME", "uploads-pvc").strip() or "uploads-pvc"
    WORKER_CONFIGMAP_NAME = os.environ.get("NETSCOPE_WORKER_CONFIGMAP_NAME", "netscope-config").strip() or "netscope-config"
    WORKER_SECRET_NAME = os.environ.get("NETSCOPE_WORKER_SECRET_NAME", "netscope-secrets").strip() or "netscope-secrets"
    WORKER_INACTIVITY_TIMEOUT_SECONDS = _int_env("NETSCOPE_WORKER_INACTIVITY_TIMEOUT_SECONDS", 600)
    WORKER_CLEANUP_INTERVAL_SECONDS = _int_env("NETSCOPE_WORKER_CLEANUP_INTERVAL_SECONDS", 60)


class DevelopmentConfig(Config):
    ENV_NAME = "development"
    DEBUG = True
    SECRET_KEY = os.environ.get("NETSCOPE_SECRET_KEY", "dev-only-insecure-key")
    SESSION_COOKIE_SECURE = False


class TestingConfig(Config):
    ENV_NAME = "testing"
    TESTING = True
    SECRET_KEY = "testing-key"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    CELERY_ALWAYS_EAGER = True
    WTF_CSRF_ENABLED = False
    SESSION_COOKIE_SECURE = False
    UPLOAD_FOLDER = os.path.join(tempfile.gettempdir(), "netscope-test-uploads")
    EVIDENCE_FOLDER = os.path.join(tempfile.gettempdir(), "netscope-test-evidence")
    DNS_CHECK_ENABLED = False
    RATE_LIMIT_ENABLED = False


class ProductionConfig(Config):
    ENV_NAME = "production"


CONFIGS = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}


def get_config(name: str | None = None) -> type[Config]:
    name = name or os.environ.get("NETSCOPE_ENV", "development")
    try:
        return CONFIGS[name]
    except KeyError as exc:
        raise RuntimeError(
            f"Unknown NETSCOPE_ENV {name!r}; expected one of {sorted(CONFIGS)}"
        ) from exc
