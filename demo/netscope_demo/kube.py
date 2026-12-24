"""Thin kubectl wrapper. It can read the HPA and Deployment and patch the HPA, nothing else.

There is deliberately no scale, apply, delete or Deployment-patch helper: the
Horizontal Pod Autoscaler alone decides the replica count during a demo.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass

from .config import DEPLOYMENT, EXPECTED_CONTEXT, HPA, NAMESPACE


class KubectlError(RuntimeError):
    pass


@dataclass
class ClusterState:
    hpa_min: int
    hpa_max: int
    cpu_target: int | None
    hpa_desired: int
    hpa_current: int
    cpu_utilization: int | None
    metric_index: int | None
    ready_replicas: int
    available_replicas: int
    spec_replicas: int

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("metric_index", None)
        return d

    def settled_at(self, replicas: int) -> bool:
        """Scale-down condition: desired == current == ready == replicas."""
        return (
            self.hpa_desired == replicas
            and self.hpa_current == replicas
            and self.ready_replicas == replicas
        )


def find_cpu_metric_index(hpa: dict) -> int | None:
    for i, m in enumerate(hpa.get("spec", {}).get("metrics", []) or []):
        res = m.get("resource") or {}
        if m.get("type") == "Resource" and res.get("name") == "cpu" and (
            (res.get("target") or {}).get("type") == "Utilization"
        ):
            return i
    return None


def parse_cluster(items: list[dict]) -> ClusterState:
    hpa = next((i for i in items if i.get("kind") == "HorizontalPodAutoscaler"), None)
    dep = next((i for i in items if i.get("kind") == "Deployment"), None)
    if hpa is None:
        raise KubectlError(f"HPA {HPA} not found in namespace {NAMESPACE}")
    if dep is None:
        raise KubectlError(f"Deployment {DEPLOYMENT} not found in namespace {NAMESPACE}")
    idx = find_cpu_metric_index(hpa)
    spec = hpa.get("spec", {})
    status = hpa.get("status", {})
    target = None
    if idx is not None:
        target = spec["metrics"][idx]["resource"]["target"].get("averageUtilization")
    cpu_now = None
    for m in status.get("currentMetrics", []) or []:
        res = m.get("resource") or {}
        if m.get("type") == "Resource" and res.get("name") == "cpu":
            cpu_now = (res.get("current") or {}).get("averageUtilization")
    dstatus = dep.get("status", {})
    return ClusterState(
        hpa_min=int(spec.get("minReplicas", 1)),
        hpa_max=int(spec.get("maxReplicas", 0)),
        cpu_target=target,
        hpa_desired=int(status.get("desiredReplicas", 0) or 0),
        hpa_current=int(status.get("currentReplicas", 0) or 0),
        cpu_utilization=cpu_now,
        metric_index=idx,
        ready_replicas=int(dstatus.get("readyReplicas", 0) or 0),
        available_replicas=int(dstatus.get("availableReplicas", 0) or 0),
        spec_replicas=int(dep.get("spec", {}).get("replicas", 0) or 0),
    )


class Kubectl:
    def __init__(self, binary: str | None = None, timeout: float = 20.0):
        self.binary = binary or os.environ.get("NETSCOPE_KUBECTL") or "kubectl"
        self.timeout = timeout

    def available(self) -> bool:
        return shutil.which(self.binary) is not None or os.access(self.binary, os.X_OK)

    def run(self, *args: str, timeout: float | None = None) -> str:
        try:
            proc = subprocess.run(
                [self.binary, *args],
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise KubectlError(f"kubectl not found: {self.binary}") from exc
        except subprocess.TimeoutExpired as exc:
            raise KubectlError(f"kubectl {' '.join(args[:2])} timed out") from exc
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip().splitlines()
            raise KubectlError(msg[-1] if msg else f"kubectl exited with {proc.returncode}")
        return proc.stdout

    def current_context(self) -> str:
        return self.run("config", "current-context").strip()

    def require_context(self, expected: str | None = None) -> None:
        expected = expected or os.environ.get("NETSCOPE_KUBE_CONTEXT") or EXPECTED_CONTEXT
        current = self.current_context()
        if current != expected:
            raise KubectlError(
                f"kubectl context is '{current}', expected '{expected}'. "
                f"Run: kubectl config use-context {expected}"
            )

    def read_cluster(self) -> ClusterState:
        out = self.run(
            "get", f"hpa/{HPA}", f"deployment/{DEPLOYMENT}", "-n", NAMESPACE, "-o", "json"
        )
        try:
            data = json.loads(out)
        except json.JSONDecodeError as exc:
            raise KubectlError("kubectl returned invalid JSON") from exc
        items = data.get("items") if data.get("kind") == "List" else [data]
        return parse_cluster(items or [])

    def patch_hpa(self, max_replicas: int, cpu_target: int, metric_index: int, min_replicas: int | None = None) -> None:
        """Set maxReplicas and the CPU utilisation target with a guarded JSON patch."""
        ops = [
            {"op": "test", "path": f"/spec/metrics/{metric_index}/resource/name", "value": "cpu"},
            {"op": "replace", "path": "/spec/maxReplicas", "value": int(max_replicas)},
            {
                "op": "replace",
                "path": f"/spec/metrics/{metric_index}/resource/target/averageUtilization",
                "value": int(cpu_target),
            },
        ]
        if min_replicas is not None:
            ops.append({"op": "replace", "path": "/spec/minReplicas", "value": int(min_replicas)})
        self.run(
            "patch", f"hpa/{HPA}", "-n", NAMESPACE, "--type", "json", "-p", json.dumps(ops)
        )
