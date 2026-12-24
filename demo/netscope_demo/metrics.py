"""Read a fixed set of series from Prometheus for the "Collected data" tab."""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request

PROMETHEUS_URL = os.environ.get("NETSCOPE_PROMETHEUS_URL", "http://127.0.0.1:9090")
WINDOW_S = 1800
STEP_S = 15

_POD = 'namespace="netscope", pod=~"netscope-web-.*", container="web"'
_HPA = 'namespace="netscope", horizontalpodautoscaler="netscope-web-hpa"'

# (title, unit, label naming each line, PromQL). The browser cannot send its own queries.
QUERIES = (
    ("Available web pods", "pods", None,
     'kube_deployment_status_replicas_available{namespace="netscope", deployment="netscope-web"}'),
    ("Pods the HPA wants", "pods", None,
     f"kube_horizontalpodautoscaler_status_desired_replicas{{{_HPA}}}"),
    ("CPU used by each web pod", "cores", "pod",
     f"sum by (pod) (rate(container_cpu_usage_seconds_total{{{_POD}}}[1m]))"),
    ("Memory used by each web pod", "MiB", "pod",
     f"sum by (pod) (container_memory_working_set_bytes{{{_POD}}}) / 1048576"),
)


def _query(expr: str, start: float, end: float) -> list[dict]:
    args = urllib.parse.urlencode({"query": expr, "start": start, "end": end, "step": STEP_S})
    with urllib.request.urlopen(f"{PROMETHEUS_URL}/api/v1/query_range?{args}", timeout=5) as resp:  # noqa: S310
        return json.load(resp)["data"]["result"]


def collect() -> dict:
    end = time.time()
    start = end - WINDOW_S
    charts = []
    try:
        for title, unit, label, expr in QUERIES:
            series = [
                {
                    "name": r.get("metric", {}).get(label, "value") if label else "value",
                    "points": [[float(t), float(v)] for t, v in r.get("values", [])],
                }
                for r in _query(expr, start, end)
            ]
            charts.append({"title": title, "unit": unit, "query": expr, "series": series})
    except (OSError, ValueError, KeyError) as exc:
        return {"error": f"Cannot read Prometheus at {PROMETHEUS_URL}: {exc}", "charts": []}
    return {"error": None, "start": start, "end": end, "charts": charts}
