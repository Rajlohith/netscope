"""NetScope Tkinter Operator Console.

Launch from the repository root:
    uv run python operator_app.py

Local-only desktop tool that runs directly against the existing Flask application
context and reuses existing SQLAlchemy models and services (``upgrade_service``,
``resource_service``, ``capture_storage``, ``evidence_storage``, and
``activity_service``). It introduces no public administrative API endpoints,
user roles, or additional subscription tiers.
"""

from __future__ import annotations

import atexit
import base64
import io
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable
from urllib.parse import quote_plus

from PIL import Image, ImageTk, UnidentifiedImageError

REPO_ROOT = Path(__file__).resolve().parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Remember whether the caller explicitly supplied NETSCOPE_DATABASE_URL before .env is loaded.
_EXPLICIT_DATABASE_URL = os.environ.get("NETSCOPE_DATABASE_URL")

try:
    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env", override=False)
except ImportError:
    pass

_operator_logger = logging.getLogger("netscope.activity")


def _format_dt(value) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.strftime("%Y-%m-%d %H:%M UTC")


def _format_bytes(size: int | None) -> str:
    if size is None:
        return "—"
    if size >= 1024 * 1024 * 1024:
        val = size / (1024 * 1024 * 1024)
        return f"{val:.0f} GB" if val == int(val) else f"{val:.2f} GB"
    if size >= 1024 * 1024:
        val = size / (1024 * 1024)
        return f"{val:.0f} MB" if val == int(val) else f"{val:.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def _format_binary_bytes(size: int | None) -> str:
    if size is None:
        return "—"
    if size >= 1024 * 1024 * 1024:
        val = size / (1024 * 1024 * 1024)
        return f"{val:.0f} GiB" if val == int(val) else f"{val:.2f} GiB"
    if size >= 1024 * 1024:
        val = size / (1024 * 1024)
        return f"{val:.0f} MiB" if val == int(val) else f"{val:.1f} MiB"
    return f"{size} B"


class ActiveJobsError(Exception):
    """Raised when attempting to delete a user with queued or running analyses."""


class UserDeletionCleanupError(Exception):
    """Raised when DB deletion succeeded but some filesystem cleanup failed."""

    def __init__(self, message: str, result: "DeletionResult"):
        super().__init__(message)
        self.result = result


@dataclass(frozen=True)
class RequestSnapshot:
    """Plain detached data passed from the DB layer to the Tkinter UI thread."""

    id: str
    owner_email: str
    current_plan: str
    requested_plan: str
    status: str
    transaction_reference: str | None
    rejection_reason: str | None
    created_at: str
    reviewed_at: str
    has_evidence: bool
    evidence_path: str | None
    evidence_filename: str | None
    evidence_size_bytes: int | None
    evidence_relative_path: str | None = None


@dataclass(frozen=True)
class DashboardStats:
    total_users: int
    free_users: int
    pro_users: int
    pending_requests: int
    approved_requests: int
    rejected_requests: int
    total_storage_bytes: int
    queued_analyses: int
    processing_analyses: int


@dataclass(frozen=True)
class UserSnapshot:
    id: str
    email: str
    plan: str
    created_at: str
    storage_used_bytes: int
    storage_quota_bytes: int
    memory_limit_bytes: int
    cpu_limit: float
    priority: str
    capture_count: int
    active_analyses: int
    queued_analyses: int
    processing_analyses: int
    upgrade_request_count: int
    pending_request_count: int
    activity_event_count: int
    evidence_file_count: int
    worker_pod_name: str = "—"
    worker_status: str = "unavailable"
    worker_cpu: str = "—"
    worker_memory: str = "—"
    worker_last_activity: str = "—"


@dataclass(frozen=True)
class DeletionResult:
    user_id: str
    email: str
    deleted_captures: int
    deleted_upgrade_requests: int
    deleted_activity_events: int
    deleted_capture_files: int
    deleted_evidence_files: int
    cleanup_errors: list[str]


def _safe_db_target(uri: str | None) -> str:
    """Format a database URI for display without ever exposing credentials."""
    if not uri:
        return "unknown"
    try:
        from sqlalchemy.engine import make_url

        url = make_url(uri)
        if url.drivername.startswith("sqlite"):
            return f"sqlite ({url.database or ':memory:'})"
        host = url.host or "localhost"
        port = f":{url.port}" if url.port else ""
        dbname = url.database or ""
        return f"{host}{port}/{dbname}"
    except Exception:
        return "configured database"


def _escape_like(term: str) -> str:
    """Escape SQL LIKE/ILIKE wildcard characters so literals match exactly."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _find_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _should_auto_connect_minikube(explicit_url: str | None, *, use_local: bool) -> bool:
    """Return True unless the caller opted into local mode or a custom non-default DB URL."""
    if use_local:
        return False
    if not explicit_url:
        return True
    try:
        from sqlalchemy.engine import make_url

        url = make_url(explicit_url)
        # Shells that ran `source .env` export localhost:5432/netscope; prefer an active
        # Minikube cluster over that stale default unless --local is passed.
        is_default_local = (
            url.drivername.startswith("postgresql")
            and (url.host in ("localhost", "127.0.0.1", "::1", None))
            and (url.port in (5432, None))
            and (url.database == "netscope")
        )
        return is_default_local
    except Exception:
        return False


class _MinikubePostgresBridge:
    """Ephemeral loopback port-forward to Minikube's svc/postgres (owned by this process only)."""

    def __init__(self, namespace: str = "netscope", service: str = "postgres") -> None:
        self.namespace = namespace
        self.service = service
        self._proc: subprocess.Popen | None = None
        self.local_port: int | None = None
        self.last_error: str | None = None

    def _run_kubectl(self, args: list[str], timeout: float = 8.0) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["kubectl", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def start(self) -> str | None:
        """Start port-forward if Minikube netscope/postgres is active; return DB URI or None."""
        self.last_error = None
        if not shutil.which("kubectl"):
            self.last_error = "kubectl not found on PATH"
            return None
        try:
            ctx = self._run_kubectl(["config", "current-context"])
            if ctx.returncode != 0:
                self.last_error = f"kubectl current-context failed: {ctx.stderr.strip() or 'no context'}"
                return None
            if ctx.stdout.strip() != "minikube":
                self.last_error = f"kubectl context is '{ctx.stdout.strip()}' (expected 'minikube')"
                return None

            svc = self._run_kubectl(["get", "svc", self.service, "-n", self.namespace, "-o", "name"])
            if svc.returncode != 0 or not svc.stdout.strip():
                self.last_error = f"service {self.namespace}/{self.service} not found"
                return None

            sec = self._run_kubectl(
                [
                    "get",
                    "secret",
                    "netscope-secrets",
                    "-n",
                    self.namespace,
                    "-o",
                    "jsonpath={.data.POSTGRES_PASSWORD}",
                ]
            )
            if sec.returncode != 0 or not sec.stdout.strip():
                self.last_error = f"secret {self.namespace}/netscope-secrets missing POSTGRES_PASSWORD"
                return None
            password = base64.b64decode(sec.stdout.strip()).decode("utf-8")
            if not password:
                self.last_error = f"secret {self.namespace}/netscope-secrets has empty POSTGRES_PASSWORD"
                return None
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

        port = _find_free_loopback_port()
        try:
            self._proc = subprocess.Popen(
                [
                    "kubectl",
                    "port-forward",
                    "--address",
                    "127.0.0.1",
                    "-n",
                    self.namespace,
                    f"svc/{self.service}",
                    f"{port}:5432",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            self._proc = None
            self.last_error = f"could not launch kubectl port-forward: {exc}"
            return None

        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                    ready = True
                    break
            except OSError:
                time.sleep(0.15)

        if not ready:
            detail = ""
            if self._proc is not None and self._proc.poll() is not None and self._proc.stderr is not None:
                try:
                    detail = self._proc.stderr.read().decode("utf-8", errors="replace").strip()
                except OSError:
                    detail = ""
            self.last_error = detail or f"timed out waiting for port-forward on 127.0.0.1:{port}"
            self.stop()
            return None

        self.local_port = port
        encoded_pw = quote_plus(password)
        return f"postgresql+psycopg://netscope:{encoded_pw}@127.0.0.1:{port}/netscope"

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        self.local_port = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass


_REL_EVIDENCE_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"\.(png|jpg)$"
)
_REL_CAPTURE_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"\.(pcap|pcapng)$"
)
_CLUSTER_EVIDENCE_MISSING_RC = 44
_CLUSTER_MAX_EVIDENCE_BYTES = 10 * 1024 * 1024  # defensive cap beyond 5 MB upload limit


def _validate_relative_evidence_path(relative_path: str | None) -> str:
    """Strictly validate ``<owner_uuid>/<request_uuid>.<png|jpg>`` to block traversal."""
    if not relative_path or not isinstance(relative_path, str):
        raise ValueError("Payment evidence path is missing or invalid.")
    cleaned = relative_path.strip()
    if not _REL_EVIDENCE_RE.match(cleaned):
        raise ValueError("Payment evidence path has an invalid format.")
    return cleaned


def _validate_relative_capture_path(relative_path: str | None) -> str:
    """Strictly validate ``<owner_uuid>/<capture_uuid>.<pcap|pcapng>``."""
    if not relative_path or not isinstance(relative_path, str):
        raise ValueError("Capture storage path is missing or invalid.")
    cleaned = relative_path.strip()
    if not _REL_CAPTURE_RE.match(cleaned):
        raise ValueError("Capture storage path has an invalid format.")
    return cleaned


def _find_ready_web_pod(namespace: str = "netscope") -> tuple[str | None, str | None]:
    """Return ``(pod_name, error)`` for a Ready, non-terminating ``netscope-web`` Pod."""
    if not shutil.which("kubectl"):
        return None, "kubectl is not available on PATH."
    try:
        proc = subprocess.run(
            ["kubectl", "get", "pods", "-n", namespace, "-l", "app=netscope-web", "-o", "json"],
            capture_output=True,
            text=True,
            timeout=8.0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"Failed to query netscope-web Pods: {exc}"
    if proc.returncode != 0:
        return None, f"kubectl get pods failed: {proc.stderr.strip() or 'unknown error'}"
    try:
        items = json.loads(proc.stdout or "{}").get("items") or []
    except ValueError:
        return None, "Could not parse Kubernetes Pod list JSON."

    candidates: list[str] = []
    for pod in items:
        meta = pod.get("metadata") or {}
        status = pod.get("status") or {}
        if meta.get("deletionTimestamp"):
            continue
        if status.get("phase") != "Running":
            continue
        conditions = status.get("conditions") or []
        ready_cond = any(
            c.get("type") == "Ready" and c.get("status") == "True" for c in conditions
        )
        cstatuses = status.get("containerStatuses") or []
        all_ready = bool(cstatuses) and all(c.get("ready") is True for c in cstatuses)
        name = meta.get("name")
        if ready_cond and all_ready and name:
            candidates.append(str(name))
    if not candidates:
        return None, f"No Ready netscope-web Pod found in namespace '{namespace}'."
    candidates.sort()
    return candidates[0], None


_CLUSTER_READ_EVIDENCE_CODE = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    "payload = json.load(sys.stdin)\n"
    "rel = payload['relative_path']\n"
    "max_bytes = int(payload['max_bytes'])\n"
    "root = Path(os.environ.get('NETSCOPE_EVIDENCE_FOLDER', '/data/payment_evidence')).resolve()\n"
    "target = (root / rel).resolve()\n"
    "if not target.is_relative_to(root) or target.is_symlink():\n"
    "    sys.stderr.write('Invalid evidence path')\n"
    "    sys.exit(2)\n"
    "if not target.is_file():\n"
    "    sys.exit(44)\n"
    "size = target.stat().st_size\n"
    "if size > max_bytes:\n"
    "    sys.stderr.write('Evidence file exceeds read limit')\n"
    "    sys.exit(3)\n"
    "sys.stdout.buffer.write(target.read_bytes())\n"
)

_CLUSTER_DELETE_USER_FILES_CODE = (
    "import json, os, shutil, sys\n"
    "from pathlib import Path\n"
    "payload = json.load(sys.stdin)\n"
    "uid = payload['user_id']\n"
    "cap_rels = payload.get('capture_paths', [])\n"
    "ev_rels = payload.get('evidence_paths', [])\n"
    "upload_root = Path(os.environ.get('NETSCOPE_UPLOAD_FOLDER', '/data/uploads')).resolve()\n"
    "ev_root = Path(os.environ.get('NETSCOPE_EVIDENCE_FOLDER', '/data/payment_evidence')).resolve()\n"
    "out = {'deleted_capture_files': 0, 'deleted_evidence_files': 0, 'errors': []}\n"
    "for rel in cap_rels:\n"
    "    try:\n"
    "        p = (upload_root / rel).resolve()\n"
    "        if not p.is_relative_to(upload_root) or p.parent.name != uid:\n"
    "            out['errors'].append(f'refused capture path: {rel}')\n"
    "        elif p.exists() or p.is_symlink():\n"
    "            p.unlink()\n"
    "            out['deleted_capture_files'] += 1\n"
    "    except OSError as exc:\n"
    "        out['errors'].append(f'capture {rel}: {exc}')\n"
    "for rel in ev_rels:\n"
    "    try:\n"
    "        p = (ev_root / rel).resolve()\n"
    "        if not p.is_relative_to(ev_root) or p.parent.name != uid:\n"
    "            out['errors'].append(f'refused evidence path: {rel}')\n"
    "        elif p.exists() or p.is_symlink():\n"
    "            p.unlink()\n"
    "            out['deleted_evidence_files'] += 1\n"
    "    except OSError as exc:\n"
    "        out['errors'].append(f'evidence {rel}: {exc}')\n"
    "for root in (upload_root, ev_root):\n"
    "    try:\n"
    "        udir = (root / uid).resolve()\n"
    "        if udir.exists() and udir.parent == root and udir.name == uid:\n"
    "            shutil.rmtree(udir)\n"
    "    except OSError as exc:\n"
    "        out['errors'].append(f'dir {uid}: {exc}')\n"
    "print(json.dumps(out))\n"
)


def _fetch_cluster_evidence_bytes(
    relative_path: str | None, *, namespace: str = "netscope"
) -> tuple[bytes | None, str | None]:
    """Read validated payment evidence bytes from a Ready ``netscope-web`` Pod."""
    try:
        rel = _validate_relative_evidence_path(relative_path)
    except ValueError as exc:
        return None, str(exc)

    pod_name, err = _find_ready_web_pod(namespace=namespace)
    if err or not pod_name:
        return None, err or "No Ready netscope-web Pod available."

    payload = json.dumps({"relative_path": rel, "max_bytes": _CLUSTER_MAX_EVIDENCE_BYTES}).encode("utf-8")
    try:
        proc = subprocess.run(
            [
                "kubectl",
                "exec",
                "-i",
                "-n",
                namespace,
                pod_name,
                "-c",
                "web",
                "--",
                "python",
                "-c",
                _CLUSTER_READ_EVIDENCE_CODE,
            ],
            input=payload,
            capture_output=True,
            timeout=15.0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"Failed to retrieve evidence from cluster: {exc}"

    if proc.returncode == _CLUSTER_EVIDENCE_MISSING_RC:
        return None, "Evidence file is missing in cluster persistent storage."
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        return None, f"Failed to retrieve evidence from Pod '{pod_name}': {detail or 'command failed'}"
    if not proc.stdout:
        return None, "Retrieved evidence file is empty."
    return proc.stdout, None


def _delete_cluster_user_files(
    user_id: str,
    capture_rel_paths: list[str],
    evidence_rel_paths: list[str],
    *,
    namespace: str = "netscope",
) -> tuple[int, int, list[str]]:
    """Safely delete validated user-owned files from cluster persistent volumes."""
    import uuid

    uid = str(uuid.UUID(str(user_id)))
    validated_caps = [_validate_relative_capture_path(p) for p in capture_rel_paths if p]
    validated_evs = [_validate_relative_evidence_path(p) for p in evidence_rel_paths if p]

    pod_name, err = _find_ready_web_pod(namespace=namespace)
    if err or not pod_name:
        return 0, 0, [f"Cluster file cleanup could not run: {err or 'no Ready netscope-web Pod'}"]

    payload = json.dumps(
        {
            "user_id": uid,
            "capture_paths": validated_caps,
            "evidence_paths": validated_evs,
        }
    ).encode("utf-8")
    try:
        proc = subprocess.run(
            [
                "kubectl",
                "exec",
                "-i",
                "-n",
                namespace,
                pod_name,
                "-c",
                "web",
                "--",
                "python",
                "-c",
                _CLUSTER_DELETE_USER_FILES_CODE,
            ],
            input=payload,
            capture_output=True,
            timeout=20.0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 0, 0, [f"Cluster file cleanup failed: {exc}"]

    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        return 0, 0, [f"Cluster file cleanup failed in Pod '{pod_name}': {detail or 'command failed'}"]

    try:
        res = json.loads(proc.stdout.decode("utf-8"))
        return (
            int(res.get("deleted_capture_files", 0)),
            int(res.get("deleted_evidence_files", 0)),
            list(res.get("errors", [])),
        )
    except (ValueError, UnicodeDecodeError) as exc:
        return 0, 0, [f"Cluster file cleanup returned invalid output: {exc}"]


class OperatorBackend:
    """Thin adapter around the existing Flask app context, models, and services."""

    def __init__(self, flask_app=None, *, source_label: str = "") -> None:
        if flask_app is None:
            from app import create_app

            flask_app = create_app()
        self.app = flask_app
        self._source_label = source_label

    @property
    def is_minikube(self) -> bool:
        return self._source_label == "minikube"

    @property
    def db_target(self) -> str:
        target = _safe_db_target(self.app.config.get("SQLALCHEMY_DATABASE_URI"))
        return f"{self._source_label} · {target}" if self._source_label else target

    def load_evidence_for_request(
        self, snap: RequestSnapshot, *, max_size: tuple[int, int] | None = None
    ) -> tuple[Image.Image | None, str | None]:
        """Load payment evidence either from Minikube persistent storage or local disk."""
        if not snap.has_evidence:
            return None, "No payment screenshot attached."
        if self.is_minikube:
            rel = snap.evidence_relative_path
            raw, err = _fetch_cluster_evidence_bytes(rel)
            if err or raw is None:
                return None, err or "Unable to retrieve payment evidence from cluster."
            return load_evidence_image_bytes(raw, max_size=max_size)
        return load_evidence_image(snap.evidence_path, max_size=max_size)

    def _to_snapshot(self, req) -> RequestSnapshot:
        from app.services import evidence_storage

        owner_email = req.owner.email if req.owner is not None else str(req.owner_id)
        current_plan = req.owner.plan.value if req.owner is not None else "unknown"
        resolved_path: str | None = None
        if req.evidence_path and not self.is_minikube:
            try:
                resolved_path = str(evidence_storage.resolve_evidence_path(req.evidence_path))
            except ValueError:
                resolved_path = None
        return RequestSnapshot(
            id=str(req.id),
            owner_email=owner_email,
            current_plan=current_plan,
            requested_plan=req.requested_plan.value,
            status=req.status.value,
            transaction_reference=req.transaction_reference,
            rejection_reason=req.rejection_reason,
            created_at=_format_dt(req.created_at),
            reviewed_at=_format_dt(req.reviewed_at),
            has_evidence=req.has_evidence,
            evidence_path=resolved_path,
            evidence_filename=req.evidence_filename,
            evidence_size_bytes=req.evidence_size_bytes,
            evidence_relative_path=req.evidence_path,
        )

    def _to_user_snapshot(self, user) -> UserSnapshot:
        from sqlalchemy import func

        from app.extensions import db
        from app.orm import ActivityEvent, CaptureRecord, UpgradeRequest, UpgradeRequestStatus, UserWorker
        from app.plans import get_plan_limits
        from app.services import resource_service

        limits = get_plan_limits(user.plan)
        storage_used = resource_service.get_storage_used_bytes(user.id)
        queued, processing = resource_service.get_active_analysis_counts(user.id)

        capture_count = int(
            db.session.execute(
                db.select(func.count(CaptureRecord.id)).where(CaptureRecord.owner_id == user.id)
            ).scalar_one()
        )
        req_count = int(
            db.session.execute(
                db.select(func.count(UpgradeRequest.id)).where(UpgradeRequest.owner_id == user.id)
            ).scalar_one()
        )
        pending_req_count = int(
            db.session.execute(
                db.select(func.count(UpgradeRequest.id)).where(
                    UpgradeRequest.owner_id == user.id,
                    UpgradeRequest.status == UpgradeRequestStatus.PENDING,
                )
            ).scalar_one()
        )
        evidence_count = int(
            db.session.execute(
                db.select(func.count(UpgradeRequest.id)).where(
                    UpgradeRequest.owner_id == user.id,
                    UpgradeRequest.evidence_path.is_not(None),
                )
            ).scalar_one()
        )
        event_count = int(
            db.session.execute(
                db.select(func.count(ActivityEvent.id)).where(ActivityEvent.owner_id == user.id)
            ).scalar_one()
        )

        worker = db.session.get(UserWorker, user.id)
        worker_pod = worker.pod_name if worker and worker.pod_name else "—"
        worker_status = worker.status.value if worker else "unavailable"
        worker_cpu = (
            f"{worker.cpu_request} / {worker.cpu_limit}"
            if worker and worker.cpu_request and worker.cpu_limit
            else f"{limits.cpu_request_k8s} / {limits.cpu_limit_k8s}"
        )
        worker_memory = (
            f"{worker.memory_request} / {worker.memory_limit}"
            if worker and worker.memory_request and worker.memory_limit
            else f"{limits.memory_request_k8s} / {limits.memory_limit_k8s}"
        )
        worker_last_activity = _format_dt(worker.last_activity_at) if worker else "—"

        return UserSnapshot(
            id=str(user.id),
            email=user.email,
            plan=limits.plan.value,
            created_at=_format_dt(user.created_at),
            storage_used_bytes=storage_used,
            storage_quota_bytes=limits.storage_quota_bytes,
            memory_limit_bytes=limits.memory_limit_bytes,
            cpu_limit=limits.cpu_limit,
            priority=limits.priority,
            capture_count=capture_count,
            active_analyses=queued + processing,
            queued_analyses=queued,
            processing_analyses=processing,
            upgrade_request_count=req_count,
            pending_request_count=pending_req_count,
            activity_event_count=event_count,
            evidence_file_count=evidence_count,
            worker_pod_name=worker_pod,
            worker_status=worker_status,
            worker_cpu=worker_cpu,
            worker_memory=worker_memory,
            worker_last_activity=worker_last_activity,
        )

    # --- Dashboard ---

    def get_dashboard_stats(self) -> DashboardStats:
        from sqlalchemy import func

        from app.extensions import db
        from app.models.capture import CaptureStatus
        from app.orm import CaptureRecord, UpgradeRequest, UpgradeRequestStatus, User
        from app.plans import UserPlan

        with self.app.app_context():
            try:
                user_rows = db.session.execute(
                    db.select(User.plan, func.count(User.id)).group_by(User.plan)
                ).all()
                plan_counts = {p: int(c) for p, c in user_rows}
                free_users = plan_counts.get(UserPlan.FREE, 0)
                pro_users = plan_counts.get(UserPlan.PRO, 0)

                req_rows = db.session.execute(
                    db.select(UpgradeRequest.status, func.count(UpgradeRequest.id)).group_by(
                        UpgradeRequest.status
                    )
                ).all()
                req_counts = {s: int(c) for s, c in req_rows}

                total_storage = int(
                    db.session.execute(
                        db.select(func.coalesce(func.sum(CaptureRecord.file_size_bytes), 0))
                    ).scalar_one()
                )

                job_rows = db.session.execute(
                    db.select(CaptureRecord.status, func.count(CaptureRecord.id))
                    .where(
                        CaptureRecord.status.in_(
                            (CaptureStatus.PENDING, CaptureStatus.PROCESSING)
                        )
                    )
                    .group_by(CaptureRecord.status)
                ).all()
                job_counts = {s: int(c) for s, c in job_rows}

                return DashboardStats(
                    total_users=free_users + pro_users,
                    free_users=free_users,
                    pro_users=pro_users,
                    pending_requests=req_counts.get(UpgradeRequestStatus.PENDING, 0),
                    approved_requests=req_counts.get(UpgradeRequestStatus.APPROVED, 0),
                    rejected_requests=req_counts.get(UpgradeRequestStatus.REJECTED, 0),
                    total_storage_bytes=total_storage,
                    queued_analyses=job_counts.get(CaptureStatus.PENDING, 0),
                    processing_analyses=job_counts.get(CaptureStatus.PROCESSING, 0),
                )
            finally:
                db.session.remove()

    # --- User Management & Plan Changes ---

    def list_users(self, search: str = "", plan_filter: str = "all") -> list[UserSnapshot]:
        from sqlalchemy import String, cast, func, or_

        from app.extensions import db
        from app.orm import User
        from app.plans import UserPlan

        with self.app.app_context():
            try:
                stmt = db.select(User).order_by(User.created_at.desc(), User.email.asc())
                term = (search or "").strip().lower()
                if term:
                    pattern = f"%{_escape_like(term)}%"
                    id_pattern = f"%{_escape_like(term.replace('-', ''))}%"
                    stmt = stmt.where(
                        or_(
                            func.lower(User.email).like(pattern, escape="\\"),
                            func.replace(func.lower(cast(User.id, String)), "-", "").like(
                                id_pattern, escape="\\"
                            ),
                        )
                    )
                normalized_plan = (plan_filter or "all").strip().lower()
                if normalized_plan and normalized_plan != "all":
                    stmt = stmt.where(User.plan == UserPlan(normalized_plan))
                users = db.session.execute(stmt).scalars().all()
                return [self._to_user_snapshot(u) for u in users]
            finally:
                db.session.remove()

    def get_user_detail(self, user_id: str) -> UserSnapshot:
        import uuid

        from app.extensions import db
        from app.orm import User

        with self.app.app_context():
            try:
                user = db.session.get(User, uuid.UUID(str(user_id)))
                if user is None:
                    raise LookupError(f"User {user_id} not found.")
                return self._to_user_snapshot(user)
            finally:
                db.session.remove()

    def change_user_plan(self, email: str, target_plan: str) -> UserSnapshot:
        from app.extensions import db
        from app.services import resource_service

        with self.app.app_context():
            try:
                user = resource_service.set_user_plan(email, target_plan)
                return self._to_user_snapshot(user)
            finally:
                db.session.remove()

    # --- Safe User Deletion ---

    def delete_user_safely(self, user_id: str, confirm_email: str) -> DeletionResult:
        """Safely delete a user, their DB records, and their private files.

        Refuses deletion when:
        - ``confirm_email`` does not match the account's exact email address.
        - Any capture owned by the user is currently ``pending`` or ``processing``
          (queued/running Celery tasks cannot be safely cancelled without risking
          inconsistent worker state).

        Cascaded DB relationships cleaned in one transaction:
        - ``activity_events`` (``owner_id -> users.id ON DELETE CASCADE``)
        - ``upgrade_requests`` (``owner_id -> users.id ON DELETE CASCADE``)
        - ``captures`` (``owner_id -> users.id ON DELETE CASCADE``), which cascades to:
          ``packets``, ``flows``, ``analysis_results``, ``advanced_analyses``,
          ``tcp_connections``, ``tcp_indicators``, ``dns_transactions``,
          ``ip_traffic``, ``ip_pairs``, and ``anomaly_findings``.

        Filesystem cleanup removes only this user's validated files and
        ``<UPLOAD_FOLDER>/<user_id>`` / ``<EVIDENCE_FOLDER>/<user_id>`` directories.
        Reports failure via ``UserDeletionCleanupError`` if any file could not be removed.
        """
        import uuid

        from app.extensions import db
        from app.orm import ActivityEvent, CaptureRecord, UpgradeRequest, User
        from app.services import capture_storage, evidence_storage, resource_service

        uid = uuid.UUID(str(user_id))
        with self.app.app_context():
            try:
                # Lock owner row on PostgreSQL so new uploads/analyses cannot start mid-delete.
                user = db.session.execute(
                    db.select(User).where(User.id == uid).with_for_update()
                ).scalar_one_or_none()
                if user is None:
                    raise LookupError(f"User {uid} not found.")

                if (confirm_email or "").strip() != user.email:
                    raise ValueError("Confirmation email does not match the user's exact email address.")

                queued, processing = resource_service.get_active_analysis_counts(uid)
                if queued > 0 or processing > 0:
                    db.session.rollback()
                    raise ActiveJobsError(
                        f"Cannot delete {user.email}: {queued} queued and {processing} processing "
                        "analysis job(s) are currently active. Active Celery tasks cannot be safely "
                        "aborted without risking inconsistent state; wait for them to complete or fail first."
                    )

                email = user.email
                captures = db.session.execute(
                    db.select(CaptureRecord.id, CaptureRecord.storage_path).where(
                        CaptureRecord.owner_id == uid
                    )
                ).all()
                upgrade_reqs = db.session.execute(
                    db.select(UpgradeRequest.id, UpgradeRequest.evidence_path).where(
                        UpgradeRequest.owner_id == uid
                    )
                ).all()
                event_rows = db.session.execute(
                    db.select(ActivityEvent.id).where(ActivityEvent.owner_id == uid)
                ).all()

                # Validate every referenced file path BEFORE modifying the database.
                capture_rel_paths = [rel for _cid, rel in captures if rel]
                evidence_rel_paths = [rel for _rid, rel in upgrade_reqs if rel]
                capture_files: list[Path] = []
                evidence_files: list[Path] = []
                if self.is_minikube:
                    for rel_path in capture_rel_paths:
                        _validate_relative_capture_path(rel_path)
                    for rel_path in evidence_rel_paths:
                        _validate_relative_evidence_path(rel_path)
                else:
                    for rel_path in capture_rel_paths:
                        capture_files.append(capture_storage.resolve_storage_path(rel_path))
                    for rel_path in evidence_rel_paths:
                        evidence_files.append(evidence_storage.resolve_evidence_path(rel_path))

                # Delete explicitly in child-safe order within a single transaction.
                db.session.execute(db.delete(ActivityEvent).where(ActivityEvent.owner_id == uid))
                db.session.execute(db.delete(UpgradeRequest).where(UpgradeRequest.owner_id == uid))
                for cap in db.session.execute(
                    db.select(CaptureRecord).where(CaptureRecord.owner_id == uid)
                ).scalars().all():
                    db.session.delete(cap)
                db.session.delete(user)
                db.session.commit()

                # Filesystem cleanup (strictly scoped to this user's own files and dirs).
                cleanup_errors: list[str] = []
                deleted_capture_files = 0
                deleted_evidence_files = 0

                if self.is_minikube:
                    deleted_capture_files, deleted_evidence_files, cluster_errors = (
                        _delete_cluster_user_files(
                            str(uid), capture_rel_paths, evidence_rel_paths
                        )
                    )
                    cleanup_errors.extend(cluster_errors)
                else:
                    for path in capture_files:
                        try:
                            if path.exists():
                                path.unlink()
                                deleted_capture_files += 1
                        except OSError as exc:
                            cleanup_errors.append(f"capture file {path.name}: {exc}")

                    for path in evidence_files:
                        try:
                            if path.exists():
                                path.unlink()
                                deleted_evidence_files += 1
                        except OSError as exc:
                            cleanup_errors.append(f"evidence file {path.name}: {exc}")

                    for root_fn in (capture_storage.upload_root, evidence_storage.evidence_root):
                        try:
                            root = root_fn().resolve()
                            user_dir = (root / str(uid)).resolve()
                            if user_dir.exists() and user_dir.parent == root and user_dir.name == str(uid):
                                shutil.rmtree(user_dir)
                        except OSError as exc:
                            cleanup_errors.append(f"directory {uid}: {exc}")

                # Safe best-effort removal of the user's dedicated K8s worker Pod (0 active jobs verified).
                from app.services import k8s_worker_manager

                k8s_worker_manager.delete_user_worker_if_safe(uid)

                result = DeletionResult(
                    user_id=str(uid),
                    email=email,
                    deleted_captures=len(captures),
                    deleted_upgrade_requests=len(upgrade_reqs),
                    deleted_activity_events=len(event_rows),
                    deleted_capture_files=deleted_capture_files,
                    deleted_evidence_files=deleted_evidence_files,
                    cleanup_errors=cleanup_errors,
                )

                _operator_logger.info(
                    "[operator.user_deleted] user=%s captures=%d upgrade_requests=%d "
                    "events=%d capture_files=%d evidence_files=%d cleanup_errors=%d",
                    str(uid)[:8],
                    result.deleted_captures,
                    result.deleted_upgrade_requests,
                    result.deleted_activity_events,
                    result.deleted_capture_files,
                    result.deleted_evidence_files,
                    len(cleanup_errors),
                )

                if cleanup_errors:
                    raise UserDeletionCleanupError(
                        "Database account records were deleted, but some files could not be removed:\n"
                        + "\n".join(cleanup_errors),
                        result,
                    )
                return result
            except Exception:
                db.session.rollback()
                raise
            finally:
                db.session.remove()

    # --- Upgrade Requests (existing milestone preserved) ---

    def list_requests(self, status_filter: str | None = None) -> list[RequestSnapshot]:
        from app.extensions import db
        from app.services import upgrade_service

        status = None if not status_filter or status_filter == "all" else status_filter
        with self.app.app_context():
            try:
                rows = upgrade_service.list_requests_for_review(status=status)
                return [self._to_snapshot(r) for r in rows]
            finally:
                db.session.remove()

    def approve_request(self, request_id: str) -> RequestSnapshot:
        from app.extensions import db
        from app.services import upgrade_service

        with self.app.app_context():
            try:
                req = upgrade_service.approve_request(request_id)
                return self._to_snapshot(req)
            finally:
                db.session.remove()

    def reject_request(self, request_id: str, reason: str) -> RequestSnapshot:
        from app.extensions import db
        from app.services import upgrade_service

        with self.app.app_context():
            try:
                req = upgrade_service.reject_request(request_id, reason)
                return self._to_snapshot(req)
            finally:
                db.session.remove()


def load_evidence_image_bytes(
    raw: bytes | None, *, max_size: tuple[int, int] | None = None
) -> tuple[Image.Image | None, str | None]:
    """Safely decode raw payment screenshot bytes via Pillow."""
    if not raw:
        return None, "Evidence file is empty or missing."
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            copy = img.convert("RGB") if img.mode not in ("RGB", "RGBA") else img.copy()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        return None, "Evidence file is not a valid or readable image."
    if max_size is not None:
        copy.thumbnail(max_size, Image.Resampling.LANCZOS)
    return copy, None


def load_evidence_image(
    path_str: str | None, *, max_size: tuple[int, int] | None = None
) -> tuple[Image.Image | None, str | None]:
    """Safely open a payment screenshot from disk via Pillow."""
    if not path_str:
        return None, "Payment evidence path is missing or invalid."
    path = Path(path_str)
    if not path.is_file():
        return None, "Evidence file is missing on disk."
    try:
        return load_evidence_image_bytes(path.read_bytes(), max_size=max_size)
    except OSError:
        return None, "Evidence file is missing or unreadable on disk."


class _RejectReasonDialog(tk.Toplevel):
    """Modal dialog asking the operator for a rejection reason."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.title("Reject Upgrade Request")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.result: str | None = None

        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Enter a reason for rejecting this upgrade request:").pack(anchor="w")
        self._text = tk.Text(frame, width=48, height=4, wrap="word")
        self._text.pack(fill="both", expand=True, pady=(6, 10))
        self._text.focus_set()

        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Continue", command=self._submit).pack(side="right")

        self.bind("<Escape>", lambda _e: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.wait_window(self)

    def _submit(self) -> None:
        reason = self._text.get("1.0", "end").strip()
        if not reason:
            messagebox.showwarning("Reason required", "Please enter a rejection reason.", parent=self)
            return
        self.result = reason
        self.destroy()


class _DeleteUserDialog(tk.Toplevel):
    """Confirmation dialog requiring exact email entry before safe user deletion."""

    def __init__(self, parent: tk.Misc, snap: UserSnapshot) -> None:
        super().__init__(parent)
        self.title("Confirm User Deletion")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self._expected_email = snap.email
        self.result: str | None = None

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=f"Permanently delete account: {snap.email}",
            font=("TkDefaultFont", 10, "bold"),
            foreground="#b91c1c",
        ).pack(anchor="w")

        summary = (
            f"\nThis action cannot be undone. The following records and user-owned files will be removed:\n"
            f"  • User account ({snap.id})\n"
            f"  • {snap.capture_count} capture(s) and all associated packet, flow, and analysis rows\n"
            f"  • {snap.upgrade_request_count} upgrade request(s) and {snap.evidence_file_count} evidence screenshot(s)\n"
            f"  • {snap.activity_event_count} activity event(s)\n"
            f"  • User upload & evidence directories ({_format_bytes(snap.storage_used_bytes)} recorded)\n"
            "\nShared application data and other users' files will NOT be touched."
        )
        ttk.Label(frame, text=summary, justify="left", wraplength=480).pack(anchor="w", pady=(0, 10))

        ttk.Label(
            frame,
            text=f"Type the exact email address ({snap.email}) to confirm:",
        ).pack(anchor="w")

        self._entry_var = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=self._entry_var, width=48)
        entry.pack(fill="x", pady=(4, 12))
        entry.focus_set()

        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        self._confirm_btn = ttk.Button(
            btns, text="Delete User", command=self._submit, state="disabled"
        )
        self._confirm_btn.pack(side="right")

        self._entry_var.trace_add("write", self._on_change)
        self.bind("<Escape>", lambda _e: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.wait_window(self)

    def _on_change(self, *_args) -> None:
        matched = self._entry_var.get().strip() == self._expected_email
        self._confirm_btn.configure(state="normal" if matched else "disabled")

    def _submit(self) -> None:
        typed = self._entry_var.get().strip()
        if typed != self._expected_email:
            return
        self.result = typed
        self.destroy()


class _EvidenceViewer(tk.Toplevel):
    """Simple scrollable window showing the full payment screenshot."""

    def __init__(self, parent: tk.Misc, snapshot: RequestSnapshot, image: Image.Image) -> None:
        super().__init__(parent)
        self.title(f"Evidence — {snapshot.evidence_filename or snapshot.id[:8]}")
        self.geometry("900x700")
        self.transient(parent)

        container = ttk.Frame(self)
        container.pack(fill="both", expand=True)

        canvas = tk.Canvas(container, bg="#1e293b")
        vbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
        hbar = ttk.Scrollbar(container, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)

        vbar.pack(side="right", fill="y")
        hbar.pack(side="bottom", fill="x")
        canvas.pack(side="left", fill="both", expand=True)

        self._photo = ImageTk.PhotoImage(image)
        canvas.create_image(0, 0, anchor="nw", image=self._photo)
        canvas.configure(scrollregion=(0, 0, image.width, image.height))


class OperatorApp:
    """Three-section NetScope Operator Console (Dashboard, User Management, Upgrade Requests)."""

    _PREVIEW_SIZE = (420, 280)

    def __init__(self, root: tk.Tk, backend: OperatorBackend) -> None:
        self.root = root
        self.backend = backend
        self._requests: dict[str, RequestSnapshot] = {}
        self._selected_id: str | None = None
        self._preview_photo: ImageTk.PhotoImage | None = None

        self._users: dict[str, UserSnapshot] = {}
        self._selected_user_id: str | None = None
        self._busy = False

        root.title("NetScope — Operator Console")
        root.geometry("1180x720")
        root.minsize(920, 580)

        self._build_ui()
        self._refresh_all()

    def _build_ui(self) -> None:
        self._notebook = ttk.Notebook(self.root)
        self._notebook.pack(fill="both", expand=True, padx=8, pady=(8, 4))

        self._build_dashboard_tab()
        self._build_users_tab()
        self._build_requests_tab()

        # Bottom status bar (shows active DB target without credentials)
        self._status_var = tk.StringVar(value=f"Ready.  |  DB: {self.backend.db_target}")
        status_bar = ttk.Label(
            self.root,
            textvariable=self._status_var,
            relief="sunken",
            anchor="w",
            padding=(8, 3),
        )
        status_bar.pack(fill="x", side="bottom")

    # --- Tab 1: Dashboard ---

    def _build_dashboard_tab(self) -> None:
        tab = ttk.Frame(self._notebook, padding=14)
        self._notebook.add(tab, text="Dashboard")

        header = ttk.Frame(tab)
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(
            header, text="System Overview", font=("TkDefaultFont", 12, "bold")
        ).pack(side="left")
        self._dash_refresh_btn = ttk.Button(
            header, text="Refresh", command=self.refresh_dashboard
        )
        self._dash_refresh_btn.pack(side="right")

        grid = ttk.Frame(tab)
        grid.pack(fill="x")

        self._stat_vars: dict[str, tk.StringVar] = {}
        cards = [
            ("total_users", "Total Users"),
            ("free_users", "Free Users"),
            ("pro_users", "Pro Users"),
            ("pending_requests", "Pending Upgrade Requests"),
            ("approved_requests", "Approved Requests"),
            ("rejected_requests", "Rejected Requests"),
            ("total_storage", "Total Storage Used"),
            ("queued_analyses", "Queued Analyses"),
            ("processing_analyses", "Processing Analyses"),
        ]
        for idx, (key, title) in enumerate(cards):
            card = ttk.LabelFrame(grid, text=title, padding=12)
            row, col = divmod(idx, 3)
            card.grid(row=row, column=col, sticky="nsew", padx=6, pady=6)
            grid.columnconfigure(col, weight=1)
            var = tk.StringVar(value="—")
            self._stat_vars[key] = var
            ttk.Label(card, textvariable=var, font=("TkDefaultFont", 18, "bold")).pack(anchor="w")

        ttk.Label(
            tab,
            text="All figures are queried live from the configured NetScope database.",
            foreground="#64748b",
        ).pack(anchor="w", padx=6, pady=(12, 0))

    # --- Tab 2: User Management ---

    def _build_users_tab(self) -> None:
        tab = ttk.Frame(self._notebook, padding=8)
        self._notebook.add(tab, text="User Management")

        paned = ttk.PanedWindow(tab, orient="horizontal")
        paned.pack(fill="both", expand=True)

        # Left: searchable/filterable user table
        left = ttk.LabelFrame(paned, text="Users", padding=8)
        paned.add(left, weight=3)

        toolbar = ttk.Frame(left)
        toolbar.pack(fill="x", pady=(0, 6))

        ttk.Label(toolbar, text="Search:").pack(side="left")
        self._user_search_var = tk.StringVar()
        search_entry = ttk.Entry(toolbar, textvariable=self._user_search_var, width=20)
        search_entry.pack(side="left", padx=(4, 8))
        search_entry.bind("<Return>", lambda _e: self.refresh_users())

        ttk.Label(toolbar, text="Plan:").pack(side="left")
        self._user_plan_var = tk.StringVar(value="all")
        plan_box = ttk.Combobox(
            toolbar,
            textvariable=self._user_plan_var,
            values=("all", "free", "pro"),
            state="readonly",
            width=8,
        )
        plan_box.pack(side="left", padx=(4, 8))
        plan_box.bind("<<ComboboxSelected>>", lambda _e: self.refresh_users())

        self._users_refresh_btn = ttk.Button(
            toolbar, text="Search / Refresh", command=self.refresh_users
        )
        self._users_refresh_btn.pack(side="left")

        self._users_clear_btn = ttk.Button(
            toolbar, text="Clear", command=self._clear_user_filters
        )
        self._users_clear_btn.pack(side="left", padx=(4, 0))

        self._users_count_var = tk.StringVar(value="")
        ttk.Label(toolbar, textvariable=self._users_count_var, foreground="#475569").pack(side="right")

        tree_frame = ttk.Frame(left)
        tree_frame.pack(fill="both", expand=True)

        cols = ("email", "id", "plan", "created_at", "storage", "quota", "active")
        self._users_tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")
        self._users_tree.heading("email", text="Email")
        self._users_tree.heading("id", text="User ID")
        self._users_tree.heading("plan", text="Plan")
        self._users_tree.heading("created_at", text="Registered")
        self._users_tree.heading("storage", text="Storage Used")
        self._users_tree.heading("quota", text="Quota")
        self._users_tree.heading("active", text="Active")

        self._users_tree.column("email", width=180, anchor="w")
        self._users_tree.column("id", width=95, anchor="w")
        self._users_tree.column("plan", width=60, anchor="center")
        self._users_tree.column("created_at", width=120, anchor="w")
        self._users_tree.column("storage", width=85, anchor="e")
        self._users_tree.column("quota", width=70, anchor="e")
        self._users_tree.column("active", width=55, anchor="center")

        self._users_tree.tag_configure("pro", background="#e0e7ff")

        u_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self._users_tree.yview)
        self._users_tree.configure(yscrollcommand=u_scroll.set)
        u_scroll.pack(side="right", fill="y")
        self._users_tree.pack(side="left", fill="both", expand=True)
        self._users_tree.bind("<<TreeviewSelect>>", self._on_user_select)

        # Right: account details & actions
        right = ttk.LabelFrame(paned, text="Account Details & Controls", padding=10)
        paned.add(right, weight=2)

        fields = ttk.Frame(right)
        fields.pack(fill="x")

        self._user_detail_vars: dict[str, tk.StringVar] = {}
        user_labels = [
            ("id", "User ID"),
            ("email", "Email"),
            ("plan", "Current Plan"),
            ("created_at", "Registered"),
            ("storage", "Storage Usage"),
            ("compute", "Compute Limits"),
            ("priority", "Scheduling Priority"),
            ("worker_pod", "Worker Pod"),
            ("worker_status", "Worker Status"),
            ("worker_resources", "Pod CPU / Mem (req/lim)"),
            ("worker_activity", "Worker Last Activity"),
            ("captures", "Captures"),
            ("active", "Active Analyses"),
            ("requests", "Upgrade Requests"),
            ("events", "Activity Events"),
        ]
        for row_idx, (key, title) in enumerate(user_labels):
            ttk.Label(fields, text=f"{title}:", font=("TkDefaultFont", 9, "bold")).grid(
                row=row_idx, column=0, sticky="nw", padx=(0, 8), pady=3
            )
            var = tk.StringVar(value="—")
            self._user_detail_vars[key] = var
            ttk.Label(fields, textvariable=var, wraplength=280, justify="left").grid(
                row=row_idx, column=1, sticky="nw", pady=3
            )

        ttk.Separator(right, orient="horizontal").pack(fill="x", pady=14)

        self._plan_btn = ttk.Button(
            right, text="Change Plan", command=self._change_selected_user_plan, state="disabled"
        )
        self._plan_btn.pack(fill="x", pady=(0, 8))

        self._delete_user_btn = ttk.Button(
            right, text="Delete User…", command=self._delete_selected_user, state="disabled"
        )
        self._delete_user_btn.pack(fill="x")

        ttk.Label(
            right,
            text="Deletion requires exact email confirmation and is blocked while analyses are queued or processing.",
            foreground="#64748b",
            wraplength=300,
            justify="left",
        ).pack(anchor="w", pady=(10, 0))

    # --- Tab 3: Upgrade Requests (existing implementation preserved) ---

    def _build_requests_tab(self) -> None:
        tab = ttk.Frame(self._notebook, padding=8)
        self._notebook.add(tab, text="Upgrade Requests")

        paned = ttk.PanedWindow(tab, orient="horizontal")
        paned.pack(fill="both", expand=True)

        # Left panel: request list
        left = ttk.LabelFrame(paned, text="Upgrade Requests", padding=8)
        paned.add(left, weight=2)

        toolbar = ttk.Frame(left)
        toolbar.pack(fill="x", pady=(0, 6))

        ttk.Label(toolbar, text="Status:").pack(side="left")
        self._filter_var = tk.StringVar(value="all")
        filter_box = ttk.Combobox(
            toolbar,
            textvariable=self._filter_var,
            values=("all", "pending", "approved", "rejected"),
            state="readonly",
            width=11,
        )
        filter_box.pack(side="left", padx=(4, 8))
        filter_box.bind("<<ComboboxSelected>>", lambda _e: self.refresh())

        self._refresh_btn = ttk.Button(toolbar, text="Refresh", command=self.refresh)
        self._refresh_btn.pack(side="left")

        self._count_var = tk.StringVar(value="")
        ttk.Label(toolbar, textvariable=self._count_var, foreground="#475569").pack(side="right")

        tree_frame = ttk.Frame(left)
        tree_frame.pack(fill="both", expand=True)

        columns = ("email", "date", "utr", "status")
        self._tree = ttk.Treeview(tree_frame, columns=columns, show="headings", selectmode="browse")
        self._tree.heading("email", text="User Email")
        self._tree.heading("date", text="Request Date")
        self._tree.heading("utr", text="UTR / Ref")
        self._tree.heading("status", text="Status")

        self._tree.column("email", width=185, anchor="w")
        self._tree.column("date", width=125, anchor="w")
        self._tree.column("utr", width=110, anchor="w")
        self._tree.column("status", width=80, anchor="center")

        self._tree.tag_configure("pending", background="#fef3c7")
        self._tree.tag_configure("approved", background="#dcfce7")
        self._tree.tag_configure("rejected", background="#fee2e2")

        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")
        self._tree.pack(side="left", fill="both", expand=True)
        self._tree.bind("<<TreeviewSelect>>", self._on_select)

        # Right panel: details + screenshot preview + actions
        right = ttk.LabelFrame(paned, text="Request Details", padding=10)
        paned.add(right, weight=3)

        fields = ttk.Frame(right)
        fields.pack(fill="x")

        self._detail_vars: dict[str, tk.StringVar] = {}
        labels = [
            ("id", "Request ID"),
            ("email", "User Email"),
            ("current_plan", "Current Plan"),
            ("requested_plan", "Requested Plan"),
            ("created_at", "Request Date"),
            ("utr", "Transaction Ref / UTR"),
            ("status", "Status"),
            ("reviewed_at", "Reviewed Date"),
            ("rejection_reason", "Rejection Reason"),
            ("evidence_info", "Evidence"),
        ]
        for row_idx, (key, title) in enumerate(labels):
            ttk.Label(fields, text=f"{title}:", font=("TkDefaultFont", 9, "bold")).grid(
                row=row_idx, column=0, sticky="nw", padx=(0, 8), pady=2
            )
            var = tk.StringVar(value="—")
            self._detail_vars[key] = var
            ttk.Label(fields, textvariable=var, wraplength=400, justify="left").grid(
                row=row_idx, column=1, sticky="nw", pady=2
            )

        preview_frame = ttk.LabelFrame(right, text="Payment Screenshot Preview", padding=8)
        preview_frame.pack(fill="both", expand=True, pady=(10, 8))

        self._preview_label = ttk.Label(
            preview_frame,
            text="Select a request to view details.",
            anchor="center",
            justify="center",
        )
        self._preview_label.pack(fill="both", expand=True)

        actions = ttk.Frame(right)
        actions.pack(fill="x")

        self._open_ev_btn = ttk.Button(
            actions, text="View / Open Evidence", command=self._open_evidence, state="disabled"
        )
        self._open_ev_btn.pack(side="left")

        self._reject_btn = ttk.Button(
            actions, text="Reject Request", command=self._reject_selected, state="disabled"
        )
        self._reject_btn.pack(side="right", padx=(6, 0))

        self._approve_btn = ttk.Button(
            actions, text="Approve Request", command=self._approve_selected, state="disabled"
        )
        self._approve_btn.pack(side="right")

    # --- Background runner ---

    def _run_async(
        self,
        status_text: str,
        work: Callable[[], object],
        on_success: Callable[[object], None],
    ) -> None:
        self._busy = True
        self._status_var.set(status_text)
        self._update_all_buttons()

        def _worker() -> None:
            try:
                result = work()
            except Exception as exc:
                self.root.after(0, lambda e=exc: self._finish_error(e))
                return
            self.root.after(0, lambda r=result: self._finish_ok(r, on_success))

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_ok(self, result: object, on_success: Callable[[object], None]) -> None:
        self._busy = False
        self._status_var.set(f"Ready.  |  DB: {self.backend.db_target}")
        on_success(result)
        self._update_all_buttons()

    def _finish_error(self, exc: Exception) -> None:
        self._busy = False
        self._status_var.set(f"Error occurred.  |  DB: {self.backend.db_target}")
        self._update_all_buttons()
        msg = str(exc)
        low = msg.lower()
        if "connection refused" in low or "connection failed" in low or "could not connect" in low:
            msg = (
                f"Cannot connect to database: {self.backend.db_target}\n\n"
                "If NetScope is running on Minikube, forward svc/postgres and pass "
                "NETSCOPE_DATABASE_URL when launching operator_app.py.\n\n"
                f"Details: {msg}"
            )
        messagebox.showerror("Operation failed", msg, parent=self.root)

    def _update_all_buttons(self) -> None:
        btn_state = "disabled" if self._busy else "normal"
        self._dash_refresh_btn.configure(state=btn_state)
        self._users_refresh_btn.configure(state=btn_state)
        self._users_clear_btn.configure(state=btn_state)
        self._refresh_btn.configure(state=btn_state)
        self._update_action_buttons()
        self._update_user_buttons()

    def _clear_user_filters(self) -> None:
        self._user_search_var.set("")
        self._user_plan_var.set("all")
        self.refresh_users()

    # --- Data refreshes ---

    def _refresh_all(self) -> None:
        def _load():
            return (
                self.backend.get_dashboard_stats(),
                self.backend.list_users(self._user_search_var.get(), self._user_plan_var.get()),
                self.backend.list_requests(self._filter_var.get()),
            )

        def _apply(payload) -> None:
            stats, users, reqs = payload
            self._apply_dashboard_stats(stats)
            self._populate_users_tree(users, self._selected_user_id)
            self._populate_tree(reqs, self._selected_id)

        self._run_async("Loading operator console…", _load, _apply)

    def refresh_dashboard(self) -> None:
        if self._busy:
            return
        self._run_async(
            "Loading dashboard statistics…",
            self.backend.get_dashboard_stats,
            self._apply_dashboard_stats,
        )

    def _apply_dashboard_stats(self, stats: DashboardStats) -> None:
        self._stat_vars["total_users"].set(str(stats.total_users))
        self._stat_vars["free_users"].set(str(stats.free_users))
        self._stat_vars["pro_users"].set(str(stats.pro_users))
        self._stat_vars["pending_requests"].set(str(stats.pending_requests))
        self._stat_vars["approved_requests"].set(str(stats.approved_requests))
        self._stat_vars["rejected_requests"].set(str(stats.rejected_requests))
        self._stat_vars["total_storage"].set(_format_bytes(stats.total_storage_bytes))
        self._stat_vars["queued_analyses"].set(str(stats.queued_analyses))
        self._stat_vars["processing_analyses"].set(str(stats.processing_analyses))

    def refresh_users(self, select_id: str | None = None) -> None:
        if self._busy:
            return
        keep_id = select_id if select_id is not None else self._selected_user_id
        search = self._user_search_var.get()
        plan_filter = self._user_plan_var.get()
        self._run_async(
            "Loading users…",
            lambda: self.backend.list_users(search, plan_filter),
            lambda rows: self._populate_users_tree(rows, keep_id),
        )

    def _populate_users_tree(self, rows: list[UserSnapshot], keep_id: str | None) -> None:
        self._users = {u.id: u for u in rows}
        self._users_tree.delete(*self._users_tree.get_children())
        for snap in rows:
            tag = ("pro",) if snap.plan == "pro" else ()
            self._users_tree.insert(
                "",
                "end",
                iid=snap.id,
                values=(
                    snap.email,
                    snap.id[:8],
                    snap.plan.title(),
                    snap.created_at,
                    _format_bytes(snap.storage_used_bytes),
                    _format_bytes(snap.storage_quota_bytes),
                    snap.active_analyses,
                ),
                tags=tag,
            )
        self._users_count_var.set(f"{len(rows)} user(s)")
        if keep_id and keep_id in self._users:
            self._users_tree.selection_set(keep_id)
            self._users_tree.focus(keep_id)
            self._show_user_details(self._users[keep_id])
        else:
            self._selected_user_id = None
            self._clear_user_details()

    def _on_user_select(self, _event=None) -> None:
        selection = self._users_tree.selection()
        if not selection:
            self._selected_user_id = None
            self._clear_user_details()
            self._update_user_buttons()
            return
        uid = selection[0]
        snap = self._users.get(uid)
        if snap is None:
            return
        self._selected_user_id = uid
        self._show_user_details(snap)
        self._update_user_buttons()

    def _clear_user_details(self) -> None:
        for var in self._user_detail_vars.values():
            var.set("—")
        self._plan_btn.configure(text="Change Plan")

    def _show_user_details(self, snap: UserSnapshot) -> None:
        self._user_detail_vars["id"].set(snap.id)
        self._user_detail_vars["email"].set(snap.email)
        self._user_detail_vars["plan"].set(snap.plan.title())
        self._user_detail_vars["created_at"].set(snap.created_at)
        self._user_detail_vars["storage"].set(
            f"{_format_bytes(snap.storage_used_bytes)} / {_format_bytes(snap.storage_quota_bytes)}"
        )
        self._user_detail_vars["compute"].set(
            f"{snap.cpu_limit} CPU · {_format_binary_bytes(snap.memory_limit_bytes)}"
        )
        self._user_detail_vars["priority"].set(snap.priority.title())
        self._user_detail_vars["worker_pod"].set(snap.worker_pod_name)
        self._user_detail_vars["worker_status"].set(snap.worker_status.title())
        self._user_detail_vars["worker_resources"].set(f"{snap.worker_cpu} CPU · {snap.worker_memory}")
        self._user_detail_vars["worker_activity"].set(snap.worker_last_activity)
        self._user_detail_vars["captures"].set(str(snap.capture_count))
        self._user_detail_vars["active"].set(
            f"{snap.active_analyses} ({snap.queued_analyses} queued, {snap.processing_analyses} processing)"
        )
        self._user_detail_vars["requests"].set(
            f"{snap.upgrade_request_count} total ({snap.pending_request_count} pending)"
        )
        self._user_detail_vars["events"].set(str(snap.activity_event_count))

        target_label = "Downgrade to Free" if snap.plan == "pro" else "Upgrade to Pro"
        self._plan_btn.configure(text=target_label)

    def _update_user_buttons(self) -> None:
        snap = self._users.get(self._selected_user_id) if self._selected_user_id else None
        if self._busy or snap is None:
            self._plan_btn.configure(state="disabled")
            self._delete_user_btn.configure(state="disabled")
            return
        self._plan_btn.configure(state="normal")
        self._delete_user_btn.configure(state="normal")

    def _change_selected_user_plan(self) -> None:
        snap = self._users.get(self._selected_user_id) if self._selected_user_id else None
        if snap is None:
            return
        target = "free" if snap.plan == "pro" else "pro"
        confirmed = messagebox.askyesno(
            "Confirm plan change",
            f"Change plan for {snap.email}?\n\n"
            f"Current plan: {snap.plan.title()}\n"
            f"Target plan: {target.title()}",
            parent=self.root,
        )
        if not confirmed:
            return

        def _after(updated: UserSnapshot) -> None:
            messagebox.showinfo(
                "Plan updated",
                f"{updated.email} is now on the {updated.plan.title()} plan.",
                parent=self.root,
            )
            self._refresh_all()

        self._run_async(
            f"Updating plan to {target.title()}…",
            lambda: self.backend.change_user_plan(snap.email, target),
            _after,
        )

    def _delete_selected_user(self) -> None:
        snap = self._users.get(self._selected_user_id) if self._selected_user_id else None
        if snap is None:
            return
        dialog = _DeleteUserDialog(self.root, snap)
        confirmed_email = dialog.result
        if not confirmed_email:
            return

        def _after(res: DeletionResult) -> None:
            messagebox.showinfo(
                "User deleted",
                f"Deleted {res.email}.\n\n"
                f"Captures removed: {res.deleted_captures} ({res.deleted_capture_files} file(s))\n"
                f"Upgrade requests removed: {res.deleted_upgrade_requests} ({res.deleted_evidence_files} screenshot(s))\n"
                f"Activity events removed: {res.deleted_activity_events}",
                parent=self.root,
            )
            self._selected_user_id = None
            self._refresh_all()

        self._run_async(
            f"Deleting user {snap.email}…",
            lambda: self.backend.delete_user_safely(snap.id, confirmed_email),
            _after,
        )

    # --- Upgrade Requests logic (preserved) ---

    def refresh(self, select_id: str | None = None) -> None:
        if self._busy:
            return
        keep_id = select_id if select_id is not None else self._selected_id
        status_filter = self._filter_var.get()
        self._run_async(
            "Loading upgrade requests…",
            lambda: self.backend.list_requests(status_filter),
            lambda rows: self._populate_tree(rows, keep_id),
        )

    def _populate_tree(self, rows: list[RequestSnapshot], keep_id: str | None) -> None:
        self._requests = {r.id: r for r in rows}
        self._tree.delete(*self._tree.get_children())

        pending_count = 0
        for snap in rows:
            if snap.status == "pending":
                pending_count += 1
            self._tree.insert(
                "",
                "end",
                iid=snap.id,
                values=(
                    snap.owner_email,
                    snap.created_at,
                    snap.transaction_reference or "—",
                    snap.status.title(),
                ),
                tags=(snap.status,),
            )

        self._count_var.set(f"{len(rows)} shown · {pending_count} pending")

        if keep_id and keep_id in self._requests:
            self._tree.selection_set(keep_id)
            self._tree.focus(keep_id)
            self._show_details(self._requests[keep_id])
        else:
            self._selected_id = None
            self._clear_details()

    def _on_select(self, _event=None) -> None:
        selection = self._tree.selection()
        if not selection:
            self._selected_id = None
            self._clear_details()
            self._update_action_buttons()
            return
        req_id = selection[0]
        snap = self._requests.get(req_id)
        if snap is None:
            return
        self._selected_id = req_id
        self._show_details(snap)
        self._update_action_buttons()

    def _clear_details(self) -> None:
        for var in self._detail_vars.values():
            var.set("—")
        self._preview_photo = None
        self._preview_label.configure(image="", text="Select a request to view details.")

    def _show_details(self, snap: RequestSnapshot) -> None:
        self._detail_vars["id"].set(snap.id)
        self._detail_vars["email"].set(snap.owner_email)
        self._detail_vars["current_plan"].set(snap.current_plan.title())
        self._detail_vars["requested_plan"].set(snap.requested_plan.title())
        self._detail_vars["created_at"].set(snap.created_at)
        self._detail_vars["utr"].set(snap.transaction_reference or "—")
        self._detail_vars["status"].set(snap.status.title())
        self._detail_vars["reviewed_at"].set(snap.reviewed_at)
        self._detail_vars["rejection_reason"].set(snap.rejection_reason or "—")

        if not snap.has_evidence:
            self._detail_vars["evidence_info"].set("None attached")
            self._preview_photo = None
            self._preview_label.configure(image="", text="No payment screenshot attached.")
            return

        info = f"{snap.evidence_filename or 'screenshot'} ({_format_bytes(snap.evidence_size_bytes)})"
        self._detail_vars["evidence_info"].set(info)

        if self.backend.is_minikube:
            req_id = snap.id
            self._preview_photo = None
            self._preview_label.configure(image="", text="Loading screenshot from cluster…")

            def _fetch():
                return self.backend.load_evidence_for_request(snap, max_size=self._PREVIEW_SIZE)

            def _apply_preview(result) -> None:
                if self._selected_id != req_id:
                    return
                img, err = result
                if err or img is None:
                    self._preview_photo = None
                    self._preview_label.configure(
                        image="", text=err or "Unable to preview screenshot."
                    )
                    return
                self._preview_photo = ImageTk.PhotoImage(img)
                self._preview_label.configure(image=self._preview_photo, text="")

            def _worker() -> None:
                res = _fetch()
                self.root.after(0, lambda r=res: _apply_preview(r))

            threading.Thread(target=_worker, daemon=True).start()
            return

        img, err = self.backend.load_evidence_for_request(snap, max_size=self._PREVIEW_SIZE)
        if err or img is None:
            self._preview_photo = None
            self._preview_label.configure(image="", text=err or "Unable to preview screenshot.")
            return

        self._preview_photo = ImageTk.PhotoImage(img)
        self._preview_label.configure(image=self._preview_photo, text="")

    def _update_action_buttons(self) -> None:
        snap = self._requests.get(self._selected_id) if self._selected_id else None
        is_pending = bool(snap and snap.status == "pending")
        can_open = bool(snap and snap.has_evidence)

        if self._busy:
            self._open_ev_btn.configure(state="disabled")
            self._approve_btn.configure(state="disabled")
            self._reject_btn.configure(state="disabled")
            return

        self._open_ev_btn.configure(state="normal" if can_open else "disabled")
        self._approve_btn.configure(state="normal" if is_pending else "disabled")
        self._reject_btn.configure(state="normal" if is_pending else "disabled")

    def _open_evidence(self) -> None:
        snap = self._requests.get(self._selected_id) if self._selected_id else None
        if snap is None or not snap.has_evidence:
            return
        if self.backend.is_minikube:
            def _after(result) -> None:
                img, err = result
                if err or img is None:
                    messagebox.showwarning(
                        "Evidence unavailable", err or "Cannot open image.", parent=self.root
                    )
                    return
                _EvidenceViewer(self.root, snap, img)

            self._run_async(
                "Loading full screenshot from cluster…",
                lambda: self.backend.load_evidence_for_request(snap),
                _after,
            )
            return

        img, err = self.backend.load_evidence_for_request(snap)
        if err or img is None:
            messagebox.showwarning("Evidence unavailable", err or "Cannot open image.", parent=self.root)
            return
        _EvidenceViewer(self.root, snap, img)

    def _approve_selected(self) -> None:
        snap = self._requests.get(self._selected_id) if self._selected_id else None
        if snap is None or snap.status != "pending":
            return
        confirmed = messagebox.askyesno(
            "Confirm approval",
            f"Approve upgrade request for {snap.owner_email} and promote the account to Pro?",
            parent=self.root,
        )
        if not confirmed:
            return

        def _after(updated: RequestSnapshot) -> None:
            messagebox.showinfo(
                "Request approved",
                f"{updated.owner_email} has been promoted to the Pro plan.",
                parent=self.root,
            )
            self._selected_id = updated.id
            self._refresh_all()

        self._run_async(
            "Approving upgrade request…",
            lambda: self.backend.approve_request(snap.id),
            _after,
        )

    def _reject_selected(self) -> None:
        snap = self._requests.get(self._selected_id) if self._selected_id else None
        if snap is None or snap.status != "pending":
            return
        dialog = _RejectReasonDialog(self.root)
        reason = dialog.result
        if not reason:
            return
        confirmed = messagebox.askyesno(
            "Confirm rejection",
            f"Reject upgrade request for {snap.owner_email} with reason:\n\n\"{reason}\"?",
            parent=self.root,
        )
        if not confirmed:
            return

        def _after(updated: RequestSnapshot) -> None:
            messagebox.showinfo(
                "Request rejected",
                f"Upgrade request for {updated.owner_email} was rejected.",
                parent=self.root,
            )
            self._selected_id = updated.id
            self._refresh_all()

        self._run_async(
            "Rejecting upgrade request…",
            lambda: self.backend.reject_request(snap.id, reason),
            _after,
        )


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    use_local = "--local" in args or os.environ.get("NETSCOPE_OPERATOR_USE_LOCAL") == "1"

    bridge: _MinikubePostgresBridge | None = None
    source_label = "env" if _EXPLICIT_DATABASE_URL else "local"

    if _should_auto_connect_minikube(_EXPLICIT_DATABASE_URL, use_local=use_local):
        candidate = _MinikubePostgresBridge()
        mk_uri = candidate.start()
        if mk_uri:
            bridge = candidate
            os.environ["NETSCOPE_DATABASE_URL"] = mk_uri
            source_label = "minikube"
            atexit.register(bridge.stop)
            print(
                f"Connected to Minikube PostgreSQL via 127.0.0.1:{bridge.local_port}/netscope",
                file=sys.stderr,
            )
        else:
            reason = f" ({candidate.last_error})" if candidate.last_error else ""
            print(
                f"Minikube PostgreSQL unavailable{reason}; falling back to local NETSCOPE_DATABASE_URL.",
                file=sys.stderr,
            )
    elif use_local:
        print("Using local NETSCOPE_DATABASE_URL (--local).", file=sys.stderr)

    try:
        backend = OperatorBackend(source_label=source_label)
        root = tk.Tk()
        OperatorApp(root, backend)
        root.mainloop()
    finally:
        if bridge is not None:
            bridge.stop()


if __name__ == "__main__":
    main()
