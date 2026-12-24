#!/usr/bin/env bash
# NetScope Kubernetes autoscaling demo, one command:   ./demo.sh
#
# Checks the tools and the cluster, deploys/verifies NetScope with Ansible,
# verifies (or installs) the Prometheus + Grafana stack, opens three browser
# tabs (NetScope, the Grafana autoscaling dashboard, the Demo Control Panel) and
# then waits while you configure and start the load test in the control panel.
# After the pods are back to the minimum, everything stays open for 5 more minutes.
# Press Ctrl+C to stop sooner.
# Minikube and Metrics Server are started automatically if needed.
#
# Optional environment variables:
#   NETSCOPE_DEMO_NO_BROWSER=1    print the URLs instead of opening a browser
#   NETSCOPE_DEMO_PORT=8765       control panel port
#   NETSCOPE_DEMO_EXIT_GRACE=30   close this many seconds after a run (default 300; 0: stay open until Ctrl+C)
#   NETSCOPE_LOCUST=/path/locust  Locust executable (default: .venv-locust/bin/locust, then PATH)
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAMESPACE="netscope"
SERVICE="netscope-web"
HPA="netscope-web-hpa"
ANSIBLE_DIR="$ROOT/ansible"
INVENTORY="$ANSIBLE_DIR/inventory.ini"
RUNTIME="${NETSCOPE_DEMO_RUNTIME:-$ROOT/.demo-runtime}"
PANEL_PORT="${NETSCOPE_DEMO_PORT:-8765}"
PANEL_URL="http://127.0.0.1:${PANEL_PORT}"
GRAFANA_PORT=3000
PROM_PORT=9090
PROM_PID=""
export NETSCOPE_DEMO_EXIT_GRACE="${NETSCOPE_DEMO_EXIT_GRACE:-300}"

# Shared helpers and pinned monitoring settings (log/ok/fail/die, require_context,
# metrics_api_available, grafana_dashboard_url, check_grafana_anonymous, ...).
# shellcheck source=monitoring/scripts/common.sh
source "$ROOT/monitoring/scripts/common.sh"

DASHBOARD_URL="$(grafana_dashboard_url "$GRAFANA_PORT")"
PANEL_PID=""
GF_PID=""
GF_OWNED=false
GF_SVC=""
APP_URL=""
LOCUST=""
CLEANED=false

# ----------------------------------------------------------------- cleanup

cleanup() {
  local rc=$?
  trap - EXIT INT TERM ERR
  $CLEANED && exit "$rc"
  CLEANED=true
  set +e
  if [[ -n "$PANEL_PID" ]] && kill -0 "$PANEL_PID" 2>/dev/null; then
    echo
    echo "Stopping the control panel (ends Locust, restores the HPA settings)..."
    kill -TERM "$PANEL_PID" 2>/dev/null
    for _ in $(seq 1 90); do
      kill -0 "$PANEL_PID" 2>/dev/null || break
      sleep 1
    done
    kill -KILL "$PANEL_PID" 2>/dev/null
  fi
  [[ -n "$PANEL_PID" ]] && wait "$PANEL_PID" 2>/dev/null
  # Safety nets, in case the panel was killed hard: any Locust it left behind,
  # and HPA settings that were saved but not restored (a no-op when all is well).
  if [[ -f "$RUNTIME/locust.pid" ]]; then
    lp="$(cat "$RUNTIME/locust.pid" 2>/dev/null)"
    if [[ "$lp" =~ ^[0-9]+$ ]] && kill -0 "$lp" 2>/dev/null; then
      kill -TERM -- "-$lp" 2>/dev/null || kill -TERM "$lp" 2>/dev/null
      sleep 1
      kill -KILL -- "-$lp" 2>/dev/null
    fi
    rm -f "$RUNTIME/locust.pid"
  fi
  if [[ -n "$PANEL_PID" && -f "$RUNTIME/hpa-original.json" ]]; then
    python3 "$ROOT/demo/control_panel.py" --recover >/dev/null 2>&1
  fi
  [[ -n "$PROM_PID" ]] && kill "$PROM_PID" 2>/dev/null
  if $GF_OWNED && [[ -n "$GF_PID" ]]; then
    kill "$GF_PID" 2>/dev/null
    wait "$GF_PID" 2>/dev/null
  fi
  exit "$rc"
}
trap cleanup EXIT
trap 'echo; echo "Interrupted."; exit 130' INT
trap 'echo; echo "Terminated."; exit 143' TERM
trap 'echo "ERROR: demo.sh failed near line $LINENO (see the message above)." >&2' ERR

step() { printf '\n[%s] %s\n' "$1" "$2"; }

# Succeeds when something listens on 127.0.0.1:$1.
port_in_use() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

# Fails when the listener on port $1 is bound to anything but loopback.
listener_is_loopback_only() {
  command -v ss >/dev/null 2>&1 || return 0
  local addrs
  addrs="$(ss -ltn 2>/dev/null | awk -v p=":$1" '$4 ~ p"$" {print $4}')"
  [[ -z "$addrs" ]] && return 0
  ! grep -Eq '^(0\.0\.0\.0|\*|\[::\]|::):' <<<"$addrs"
}

open_url() {
  echo "  $1"
  if [[ "${NETSCOPE_DEMO_NO_BROWSER:-0}" != "1" ]] && command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$1" >/dev/null 2>&1 &
    sleep 1
  fi
}

# ------------------------------------------------------- 1. tools

echo "=========================================="
echo "     NETSCOPE KUBERNETES AUTOSCALING DEMO"
echo "=========================================="

step "1/9" "Checking required tools..."
for cmd in docker minikube kubectl helm ansible ansible-playbook python3 curl jq openssl diff; do
  command -v "$cmd" >/dev/null 2>&1 || die "Required command not found: $cmd"
done
docker info >/dev/null 2>&1 || warn "Docker daemon is not answering (Minikube's Docker driver needs it)"

if [[ -n "${NETSCOPE_LOCUST:-}" && -x "${NETSCOPE_LOCUST}" ]]; then
  LOCUST="$NETSCOPE_LOCUST"
elif [[ -x "$ROOT/.venv-locust/bin/locust" ]]; then
  LOCUST="$ROOT/.venv-locust/bin/locust"
elif command -v locust >/dev/null 2>&1; then
  LOCUST="$(command -v locust)"
else
  die "Locust not found. Create it once:  python3 -m venv .venv-locust && .venv-locust/bin/pip install locust"
fi
ok "docker, minikube, kubectl, helm, ansible, locust ($("$LOCUST" --version 2>/dev/null | head -n1))"

for file in ansible.cfg inventory.ini playbooks/prerequisites.yml playbooks/deploy.yml playbooks/verify.yml; do
  [[ -f "$ANSIBLE_DIR/$file" ]] || die "Missing Ansible file: $ANSIBLE_DIR/$file"
done
for file in demo/control_panel.py monitoring/scripts/verify.sh monitoring/scripts/install.sh load-testing/locustfile.py; do
  [[ -f "$ROOT/$file" ]] || die "Missing project file: $file"
done
port_in_use "$PANEL_PORT" && die "Port $PANEL_PORT is already in use (is another demo running?). Set NETSCOPE_DEMO_PORT to use another."

mkdir -p "$RUNTIME"
: >"$RUNTIME/port-forward.log"

# ------------------------------------------------------- 2. cluster

step "2/9" "Checking Kubernetes and Metrics Server..."
if [[ "$(minikube status -f '{{.Host}}' 2>/dev/null || true)" != "Running" ]]; then
  echo "Minikube is not running; starting it (this can take a few minutes)..."
  minikube start || die "minikube start failed (is Docker running?)"
fi
require_context
kubectl get nodes
if ! metrics_api_available; then
  echo "Enabling the metrics-server addon (the HPA needs it)..."
  minikube addons enable metrics-server || die "Could not enable metrics-server"
  for _ in $(seq 1 36); do
    metrics_api_available && break
    sleep 5
  done
  metrics_api_available || die "Metrics are still unavailable after 3 minutes. Run demo.sh again."
fi
# Minikube samples CPU every 60 s by default; 15 s lets the HPA react sooner.
ms="$(kubectl get deploy metrics-server -n kube-system -o yaml 2>/dev/null || true)"
if grep -q -- '--metric-resolution=60s' <<<"$ms"; then
  sed 's/--metric-resolution=60s/--metric-resolution=15s/' <<<"$ms" | kubectl replace -f - ||
    warn "Could not speed up Metrics Server; scaling will react more slowly"
  kubectl rollout status deploy/metrics-server -n kube-system --timeout=120s || true
  for _ in $(seq 1 24); do
    metrics_api_available && break
    sleep 5
  done
fi
ok "Metrics Server is serving the Kubernetes Metrics API"

# ------------------------------------------------------- 3. Ansible

step "3/9" "Running Ansible (explicit local inventory)..."
# Ansible only auto-loads ansible.cfg from the current directory and ignores it
# in a world-writable one, so it is set explicitly.
export ANSIBLE_CONFIG="$ANSIBLE_DIR/ansible.cfg"
ansible local -i "$INVENTORY" --list-hosts | grep -qw localhost ||
  die "Host pattern 'local' matches no hosts in $INVENTORY"
(
  cd "$ANSIBLE_DIR"
  ansible-playbook -i inventory.ini playbooks/prerequisites.yml
  ansible-playbook -i inventory.ini playbooks/deploy.yml
  ansible-playbook -i inventory.ini playbooks/verify.yml
)

# ------------------------------------------------------- 4. monitoring

step "4/9" "Checking the monitoring stack (Prometheus and Grafana)..."
reason=""
monitoring_needs_install() {
  local status chart
  status="$(helm status "$RELEASE_NAME" -n "$MONITORING_NAMESPACE" -o json 2>/dev/null | jq -r '.info.status // "missing"' || true)"
  if [[ "$status" != "deployed" ]]; then reason="Helm release '$RELEASE_NAME' is '${status:-missing}'"; return 0; fi
  chart="$(helm list -n "$MONITORING_NAMESPACE" -f "^${RELEASE_NAME}\$" -o json 2>/dev/null | jq -r '.[0].chart // "none"' || true)"
  if [[ "$chart" != "$CHART_NAME-$CHART_VERSION" ]]; then reason="chart is '$chart', pinned '$CHART_NAME-$CHART_VERSION'"; return 0; fi
  if ! grafana_anonymous_configured; then reason="Grafana anonymous Viewer access is not configured yet"; return 0; fi
  return 1
}
if monitoring_needs_install; then
  echo "Installing/upgrading the monitoring stack: $reason"
  "$ROOT/monitoring/scripts/install.sh"
else
  ok "Monitoring stack already installed ($CHART_NAME-$CHART_VERSION, anonymous Viewer access on); not reinstalling"
fi
echo "Running monitoring/scripts/verify.sh..."
"$ROOT/monitoring/scripts/verify.sh" || die "Monitoring verification failed (see the output above)."

# ------------------------------------------------------- 5. NetScope

step "5/9" "Preparing NetScope access..."
SERVICE_TYPE="$(kubectl get svc "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.spec.type}')"
if [[ "$SERVICE_TYPE" != "NodePort" ]]; then
  # NodePort, not port-forward: a port-forward reaches one pod, a NodePort load-balances over all.
  kubectl patch svc "$SERVICE" -n "$NAMESPACE" -p '{"spec":{"type":"NodePort"}}'
fi
NODE_PORT="$(kubectl get svc "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.spec.ports[0].nodePort}')"
[[ -n "$NODE_PORT" ]] || die "Service $SERVICE has no NodePort."
MINIKUBE_IP="$(minikube ip)"
APP_URL="http://${MINIKUBE_IP}:${NODE_PORT}"
echo "NetScope URL: $APP_URL"

healthy=false
for attempt in $(seq 1 30); do
  if curl --max-time 3 -fsS "$APP_URL/api/v1/health" >/dev/null 2>&1; then healthy=true; break; fi
  echo "Waiting for the application... $attempt/30"
  sleep 3
done
if ! $healthy; then
  kubectl get pods -n "$NAMESPACE"
  die "NetScope health check failed at $APP_URL/api/v1/health"
fi
ok "NetScope is healthy"

# ------------------------------------------------------- 6. Grafana

step "6/9" "Starting the Grafana port-forward (127.0.0.1 only)..."
GF_SVC="$(kubectl get svc -n "$MONITORING_NAMESPACE" \
  -l "app.kubernetes.io/name=grafana,app.kubernetes.io/instance=$RELEASE_NAME" \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
[[ -n "$GF_SVC" ]] || die "Grafana service not found. Run monitoring/scripts/install.sh."

start_grafana_forward() {
  kubectl port-forward --address 127.0.0.1 -n "$MONITORING_NAMESPACE" "svc/$GF_SVC" "$GRAFANA_PORT:80" \
    >>"$RUNTIME/port-forward.log" 2>&1 &
  GF_PID=$!
  GF_OWNED=true
}
wait_for_grafana() {
  for _ in $(seq 1 60); do
    curl -fsS --max-time 2 "http://127.0.0.1:$GRAFANA_PORT/api/health" >/dev/null 2>&1 && return 0
    [[ -n "$GF_PID" ]] && ! kill -0 "$GF_PID" 2>/dev/null && return 1
    sleep 1
  done
  return 1
}

if port_in_use "$GRAFANA_PORT"; then
  if curl -fsS --max-time 3 "http://127.0.0.1:$GRAFANA_PORT/api/health" 2>/dev/null | grep -q '"database"'; then
    GF_PID=""; GF_OWNED=false
    warn "Port $GRAFANA_PORT already serves Grafana; reusing that port-forward (demo.sh will not stop it)"
  else
    die "Port $GRAFANA_PORT is in use by something that is not Grafana. Free it and retry."
  fi
else
  start_grafana_forward
fi
wait_for_grafana || { cat "$RUNTIME/port-forward.log" >&2; die "Grafana did not answer on 127.0.0.1:$GRAFANA_PORT"; }
listener_is_loopback_only "$GRAFANA_PORT" || die "Port $GRAFANA_PORT is not bound to 127.0.0.1 only; stop that listener and retry."
ok "Grafana answers on 127.0.0.1:$GRAFANA_PORT"
echo "Checking that the dashboard URL opens without a login prompt..."
check_grafana_anonymous "http://localhost:$GRAFANA_PORT" ||
  die "Grafana anonymous Viewer access check failed (see above). Re-run monitoring/scripts/install.sh."

# Prometheus, for the "Collected data" tab. Optional: the demo works without it.
start_prom_forward() {
  kubectl port-forward --address 127.0.0.1 -n "$MONITORING_NAMESPACE" "svc/${RELEASE_NAME}-prometheus" "$PROM_PORT:9090" \
    >>"$RUNTIME/port-forward.log" 2>&1 &
  PROM_PID=$!
}
if port_in_use "$PROM_PORT"; then
  warn "Port $PROM_PORT is already in use; assuming it is Prometheus"
else
  start_prom_forward
fi

# ------------------------------------------------------- 7. control panel

step "7/9" "Starting the Demo Control Panel..."
python3 "$ROOT/demo/control_panel.py" \
  --app-url "$APP_URL" --locust "$LOCUST" --port "$PANEL_PORT" --runtime-dir "$RUNTIME" &
PANEL_PID=$!
for _ in $(seq 1 40); do
  curl -fsS --max-time 2 "$PANEL_URL/api/state" >/dev/null 2>&1 && break
  kill -0 "$PANEL_PID" 2>/dev/null || { wait "$PANEL_PID" || true; die "The control panel did not start (see the message above)."; }
  sleep 0.5
done
curl -fsS --max-time 2 "$PANEL_URL/api/state" >/dev/null 2>&1 || die "The control panel did not answer on $PANEL_URL"
ok "Control panel running on $PANEL_URL"

# ------------------------------------------------------- 8. browser

step "8/9" "Opening the browser tabs..."
open_url "$APP_URL"
open_url "$DASHBOARD_URL"
open_url "$PANEL_URL"
open_url "$PANEL_URL/data"

# ------------------------------------------------------- 9. wait

step "9/9" "Demo ready."
cat <<EOT

  1. In the Demo Control Panel ($PANEL_URL) choose a preset or the sliders.
  2. Press Start Demo and watch the Grafana tab: CPU rises, the HPA adds pods.
  3. After scale-down, everything stays open for $NETSCOPE_DEMO_EXIT_GRACE more seconds (0 = until Ctrl+C).
     Collected data: $PANEL_URL/data
     Press Ctrl+C here to stop sooner.

EOT

# Supervise: keep the Grafana port-forward alive for the whole demo.
while kill -0 "$PANEL_PID" 2>/dev/null; do
  if $GF_OWNED && ! kill -0 "$GF_PID" 2>/dev/null; then
    warn "Grafana port-forward stopped; restarting it"
    start_grafana_forward
  fi
  if [[ -n "$PROM_PID" ]] && ! kill -0 "$PROM_PID" 2>/dev/null; then
    start_prom_forward
  fi
  sleep 3 &
  wait $! 2>/dev/null || true
done
PANEL_RC=0
wait "$PANEL_PID" || PANEL_RC=$?
PANEL_PID=""

if [[ "$PANEL_RC" -ne 0 ]]; then
  die "The control panel stopped unexpectedly (exit code $PANEL_RC)."
fi

echo "=========================================="
echo "          DEMO COMPLETED"
echo "=========================================="
echo
echo "Final HPA status:"
kubectl get hpa "$HPA" -n "$NAMESPACE"
echo
echo "Final deployment and pod status:"
kubectl get deployments,pods -n "$NAMESPACE"
echo
echo "Dashboard: $DASHBOARD_URL"
echo "Stopping background processes..."
exit 0
