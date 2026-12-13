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
| Applying the namespace, ConfigMap, storage, PostgreSQL, Valkey, web, worker and HPA manifests | Building the `netscope:local` image and loading it into Minikube (`minikube image load netscope:local`) |
| Waiting for PostgreSQL, Valkey, the migration Job, the web Deployment and the worker Deployment | Creating the `netscope-secrets` Secret (the playbooks only check that it exists; they never read or print its values) |
| Running the database migration Job once, and re-running it on request | Installing Metrics Server (needed by the HPA and by `verify.yml`) |
| Reporting workloads, storage, migration, HPA and resource metrics | Running load tests (see the Locust section of the Kubernetes README) |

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
    ├── require_local_inventory.yml   # imported by all three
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

Checks the Kubernetes context and the Secret, then applies the manifests from `../k8s/` in dependency order. For each manifest except the migration Job it runs `kubectl diff` first and applies only when there is a difference.

| Stage | Behaviour |
|---|---|
| Foundation and data services | Namespace, ConfigMap, uploads claim, PostgreSQL, Valkey; wait for PostgreSQL and Valkey. |
| Migration | Missing Job: apply it. Succeeded: skip. Running: wait for it. Failed, or `rerun_migrations=true`: delete and apply again. |
| Application | Web and worker. The live replica count (when above 1) and a `NodePort` Service type are kept, so a redeploy does not undo HPA scaling or `demo.sh`. `web.yaml` itself is not modified. |
| Autoscaling and readiness | Apply the HPA (CPU 50%, 1 to 5 replicas); wait for web and worker. |

The only variable is `rerun_migrations` (default `false`). No PersistentVolumeClaim or database storage is ever deleted.

### verify.yml

A read-only report. It runs five `kubectl` queries and prints the output together:

| Query | Shows |
|---|---|
| `kubectl get deployments,statefulsets,pods,services -n netscope` | Workload readiness and Services |
| `kubectl get pvc -n netscope` | Persistent claims and their status |
| `kubectl get jobs -n netscope` | Migration Job completion |
| `kubectl get hpa -n netscope` | Autoscaler targets and replica counts |
| `kubectl top pods -n netscope` | Pod CPU and memory (requires Metrics Server) |

`verify.yml` checks the context, prints the report, and fails if pod metrics are unavailable. It does not assert that every workload is ready, so read the output.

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
ansible-playbook playbooks/deploy.yml          # apply the manifests
ansible-playbook playbooks/verify.yml          # report the result
```

All three playbooks require the `minikube` context. Loading a new image does not restart running pods; use `kubectl rollout restart deployment/netscope-web deployment/netscope-worker -n netscope`.

### Re-running migrations

A completed migration Job is skipped on normal deployments. To delete and recreate it deliberately (for example after loading an image that contains new migrations):

```bash
ansible-playbook playbooks/deploy.yml -e rerun_migrations=true
```

### Optional syntax check

```bash
ansible-playbook -i inventory.ini playbooks/prerequisites.yml playbooks/deploy.yml playbooks/verify.yml --syntax-check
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