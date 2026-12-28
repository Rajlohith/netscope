"""Dynamic per-user Kubernetes worker Pod manager.

Uses Python stdlib HTTPS calls against the Kubernetes REST API so no extra client
dependency is required. Supports in-cluster ServiceAccount authentication
(``/var/run/secrets/kubernetes.io/serviceaccount``), an optional explicit API URL
(e.g. ``kubectl proxy``), and dependency injection for automated tests.

Security invariants:
- Strictly validates user UUIDs and RFC 1123 DNS names before constructing URLs or manifests.
- Never logs or returns Kubernetes bearer tokens or credentials.
- Mounts only ``subPath: <user_id>`` on ``uploads-pvc`` so each Pod sees only its own files.
- Sets ``automountServiceAccountToken: false`` on user worker Pods.
- Never deletes a Pod while the owning user has ``pending`` or ``processing`` analyses.
"""

from __future__ import annotations

import json
import logging
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.orm import User, UserWorker, WorkerStatus
from app.orm.user import utcnow
from app.plans import (
    PlanLimits,
    UserPlan,
    get_plan_limits,
    user_queue_name,
    user_worker_pod_name,
    validate_user_uuid,
)
from app.services import activity_service, resource_service

logger = logging.getLogger(__name__)

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
MANAGED_BY_LABEL = "netscope.io/managed-by"
MANAGED_BY_VALUE = "worker-manager"
USER_ID_LABEL = "netscope.io/user-id"
PLAN_LABEL = "netscope.io/plan"


class K8sApiError(Exception):
    """Sanitized error communicating with the Kubernetes API."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class K8sClient(Protocol):
    def get_pod(self, namespace: str, name: str) -> dict[str, Any] | None: ...
    def list_pods(self, namespace: str, label_selector: str) -> list[dict[str, Any]]: ...
    def create_pod(self, namespace: str, manifest: dict[str, Any]) -> dict[str, Any]: ...
    def delete_pod(self, namespace: str, name: str) -> bool: ...


def _validate_dns_label(value: str, kind: str) -> str:
    if not isinstance(value, str) or not _DNS_LABEL_RE.match(value):
        raise ValueError(f"Invalid Kubernetes {kind}: {value!r}")
    return value


class RestK8sClient:
    """Minimal stdlib REST client for namespaced Kubernetes Pod operations."""

    def __init__(
        self,
        *,
        api_url: str,
        token: str | None = None,
        ca_cert_path: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._ssl_ctx: ssl.SSLContext | None = None
        if self.api_url.startswith("https://"):
            if ca_cert_path and Path(ca_cert_path).is_file():
                self._ssl_ctx = ssl.create_default_context(cafile=ca_cert_path)
            else:
                self._ssl_ctx = ssl.create_default_context()

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        url = f"{self.api_url}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="ignore") if exc.fp else ""
            if exc.code == 404:
                return 404, None
            detail = ""
            try:
                parsed = json.loads(raw)
                detail = str(parsed.get("message", ""))[:180]
            except ValueError:
                detail = ""
            raise K8sApiError(
                detail or f"Kubernetes API returned HTTP {exc.code}.",
                status_code=exc.code,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise K8sApiError("Kubernetes API is unavailable.") from exc

    def get_pod(self, namespace: str, name: str) -> dict[str, Any] | None:
        ns = _validate_dns_label(namespace, "namespace")
        pod_name = _validate_dns_label(name, "pod name")
        status, data = self._request("GET", f"/api/v1/namespaces/{ns}/pods/{pod_name}")
        return None if status == 404 else data

    def list_pods(self, namespace: str, label_selector: str) -> list[dict[str, Any]]:
        ns = _validate_dns_label(namespace, "namespace")
        query = urllib.parse.urlencode({"labelSelector": label_selector})
        _status, data = self._request("GET", f"/api/v1/namespaces/{ns}/pods?{query}")
        return list((data or {}).get("items", []))

    def create_pod(self, namespace: str, manifest: dict[str, Any]) -> dict[str, Any]:
        ns = _validate_dns_label(namespace, "namespace")
        _status, data = self._request("POST", f"/api/v1/namespaces/{ns}/pods", body=manifest)
        return data or manifest

    def delete_pod(self, namespace: str, name: str) -> bool:
        ns = _validate_dns_label(namespace, "namespace")
        pod_name = _validate_dns_label(name, "pod name")
        status, _data = self._request("DELETE", f"/api/v1/namespaces/{ns}/pods/{pod_name}")
        return status != 404


def get_k8s_client() -> K8sClient | None:
    """Return a configured Kubernetes API client, or ``None`` if unavailable."""
    override = current_app.extensions.get("k8s_client")
    if override is not None:
        return override

    timeout = float(current_app.config.get("K8S_API_TIMEOUT_SECONDS", 5.0))
    explicit_url = current_app.config.get("K8S_API_URL")
    if explicit_url:
        token_file = _SA_DIR / "token"
        token = token_file.read_text(encoding="utf-8").strip() if token_file.is_file() else None
        ca_path = str(_SA_DIR / "ca.crt") if (_SA_DIR / "ca.crt").is_file() else None
        return RestK8sClient(api_url=explicit_url, token=token, ca_cert_path=ca_path, timeout=timeout)

    host = os.environ.get("KUBERNETES_SERVICE_HOST")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    token_file = _SA_DIR / "token"
    if host and token_file.is_file():
        token = token_file.read_text(encoding="utf-8").strip()
        ca_path = str(_SA_DIR / "ca.crt") if (_SA_DIR / "ca.crt").is_file() else None
        return RestK8sClient(
            api_url=f"https://{host}:{port}",
            token=token,
            ca_cert_path=ca_path,
            timeout=timeout,
        )
    return None


def queue_for_user(user_id: uuid.UUID | str) -> str:
    """Return the single Celery queue to route *user_id*'s analysis tasks to.

    Never routes to both queues: uses the isolated per-user queue when
    ``PER_USER_WORKERS_ENABLED`` or ``USE_USER_QUEUES`` is enabled, otherwise
    the fallback shared queue.
    """
    uid = validate_user_uuid(user_id)
    if current_app.config.get("PER_USER_WORKERS_ENABLED") or current_app.config.get("USE_USER_QUEUES"):
        return user_queue_name(uid)
    return str(current_app.config.get("FALLBACK_SHARED_QUEUE", "celery"))


def build_worker_pod_manifest(user_id: uuid.UUID | str, plan: UserPlan | str) -> dict[str, Any]:
    """Build a strictly isolated, plan-sized Kubernetes Pod manifest for one user."""
    uid = validate_user_uuid(user_id)
    uid_str = str(uid).lower()
    limits: PlanLimits = get_plan_limits(plan)

    namespace = _validate_dns_label(current_app.config.get("K8S_NAMESPACE", "netscope"), "namespace")
    pod_name = _validate_dns_label(user_worker_pod_name(uid), "pod name")
    queue = user_queue_name(uid)
    image = current_app.config.get("WORKER_IMAGE", "netscope:local")
    pull_policy = current_app.config.get("WORKER_IMAGE_PULL_POLICY", "IfNotPresent")
    pvc_name = current_app.config.get("WORKER_PVC_NAME", "uploads-pvc")
    configmap_name = current_app.config.get("WORKER_CONFIGMAP_NAME", "netscope-config")
    secret_name = current_app.config.get("WORKER_SECRET_NAME", "netscope-secrets")

    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": pod_name,
            "namespace": namespace,
            "labels": {
                "app": "netscope-user-worker",
                "app.kubernetes.io/component": "user-worker",
                MANAGED_BY_LABEL: MANAGED_BY_VALUE,
                USER_ID_LABEL: uid_str,
                PLAN_LABEL: limits.plan.value,
            },
        },
        "spec": {
            "restartPolicy": "Always",
            # User worker Pods must NOT receive Kubernetes API credentials.
            "automountServiceAccountToken": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 999,
                "runAsGroup": 999,
                "fsGroup": 999,
                "fsGroupChangePolicy": "OnRootMismatch",
            },
            "initContainers": [
                {
                    "name": "wait-for-postgres",
                    "image": "postgres:16-alpine",
                    "imagePullPolicy": "IfNotPresent",
                    "command": [
                        "sh",
                        "-c",
                        "until pg_isready -h postgres -p 5432 -U netscope -d netscope; do sleep 2; done",
                    ],
                },
                {
                    "name": "wait-for-valkey",
                    "image": "valkey/valkey:8-alpine",
                    "imagePullPolicy": "IfNotPresent",
                    "command": [
                        "sh",
                        "-c",
                        "until valkey-cli -h valkey -p 6379 ping | grep -q PONG; do sleep 2; done",
                    ],
                },
            ],
            "containers": [
                {
                    "name": "worker",
                    "image": image,
                    "imagePullPolicy": pull_policy,
                    "command": [
                        "celery",
                        "-A",
                        "wsgi:celery_app",
                        "worker",
                        "--loglevel=info",
                        f"--queues={queue}",
                        f"--concurrency={limits.max_concurrent_analyses}",
                        f"--hostname=user-{uid_str[:8]}@%h",
                    ],
                    "envFrom": [{"configMapRef": {"name": configmap_name}}],
                    "env": [
                        {
                            "name": "NETSCOPE_SECRET_KEY",
                            "valueFrom": {
                                "secretKeyRef": {"name": secret_name, "key": "NETSCOPE_SECRET_KEY"}
                            },
                        },
                        {
                            "name": "POSTGRES_PASSWORD",
                            "valueFrom": {
                                "secretKeyRef": {"name": secret_name, "key": "POSTGRES_PASSWORD"}
                            },
                        },
                        {
                            "name": "NETSCOPE_DATABASE_URL",
                            "value": "postgresql+psycopg://netscope:$(POSTGRES_PASSWORD)@postgres:5432/netscope",
                        },
                        {"name": "NETSCOPE_USER_WORKER_ID", "value": uid_str},
                        {"name": "NETSCOPE_USER_WORKER_PLAN", "value": limits.plan.value},
                        {"name": "NETSCOPE_USER_WORKER_QUEUE", "value": queue},
                    ],
                    "volumeMounts": [
                        {
                            # Mount only this user's capture directory from the shared PVC.
                            "name": "uploads",
                            "mountPath": f"/data/uploads/{uid_str}",
                            "subPath": uid_str,
                        }
                    ],
                    "resources": {
                        "requests": {
                            "cpu": limits.cpu_request_k8s,
                            "memory": limits.memory_request_k8s,
                        },
                        "limits": {
                            "cpu": limits.cpu_limit_k8s,
                            "memory": limits.memory_limit_k8s,
                        },
                    },
                }
            ],
            "volumes": [
                {
                    "name": "uploads",
                    "persistentVolumeClaim": {"claimName": pvc_name},
                }
            ],
        },
    }


def _classify_pod_status(pod: dict[str, Any] | None) -> tuple[WorkerStatus, str | None]:
    """Map a Kubernetes Pod object to ``(WorkerStatus, sanitized_error)``."""
    if pod is None:
        return WorkerStatus.UNAVAILABLE, "Worker Pod does not exist."

    meta = pod.get("metadata") or {}
    if meta.get("deletionTimestamp"):
        return WorkerStatus.STOPPING, None

    status = pod.get("status") or {}
    phase = str(status.get("phase") or "")
    if phase in ("Failed", "Succeeded"):
        return WorkerStatus.UNAVAILABLE, f"Worker Pod terminated ({phase})."

    # Surface scheduling failures cleanly.
    for cond in status.get("conditions") or []:
        if cond.get("type") == "PodScheduled" and cond.get("status") == "False":
            reason = str(cond.get("reason") or "Unschedulable")
            return WorkerStatus.UNAVAILABLE, f"Worker Pod cannot be scheduled ({reason})."
        if cond.get("type") == "Ready" and cond.get("status") == "True":
            return WorkerStatus.READY, None

    # Detect crash loops / image pull errors.
    for cs in status.get("containerStatuses") or []:
        waiting = (cs.get("state") or {}).get("waiting") or {}
        reason = str(waiting.get("reason") or "")
        if reason in ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError"):
            return WorkerStatus.UNAVAILABLE, f"Worker container error ({reason})."

    if phase in ("Pending", "Running", ""):
        return WorkerStatus.STARTING, None
    return WorkerStatus.UNAVAILABLE, f"Unexpected worker phase ({phase})."


def _apply_plan_metadata(worker: UserWorker, limits: PlanLimits, uid: uuid.UUID) -> None:
    worker.pod_name = user_worker_pod_name(uid)
    worker.queue_name = user_queue_name(uid)
    worker.plan = limits.plan
    worker.cpu_request = limits.cpu_request_k8s
    worker.cpu_limit = limits.cpu_limit_k8s
    worker.memory_request = limits.memory_request_k8s
    worker.memory_limit = limits.memory_limit_k8s
    worker.concurrency = limits.max_concurrent_analyses


def _sync_worker_metadata_from_pod(
    worker: UserWorker, pod: dict[str, Any], uid: uuid.UUID, fallback_plan: UserPlan
) -> None:
    """Keep UserWorker plan/resource columns truthful to the actual Kubernetes Pod."""
    raw_plan = ((pod.get("metadata") or {}).get("labels") or {}).get(PLAN_LABEL)
    try:
        actual_plan = UserPlan(raw_plan) if raw_plan else fallback_plan
    except ValueError:
        actual_plan = fallback_plan
    _apply_plan_metadata(worker, get_plan_limits(actual_plan), uid)


def _get_or_create_worker_row(user_id: uuid.UUID) -> UserWorker:
    row = db.session.execute(
        db.select(UserWorker).where(UserWorker.user_id == user_id).with_for_update()
    ).scalar_one_or_none()
    if row is not None:
        return row

    row = UserWorker(user_id=user_id, status=WorkerStatus.UNAVAILABLE)
    db.session.add(row)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        row = db.session.execute(
            db.select(UserWorker).where(UserWorker.user_id == user_id).with_for_update()
        ).scalar_one()
    return row


def _safe_as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _ensure_enabled(client: K8sClient | None) -> bool:
    return bool(current_app.config.get("PER_USER_WORKERS_ENABLED") or client is not None)


def touch_user_activity(user_id: uuid.UUID) -> None:
    """Update ``last_activity_at`` for *user_id* without blocking or failing primary actions."""
    try:
        with db.session.begin_nested():
            row = db.session.get(UserWorker, user_id)
            if row is not None:
                row.last_activity_at = utcnow()
        db.session.commit()
    except Exception:
        db.session.rollback()
        logger.debug("Could not touch worker activity for user %s", str(user_id)[:8], exc_info=True)


def ensure_user_worker(
    user: User,
    *,
    client: K8sClient | None = None,
    touch_activity: bool = True,
) -> UserWorker:
    """Ensure a dedicated Kubernetes worker Pod matches *user*'s current plan.

    Guarantees:
    - Reuses an existing healthy/starting Pod when its plan matches ``user.plan``.
    - Never terminates a Pod while the user has ``pending`` or ``processing`` analyses.
    - Keeps ``UserWorker.plan`` and resource fields accurate to the *actual* Pod state
      (never falsely marking ``pro`` before the replacement Pod is actually created).
    - Handles async Pod deletion (``409`` while terminating) and API failures cleanly.
    """
    uid = validate_user_uuid(user.id)
    limits = get_plan_limits(user.plan)

    worker = _get_or_create_worker_row(uid)
    worker.pod_name = user_worker_pod_name(uid)
    worker.queue_name = user_queue_name(uid)
    if touch_activity:
        worker.last_activity_at = utcnow()

    if not _ensure_enabled(client):
        # When K8s workers are disabled, keep DB plan metadata aligned with User.plan.
        _apply_plan_metadata(worker, limits, uid)
        worker.status = WorkerStatus.UNAVAILABLE
        worker.last_error = "Per-user Kubernetes workers are disabled."
        db.session.commit()
        return worker

    k8s = client or get_k8s_client()
    if k8s is None:
        if worker.plan is None:
            _apply_plan_metadata(worker, limits, uid)
        worker.status = WorkerStatus.UNAVAILABLE
        worker.last_error = "Kubernetes API is not configured or unavailable."
        db.session.commit()
        activity_service.record_event(
            uid,
            "worker.unavailable",
            "Analysis worker unavailable: Kubernetes API not reachable",
            level="warning",
        )
        return worker

    namespace = current_app.config.get("K8S_NAMESPACE", "netscope")
    pod_name = user_worker_pod_name(uid)

    try:
        existing = k8s.get_pod(namespace, pod_name)
        if existing is not None:
            meta = existing.get("metadata") or {}
            phase = str((existing.get("status") or {}).get("phase") or "")
            pod_plan = (meta.get("labels") or {}).get(PLAN_LABEL)

            # Pod is already terminating (async delete in progress) — wait for reconcile.
            if meta.get("deletionTimestamp"):
                _sync_worker_metadata_from_pod(worker, existing, uid, limits.plan)
                worker.status = WorkerStatus.STOPPING
                worker.last_error = (
                    f"Waiting for previous worker Pod to terminate before applying {limits.plan.value} plan."
                )
                db.session.commit()
                return worker

            # Recover from terminated Pods by replacing them with the user's current plan.
            if phase in ("Failed", "Succeeded"):
                k8s.delete_pod(namespace, pod_name)
                existing = None
            elif pod_plan and pod_plan != limits.plan.value:
                active = resource_service.get_active_analysis_count(uid)
                if active > 0:
                    # Keep running Pod until active jobs finish; keep DB metadata honest to actual Pod.
                    _sync_worker_metadata_from_pod(worker, existing, uid, limits.plan)
                    status, err = _classify_pod_status(existing)
                    worker.status = status
                    worker.last_error = (
                        err
                        or f"Plan change to {limits.plan.value} deferred while {active} active job(s) complete."
                    )
                    db.session.commit()
                    activity_service.record_event(
                        uid,
                        "worker.plan_deferred",
                        f"Worker resize to {limits.plan.value} deferred ({active} active job(s) running)",
                        level="info",
                        details={"target_plan": limits.plan.value, "active_analyses": active},
                    )
                    return worker

                # Safe to replace: 0 active jobs.
                k8s.delete_pod(namespace, pod_name)
                manifest = build_worker_pod_manifest(uid, limits.plan)
                try:
                    k8s.create_pod(namespace, manifest)
                except K8sApiError as exc:
                    if exc.status_code == 409:
                        # Old Pod is still terminating asynchronously in Kubernetes.
                        still_there = k8s.get_pod(namespace, pod_name)
                        if still_there is not None:
                            _sync_worker_metadata_from_pod(worker, still_there, uid, limits.plan)
                            still_plan = ((still_there.get("metadata") or {}).get("labels") or {}).get(PLAN_LABEL)
                            if still_plan == limits.plan.value:
                                status, err = _classify_pod_status(still_there)
                                worker.status = status
                                worker.last_error = err
                                db.session.commit()
                                return worker
                        worker.status = WorkerStatus.STOPPING
                        worker.last_error = (
                            f"Waiting for previous worker Pod to terminate before applying {limits.plan.value} plan."
                        )
                        db.session.commit()
                        return worker
                    # Creation failed after deleting old Pod: record accurate unavailable status.
                    worker.status = WorkerStatus.UNAVAILABLE
                    worker.last_error = f"Failed to create {limits.plan.value} worker Pod: {exc}"[:256]
                    db.session.commit()
                    activity_service.record_event(
                        uid,
                        "worker.unavailable",
                        f"Failed to replace worker for {limits.plan.value} plan: {exc}",
                        level="error",
                        details={"target_plan": limits.plan.value},
                    )
                    return worker

                _apply_plan_metadata(worker, limits, uid)
                worker.status = WorkerStatus.STARTING
                worker.last_error = None
                db.session.commit()
                activity_service.record_event(
                    uid,
                    "worker.replaced",
                    f"Analysis worker replaced for {limits.plan.value} plan "
                    f"({limits.cpu_limit_k8s} CPU, {limits.memory_limit_k8s}, concurrency={limits.max_concurrent_analyses})",
                    level="info",
                    details={
                        "plan": limits.plan.value,
                        "cpu_request": limits.cpu_request_k8s,
                        "cpu_limit": limits.cpu_limit_k8s,
                        "memory_request": limits.memory_request_k8s,
                        "memory_limit": limits.memory_limit_k8s,
                        "concurrency": limits.max_concurrent_analyses,
                    },
                )
                return worker
            else:
                # Pod matches target plan — reuse it and ensure DB metadata matches the Pod.
                _sync_worker_metadata_from_pod(worker, existing, uid, limits.plan)
                status, err = _classify_pod_status(existing)
                worker.status = status
                worker.last_error = err
                db.session.commit()
                return worker

        # No usable Pod exists — create one deterministically for the user's current plan.
        manifest = build_worker_pod_manifest(uid, limits.plan)
        try:
            k8s.create_pod(namespace, manifest)
        except K8sApiError as exc:
            if exc.status_code == 409:
                pod = k8s.get_pod(namespace, pod_name)
                if pod is not None:
                    _sync_worker_metadata_from_pod(worker, pod, uid, limits.plan)
                    status, err = _classify_pod_status(pod)
                    worker.status = status
                    worker.last_error = err
                else:
                    worker.status = WorkerStatus.STARTING
                    worker.last_error = None
                db.session.commit()
                return worker
            raise

        _apply_plan_metadata(worker, limits, uid)
        worker.status = WorkerStatus.STARTING
        worker.last_error = None
        db.session.commit()
        activity_service.record_event(
            uid,
            "worker.starting",
            f"Dedicated analysis worker starting ({limits.plan.value} plan, {limits.cpu_limit_k8s} CPU, {limits.memory_limit_k8s})",
            level="info",
            details={"plan": limits.plan.value, "concurrency": limits.max_concurrent_analyses},
        )
        return worker
    except K8sApiError as exc:
        logger.warning("Failed to ensure worker Pod for user %s: %s", str(uid)[:8], exc)
        if worker.plan is None:
            _apply_plan_metadata(worker, limits, uid)
        worker.status = WorkerStatus.UNAVAILABLE
        worker.last_error = str(exc)[:256]
        db.session.commit()
        activity_service.record_event(
            uid,
            "worker.unavailable",
            f"Analysis worker unavailable: {worker.last_error}",
            level="warning",
        )
        return worker


def sync_worker_for_user(
    user: User,
    *,
    client: K8sClient | None = None,
) -> UserWorker | None:
    """Reconcile a single user's worker after a plan change or active job completion.

    Safe no-op (returning ``None``) if K8s workers are disabled and no worker row exists,
    so non-K8s environments don't create noisy warnings or fake Pods.
    If a ``UserWorker`` row already exists while workers are disabled, updates its
    plan/resource metadata cleanly so DB never drifts from ``User.plan``.
    """
    uid = validate_user_uuid(user.id)
    row = db.session.get(UserWorker, uid)
    if not _ensure_enabled(client):
        if row is not None:
            _apply_plan_metadata(row, get_plan_limits(user.plan), uid)
            db.session.commit()
        return row
    return ensure_user_worker(user, client=client, touch_activity=False)


def get_worker_status(
    user: User,
    *,
    refresh: bool = False,
    client: K8sClient | None = None,
) -> dict[str, Any]:
    """Return user-safe worker provisioning status strictly scoped to *user*."""
    uid = validate_user_uuid(user.id)
    row = db.session.get(UserWorker, uid)
    limits = get_plan_limits(user.plan)

    if refresh and _ensure_enabled(client):
        k8s = client or get_k8s_client()
        if k8s is not None and row is not None and row.pod_name:
            try:
                pod = k8s.get_pod(current_app.config.get("K8S_NAMESPACE", "netscope"), row.pod_name)
                status, err = _classify_pod_status(pod)
                row.status = status
                row.last_error = err
                db.session.commit()
            except K8sApiError as exc:
                row.status = WorkerStatus.UNAVAILABLE
                row.last_error = str(exc)[:256]
                db.session.commit()

    if row is None:
        return {
            "status": WorkerStatus.UNAVAILABLE.value,
            "plan": limits.plan.value,
            "cpu_request": limits.cpu_request_k8s,
            "cpu_limit": limits.cpu_limit_k8s,
            "memory_request": limits.memory_request_k8s,
            "memory_limit": limits.memory_limit_k8s,
            "concurrency": limits.max_concurrent_analyses,
            "last_activity_at": None,
            "error": (
                "Per-user Kubernetes workers are disabled."
                if not current_app.config.get("PER_USER_WORKERS_ENABLED")
                else "Worker has not been provisioned yet."
            ),
        }
    return row.to_public_dict()


def cleanup_idle_workers(
    *,
    client: K8sClient | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Terminate idle managed user worker Pods that have zero active jobs."""
    summary = {"checked": 0, "deleted": 0, "skipped_active": 0, "errors": 0}
    if not _ensure_enabled(client):
        return summary
    k8s = client or get_k8s_client()
    if k8s is None:
        return summary

    namespace = current_app.config.get("K8S_NAMESPACE", "netscope")
    timeout_s = int(current_app.config.get("WORKER_INACTIVITY_TIMEOUT_SECONDS", 600))
    cutoff = (now or utcnow()) - timedelta(seconds=timeout_s)

    pods = k8s.list_pods(namespace, f"{MANAGED_BY_LABEL}={MANAGED_BY_VALUE}")
    for pod in pods:
        summary["checked"] += 1
        meta = pod.get("metadata") or {}
        pod_name = str(meta.get("name") or "")
        labels = meta.get("labels") or {}
        raw_uid = labels.get(USER_ID_LABEL)
        if not pod_name or not raw_uid:
            continue
        try:
            uid = validate_user_uuid(raw_uid)
        except ValueError:
            continue

        # Never terminate a Pod while the user has queued or processing analyses.
        active = resource_service.get_active_analysis_count(uid)
        if active > 0:
            summary["skipped_active"] += 1
            continue

        worker = db.session.get(UserWorker, uid)
        last_active = _safe_as_utc(worker.last_activity_at) if worker else None
        is_orphan = db.session.get(User, uid) is None
        is_idle = is_orphan or (last_active is not None and last_active <= cutoff)
        if not is_idle:
            continue

        try:
            if worker is not None:
                worker.status = WorkerStatus.STOPPING
                db.session.commit()
            k8s.delete_pod(namespace, pod_name)
            summary["deleted"] += 1
            if worker is not None and not is_orphan:
                worker.status = WorkerStatus.UNAVAILABLE
                worker.last_error = "Stopped after inactivity timeout; will restart on next login."
                db.session.commit()
                activity_service.record_event(
                    uid,
                    "worker.stopped",
                    "Idle analysis worker stopped after inactivity timeout",
                    level="info",
                )
        except K8sApiError as exc:
            logger.warning("Failed to delete idle worker Pod %s: %s", pod_name, exc)
            summary["errors"] += 1
    return summary


def reconcile_user_workers(*, client: K8sClient | None = None) -> dict[str, int]:
    """Reconcile DB worker records against live Kubernetes Pods and plan drift."""
    summary = {"reconciled": 0, "replaced": 0, "unavailable": 0}
    if not _ensure_enabled(client):
        return summary
    k8s = client or get_k8s_client()
    if k8s is None:
        return summary

    namespace = current_app.config.get("K8S_NAMESPACE", "netscope")
    rows = db.session.execute(db.select(UserWorker)).scalars().all()
    for row in rows:
        user = db.session.get(User, row.user_id)
        if user is None or not row.pod_name:
            continue
        summary["reconciled"] += 1
        try:
            pod = k8s.get_pod(namespace, row.pod_name)
            if pod is None:
                # Re-sync metadata/status if Pod is missing (e.g. previous deletion succeeded
                # while replacement creation failed) and recreate cleanly if idle/desired.
                row.status = WorkerStatus.UNAVAILABLE
                row.last_error = "Worker Pod not found in cluster."
                summary["unavailable"] += 1
                db.session.commit()
                if row.plan != user.plan:
                    ensure_user_worker(user, client=k8s, touch_activity=False)
                    summary["replaced"] += 1
                continue

            pod_plan = ((pod.get("metadata") or {}).get("labels") or {}).get(PLAN_LABEL)
            if (pod_plan and pod_plan != user.plan.value) or row.plan != user.plan:
                active = resource_service.get_active_analysis_count(user.id)
                if active == 0:
                    updated = ensure_user_worker(user, client=k8s, touch_activity=False)
                    if updated.plan == user.plan and updated.status in (
                        WorkerStatus.STARTING,
                        WorkerStatus.READY,
                    ):
                        summary["replaced"] += 1
                    continue

            _sync_worker_metadata_from_pod(row, pod, user.id, user.plan)
            status, err = _classify_pod_status(pod)
            row.status = status
            row.last_error = err
            db.session.commit()
        except K8sApiError as exc:
            row.status = WorkerStatus.UNAVAILABLE
            row.last_error = str(exc)[:256]
            summary["unavailable"] += 1
            db.session.commit()
    return summary


def delete_user_worker_if_safe(user_id: uuid.UUID, *, client: K8sClient | None = None) -> bool:
    """Best-effort delete of a user's worker Pod during user deletion (0 active jobs only)."""
    if not _ensure_enabled(client):
        return False
    k8s = client or get_k8s_client()
    if k8s is None:
        return False
    if resource_service.get_active_analysis_count(user_id) > 0:
        return False
    namespace = current_app.config.get("K8S_NAMESPACE", "netscope")
    pod_name = user_worker_pod_name(user_id)
    try:
        return k8s.delete_pod(namespace, pod_name)
    except K8sApiError as exc:
        logger.warning("Could not delete worker Pod %s during user deletion: %s", pod_name, exc)
        return False
