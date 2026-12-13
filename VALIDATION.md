# Phase 2 fix: Prometheus readiness wait in `monitoring/scripts/install.sh`

**Problem.** The loop ran up to 60 times with a 10 s `kubectl wait` plus a 5 s sleep (up to about 15 minutes), and if Prometheus never became Ready the script carried on, printed "next steps" and exited 0.

**Change (only `install.sh` and this file).** The wait now uses a deadline of at most 300 s (5 minutes). If Prometheus is not Ready by then, the script prints `[FAIL]`, the Prometheus pod status (`kubectl get pods -o wide`), the last lines of `kubectl describe pods` and the 10 latest namespace events, then exits 1 with an error message. Nothing after the wait runs on failure. `PROMETHEUS_READY_TIMEOUT` (seconds) can only lower the limit; values above 300 are capped at 300. The script stays idempotent: the Helm release is left installed on timeout, the Grafana Secret is kept, and re-running continues from the same point.

## Actually run (sandbox, stub `kubectl`/`helm`, no cluster)

| Test | Result |
|---|---|
| `bash -n` and `shellcheck` on `install.sh` | Pass |
| Prometheus Ready immediately | "Prometheus is ready", exit 0 |
| Prometheus never Ready, limit lowered to 12 s | Exit 1 after 12 s; `[FAIL]` message, pod status, describe output and events printed; no success output |
| `PROMETHEUS_READY_TIMEOUT=9999` | Message reports a 300 s limit (cap applied; run interrupted after 3 s) |
| Re-run after the failed run, Prometheus now Ready | Exit 0 |
| Diff against the previous Phase 2 ZIP | Only `monitoring/scripts/install.sh` and `VALIDATION.md` differ |

Not run: a real 300 s timeout (the 5-minute limit was checked only through the capped value and the shortened run), and any behaviour on a real cluster. The earlier "Needs your Minikube environment" list below still applies.

---

# Phase 2 validation: monitoring stack

Scope: `monitoring/` (new), plus documentation and ignore-file updates. The application code, `k8s/` manifests (including the HPA: 50% CPU, 1 to 5 replicas; only `k8s/README.md` gained a pointer to the monitoring docs), `ansible/`, `demo.sh`, the Locust test, Compose and the Dockerfile are unchanged (confirmed by a file-by-file diff against the Phase 1 ZIP).

**This stack has not been run on a cluster.** The sandbox had no Kubernetes cluster, no Minikube and no Helm binary (the Helm download host and the chart repository were blocked), so nothing below was installed or scraped for real.

## Actually run (sandbox)

| Check | Result |
|---|---|
| Chart version and bundled components read from the chart source (`prometheus-community/helm-charts`) | kube-prometheus-stack 96.2.1; Prometheus Operator v0.95.2; kube-state-metrics subchart 9.2.0 (app 2.21.0); Grafana subchart 15.0.0 |
| Values file parses as YAML; every key path checked against the chart's own `values.yaml` (and the kube-state-metrics subchart's) | All found, except `grafana.resources`, a standard Grafana-subchart key whose defaults are not in the checked-out source |
| Metric names checked against the kube-state-metrics **v2.21.0** documentation and source | `kube_horizontalpodautoscaler_status_desired_replicas`, `_status_current_replicas`, `_spec_max_replicas`, `_info` (labels `scaletargetref_kind`, `scaletargetref_name`), `_spec_target_metric` and `_status_target_metric` (labels `metric_name`, `metric_target_type`; utilisation value is the percentage), `kube_deployment_status_replicas_available` all exist. `container_cpu_usage_seconds_total` is kept by the chart's cAdvisor relabelling (only the cfs-throttled, load-average, system and user CPU series are dropped) |
| Dashboard JSON valid; 7 queries parsed with the `promql-parser` library | Pass |
| Every query contains `namespace="netscope"` and `netscope-web` (checked by `verify.sh` logic and by hand) | Pass |
| `bash -n` and `shellcheck` on all scripts | Pass |
| All five scripts run against **stub** `kubectl`/`helm`/`curl` that return canned answers for a healthy cluster | `install`, `upgrade`, `remove --yes --purge-crds` completed; `verify.sh` reported all checks passed and, with the stub returning `up == 0`, reported failures and exited 1 |
| Generated Grafana credentials | Written with mode 600 outside the repository tree; `grafana-access.sh --show` printed them from the (stub) Secret |
| ZIP contents | No `.git`, virtual environments, caches, `node_modules`, `.env`, uploaded captures or credential files |

The stubs test the scripts' control flow and parsing, not Kubernetes or Prometheus behaviour.

## Needs your Minikube environment (not run)

```bash
minikube addons enable metrics-server
monitoring/scripts/install.sh      # helm upgrade --install (this is the first real `helm lint`/render)
monitoring/scripts/verify.sh       # readiness, targets, metric existence, all 7 queries, Grafana, provisioning
monitoring/scripts/grafana-access.sh
```

Specifically unverified:

- `helm lint` and `helm template` of the chart with this values file, and that chart 96.2.1 is published in the Helm repository index (`install.sh` checks and stops with a message if not).
- The Grafana subchart keys `grafana.resources`, `grafana.admin.*` and `grafana.sidecar.*` at subchart version 15.0.0.
- `kubectl apply -k monitoring/grafana` (kustomize ConfigMap generation) and the Grafana sidecar loading the dashboard.
- That the kubelet cAdvisor endpoint is reachable by Prometheus on your Minikube (needs kubelet token authentication; see the troubleshooting table in `monitoring/README.md`).
- That each PromQL query **evaluates** and returns the expected series. Syntax and label names were checked offline; `verify.sh` runs the real queries and fails if a query errors or, with NetScope deployed, returns nothing.
- Dashboard appearance and the rise and fall of the replica lines under the Locust load, including the 300 s scale-down delay.
- Prometheus, Grafana and kube-state-metrics readiness and memory use on your Minikube size.

## Notes

- The "Web pod CPU usage" panel selects pods with `pod=~"netscope-web-[a-z0-9]+-[a-z0-9]+"` and `container="web"` because cAdvisor series carry no Deployment label. It would need updating if the pod or container names change.
- `kube_horizontalpodautoscaler_info` and `_spec_target_metric` are marked experimental in kube-state-metrics 2.21.0; a future exporter version could rename them, which `verify.sh` would report.
- Prometheus data is kept in an `emptyDir` (no PVC) by design.

---

# Phase 1 validation

## Root cause

`ansible/inventory.ini` was correct, but `demo.sh` ran `ansible-playbook` from
`ansible/playbooks/`, where Ansible does not load `ansible/ansible.cfg`. With no
inventory, `hosts: local` matched nothing and the command still exited 0.

## Actually run (sandbox, ansible-core 2.21.7, Python 3.12)

Real Ansible, with **stand-in** `kubectl` and `minikube` scripts (no cluster).

| Check | Result |
|---|---|
| Original project, run from `ansible/playbooks/` | Reproduced: "no hosts matched", exit 0 |
| `--syntax-check`, all three playbooks | Pass |
| `ansible local --list-hosts`, from `ansible/` and with `-i` from the root | `localhost` |
| Playbook run without an inventory | Fails with a message, exit 2 |
| First deploy, then repeat deploy | Repeat: `changed=0`, no apply or delete |
| Simulated 4 replicas and NodePort | Both kept |
| Migration Job: running / failed / forced re-run | Waited / recreated / recreated |
| Missing image, wrong context | Stop with a message |
| `prerequisites.yml`, `verify.yml` | Pass |
| `demo.sh` from the packaged ZIP (GUI, curl, Locust also stubbed) | Reached the end, all three playbooks executed |
| `demo.sh` run a second time | One change: web manifest applied once after the switch to NodePort |
| `bash -n` and `shellcheck demo.sh` | Pass |
| `k8s/`, app sources, Locust test, Compose, Dockerfile | Unchanged |

`demo.sh` changes into `ansible/` and runs each playbook with `-i inventory.ini`.

## Needs your Minikube environment (not run)

```bash
cd ansible
ansible local --list-hosts
ansible-playbook -i inventory.ini playbooks/prerequisites.yml
ansible-playbook -i inventory.ini playbooks/deploy.yml
ansible-playbook -i inventory.ini playbooks/deploy.yml   # expect changed=0
ansible-playbook -i inventory.ini playbooks/verify.yml
cd .. && ./demo.sh
```

Also unverified: real `kubectl diff` output (the repeat-deploy result depends on
it), image build, HPA scaling under load, Ansible 2.22 and Fedora 45.

## Not in the ZIP

`.env`, uploaded captures (`backend/instance/`), `frontend/dist/` and caches.
Keep your originals. `compose.yaml` still contains its existing local-development
database password; it was left unchanged.
