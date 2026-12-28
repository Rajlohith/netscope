# NetScope Ansible Automation

This directory automates the deployment of NetScope to a local Minikube cluster. Instead of running a long sequence of `kubectl` commands by hand (see [`../k8s/README.md`](../k8s/README.md)), three playbooks check the environment, apply the existing Kubernetes manifests in the correct order, and verify the result.

Ansible runs **locally** against `localhost` (`ansible_connection=local`). Remote or SSH-based deployment is not implemented.

The playbooks reuse the manifests in [`../k8s/`](../k8s/); they do not duplicate any Kubernetes configuration.

## Table of Contents

- [What is automated](#what-is-automated)
- [Directory structure](#directory-structure)
- [Configuration files](#configuration-files)
- [Prerequisites](#prerequisites)
- [Playbooks](#playbooks)
  - [prerequisites.yml](#prerequisitesyml)
  - [deploy.yml](#deployyml)
  - [verify.yml](#verifyyml)
- [Running the playbooks](#running-the-playbooks)
- [Test results](#test-results)
- [Behaviour notes](#behaviour-notes)
- [Troubleshooting](#troubleshooting)
- [Limitations and possible improvements](#limitations-and-possible-improvements)

## What is automated

| Automated by Ansible | Not automated (do it beforehand) |
|---|---|
| Checking Minikube, `kubectl`, the Kubernetes context, the namespace, the Secret and the persistent claims | Starting Minikube |
| Optionally building `netscope:local` (`-e build_image=true`) and loading it into Minikube (`-e load_image=true`) with automatic rollout only when the image ID changes | Creating the `netscope-secrets` Secret (the playbooks only check that it exists; they never read or print its values) |
| Applying the namespace, ConfigMap, namespaced RBAC (`k8s/rbac.yaml`), storage, PostgreSQL, Valkey, web, worker and HPA manifests | Installing Metrics Server (needed by the HPA and by `verify.yml`) |
| Waiting for PostgreSQL, Valkey, the migration Job, the web Deployment and the worker Deployment | Running load tests (see the Locust section of the Kubernetes README) |
| Running the database migration Job automatically on new/changed Alembic revisions, failed Jobs, image updates, or `rerun_migrations=true` (and printing logs on failure) | |
| Verifying workload readiness, migration completion, RBAC scope, `/api/v1/health`, and pod resource metrics | |
| Per-user worker reconciliation and safe idle cleanup (`workers.yml`, delegating to existing Flask CLI commands) | |
| Read-only cluster, health, error, and worker-reconciliation diagnostics (`diagnostics.yml`) | |

## Directory structure

```text
ansible/
├── ansible.cfg
├── inventory.ini
├── README.md
└── playbooks/
    ├── prerequisites.yml
    ├── deploy.yml
    ├── verify.yml
    ├── workers.yml
    ├── diagnostics.yml
    ├── require_local_inventory.yml   # imported by all playbooks
    └── tasks/
        ├── apply.yml                 # diff, then apply only if different
        └── check_context.yml         # requires the minikube context
```

## Configuration files

**`ansible.cfg`**

```ini
[defaults]
inventory = ./inventory.ini
interpreter_python = auto_silent
retry_files_enabled = False
host_key_checking = False

[privilege_escalation]
become = False
```

| Setting | Effect |
|---|---|
| `inventory = ./inventory.ini` | Uses the local inventory (resolved relative to `ansible.cfg`). Ansible only picks up this file automatically when run from `ansible/`; elsewhere pass `-i`. |
| `interpreter_python = auto_silent` | Lets Ansible discover a Python interpreter without warnings (the inventory also pins one, below). |
| `retry_files_enabled = False` | No `.retry` files are written. |
| `host_key_checking = False` | Not relevant for a local connection. |
| `become = False` | No privilege escalation: the playbooks run as your user and need no `sudo`. |

**`inventory.ini`**

```ini
[local]
localhost ansible_connection=local ansible_python_interpreter=/usr/bin/python3
```

One host, `localhost`, using the local connection and `/usr/bin/python3`. If your Python is installed elsewhere, change the interpreter path.

## Prerequisites

Install and have ready on the machine that runs the playbooks:

| Requirement | Notes |
|---|---|
| Ansible Core | Developed and tested with Ansible Core 2.22.0. |
| `kubectl` | On `PATH`, with a context pointing at Minikube. Tested with kubectl 1.37.2. |
| Minikube | Running, on `PATH`. Tested with Minikube 1.38.1 (Docker driver). |
| Image in the cluster | `netscope:local` loaded with `minikube image load netscope:local`. The manifests use `imagePullPolicy: IfNotPresent` and do not pull from a registry. |
| Secret | `netscope-secrets` in the `netscope` namespace, with the keys `POSTGRES_PASSWORD` and `NETSCOPE_SECRET_KEY` (see step 2 of [`../k8s/README.md`](../k8s/README.md)). |
| Metrics Server | Needed for the HPA and for the resource-metrics step of `verify.yml`. |

The development environment was Fedora Linux with Docker. All playbooks use `ansible.builtin.command` to call `kubectl` and `minikube`, so both must be on `PATH` when you run them.

## Playbooks

### prerequisites.yml

A read-only check. It stops with an explanation and a suggested command when any of these is missing: `minikube`, `kubectl` or `diff` on `PATH`; a running Minikube; the `minikube` context; a reachable node; the `netscope` namespace; the `netscope-secrets` Secret (name only, values are never read); the `netscope:local` image in Minikube.

Missing persistent claims (normal before the first deployment) and unavailable metrics are reported but do not stop it.

### deploy.yml

Checks the Kubernetes context and the Secret, optionally builds/loads `netscope:local`, then applies the manifests from `../k8s/` in dependency order. For each manifest except the migration Job it runs `kubectl diff` first and applies only when there is a difference.

| Stage | Behaviour |
|---|---|
| Optional image build & load | With `build_image=true`, builds `netscope:local` from the repo root. With `load_image=true`, compares the local Docker image ID against the `netscope.io/image-id` annotation on `netscope-web` and `netscope-worker`, runs `minikube image load --overwrite=true` only when it differs, and updates that annotation so Kubernetes rolls out the Deployments automatically (unchanged images never trigger restarts). |
| Foundation, RBAC and data services | Namespace, ConfigMap, namespaced RBAC (`k8s/rbac.yaml` — `ServiceAccount netscope-web`, `Role`/`RoleBinding netscope-worker-manager` scoped to `pods` and `pods/status`), uploads claim, PostgreSQL, Valkey; wait for PostgreSQL and Valkey. |
| Migration | Fingerprints `backend/migrations/versions/*.py` into a `netscope.io/migrations-hash` annotation. Missing Job: apply. Actively running: wait without deleting. Succeeded with matching hash and unchanged image: skip. Failed, hash changed, image loaded, or `rerun_migrations=true`: delete and recreate, polling until `Complete` or `Failed` (printing Job logs and describe output on failure and stopping before web/worker rollouts). |
| Application | Web and worker. The live web replica count (when above 1), a `NodePort` Service type, and existing `netscope.io/image-id` annotations are preserved, so a redeploy does not undo HPA scaling, `demo.sh`, or trigger unnecessary restarts. Manifest files on disk are not modified. |
| Autoscaling and readiness | Apply the HPA (CPU 50%, 1 to 5 replicas); wait for web and worker. |

Variables (all optional):

| Variable | Default | Effect |
|---|---|---|
| `build_image` | `false` | Build `netscope:local` with `docker build` before deploying. |
| `load_image` | `false` | Load `netscope:local` into Minikube when its image ID differs from the deployed `netscope.io/image-id` annotation, triggering rollouts and migrations. |
| `image_name` | `netscope:local` | Image tag to build/load. |
| `docker_build_network` | `host` | Docker network mode passed via `--network=` when `build_image=true` (avoids DNS resolution failures during builds on Fedora). |
| `rerun_migrations` | `false` | Force deleting and re-running `job/netscope-migration` even when the migration hash matches. |
| `require_nodeport` | `true` | Assert `service/netscope-web` is type `NodePort` with an assigned port, verify `availableReplicas >= 1`, print `http://MINIKUBE_IP:NODEPORT`, and run a read-only `/api/v1/health` reachability check. Pass `-e require_nodeport=false` only for ClusterIP-only environments such as CI. |

No PersistentVolumeClaim or database storage is ever deleted. Existing per-user worker Pods are not force-deleted during `deploy.yml` so active jobs are protected; newly created user worker Pods use the updated `netscope:local` image.

### verify.yml

Read-only verification playbook. It prints workloads, PVCs, migration Jobs, HPA, `/api/v1/health`, and `kubectl top pods`, and **asserts** all of the following:

| Check | Assertion |
|---|---|
| `deployment/netscope-web` | `readyReplicas >= 1`, `readyReplicas == spec.replicas`, `availableReplicas >= 1` |
| `statefulset/postgres` | `readyReplicas >= 1`, `readyReplicas == spec.replicas` |
| `deployment/valkey` | `readyReplicas >= 1`, `readyReplicas == spec.replicas` |
| `deployment/netscope-worker` | `readyReplicas >= 1`, `readyReplicas == spec.replicas` |
| `job/netscope-migration` | `succeeded >= 1`, condition `Complete=True`, no `Failed=True` |
| Per-user worker RBAC | `ServiceAccount netscope-web`, `Role` + `RoleBinding netscope-worker-manager` scoped to `pods` and `pods/status` with no wildcard verbs |
| `/api/v1/health` | Returns `{"status": "healthy"}` through the Kubernetes API service proxy (no port-forward) |
| Pod resource metrics | `kubectl top pods -n netscope` succeeds |

### workers.yml

Invokes the existing Flask CLI commands inside a Ready `netscope-web` Pod (which holds the namespaced `netscope-worker-manager` ServiceAccount). Business logic stays in `backend/app/services/k8s_worker_manager.py`:

| Variable | Default | Effect |
|---|---|---|
| `reconcile_workers` | `true` | Runs `flask --app wsgi workers-reconcile` and reports reconciled, replaced, and unavailable counts. |
| `cleanup_idle_workers` | `false` | Runs `flask --app wsgi workers-cleanup` (never deletes Pods with pending or processing analyses) and reports checked, removed, skipped-active, and error counts. |

### diagnostics.yml

Read-only operational report covering Pod status, workload health (`netscope-web`, `postgres`, `valkey`, `netscope-worker`), `/api/v1/health`, RBAC names, migration Job, HPA, PVCs, pod metrics, recent Warning events, redacted error lines from the last 100 web/worker log lines, live managed worker Pods, and non-sensitive `UserWorker` counts/drift (no secrets, emails, filenames, or tokens).

## Running the playbooks

From the `ansible/` directory:

```bash
cd ansible
ansible local --list-hosts        # must list: localhost
ansible-playbook -i inventory.ini playbooks/prerequisites.yml
ansible-playbook -i inventory.ini playbooks/deploy.yml
ansible-playbook -i inventory.ini playbooks/verify.yml
```

From the project root:

```bash
ansible-playbook -i ansible/inventory.ini ansible/playbooks/deploy.yml
```

`./demo.sh` (now the interactive autoscaling demo, see the main README) works from any directory. A playbook started without the inventory now fails with a message instead of being skipped.

### First-time deployment

On a cluster where NetScope has never been deployed, create the namespace and the Secret first. The playbooks do not create the Secret, and PostgreSQL and the application pods cannot start without it:

```bash
kubectl apply -f ../k8s/namespace.yaml
kubectl create secret generic netscope-secrets \
  --namespace netscope \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
  --from-literal=NETSCOPE_SECRET_KEY="$(openssl rand -base64 48)"
docker build -t netscope:local ..
minikube image load netscope:local
ansible-playbook playbooks/deploy.yml
ansible-playbook playbooks/verify.yml
```

Use a hex password: it is placed inside a database URL by the manifests. Never commit secret values.

### Regular deployment

```bash
ansible-playbook playbooks/prerequisites.yml   # check the environment and context
ansible-playbook playbooks/deploy.yml          # apply the manifests (skips unchanged resources)
ansible-playbook playbooks/verify.yml          # verify readiness, RBAC, migration, health, metrics
```

To build and load an updated image (rolling out web/worker and running migrations only when the image ID actually changed):

```bash
ansible-playbook playbooks/deploy.yml -e build_image=true -e load_image=true
```

The Docker build defaults to `--network=host`. Override it if your environment requires another Docker network mode (for example `default` or `none`):

```bash
ansible-playbook playbooks/deploy.yml -e build_image=true -e load_image=true -e docker_build_network=default
```

To load an image you already built locally:

```bash
ansible-playbook playbooks/deploy.yml -e load_image=true
```

All three playbooks require the `minikube` context.

### Re-running migrations

`deploy.yml` automatically re-runs `job/netscope-migration` when the Alembic revision files in `backend/migrations/versions/` change (tracked via the `netscope.io/migrations-hash` annotation), when a new image is loaded, or when a previous Job failed. To force a re-run manually:

```bash
ansible-playbook playbooks/deploy.yml -e rerun_migrations=true
```

### Accessing the Web UI (NodePort)

`deploy.yml` preserves the existing `netscope-web` Service type and assigned NodePort (it does not modify a `ClusterIP` Service automatically), verifies `availableReplicas >= 1`, retrieves `minikube ip` and the assigned `nodePort`, and prints the direct URL at the end of both normal and `build_image`/`load_image` deployments:

```text
Web UI URL: http://<MINIKUBE_IP>:<NODEPORT>
```

If `service/netscope-web` is still `ClusterIP` (for example on a brand-new cluster before `demo.sh` has run), patch it **once**:

```bash
kubectl patch svc netscope-web -n netscope -p '{"spec":{"type":"NodePort"}}'
```

**Driver / host-networking note:** On Linux with the standard rootful **Docker** driver (the documented Fedora setup), `http://<MINIKUBE_IP>:<NODEPORT>` is normally reachable directly from the host with no port-forwarding. On other drivers/setups (such as rootless Docker, Podman, or VM NAT without host routing), `minikube ip` may not be directly reachable from the host. `deploy.yml` performs a read-only `/api/v1/health` probe against the URL and reports honestly if it cannot be reached; when blocked, run `minikube service netscope-web -n netscope --url` or switch to a directly routable driver (`docker` rootful or `kvm2`).

### Common operational commands

From `ansible/`:

```bash
# Deployment
ansible-playbook playbooks/prerequisites.yml
ansible-playbook playbooks/deploy.yml -e build_image=true -e load_image=true

# Verification
ansible-playbook playbooks/verify.yml

# Worker maintenance (reconcile only by default; cleanup is safe opt-in)
ansible-playbook playbooks/workers.yml
ansible-playbook playbooks/workers.yml -e cleanup_idle_workers=true

# Read-only diagnostics
ansible-playbook playbooks/diagnostics.yml
```

### Optional syntax check

```bash
ansible-playbook -i inventory.ini playbooks/prerequisites.yml playbooks/deploy.yml playbooks/verify.yml playbooks/workers.yml playbooks/diagnostics.yml --syntax-check
```

## Test results

See [`../VALIDATION.md`](../VALIDATION.md) for what was tested for this version and what still needs to be run on Minikube.

## Behaviour notes

- **Context safety.** All three playbooks stop unless the current context is `minikube`.
- **`changed` reporting.** Manifests are applied only when `kubectl diff` finds a difference. A migration re-run always reports `changed`.
- **Replica count.** A redeploy keeps the live web replica count while the HPA has it above 1.
- **Persistent data.** No playbook deletes a PersistentVolumeClaim, a PersistentVolume or any database storage, and none should be added to routine deployment or cleanup. The only deletion performed is the migration Job.
- **Secrets.** The Secret is created outside Ansible and its values are never read or printed.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `Expected Minikube context. Stopping deployment.` | The current context is not `minikube`. Run `kubectl config current-context` and `kubectl config use-context minikube`. |
| `prerequisites.yml` fails on the namespace, Secret or PVC check | The environment has not been set up yet. Follow [first-time deployment](#first-time-deployment); the PVC check passes only after PostgreSQL and the uploads claim have been created. |
| `minikube` or `kubectl: command not found` | Install the tool or fix `PATH`; the playbooks call both directly. |
| `No hosts in the 'local' group`, or `no hosts matched` | The inventory was not loaded. Add `-i inventory.ini` (from `ansible/`) or `-i ansible/inventory.ini` (from the root). |
| Wait for PostgreSQL or Valkey times out | `kubectl get pods -n netscope` and `kubectl describe pod <pod> -n netscope`. A missing `netscope-secrets` Secret or a missing image are common causes. |
| Image errors (`ErrImageNeverPull`, `ImagePullBackOff`) | Run `minikube image load netscope:local`. |
| Wait for migration times out or the Job fails | `kubectl logs job/netscope-migration -n netscope`. Check PostgreSQL readiness and that the Secret password matches the database. |
| `verify.yml` fails on `kubectl top` | Metrics Server is not running or not ready yet; check `kubectl top nodes`. |

## Limitations and possible improvements

Implemented behaviour is described above. The following are **not** implemented:

- Starting Minikube, building or loading the image, and creating the Secret are manual steps.
- Remote or SSH-based deployment: the inventory contains only `localhost`.
- `verify.yml` reports state without asserting readiness.

Possible future improvements: add readiness assertions to `verify.yml`, manage the Secret with Ansible Vault, and organise the tasks into roles.