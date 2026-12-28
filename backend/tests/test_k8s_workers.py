import uuid
from datetime import timedelta
from pathlib import Path

from app.extensions import db
from app.models.capture import CaptureStatus
from app.orm import CaptureRecord, User, UserWorker, WorkerStatus
from app.orm.user import utcnow
from app.plans import (
    UserPlan,
    get_plan_limits,
    user_queue_name,
    user_worker_pod_name,
)
from app.services import k8s_worker_manager
from app.services.k8s_worker_manager import K8sApiError, MANAGED_BY_LABEL, MANAGED_BY_VALUE, PLAN_LABEL
from app.services.resource_service import set_user_plan
from tests.conftest import register, upload


class FakeK8sClient:
    """In-memory Kubernetes Pods API double for deterministic unit testing."""

    def __init__(self) -> None:
        self.pods: dict[tuple[str, str], dict] = {}
        self.created: list[dict] = []
        self.deleted: list[str] = []
        self.fail_next: K8sApiError | None = None
        self.fail_all: K8sApiError | None = None

    def _maybe_fail(self) -> None:
        if self.fail_all is not None:
            raise self.fail_all
        if self.fail_next is not None:
            exc = self.fail_next
            self.fail_next = None
            raise exc

    def get_pod(self, namespace: str, name: str):
        self._maybe_fail()
        return self.pods.get((namespace, name))

    def list_pods(self, namespace: str, label_selector: str):
        self._maybe_fail()
        key, value = label_selector.split("=", 1)
        return [
            pod
            for (ns, _name), pod in self.pods.items()
            if ns == namespace and (pod.get("metadata", {}).get("labels") or {}).get(key) == value
        ]

    def create_pod(self, namespace: str, manifest: dict):
        self._maybe_fail()
        name = manifest["metadata"]["name"]
        if (namespace, name) in self.pods:
            raise K8sApiError("already exists", status_code=409)
        pod = {
            **manifest,
            "status": {"phase": "Pending", "conditions": [{"type": "Ready", "status": "False"}]},
        }
        self.pods[(namespace, name)] = pod
        self.created.append(manifest)
        return pod

    def delete_pod(self, namespace: str, name: str) -> bool:
        self._maybe_fail()
        self.deleted.append(name)
        return self.pods.pop((namespace, name), None) is not None

    def mark_ready(self, namespace: str, name: str) -> None:
        self.pods[(namespace, name)]["status"] = {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
        }


def _enable_workers(app) -> FakeK8sClient:
    fake = FakeK8sClient()
    app.config["PER_USER_WORKERS_ENABLED"] = True
    app.config["K8S_NAMESPACE"] = "netscope"
    app.config["WORKER_INACTIVITY_TIMEOUT_SECONDS"] = 300
    app.extensions["k8s_client"] = fake
    return fake


def test_deterministic_names_and_manifest_isolation(app):
    uid = uuid.uuid4()
    pod_name = user_worker_pod_name(uid)
    queue = user_queue_name(uid)

    assert len(pod_name) <= 63
    assert pod_name == f"netscope-worker-{uid}"
    assert queue == f"netscope.user.{uid}"

    free_manifest = k8s_worker_manager.build_worker_pod_manifest(uid, UserPlan.FREE)
    free_limits = get_plan_limits(UserPlan.FREE)
    assert free_manifest["spec"]["automountServiceAccountToken"] is False
    c_free = free_manifest["spec"]["containers"][0]
    assert f"--queues={queue}" in c_free["command"]
    assert f"--concurrency={free_limits.max_concurrent_analyses}" in c_free["command"]
    assert c_free["resources"]["requests"]["cpu"] == free_limits.cpu_request_k8s
    assert c_free["resources"]["limits"]["cpu"] == free_limits.cpu_limit_k8s
    assert c_free["resources"]["requests"]["memory"] == free_limits.memory_request_k8s
    assert c_free["resources"]["limits"]["memory"] == free_limits.memory_limit_k8s
    assert c_free["volumeMounts"][0]["subPath"] == str(uid)
    assert c_free["volumeMounts"][0]["mountPath"] == f"/data/uploads/{uid}"

    pro_manifest = k8s_worker_manager.build_worker_pod_manifest(uid, UserPlan.PRO)
    pro_limits = get_plan_limits(UserPlan.PRO)
    c_pro = pro_manifest["spec"]["containers"][0]
    assert f"--concurrency={pro_limits.max_concurrent_analyses}" in c_pro["command"]
    assert c_pro["resources"]["limits"]["cpu"] == pro_limits.cpu_limit_k8s
    assert c_pro["resources"]["limits"]["memory"] == pro_limits.memory_limit_k8s


def test_login_provisions_once_reuses_pod_and_isolates_users(app, client, make_client):
    fake = _enable_workers(app)

    assert register(client, "alice@example.com").status_code == 201
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    alice_pod = user_worker_pod_name(alice.id)
    assert ("netscope", alice_pod) in fake.pods
    assert len(fake.created) == 1

    # Pod becomes ready; repeated login + logout MUST reuse the same Pod.
    fake.mark_ready("netscope", alice_pod)
    client.post("/api/v1/auth/logout")
    assert ("netscope", alice_pod) in fake.pods  # logout does NOT delete Pod

    relogin = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@example.com", "password": "Tr0ub4dor&Horse!"},
    )
    assert relogin.status_code == 200
    assert len(fake.created) == 1  # reused, no duplicate Pod created!

    # /auth/me exposes user-safe worker status without internal pod/K8s credentials.
    worker_info = client.get("/api/v1/auth/me").get_json()["resources"]["worker"]
    assert worker_info["status"] == "ready"
    assert worker_info["cpu_limit"] == "500m"
    assert worker_info["memory_limit"] == "512Mi"
    assert "pod_name" not in worker_info
    assert "token" not in worker_info

    # User B gets a separate Pod.
    bob = make_client()
    assert register(bob, "bob@example.com").status_code == 201
    bob_user = db.session.execute(db.select(User).filter_by(email="bob@example.com")).scalar_one()
    bob_pod = user_worker_pod_name(bob_user.id)
    assert bob_pod != alice_pod
    assert ("netscope", bob_pod) in fake.pods
    assert len(fake.created) == 2


def test_per_user_queue_routing_and_shared_fallback(app, auth_client, make_client, pcap_bytes, monkeypatch):
    from app.workers.tasks import analyze_capture

    routed: list[tuple[str, int]] = []
    monkeypatch.setattr(
        analyze_capture,
        "apply_async",
        lambda *args, **kwargs: routed.append((kwargs.get("queue"), kwargs.get("priority"))),
    )

    # Default fallback uses shared queue when per-user workers are disabled.
    app.config["PER_USER_WORKERS_ENABLED"] = False
    app.config["USE_USER_QUEUES"] = False
    upload(auth_client, pcap_bytes, "shared.pcap")
    assert routed[-1][0] == "celery"

    # When enabled, each user's job routes EXCLUSIVELY to their own queue.
    _enable_workers(app)
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    bob = make_client()
    register(bob, "bob@example.com")
    bob_user = db.session.execute(db.select(User).filter_by(email="bob@example.com")).scalar_one()

    # Clear Alice's queued job from above first.
    db.session.execute(db.update(CaptureRecord).values(status=CaptureStatus.COMPLETED))
    db.session.commit()

    upload(auth_client, pcap_bytes, "a.pcap")
    assert routed[-1][0] == user_queue_name(alice.id)
    assert routed[-1][1] == get_plan_limits(UserPlan.FREE).celery_priority

    set_user_plan("bob@example.com", "pro")
    upload(bob, pcap_bytes, "b.pcap")
    assert routed[-1][0] == user_queue_name(bob_user.id)
    assert routed[-1][1] == get_plan_limits(UserPlan.PRO).celery_priority


def test_plan_change_replaces_pod_safely_only_when_idle(app, auth_client, pcap_bytes, monkeypatch):
    from app.workers.tasks import analyze_capture

    monkeypatch.setattr(analyze_capture, "apply_async", lambda *a, **k: None)
    fake = _enable_workers(app)

    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    pod_name = user_worker_pod_name(alice.id)
    k8s_worker_manager.ensure_user_worker(alice, client=fake)
    fake.mark_ready("netscope", pod_name)

    # Active job present -> plan change does NOT kill running worker immediately.
    cap_id = upload(auth_client, pcap_bytes, "active.pcap").get_json()["capture"]["id"]
    set_user_plan("alice@example.com", "pro")
    db.session.refresh(alice)
    k8s_worker_manager.reconcile_user_workers(client=fake)
    assert fake.pods[("netscope", pod_name)]["metadata"]["labels"][PLAN_LABEL] == "free"
    assert pod_name not in fake.deleted

    # Once active job finishes, reconcile safely replaces Pod with Pro resources.
    rec = db.session.get(CaptureRecord, uuid.UUID(cap_id))
    rec.status = CaptureStatus.COMPLETED
    db.session.commit()

    summary = k8s_worker_manager.reconcile_user_workers(client=fake)
    assert summary["replaced"] == 1
    assert pod_name in fake.deleted
    assert fake.pods[("netscope", pod_name)]["metadata"]["labels"][PLAN_LABEL] == "pro"
    assert fake.pods[("netscope", pod_name)]["spec"]["containers"][0]["resources"]["limits"]["memory"] == "1Gi"


def test_idle_cleanup_protects_active_workers_and_cleans_idle(app, auth_client, make_client, pcap_bytes, monkeypatch):
    from app.workers.tasks import analyze_capture

    monkeypatch.setattr(analyze_capture, "apply_async", lambda *a, **k: None)
    fake = _enable_workers(app)

    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    bob = make_client()
    register(bob, "bob@example.com")
    bob_user = db.session.execute(db.select(User).filter_by(email="bob@example.com")).scalar_one()

    k8s_worker_manager.ensure_user_worker(alice, client=fake)
    k8s_worker_manager.ensure_user_worker(bob_user, client=fake)

    # Alice has an active job -> MUST NOT be terminated even when stale.
    upload(auth_client, pcap_bytes, "active.pcap")
    stale_time = utcnow() - timedelta(seconds=900)
    db.session.get(UserWorker, alice.id).last_activity_at = stale_time
    db.session.get(UserWorker, bob_user.id).last_activity_at = stale_time
    db.session.commit()

    summary = k8s_worker_manager.cleanup_idle_workers(client=fake)
    assert summary["deleted"] == 1
    assert summary["skipped_active"] == 1
    assert ("netscope", user_worker_pod_name(alice.id)) in fake.pods
    assert ("netscope", user_worker_pod_name(bob_user.id)) not in fake.pods
    assert db.session.get(UserWorker, bob_user.id).status == WorkerStatus.UNAVAILABLE


def test_k8s_api_failure_does_not_block_login(app, client):
    fake = _enable_workers(app)
    assert register(client, "resilient@example.com").status_code == 201
    client.post("/api/v1/auth/logout")

    fake.fail_all = K8sApiError("cluster unreachable")
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "resilient@example.com", "password": "Tr0ub4dor&Horse!"},
    )
    assert resp.status_code == 200
    worker_info = client.get("/api/v1/auth/me").get_json()["resources"]["worker"]
    assert worker_info["status"] == "unavailable"
    assert "cluster unreachable" in (worker_info["error"] or "")

    # Recovery: once K8s API comes back, /auth/me refresh detects the Pod again.
    fake.fail_all = None
    recovered = client.get("/api/v1/auth/me").get_json()["resources"]["worker"]
    assert recovered["status"] == "starting"


def test_rbac_manifest_is_least_privilege():
    rbac = (Path(__file__).resolve().parents[2] / "k8s" / "rbac.yaml").read_text(encoding="utf-8")
    assert "kind: Role" in rbac
    assert "ClusterRole" not in rbac
    assert "cluster-admin" not in rbac
    assert "namespace: netscope" in rbac
    assert MANAGED_BY_LABEL and MANAGED_BY_VALUE


def test_set_user_plan_syncs_free_to_pro_and_pro_to_free_idempotently(app, client):
    fake = _enable_workers(app)
    assert register(client, "abhi@gmail.com").status_code == 201
    user = db.session.execute(db.select(User).filter_by(email="abhi@gmail.com")).scalar_one()
    pod_name = user_worker_pod_name(user.id)
    queue = user_queue_name(user.id)
    fake.mark_ready("netscope", pod_name)

    # Free -> Pro via set_user_plan (used by Operator Console & CLI)
    set_user_plan("abhi@gmail.com", "pro")
    worker = db.session.get(UserWorker, user.id)
    assert worker.plan == UserPlan.PRO
    assert worker.cpu_request == "200m"
    assert worker.cpu_limit == "1000m"
    assert worker.memory_request == "256Mi"
    assert worker.memory_limit == "1Gi"
    assert worker.concurrency == 2
    assert worker.queue_name == queue
    assert worker.pod_name == pod_name

    pod = fake.pods[("netscope", pod_name)]
    c = pod["spec"]["containers"][0]
    assert pod["metadata"]["labels"][PLAN_LABEL] == "pro"
    assert c["resources"]["requests"] == {"cpu": "200m", "memory": "256Mi"}
    assert c["resources"]["limits"] == {"cpu": "1000m", "memory": "1Gi"}
    assert "--concurrency=2" in c["command"]
    assert f"--queues={queue}" in c["command"]
    assert c["volumeMounts"][0]["subPath"] == str(user.id)

    # Repeating set_user_plan("pro") & reconcile is idempotent (no churn).
    fake.mark_ready("netscope", pod_name)
    created_before = len(fake.created)
    set_user_plan("abhi@gmail.com", "pro")
    k8s_worker_manager.reconcile_user_workers(client=fake)
    assert len(fake.created) == created_before

    # Pro -> Free downgrades UserWorker and Pod cleanly.
    set_user_plan("abhi@gmail.com", "free")
    worker = db.session.get(UserWorker, user.id)
    assert worker.plan == UserPlan.FREE
    assert worker.cpu_request == "100m"
    assert worker.cpu_limit == "500m"
    assert worker.memory_request == "192Mi"
    assert worker.memory_limit == "512Mi"
    assert worker.concurrency == 1
    assert fake.pods[("netscope", pod_name)]["metadata"]["labels"][PLAN_LABEL] == "free"


def test_approve_upgrade_request_syncs_worker_to_pro(app, auth_client):
    from app.services import upgrade_service

    fake = _enable_workers(app)
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    pod_name = user_worker_pod_name(alice.id)
    k8s_worker_manager.ensure_user_worker(alice, client=fake)
    fake.mark_ready("netscope", pod_name)

    created = auth_client.post("/api/v1/upgrade-requests", json={"transaction_reference": "UTR-SYNC"})
    req_id = created.get_json()["request"]["id"]

    upgrade_service.approve_request(req_id)

    worker = db.session.get(UserWorker, alice.id)
    assert worker.plan == UserPlan.PRO
    assert worker.cpu_limit == "1000m"
    assert worker.memory_limit == "1Gi"
    assert worker.concurrency == 2
    assert fake.pods[("netscope", pod_name)]["metadata"]["labels"][PLAN_LABEL] == "pro"


def test_active_job_deferral_keeps_worker_plan_honest_and_retries_on_completion(
    app, auth_client, pcap_bytes, monkeypatch
):
    from app.workers.tasks import _sync_worker_if_plan_drifted, analyze_capture

    monkeypatch.setattr(analyze_capture, "apply_async", lambda *a, **k: None)
    fake = _enable_workers(app)
    alice = db.session.execute(db.select(User).filter_by(email="alice@example.com")).scalar_one()
    pod_name = user_worker_pod_name(alice.id)
    k8s_worker_manager.ensure_user_worker(alice, client=fake)
    fake.mark_ready("netscope", pod_name)

    # Queue an active job, then upgrade Alice Free -> Pro.
    cap_id = upload(auth_client, pcap_bytes, "busy.pcap").get_json()["capture"]["id"]
    set_user_plan("alice@example.com", "pro")

    # DB metadata stays honest ('free') while the Free Pod is still serving the active job.
    worker = db.session.get(UserWorker, alice.id)
    assert worker.plan == UserPlan.FREE
    assert worker.status == WorkerStatus.READY
    assert fake.pods[("netscope", pod_name)]["metadata"]["labels"][PLAN_LABEL] == "free"
    assert pod_name not in fake.deleted

    # Job completes -> deferred sync hook replaces the Pod and updates UserWorker to 'pro'.
    rec = db.session.get(CaptureRecord, uuid.UUID(cap_id))
    rec.status = CaptureStatus.COMPLETED
    db.session.commit()
    _sync_worker_if_plan_drifted(alice.id)

    worker = db.session.get(UserWorker, alice.id)
    assert worker.plan == UserPlan.PRO
    assert worker.status == WorkerStatus.STARTING
    assert fake.pods[("netscope", pod_name)]["metadata"]["labels"][PLAN_LABEL] == "pro"


def test_failed_pod_replacement_records_unavailable_and_recovers_on_reconcile(app, client):
    fake = _enable_workers(app)
    assert register(client, "recover@example.com").status_code == 201
    user = db.session.execute(db.select(User).filter_by(email="recover@example.com")).scalar_one()
    pod_name = user_worker_pod_name(user.id)
    fake.mark_ready("netscope", pod_name)

    # Inject a failure on create_pod right after old Pod is deleted.
    orig_create = fake.create_pod

    def _fail_once(ns, manifest):
        fake.create_pod = orig_create
        raise K8sApiError("insufficient memory", status_code=503)

    fake.create_pod = _fail_once
    set_user_plan("recover@example.com", "pro")

    worker = db.session.get(UserWorker, user.id)
    assert worker.status == WorkerStatus.UNAVAILABLE
    assert worker.plan == UserPlan.FREE  # honest: Pro Pod was NOT created yet
    assert "insufficient memory" in (worker.last_error or "")

    # Next reconcile recovers cleanly and creates the Pro Pod.
    summary = k8s_worker_manager.reconcile_user_workers(client=fake)
    assert summary["replaced"] == 1
    worker = db.session.get(UserWorker, user.id)
    assert worker.plan == UserPlan.PRO
    assert worker.status == WorkerStatus.STARTING
    assert fake.pods[("netscope", pod_name)]["metadata"]["labels"][PLAN_LABEL] == "pro"
