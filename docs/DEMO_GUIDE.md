# NetScope — Live Demo Runbook

**Automated launcher (optional):** Run `./full-demo.sh` from `~/Dev/netscope`. It runs preflight, Minikube/Metrics Server, concise Ansible deploy/verify, Prometheus/Grafana setup and port-forward, prints all access URLs (no browser is launched), displays worker and PCAP monitoring info without pausing, asks **one** question (`Run the Locust HPA demonstration? [y/N]`), and prints final status + links.
- Configure Locust: `./full-demo.sh --users 200 --spawn-rate 15 --duration 2m` (defaults; or set `NETSCOPE_LOCUST_USERS`, `NETSCOPE_LOCUST_SPAWN_RATE`, `NETSCOPE_LOCUST_DURATION`).
- Other flags: `--build-image`, `--skip-monitoring`, `--grafana-port <PORT>`.
- Press `Ctrl+C` at any time to stop only script-started processes (Minikube, PVCs, Secrets, and DB data are never deleted or stopped automatically).

To run every step manually instead, follow Steps 1–15 below:

**Step 1 — Check tools**
```bash
for cmd in minikube kubectl docker ansible-playbook diff openssl jq curl helm; do
  command -v "$cmd" >/dev/null && echo "OK: $cmd" || echo "MISSING: $cmd"
done
```

**Step 2 — Start Minikube and enable Metrics Server**
```bash
cd ~/Dev/netscope
minikube start
minikube addons enable metrics-server
kubectl config use-context minikube
```

**Step 3 — First-time namespace and Secret (skip if already created)**
```bash
kubectl apply -f k8s/namespace.yaml
kubectl get secret netscope-secrets -n netscope -o name 2>/dev/null || \
  kubectl create secret generic netscope-secrets \
    --namespace netscope \
    --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
    --from-literal=NETSCOPE_SECRET_KEY="$(openssl rand -hex 48)"
```

**Step 4 — Deploy NetScope with Ansible**
```bash
cd ~/Dev/netscope/ansible
ansible-playbook playbooks/prerequisites.yml
ansible-playbook playbooks/deploy.yml -e build_image=true -e load_image=true
```
If `service/netscope-web` is still `ClusterIP` on a fresh cluster:
```bash
kubectl patch svc netscope-web -n netscope -p '{"spec":{"type":"NodePort"}}'
ansible-playbook playbooks/deploy.yml
```
Copy the printed URL: `http://<MINIKUBE_IP>:<NODEPORT>`.

**Step 5 — Verify deployment**
```bash
ansible-playbook playbooks/verify.yml
```

**Step 6 — Start Grafana access (separate terminal, leave running)**
```bash
cd ~/Dev/netscope
kubectl apply -k monitoring/grafana
monitoring/scripts/grafana-access.sh
```
Open this URL in a browser tab (anonymous Viewer, no login needed):
```text
http://localhost:3000/d/netscope-autoscaling/netscope-kubernetes-autoscaling?from=now-30m&to=now&timezone=browser&refresh=5s
```

**Step 7 — Open Browser 1 (Free account)**
- Open `http://<MINIKUBE_IP>:<NODEPORT>/register`.
- Type a typo email like `demo@gnail.com` — show the `gmail.com` suggestion.
- Start typing a weak password — show the strength meter and checklist.
- Register with `<FREE_DEMO_EMAIL>` and a strong password, then log in if not redirected.
- On `/dashboard`, show:
  - **Resource Panel:** `Free`, `500 MB` storage quota, `1` concurrent analysis, `0.5` CPU / `512 MiB` memory, worker status.
  - **Live Activity Terminal:** login and worker provisioning events.

**Step 8 — Open Browser 2 (Pro account, separate browser or incognito window)**
- Open `http://<MINIKUBE_IP>:<NODEPORT>/register`.
- Register with `<PRO_DEMO_EMAIL>` and a strong password.
- Promote this account to `pro` from the terminal:
```bash
WEB_POD="$(kubectl get pods -n netscope -l app=netscope-web -o jsonpath='{.items[0].metadata.name}')"
kubectl exec -n netscope "$WEB_POD" -c web -- \
  flask --app wsgi set-plan "<PRO_DEMO_EMAIL>" pro
```
- Refresh Browser 2 (or log out and back in).
- On `/dashboard`, show:
  - **Resource Panel:** `Pro`, `2 GB` storage quota, `2` concurrent analyses, `1` CPU / `1 GiB` memory, worker status.

**Step 9 — Show dedicated per-user worker Pods (application-managed, not HPA)**
```bash
kubectl get pods -n netscope -l netscope.io/managed-by=worker-manager \
  -L netscope.io/plan -o wide

for p in $(kubectl get pods -n netscope -l netscope.io/managed-by=worker-manager -o jsonpath='{.items[*].metadata.name}'); do
  echo "=== $p ==="
  kubectl get pod "$p" -n netscope -o jsonpath='plan={.metadata.labels.netscope\.io/plan}{"\n"}cmd={.spec.containers[0].command}{"\n"}requests={.spec.containers[0].resources.requests}{"\n"}limits={.spec.containers[0].resources.limits}{"\n"}automountSA={.spec.automountServiceAccountToken}{"\n"}'
done
```
Point out:
- One Pod per logged-in user (`netscope-worker-<uuid>`), each listening only to `--queues=netscope.user.<uuid>`.
- Free Pod: `--concurrency=1`, `100m/192Mi` req, `500m/512Mi` lim.
- Pro Pod: `--concurrency=2`, `200m/256Mi` req, `1000m/1Gi` lim.
- `automountSA=false`.

**Step 10 — Watch worker logs (separate terminal)**
```bash
USER_WORKER="$(kubectl get pods -n netscope -l netscope.io/managed-by=worker-manager -o jsonpath='{.items[0].metadata.name}')"
kubectl logs -f "$USER_WORKER" -n netscope -c worker --tail=20
```

**Step 11 — Upload and analyze PCAPs**
*(Use your own local `.pcap` / `.pcapng` files — none are committed in this repo.)*
- **Browser 1 (Free):** Go to `/dashboard` or `/captures`, upload a sample PCAP, start analysis.
  - Show status moving `pending` → `processing` → `completed` in the **Live Activity Terminal**.
- **Browser 2 (Pro):** Upload a sample PCAP and start analysis.
  - Show each user's job running in its own worker Pod.
- Click a completed capture in either browser to show results:
  - Overview, Protocols, Flows, Packets, Performance, TCP, DNS, Traffic.

**Step 12 — Demonstrate HPA (scales `netscope-web` only, not per-user workers)**
Terminal 1 — watch HPA (`minReplicas=1`, `maxReplicas=5`, CPU target `50%`):
```bash
kubectl get hpa netscope-web-hpa -n netscope -w
```
Terminal 2 — watch `netscope-web` Pod replicas:
```bash
kubectl get pods -n netscope -l app=netscope-web -w
```
Terminal 3 — generate HTTP load against the NodePort using `.venv-locust/bin/locust`:
```bash
cd ~/Dev/netscope
APP_URL="http://$(minikube ip):$(kubectl get svc netscope-web -n netscope -o jsonpath='{.spec.ports[0].nodePort}')"
.venv-locust/bin/locust -f load-testing/locustfile.py --host "$APP_URL" \
  --headless -u 50 -r 5 -t 2m
```
*(To stop early, press `Ctrl+C` in Terminal 3. Once load stops, keep Terminals 1 and 2 open to observe scale-down after the `30s` stabilization window. Or run `./demo.sh` for the interactive browser control panel.)*

**Step 13 — Show Grafana dashboard during and after load**
Switch to the Grafana tab (`http://localhost:3000/d/netscope-autoscaling/netscope-kubernetes-autoscaling?from=now-30m&to=now&timezone=browser&refresh=5s`) and show:
- **Autoscaling:** `HPA desired replicas`, `HPA current replicas`, `Available web pods`, `Web pod CPU usage`, `Average CPU utilisation vs HPA target`.
- **Pod Health:** `Ready vs unavailable NetScope pods`, `Ready pods by component`, `Container restarts by component`.
- **CPU and Memory:** `CPU usage by NetScope component`, `Memory usage by NetScope component`.
- **Per-User Worker Visibility:** ready/unavailable count, CPU (`total / avg / max`), memory (`total / avg / max`) — no user IDs exposed.
- **Supporting Services:** PostgreSQL & Valkey CPU and memory.

After load stops, watch HPA scale back down after the `30s` stabilization window.

**Step 14 — Demonstrate Ansible operations**
```bash
cd ~/Dev/netscope/ansible

# Verify deployment (read-only)
ansible-playbook playbooks/verify.yml

# Cluster + worker diagnostics (read-only, emails/tokens redacted)
ansible-playbook playbooks/diagnostics.yml

# Reconcile worker DB records against live Pods
ansible-playbook playbooks/workers.yml

# Safe idle worker cleanup (skips workers with pending/processing jobs)
ansible-playbook playbooks/workers.yml -e cleanup_idle_workers=true
```

**Step 15 — Cleanup**
- Press `Ctrl+C` in the Grafana port-forward, worker log tail, HPA watch, and `./demo.sh` (if used).
```bash
cd ~/Dev/netscope/ansible
ansible-playbook playbooks/workers.yml -e cleanup_idle_workers=true
minikube stop
```
*(Do not run `minikube delete` unless you want to wipe all database and upload PVCs.)*
