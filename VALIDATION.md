# Phase 3 validation: interactive autoscaling demo

Scope: new `demo/` (control panel, tests), rewritten root `demo.sh`, Grafana anonymous-Viewer setting in `monitoring/helm/kube-prometheus-stack-values.yaml`, Grafana checks in `monitoring/scripts/common.sh` and `verify.sh`, `--address 127.0.0.1` on the Grafana port-forwards, a progress reporter in `load-testing/locustfile.py`, `.gitignore`, `.dockerignore`, documentation. Unchanged (file-by-file diff against the uploaded Phase 2 ZIP): application and backend code, frontend, migrations, `k8s/` manifests (HPA still 1 to 5 replicas, 50% CPU), `ansible/` playbooks and inventory, the Grafana dashboard JSON (UID `netscope-autoscaling` and all queries), Compose, Dockerfile.

**This has NOT been run on a real Minikube cluster.** The sandbox had no Minikube, Docker daemon, kubectl, browser or live Grafana/Prometheus. Everything below that says "fake" or "stub" used test doubles; it tests this project's logic, not Kubernetes behaviour.

## Actually run (sandbox)

| Check | How | Result |
|---|---|---|
| Shell syntax and lint | `bash -n` and ShellCheck 0.11 (`-S warning`) on `demo.sh`, all `monitoring/scripts/*.sh`, both test scripts | Pass |
| Python syntax | `py_compile` on the panel, package, tests and `locustfile.py` (Python 3.12) | Pass |
| JavaScript / HTML | `node --check` on `app.js`; test that every element id used by the JS exists in the HTML, tags balance, no external resources, no inline script or style (CSP-compatible) | Pass |
| Browser UI in a DOM | jsdom drove the real page against the real panel server and fake cluster (`demo/tests/ui_check.mjs`): 5 sliders with the documented min/max/default, immediate value display, presets, Restore Default Settings, controls disabled while running, Start/Stop button states, live metrics, Completed state, results card, closing banner | 23 of 23 pass |
| Slider boundaries and validation | `test_config.py`: every minimum, maximum and default accepted; one outside each boundary, zero, negatives and huge values rejected; booleans, floats, strings, null, lists, missing and unknown keys rejected; presets valid | Pass |
| HTTP API | `test_server.py`: loopback-only bind, foreign `Host` rejected, POST needs `application/json` and a same-origin `Origin`, 400 with per-field messages, 413 oversize, 409 when busy or when stopping while idle, security headers, no path traversal | Pass |
| Runner against a fake cluster | `test_runner.py` (16 tests): full run, HPA maximum respected, original HPA settings restored (including non-default originals), no `scale`, Deployment patch, apply or delete ever issued, Locust crash shown as an error and HPA restored, wrong kubectl context stops before any change, finite scale-down timeout (fails and still restores), wait for one-replica baseline, cancel while preparing, shutdown during load stops Locust and restores, recovery of settings left by a killed demo (and leaving them alone if someone else changed the HPA), failed restore reported | Pass |
| Real Locust 2.48.0 | `real_locust_check.py`: panel started the real `locust` with the project's `locustfile.py` against a local dummy server: live users, requests per second and totals reached the panel; SIGINT stop was graceful; run completed | Pass |
| Starting and stopping Locust | The above, plus the Ctrl+C and SIGTERM scenarios below (Locust process group gone, no orphans) | Pass |
| `demo.sh` end to end with stubs | `e2e_demo_sh.sh` runs the real `demo.sh`, panel and runner with stub `kubectl`, `minikube`, `helm`, `docker`, `ansible`, `xdg-open`, a fake Grafana on port 3000 and a fake Locust. Scenarios: (A) full run, Stop pressed, `demo.sh` exits by itself with results, three tabs opened with the exact Grafana URL, port-forward invoked with `--address 127.0.0.1`, NodePort taken from the Service, Ansible run three times with `-i inventory.ini`, HPA settings restored, no leftover processes, no password in output or runtime files; (B) Ctrl+C (SIGINT to the process group) during load; (C) SIGTERM to `demo.sh` during load; (D) Grafana redirecting to login stops the demo with a clear message and cleans up; (E) failing `verify.sh` stops before the panel; (F) a second complete run | All pass |
| Cleanup on Ctrl+C and failures | Scenarios B, C, D, E above: HPA restored, Locust, panel and port-forward gone | Pass |
| HPA restore | Runner tests and scenarios A, B, C, F | Pass |
| Grafana anonymous access logic | `test_grafana_check.sh` runs `check_grafana_anonymous` against a fake Grafana in three modes: Viewer (all checks pass), login redirect (fails), anonymous Editor (fails on `canEdit`, write and admin endpoints); wrong admin password fails | Pass |
| Helm values | Pinned chart `kube-prometheus-stack-96.2.1` (downloaded from the chart's GitHub release) with Helm 4.3.3: `helm lint` passes and `helm template` renders `[auth.anonymous] enabled = true, org_role = Viewer`, `disable_login_form = false`, `viewers_can_edit = false` in Grafana's `grafana.ini`; the Grafana Service renders as `ClusterIP`; the render contains no Ingress | Pass |
| Ansible | Ansible Core 2.21.7: `ansible-inventory` lists `localhost` in group `local`; `--syntax-check` of all three playbooks | Pass |
| YAML / JSON | yamllint on the values file; dashboard JSON parses | Pass |
| No manual scaling | A test greps all demo sources and `demo.sh` for `kubectl scale`; the fake cluster logs every kubectl call and the tests assert none is a scale, Deployment patch, apply or delete | Pass |

Reproduce: `python3 -m unittest discover -s demo/tests` (34 tests), `demo/tests/test_grafana_check.sh`, `demo/tests/e2e_demo_sh.sh` (needs `jq`; takes a few minutes), `node demo/tests/ui_check.mjs <url>` (needs `jsdom`; see `demo/tests/ui_serve.py`).

## Needs your Minikube cluster (not run)

```bash
minikube start && minikube addons enable metrics-server
./demo.sh
```

Specifically unverified:

- That the HPA really scales 1 to N to 1 under the Locust load through your NodePort, how long each step takes, and that the panel's Running / Scaling Up / Scaling Down states match what you see in Grafana. The fake cluster's scaling model is invented.
- `kubectl patch` of the HPA with a JSON patch (`maxReplicas` and the CPU `averageUtilization`) and `kubectl get hpa/... deployment/... -o json` as used by the panel, against your kubectl version.
- That `helm upgrade` with the new values restarts Grafana with anonymous Viewer access, and that Grafana 13.4.0 (chart 96.2.1) answers as the checks expect: HTTP 200 without redirect on the dashboard URL; `meta.canEdit` and `meta.canAdmin` false; 401/403 for an empty-body `POST /api/dashboards/db` and for `/api/admin/settings`; `/api/user` returning `isGrafanaAdmin: true` for admin. The fake Grafana encodes these assumptions; the real one may differ.
- `monitoring/scripts/verify.sh` itself (unchanged except for the added anonymous check and the `--address` flag) against a live stack, as in Phase 2.
- The `localhost` URL in a browser whose `localhost` resolves to `::1` first (the forward listens on IPv4 only; browsers fall back to IPv4).
- Fedora 45 KDE specifics: `xdg-open` opening three tabs in your default browser, `ss` output format for the loopback check, SELinux, firewalld.
- Idempotency of `demo.sh` against real Ansible (`changed=0` on repeat deploys), and the Ansible/`kubectl diff` behaviour that Phase 1 documents.
- Memory and CPU use on your Minikube size with Locust, Prometheus and Grafana running together.
- The 10-minute scale-down limit with your cluster's real timings (Kubernetes' default stabilisation window is 5 minutes).
- The load test's failure rate: Phase 1 recorded about 21% failed requests with an unestablished cause. This work does not investigate it; the panel shows failures as Locust reports them.

## Notes and behaviour to know

- The panel waits for `desired == current == ready == 1` and never longer than 600 s. On timeout the run is marked Failed, the HPA settings are restored anyway, and the panel stays open for a retry.
- After a successful run the panel closes after a grace period so the browser can show the results, and `demo.sh` then exits (0). Failed runs do not exit the script.
- `Restore Default Settings` resets the sliders only. The *HPA's* original settings are restored automatically after every run.
- `demo.sh` no longer needs `konsole`; the browser panel replaces the two watch terminals.
- Anonymous Viewer access lets any local user of the machine view the dashboard while a port-forward runs. Nothing is reachable from other machines through this setup.
- Test doubles live in `demo/tests/` (`fake_kubectl.py`, `fake_locust.py`, `fake_grafana.py`) and are included in the ZIP.

---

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
