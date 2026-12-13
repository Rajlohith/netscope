# NetScope Monitoring (Prometheus and Grafana)

A lightweight monitoring stack for the local Minikube deployment, installed with Helm from the maintained `prometheus-community/kube-prometheus-stack` chart. Its purpose is to make the HorizontalPodAutoscaler visible: a provisioned Grafana dashboard, **NetScope Kubernetes Autoscaling**, shows replicas rising under load and falling afterwards.

No application code, Kubernetes manifest in `k8s/`, HPA setting (50% CPU, 1 to 5 replicas) or Ansible playbook was changed. Loki, Elasticsearch and other log tooling are intentionally not installed.

> **Status.** The configuration was checked statically (YAML, value keys against the chart, dashboard JSON, PromQL syntax, shell scripts) and the scripts were exercised against stub `kubectl`/`helm` commands. It has **not** been run against a live cluster. See [`../VALIDATION.md`](../VALIDATION.md) for exactly what was and was not checked, and run `scripts/verify.sh` on your cluster for the real result.

## Contents

- [What is installed](#what-is-installed)
- [Metrics Server and Prometheus are separate](#metrics-server-and-prometheus-are-separate)
- [Versions](#versions)
- [Prerequisites](#prerequisites)
- [Install](#install)
- [Open Grafana](#open-grafana)
- [The dashboard](#the-dashboard)
- [Watch autoscaling](#watch-autoscaling)
- [Upgrade, verify, remove](#upgrade-verify-remove)
- [Credentials](#credentials)
- [Resource footprint](#resource-footprint)
- [Troubleshooting](#troubleshooting)
- [Layout](#layout)

## What is installed

Namespace `monitoring`, Helm release `kube-prometheus-stack`:

| Component | State | Why |
|---|---|---|
| Prometheus Operator and Prometheus | **on** (24 h retention, 15 s scrape, no persistent volume) | Stores the metrics. |
| kube-state-metrics | **on**, limited to the `deployments`, `horizontalpodautoscalers` and `pods` collectors | Exports `kube_horizontalpodautoscaler_*` and `kube_deployment_*`. |
| kubelet / cAdvisor scraping | **on** (`/metrics/cadvisor` only) | Exports `container_cpu_usage_seconds_total`. |
| Grafana | **on**, ClusterIP only, Prometheus datasource and dashboard provisioned | Visualisation. |
| Alertmanager | off | No alert routing needed. |
| Node Exporter | off | Host metrics are not used. |
| Default rules and stock dashboards | off | They need recording rules that are not deployed. |
| API server, controller manager, scheduler, proxy, etcd, CoreDNS targets | off | Minikube binds several of them to localhost, so they would show as DOWN. |

## Metrics Server and Prometheus are separate

The HPA reads CPU from the Kubernetes **Metrics API**, which Metrics Server serves (`kubectl top`). Prometheus is only an observer. This stack does not install `prometheus-adapter` and never touches Metrics Server in `kube-system`. `install.sh` refuses to run if the Metrics API is unavailable, and `verify.sh` and `remove.sh` check that it still works afterwards.

## Versions

Pinned in [`versions.env`](versions.env):

| Item | Version |
|---|---|
| Helm chart `prometheus-community/kube-prometheus-stack` | **96.2.1** |
| Prometheus Operator (chart appVersion) | v0.95.2 |
| kube-state-metrics (subchart 9.2.0) | 2.21.0 |
| Grafana (subchart 15.0.0) | version bundled with that subchart |
| Helm | 3.x (any recent 3.x release) |
| Kubernetes | 1.25 or newer (the chart's `kubeVersion` requirement) |

The chart version and its bundled component versions were read from the chart source in the `prometheus-community/helm-charts` repository. The dashboard's metric names were checked against the kube-state-metrics v2.21.0 documentation and source. If you change `CHART_VERSION`, re-run `scripts/verify.sh`: it tests every dashboard query against the installed exporter.

## Prerequisites

- Minikube running, `kubectl` context `minikube`, NetScope deployed (see [`../k8s/README.md`](../k8s/README.md) or `../ansible/`).
- Metrics Server enabled: `minikube addons enable metrics-server`.
- `helm` 3.x, `kubectl`, `openssl`, `jq` and `curl` on your PATH.
- About 1 GiB of free memory in the cluster. Minikube with 4 GiB or more is recommended.
- Network access to `https://prometheus-community.github.io/helm-charts` and the container registries the chart pulls from.

Run every command from the repository root.

## Install

```bash
monitoring/scripts/install.sh
monitoring/scripts/verify.sh
```

`install.sh` is idempotent. It checks the context and the Metrics API, adds the Helm repository, confirms the pinned chart version exists, creates the namespace, generates the Grafana login (first run only), runs `helm upgrade --install --wait`, applies the dashboard ConfigMap and waits for Prometheus.

To use another kubectl context set `NETSCOPE_KUBE_CONTEXT=<name>`.

## Open Grafana

Grafana is a ClusterIP Service; nothing is exposed outside the cluster.

```bash
monitoring/scripts/grafana-access.sh          # forwards http://localhost:3000
monitoring/scripts/grafana-access.sh --show   # prints the generated user and password
```

Open <http://localhost:3000>, sign in as `admin` with the printed password and open **Dashboards → NetScope Kubernetes Autoscaling**. Use `GRAFANA_LOCAL_PORT=3100` for another local port.

## The dashboard

Provisioned from [`grafana/dashboards/netscope-autoscaling.json`](grafana/dashboards/netscope-autoscaling.json) (uid `netscope-autoscaling`), default range 30 minutes, refresh 10 s. Every query filters on namespace `netscope` and Deployment `netscope-web`. HPA series are restricted to the HPA whose scale target is that Deployment, by joining with `kube_horizontalpodautoscaler_info{scaletargetref_kind="Deployment", scaletargetref_name="netscope-web"}`.

| Panel | Metric | Source |
|---|---|---|
| HPA desired replicas (dashed line: HPA max) | `kube_horizontalpodautoscaler_status_desired_replicas`, `kube_horizontalpodautoscaler_spec_max_replicas` | kube-state-metrics |
| HPA current replicas | `kube_horizontalpodautoscaler_status_current_replicas` | kube-state-metrics |
| Available web pods | `kube_deployment_status_replicas_available{deployment="netscope-web"}` | kube-state-metrics |
| Web pod CPU usage (one line per pod, in cores) | `rate(container_cpu_usage_seconds_total{container="web"}[$__rate_interval])` | kubelet cAdvisor |
| Average CPU utilisation vs HPA target (supporting panel) | `kube_horizontalpodautoscaler_status_target_metric` and `..._spec_target_metric` (`metric_name="cpu"`, `metric_target_type="utilization"`) | kube-state-metrics |

The four required panels are the first four. The fifth is added because it shows *why* the HPA scales: the target line is read from the live HPA spec, not hard-coded. Replica panels use stepped lines with markers and an integer axis, so each increase and decrease is a visible step.

## Watch autoscaling

1. Open the dashboard.
2. Start the demo (`./demo.sh`, then press **Start Demo** in the control panel; see the main README, "Interactive autoscaling demo") or the Locust test from [`../k8s/README.md`](../k8s/README.md). Send load through the NodePort (as `demo.sh` does), not through `kubectl port-forward`, which reaches a single pod.
3. Expect, in this order: CPU utilisation above the target, *desired* replicas stepping up (to at most 5), *current* and *available* following a little later as pods start, CPU per pod falling as load spreads.
4. After the load stops, *desired* replicas drop only after the HPA's default 300 s scale-down stabilisation window, then *available* pods follow. Allow about six minutes.

## Anonymous Viewer access (no login prompt)

For the demo the dashboard must open straight from its URL, so the values file enables Grafana's anonymous access with the **Viewer** role only (`grafana.grafana.ini` in `helm/kube-prometheus-stack-values.yaml`):

```ini
[auth.anonymous]
enabled = true
org_role = Viewer
[auth]
disable_login_form = false
[users]
viewers_can_edit = false
```

- Anonymous visitors can look at dashboards. They cannot edit, create or administer anything (no Editor or Admin role is granted).
- The `admin` account and the login page keep working; the generated password and its file `~/.config/netscope-monitoring/grafana-admin.env` are unchanged.
- Grafana stays a `ClusterIP` Service with no NodePort and no Ingress. `grafana-access.sh`, `verify.sh` and `demo.sh` forward it with `kubectl port-forward --address 127.0.0.1`, so only your own machine can reach it. Anyone with a shell on this machine can open `http://localhost:3000` as a Viewer while a forward is running.
- Exact dashboard URL: `http://localhost:3000/d/netscope-autoscaling/netscope-kubernetes-autoscaling?from=now-5m&to=now&timezone=browser&refresh=5s`
- `verify.sh` checks this (function `check_grafana_anonymous` in `scripts/common.sh`): the dashboard URL answers HTTP 200 and does not redirect to `/login`; an anonymous request can read the dashboard but `canEdit` and `canAdmin` are false; an anonymous write request and an anonymous admin request get 401 or 403 (the write probe sends an empty body, so it can never create anything); the login page is still served; and the admin login still works.

Applying the change to an existing installation is a normal `monitoring/scripts/install.sh` (or `upgrade.sh`) run; the Grafana pod restarts once. `demo.sh` does this for you only when it detects that the live `grafana.ini` lacks the setting; otherwise it does not reinstall anything.

## Upgrade, verify, remove

```bash
monitoring/scripts/upgrade.sh                    # apply versions.env and the values file again
monitoring/scripts/upgrade.sh --version 96.3.0   # try another chart version (update versions.env to keep it)
monitoring/scripts/verify.sh                     # exits 1 if any check fails
monitoring/scripts/remove.sh                     # asks before deleting
monitoring/scripts/remove.sh --yes --purge-crds  # non-interactive, also removes Operator CRDs
```

`verify.sh` is read-only. It checks: Metrics Server untouched; Helm release status and pinned chart version; every workload ready; Alertmanager, Node Exporter and Loki absent; Prometheus ready; `up == 1` for kube-state-metrics and kubelet cAdvisor; that each metric used by the dashboard exists; that each dashboard query executes (and returns data when NetScope and its HPA are deployed); Grafana health, the `prometheus` datasource, the provisioned dashboard, a query through Grafana's datasource proxy, and anonymous Viewer access plus the admin login (see above).

`remove.sh` deletes the dashboard ConfigMap, the Helm release, the Grafana login (unless `--keep-credentials`) and the `monitoring` namespace. It leaves the Prometheus Operator CRDs in place unless you pass `--purge-crds` (Helm never deletes CRDs; deleting them removes every ServiceMonitor, PrometheusRule and similar object in the cluster). It does not touch Metrics Server or the `netscope` namespace.

For chart upgrades across major versions, read the [chart's upgrade notes](https://github.com/prometheus-community/helm-charts/blob/main/charts/kube-prometheus-stack/README.md#upgrading-chart) first.

## Credentials

No password is stored in the repository, in `values.yaml` or in a ZIP.

- `install.sh` generates the Grafana admin password with `openssl rand -hex 16` and stores it in the Kubernetes Secret `netscope-grafana-admin` (namespace `monitoring`). The Helm values only name that Secret (`grafana.admin.existingSecret`).
- A convenience copy is written with mode `0600` to `~/.config/netscope-monitoring/grafana-admin.env`, **outside the repository**. Override the directory with `NETSCOPE_MONITORING_SECRETS_DIR`.
- Re-running `install.sh` or `upgrade.sh` keeps the existing Secret, so the login stays the same.
- To rotate the password: delete the Secret (`kubectl delete secret netscope-grafana-admin -n monitoring`) and the local file `~/.config/netscope-monitoring/grafana-admin.env`, run `install.sh`, then restart Grafana (`kubectl rollout restart deployment -n monitoring -l app.kubernetes.io/name=grafana`). Grafana keeps no persistent volume in this setup, so the new password is applied on restart.
- `.gitignore` and `.dockerignore` exclude credential files as a second line of defence.

## Resource footprint

Requests set in the values file: Prometheus 100m CPU / 400Mi, Prometheus Operator 20m / 64Mi, kube-state-metrics 10m / 32Mi, Grafana 50m / 128Mi, about 180m CPU and 630Mi memory in total, with memory limits on each. Prometheus data is in an `emptyDir`, so history is lost when its pod is recreated (acceptable for a demo; add `prometheus.prometheusSpec.storageSpec` to keep it). The chart's one-off certificate jobs for the operator's admission webhook run at install time and finish.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `install.sh`: Metrics API not available | `minikube addons enable metrics-server`, wait, then `kubectl top nodes`. |
| `install.sh`: chart version not found | `helm search repo prometheus-community/kube-prometheus-stack --versions`, then fix `CHART_VERSION` in `versions.env`. |
| `verify.sh`: kubelet cAdvisor target down | Open Prometheus targets (`kubectl port-forward -n monitoring svc/prometheus-operated 9090`, then `/targets`). On Minikube the kubelet must accept token authentication: `minikube start --extra-config=kubelet.authentication-token-webhook=true --extra-config=kubelet.authorization-mode=Webhook`. This is the usual cause of "401/403" on the kubelet target. |
| Web pod CPU panel is empty but HPA panels work | cAdvisor is not scraped (see the row above), or the pod name does not match `netscope-web-<hash>-<hash>`, or the container is no longer named `web`. |
| HPA panels are empty | The HPA does not exist or targets another Deployment: `kubectl get hpa -n netscope`. Allow up to about 30 s after install for the first scrape. |
| Dashboard missing in Grafana | `kubectl get cm -n monitoring -l grafana_dashboard=1`; look at the sidecar logs: `kubectl logs -n monitoring deploy/kube-prometheus-stack-grafana -c grafana-sc-dashboard`. |
| Prometheus pod `Pending` or `OOMKilled` | Not enough memory in Minikube. Give Minikube more (`minikube start --memory=4096`) or reduce `retention` in the values file. |
| Replica lines stay high after load stops | Expected for about 5 minutes (HPA scale-down stabilisation). |
| `remove.sh` leaves CRDs | By design; pass `--purge-crds` if no other stack uses them. |

## Layout

```text
monitoring/
├── README.md
├── versions.env                       # chart version pin, release and namespace names
├── helm/
│   └── kube-prometheus-stack-values.yaml
├── grafana/
│   ├── kustomization.yaml             # builds the labelled dashboard ConfigMap
│   └── dashboards/
│       └── netscope-autoscaling.json
└── scripts/
    ├── common.sh                      # shared helpers (sourced)
    ├── install.sh
    ├── upgrade.sh
    ├── verify.sh
    ├── remove.sh
    └── grafana-access.sh
```
