# NetScope

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.1-000000?logo=flask&logoColor=white)
![Vue](https://img.shields.io/badge/Vue-3-4FC08D?logo=vuedotjs&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Celery](https://img.shields.io/badge/Celery-5.7-37814A?logo=celery&logoColor=white)
![Scapy](https://img.shields.io/badge/Scapy-2.8-1F6FEB)
![License](https://img.shields.io/badge/License-Apache_2.0-blue)

**A multi-user web platform for uploading and analysing PCAP/PCAPNG packet captures—with isolated per-user Kubernetes Celery workers, Free/Pro resource plans, Ansible automation, CPU-based web autoscaling, and Prometheus/Grafana monitoring.**

NetScope analyses uploaded capture files only. It does not sniff live network interfaces.

---

## Table of Contents

- [Project Overview](#project-overview)
- [Features](#features)
- [Technology Stack](#technology-stack)
- [Prerequisites](#prerequisites)
- [Setup and Deployment (Minikube + Ansible)](#setup-and-deployment-minikube--ansible)
- [Running the Demo](#running-the-demo)
- [Monitoring (Prometheus and Grafana)](#monitoring-prometheus-and-grafana)
- [Ansible Operations](#ansible-operations)
- [Local Development and Testing](#local-development-and-testing)
- [Project Structure](#project-structure)
- [Documentation](#documentation)
- [Limitations](#limitations)
- [License](#license)

---

## Project Overview

NetScope turns uploaded `.pcap`, `.pcapng`, and `.cap` captures into persistent, queryable analytics stored in PostgreSQL. Authenticated users upload captures through a Vue 3 web interface, background Celery workers process each capture in a single pass with Scapy, and results—packets, bidirectional flows, protocol breakdowns, TCP/DNS diagnostics, anomalies, charts, and CSV/PDF reports—are served directly from the database.

On Kubernetes (Minikube), NetScope separates **shared platform services** (`netscope-web`, `postgres`, `valkey`, fallback `netscope-worker`) from **dedicated per-user worker Pods** (`netscope-worker-<uuid>`) so each user's jobs run on an isolated Celery queue with plan-scoped CPU, memory, concurrency, and storage limits.

---

## Features

- **Authentication & security**
  - Immediate registration and login (no email verification link or SMTP setup required) with Flask-Login sessions (`HttpOnly`, `SameSite=Lax`, `Secure` in production) and Flask-WTF CSRF protection.
  - Server-side email validation: syntax/normalization, disposable-domain rejection, Damerau-Levenshtein typo suggestions (keeping custom and institutional domains such as `rvce.edu.in` supported), and optional DNS MX/A/AAAA checks.
  - Password policy: 8–128 characters, upper/lower/digit/special character requirements, no leading/trailing whitespace, offline blocklist support (`NETSCOPE_PASSWORD_BLOCKLIST_FILE`), email-derived rejection, and Werkzeug `scrypt:32768:8:1` hashing with transparent legacy-hash upgrade on login.
  - Sliding-window rate limiting on login, registration, and email validation. Planned password-reset design: [docs/password-reset-architecture.md](docs/password-reset-architecture.md).
- **Free & Pro resource plans** ([backend/app/plans.py](backend/app/plans.py))

  | Plan | Storage Quota | Concurrent Analyses | CPU Req / Limit | Memory Req / Limit | Celery Priority |
  |---|---:|---:|---:|---:|---|
  | **Free** | `500 MB` | `1` | `100m` / `500m` (`0.5`) | `192Mi` / `512Mi` | `6` (`normal`) |
  | **Pro** | `2 GB` | `2` | `200m` / `1000m` (`1.0`) | `256Mi` / `1Gi` | `0` (`high`) |

  - Manual Free-to-Pro upgrade request workflow with optional UPI reference (UTR) and owner-scoped screenshot evidence (PNG/JPG/JPEG, max `5 MB`), plus local CLI (`set-plan`, `upgrade-requests`, `approve-upgrade`, `reject-upgrade`) and desktop operator console ([operator_app.py](operator_app.py)).
- **PCAP analysis & reporting**
  - Streaming upload validation by content (magic bytes and record framing), SHA-256 hashing, per-user storage paths (`<UPLOAD_FOLDER>/<user_id>/<capture_id>.<pcap|pcapng>`), and strict owner-scoped API access (`404` on other users' captures).
  - Single-pass extraction for Ethernet, VLAN (802.1Q), IPv4/IPv6 (with extension-header skipping), TCP, UDP, ICMP/ICMPv6, ARP, DNS, HTTP, and signature/port-based application protocols; malformed packets are kept and tagged.
  - Bidirectional flow reconstruction, protocol distribution, throughput, packet-size statistics, time series, TCP retransmissions, handshake RTT, jitter, DNS transactions, reset/loss/window analysis, top talkers, direction classification, rule-based anomaly findings, capture comparison, and CSV/PDF exports.
  - Dashboard **Resource Panel** (live plan limits, usage, worker state) and PostgreSQL-backed **Live Activity Terminal** (1.5 s polling).
- **Per-user Celery workers & isolation**
  - On login, `netscope-web` provisions (or reuses) a dedicated Pod `netscope-worker-<uuid>` via strictly namespaced RBAC ([k8s/rbac.yaml](k8s/rbac.yaml): `pods` and `pods/status` only — no cluster-admin).
  - Each worker consumes only its owner's queue (`netscope.user.<uuid>`), mounts only `subPath: <user_id>` from `uploads-pvc`, sets `automountServiceAccountToken: false`, and enforces plan-specific concurrency, CPU, and memory.
  - Active jobs (`pending`/`processing`) protect worker Pods from deletion during idle cleanup or plan-change replacement. Idle workers exceeding `NETSCOPE_WORKER_INACTIVITY_TIMEOUT_SECONDS` (`300` s in Kubernetes) can be removed safely with `workers-cleanup` and restart automatically on next login.
- **Kubernetes autoscaling (HPA)**
  - [k8s/hpa.yaml](k8s/hpa.yaml) (`netscope-web-hpa`) scales **`netscope-web` only** (`minReplicas: 1`, `maxReplicas: 5`, `50%` CPU target, `0s` scale-up window, `30s` scale-down window). Per-user Celery worker Pods are application-managed, **not** scaled by HPA.

---

## Technology Stack

| Layer | Technologies |
|---|---|
| **Frontend** | Vue 3 (`^3.5`), Vue Router (`^4.5`), Pinia (`^3.0`), Chart.js (`4.4`), Axios (`^1.7`), Tailwind CSS (`3.4`), Vite (`^7.0`), Vitest (`^5.1`) |
| **Backend** | Python `>=3.12.16`, Flask (`3.1`), Flask-SQLAlchemy, Flask-Migrate (Alembic), Flask-Login, Flask-WTF, Pydantic, Gunicorn, Scapy (`2.8`), pandas, ReportLab |
| **Database** | PostgreSQL (`postgres:16-alpine` in Compose and Kubernetes; SQLite for automated tests) |
| **Queue & Workers** | Celery (`5.7`) + Valkey (`valkey/valkey:8-alpine`, Redis protocol) with priority steps `[0, 3, 6, 9]` |
| **Containers & Orchestration** | Docker (multi-stage [Dockerfile](Dockerfile)), Docker Compose ([compose.yaml](compose.yaml)), Kubernetes / Minikube ([k8s/](k8s/)) |
| **Automation** | Ansible Core (`ansible/`), CI/CD via GitHub Actions ([.github/workflows/ci-cd.yml](.github/workflows/ci-cd.yml)) |
| **Monitoring & Load Testing** | Prometheus + `kube-state-metrics` + Grafana via `prometheus-community/kube-prometheus-stack` `96.2.1` ([monitoring/](monitoring/)), Locust `2.48.0` in `.venv-locust/` ([load-testing/](load-testing/)) |

---

## Prerequisites

For Minikube deployment and the live demo on Linux (developed on Fedora with Docker):

- `docker` (running daemon; `deploy.yml` defaults to `--network=host` during builds)
- `minikube` (4 GiB+ RAM recommended when monitoring is installed)
- `kubectl`
- `ansible` / `ansible-playbook` (Ansible Core 2.22+)
- `helm` 3.x (for Prometheus/Grafana monitoring)
- `diff` (`diffutils`), `openssl`, `jq`, `curl`
- **Locust** in a dedicated virtual environment (git-ignored, kept separate from `.venv/` so `gevent` cannot conflict with NetScope dependencies):

```bash
python3 -m venv .venv-locust
.venv-locust/bin/pip install -r load-testing/requirements.txt
```

For local source development, you also need `uv` and Node.js (`^20.19.0 || >=22.12.0`).

---

## Setup and Deployment (Minikube + Ansible)

```bash
# 1. Start Minikube and enable Metrics Server (required for HPA and verify.yml)
minikube start
minikube addons enable metrics-server
kubectl config use-context minikube

# 2. First-time cluster only: create namespace and Secret (never commit secrets)
kubectl apply -f k8s/namespace.yaml
kubectl create secret generic netscope-secrets \
  --namespace netscope \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
  --from-literal=NETSCOPE_SECRET_KEY="$(openssl rand -hex 48)"

# 3. Run prerequisite checks, deploy (building & loading netscope:local), and verify
cd ansible
ansible-playbook playbooks/prerequisites.yml
ansible-playbook playbooks/deploy.yml -e build_image=true -e load_image=true
ansible-playbook playbooks/verify.yml
```

On a brand-new cluster, [k8s/web.yaml](k8s/web.yaml) creates `service/netscope-web` as `ClusterIP`. Patch it **once** to `NodePort` for direct host access:

```bash
kubectl patch svc netscope-web -n netscope -p '{"spec":{"type":"NodePort"}}'
ansible-playbook playbooks/deploy.yml
```

Subsequent deployments (`ansible-playbook playbooks/deploy.yml`) preserve the live `netscope-web` replica count (`> 1`), the `NodePort` Service, and existing `netscope.io/image-id` annotations. Migrations run automatically when Alembic revision files change (tracked via `netscope.io/migrations-hash`), when a new image is loaded, when a previous Job failed, or when `-e rerun_migrations=true` is passed.

---

## Running the Demo

Launch the automated end-to-end demo script from the repository root:

```bash
./full-demo.sh
```

**What `./full-demo.sh` does automatically:**
1. Runs preflight checks (tools, `.venv-locust/bin/locust`, required project files).
2. Starts Minikube if stopped, selects context `minikube`, and enables Metrics Server if needed.
3. Runs Ansible `prerequisites.yml`, `deploy.yml`, and `verify.yml` with concise output (full logs printed on failure).
4. Installs/applies and verifies Prometheus + Grafana, starts or reuses the `127.0.0.1`-only Grafana port-forward, and verifies anonymous `Viewer` access.
5. Displays current HPA status, per-user worker Pods (plan label, readiness, CPU/memory requests/limits), and PCAP log-monitoring commands.
6. Prints the **NetScope Demo Links** block for manual browser opening (no browsers are launched automatically):
   - **NetScope Application:** `http://<MINIKUBE_IP>:<NODEPORT>`
   - **Grafana Dashboard:** `http://localhost:<GRAFANA_PORT>/d/netscope-autoscaling/netscope-kubernetes-autoscaling`
   - **Grafana Home:** `http://localhost:<GRAFANA_PORT>`
7. Asks **one** question: `Run the Locust HPA demonstration? [y/N]`.
   - Answering **`y`** runs `.venv-locust/bin/locust -f load-testing/locustfile.py` against the live NodePort (defaults in `full-demo.sh`: **`200` users**, **`15` users/sec**, **`2m`** duration), monitors CPU%/desired/current/ready web Pods live, reports whether HPA reached `maxReplicas`, and automatically observes scale-down.
   - Answering **`n`** skips Locust and prints the final summary and links.

Override Locust settings via flags or environment variables:

```bash
./full-demo.sh --users 200 --spawn-rate 15 --duration 2m
./full-demo.sh --build-image --skip-monitoring --grafana-port 3100
```

Pressing `Ctrl+C` safely stops only processes started by `full-demo.sh` and never stops Minikube or deletes PVCs, databases, or Secrets.

- For a step-by-step live presenter runbook (including the two-browser Free/Pro walkthrough and PCAP analysis steps), see [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md).
- For the older interactive browser-based HPA control panel demo, `./demo.sh` remains available (see [demo/PRESENTATION.md](demo/PRESENTATION.md)).

---

## Monitoring (Prometheus and Grafana)

The `monitoring/` directory installs `prometheus-community/kube-prometheus-stack` `96.2.1` into namespace `monitoring` with Prometheus (24 h retention, `1GiB`, `emptyDir`), `kube-state-metrics` (`deployments`, `horizontalpodautoscalers`, `pods`), kubelet cAdvisor (`/metrics/cadvisor`), and Grafana (ClusterIP only, anonymous `Viewer` enabled, `allowUiUpdates: false`). Alertmanager, Node Exporter, Loki, and PVC metrics are intentionally not enabled/collected.

```bash
monitoring/scripts/install.sh                 # install Helm release + generate local Grafana Secret
kubectl apply -k monitoring/grafana           # apply/update provisioned dashboard ConfigMap
monitoring/scripts/verify.sh                  # verify targets, metrics, dashboard queries & anonymous access
monitoring/scripts/grafana-access.sh          # port-forward on http://localhost:3000
monitoring/scripts/grafana-access.sh --show   # print generated admin credentials
monitoring/scripts/remove.sh                  # remove monitoring stack (keeps netscope & Metrics Server)
```

Dashboard **NetScope Kubernetes Autoscaling** (`uid: netscope-autoscaling`) includes:
- **Autoscaling:** HPA desired/current replicas, available web pods, web pod CPU usage, average CPU utilization vs HPA target.
- **Pod Health:** Ready vs unavailable pods, ready pods and container restarts by component (`web`, `shared worker`, `per-user workers`, `postgres`, `valkey`).
- **CPU & Memory:** Component CPU and working-set memory usage.
- **Per-User Worker Visibility:** Aggregated ready/unavailable count, CPU, and memory (`total` / `avg` / `max`) without exposing user UUIDs in labels.
- **Supporting Services:** PostgreSQL and Valkey CPU and memory usage.

See [monitoring/README.md](monitoring/README.md) for details.

---

## Ansible Operations

All playbooks run locally against `localhost` and enforce the `minikube` context. Run from `ansible/` (or pass `-i ansible/inventory.ini` from the repository root):

| Playbook | Mode | Purpose |
|---|---|---|
| [prerequisites.yml](ansible/playbooks/prerequisites.yml) | Read-only | Checks tools, Minikube, context, namespace, `netscope-secrets` name (never values), image, PVCs, and Metrics Server. |
| [deploy.yml](ansible/playbooks/deploy.yml) | Mutating | Optional image build/load (`-e build_image=true -e load_image=true`, default `-e docker_build_network=host`), applies `configmap`, `rbac`, `storage`, `postgres`, `valkey`, auto-runs migrations on revision hash changes, preserves live replicas & `NodePort`, and verifies/prints the NodePort URL. |
| [verify.yml](ansible/playbooks/verify.yml) | Read-only | Asserts readiness of `netscope-web`, `postgres`, `valkey`, and `netscope-worker`, migration completion, namespaced RBAC scope, `/api/v1/health`, and `kubectl top pods`. |
| [workers.yml](ansible/playbooks/workers.yml) | Mutating | Runs `flask --app wsgi workers-reconcile` (default) and optional safe idle cleanup (`-e cleanup_idle_workers=true`, skipping workers with pending/processing jobs). |
| [diagnostics.yml](ansible/playbooks/diagnostics.yml) | Read-only | Reports Pods, workloads, `/api/v1/health`, RBAC names, Jobs, HPA, PVCs, metrics, Warning events, redacted error lines from recent logs, and non-sensitive `UserWorker` counts/drift. |

See [ansible/README.md](ansible/README.md) for variables, first-time setup, and troubleshooting.

---

## Local Development and Testing

For Docker Compose (PostgreSQL + Valkey + migrate + web + worker), copy [.env.example](.env.example) to `.env`, build `netscope:local`, and run `docker compose up` (see [compose.yaml](compose.yaml)).

```bash
# Backend unit and API tests (SQLite + eager Celery; skips Playwright if unavailable)
uv run pytest

# Backend tests only
uv run pytest backend/tests

# Frontend unit and component tests (Vitest) and production build
npm --prefix frontend test
npm --prefix frontend run build

# End-to-end browser tests (requires frontend/dist and Playwright Chromium)
uv run pytest tests/e2e

# Ansible syntax check across all playbooks
ansible-playbook -i ansible/inventory.ini \
  ansible/playbooks/prerequisites.yml ansible/playbooks/deploy.yml \
  ansible/playbooks/verify.yml ansible/playbooks/workers.yml \
  ansible/playbooks/diagnostics.yml --syntax-check
```

Optional local operator console (reads/manages users, upgrade requests, payment evidence, and worker status directly against the Flask app context; no Admin API or role):

```bash
uv run python operator_app.py
```

---

## Project Structure

```text
netscope/
├── backend/                 # Flask API, ORM models, Alembic migrations, services, Celery tasks
│   ├── app/plans.py         # Single source of truth for Free/Pro limits & queue/pod naming
│   ├── app/cli.py           # CLI: set-plan, upgrade-requests, approve/reject-upgrade, workers-*
│   ├── app/services/        # Auth, email/password validation, analytics, k8s_worker_manager
│   ├── migrations/          # Alembic schema migration history
│   └── tests/               # Backend pytest suite
├── frontend/                # Vue 3 + Vite + Pinia + Chart.js + Tailwind SPA and Vitest tests
├── k8s/                     # Namespace, ConfigMap, RBAC, PVC, Postgres, Valkey, web, worker, HPA
├── ansible/                 # Local Minikube playbooks (prerequisites, deploy, verify, workers, diagnostics)
├── monitoring/              # Helm values, pinned versions, Grafana dashboard JSON & helper scripts
├── load-testing/            # Locust script (locustfile.py) and pinned requirements.txt
├── demo/                    # Interactive HPA demo control panel (used by demo.sh)
├── docs/                    # DEMO_GUIDE.md and password-reset-architecture.md
├── tests/e2e/               # Optional Playwright browser tests
├── operator_app.py          # Local Tkinter Operator Console
├── full-demo.sh             # Automated end-to-end demo launcher
├── demo.sh                  # Interactive browser-based autoscaling demo
├── compose.yaml             # Docker Compose stack for local runs
├── Dockerfile               # Multi-stage frontend + Python runtime image
└── .github/workflows/       # CI/CD (tests, image build, Minikube Ansible deploy, GHCR publish)
```

---

## Documentation

- [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) — concise live demonstration runbook (and `./full-demo.sh` launcher options)
- [ansible/README.md](ansible/README.md) — Ansible playbook details, variables, and troubleshooting
- [k8s/README.md](k8s/README.md) — Kubernetes manifests, storage, and manual Locust testing notes
- [monitoring/README.md](monitoring/README.md) — Prometheus/Grafana stack, credentials, and verification
- [docs/password-reset-architecture.md](docs/password-reset-architecture.md) — planned password-reset design
- [VALIDATION.md](VALIDATION.md) — validation notes and what requires live-cluster testing

---

## Limitations

- Analyzes uploaded capture files only (no live packet sniffing).
- Packet-loss indicators and DNS timeouts are inferred/heuristic rather than direct measurements.
- Not implemented: email verification (intentionally removed), password reset, Ingress/TLS, and autoscaling of per-user Celery workers (HPA scales `netscope-web` only).
- Valkey has no persistent volume, so queued tasks are lost if its Pod restarts.
- `uploads-pvc` is `ReadWriteOnce` (single-node Minikube).
- Prometheus stores metrics in an `emptyDir` (24 h retention); PVC storage metrics, Alertmanager, Node Exporter, and Loki are not enabled.
- Automated backend tests run on SQLite with Celery eager mode and mocked Kubernetes APIs; live PostgreSQL, Valkey, and Minikube behavior must be verified against a running cluster.

---

## License

NetScope is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE).
