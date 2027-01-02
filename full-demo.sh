#!/usr/bin/env bash
# NetScope — Automated Live Demonstration Launcher
#
# Launch with:   ./full-demo.sh
#
# Runs automatically end-to-end: preflight, Minikube/Metrics Server, Ansible
# prerequisites/deploy/verify, Prometheus/Grafana setup & port-forward, prints
# all access links, displays worker & PCAP monitoring info, asks ONE question
# (whether to run the Locust HPA demo), and finishes with status + links.
#
# Options (all optional):
#   --build-image         Force Ansible build_image=true and load_image=true
#   --skip-monitoring     Skip Prometheus/Grafana setup & port-forward
#   --grafana-port PORT   Local port for Grafana port-forward (default: 3000)
#   -h, --help            Show this help message
#
# Locust runs a single continuous LoadTestShape (load-testing/locust_demo_shape.py):
#   10 (30s) -> 50 -> 100 -> 150 -> 200 (45s peak) -> 150 -> 100 -> 50 -> 10 -> 0 (330s total).
# Set NETSCOPE_SCALE_DOWN_WATCH_SECONDS (default: 360) to adjust post-load watch time.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ANSIBLE_DIR="$ROOT/ansible"
INVENTORY="$ANSIBLE_DIR/inventory.ini"
NAMESPACE="netscope"
SERVICE="netscope-web"
HPA="netscope-web-hpa"
RUNTIME="${NETSCOPE_FULL_DEMO_RUNTIME:-$ROOT/.demo-runtime/full-demo}"

# Shared pinned versions and helpers (log/ok/warn/fail/die, require_context,
# metrics_api_available, grafana_anonymous_configured, check_grafana_anonymous).
# shellcheck source=monitoring/scripts/common.sh
source "$ROOT/monitoring/scripts/common.sh"

# Configurable parameters (CLI flags override env vars)
SCALE_DOWN_WATCH_SECONDS="${NETSCOPE_SCALE_DOWN_WATCH_SECONDS:-360}"
FORCE_BUILD_IMAGE="${NETSCOPE_BUILD_IMAGE:-0}"
SKIP_MONITORING="${NETSCOPE_SKIP_MONITORING:-0}"
GRAFANA_PORT="${GRAFANA_LOCAL_PORT:-3000}"

# Tracked runtime state (only PIDs started by this script are ever stopped)
GF_PID=""
GF_OWNED=false
LOCUST_PID=""
WATCH_PIDS=()
APP_URL=""
LOCUST_BIN=""
LOCUST_FILE="$ROOT/load-testing/locust_demo_shape.py"
LOCUST_STATUS="skipped"
HPA_START_REPLICAS="n/a"
HPA_PEAK_REPLICAS="0"
HPA_PEAK_CPU_PCT="0"
HPA_MAX_REPLICAS="n/a"
HPA_REACHED_MAX="n/a"
CLEANED=false
INTERRUPTED=false
FINAL_LINKS_PRINTED=false
OPENED_APP_URL=false
OPENED_GRAFANA_URL=false

# ----------------------------------------------------------------- CLI parsing

show_help() {
  sed -n '2,20p' "${BASH_SOURCE[0]}"
  exit 0
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --build-image)
        FORCE_BUILD_IMAGE=1; shift ;;
      --skip-monitoring)
        SKIP_MONITORING=1; shift ;;
      --grafana-port)
        [[ $# -ge 2 ]] || die "--grafana-port requires a value"
        GRAFANA_PORT="$2"; shift 2 ;;
      -h|--help)
        show_help ;;
      *)
        die "Unknown option: $1 (use --help for usage)" ;;
    esac
  done

  [[ "$SCALE_DOWN_WATCH_SECONDS" =~ ^[1-9][0-9]*$ ]] || die "NETSCOPE_SCALE_DOWN_WATCH_SECONDS must be a positive integer (got '$SCALE_DOWN_WATCH_SECONDS')"
  [[ "$GRAFANA_PORT" =~ ^[1-9][0-9]*$ ]] || die "--grafana-port must be a positive integer (got '$GRAFANA_PORT')"
}

# ----------------------------------------------------------------- helpers

stage() {
  printf '\n========================================\n'
  printf '[%s] %s\n' "$1" "$2"
  printf '========================================\n'
}

port_in_use() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

grafana_home_url() {
  printf 'http://localhost:%s' "$GRAFANA_PORT"
}

grafana_dash_url() {
  printf 'http://localhost:%s/d/%s/%s' "$GRAFANA_PORT" "$GRAFANA_DASHBOARD_UID" "$GRAFANA_DASHBOARD_SLUG"
}

# Run an Ansible playbook concisely: print only success + PLAY RECAP on pass,
# and dump the full output to stderr on failure so errors are never hidden.
run_ansible_playbook() {
  local playbook="$1"
  shift
  local name log_file recap rc=0
  name="$(basename "$playbook")"
  log_file="$RUNTIME/ansible-${name%.yml}.log"
  mkdir -p "$RUNTIME"
  : >"$log_file"

  (
    cd "$ANSIBLE_DIR"
    ansible-playbook -i inventory.ini "$playbook" "$@"
  ) >"$log_file" 2>&1 || rc=$?

  if (( rc == 0 )); then
    recap="$(awk '/^localhost[[:space:]]+:/ {line=$0} END {print line}' "$log_file" || true)"
    ok "$name passed${recap:+ ($recap)}"
  else
    fail "$name failed (exit $rc) — full log:"
    cat "$log_file" >&2
    die "Stopping because $name failed."
  fi
}

# Run a monitoring script concisely: show summary line on pass, full log on fail.
run_monitoring_step() {
  local label="$1" log_file="$2"
  shift 2
  local summary rc=0
  mkdir -p "$RUNTIME"
  : >"$log_file"

  "$@" >"$log_file" 2>&1 || rc=$?
  if (( rc == 0 )); then
    summary="$(grep -E '^RESULT:' "$log_file" | tail -n1 || true)"
    ok "$label${summary:+ — $summary}"
  else
    fail "$label failed (exit $rc) — details:"
    grep -E '\[FAIL\]|ERROR:|RESULT:' "$log_file" >&2 || true
    echo "--- full log: $log_file ---" >&2
    tail -n 30 "$log_file" >&2 || true
    die "Stopping because $label failed."
  fi
}

build_locust_cmd() {
  local target_url="$1"
  LOCUST_CMD=(
    "$LOCUST_BIN"
    -f "$LOCUST_FILE"
    --host "$target_url"
    --headless
    --only-summary
  )
}

resolve_app_url() {
  local svc_type node_port mk_ip
  svc_type="$(kubectl get svc "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.spec.type}' 2>/dev/null || true)"
  [[ "$svc_type" == "NodePort" ]] || return 1
  node_port="$(kubectl get svc "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.spec.ports[0].nodePort}' 2>/dev/null || true)"
  [[ -n "$node_port" ]] || return 1
  mk_ip="$(minikube ip 2>/dev/null || true)"
  [[ -n "$mk_ip" ]] || return 1
  APP_URL="http://${mk_ip}:${node_port}"
  return 0
}

stop_pid() {
  local pid="$1" label="${2:-process}"
  [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]] || return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 10); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.3
    done
    if kill -0 "$pid" 2>/dev/null; then
      warn "Force-stopping $label (PID $pid)"
      kill -KILL "$pid" 2>/dev/null || true
    fi
    wait "$pid" 2>/dev/null || true
  fi
}

stop_watch_processes() {
  local pid
  for pid in "${WATCH_PIDS[@]:-}"; do
    stop_pid "$pid" "watch process"
  done
  WATCH_PIDS=()
}

stop_locust() {
  if [[ -n "$LOCUST_PID" ]]; then
    stop_pid "$LOCUST_PID" "Locust"
    LOCUST_PID=""
  fi
}

open_demo_url() {
  local label="$1" url="$2"
  if ! command -v xdg-open >/dev/null 2>&1; then
    return 1
  fi
  if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
    return 1
  fi
  if xdg-open "$url" >/dev/null 2>&1 </dev/null; then
    ok "Opened $label in default browser: $url"
    return 0
  else
    warn "Could not open $label automatically with xdg-open; open it manually: $url"
    return 1
  fi
}

print_demo_links() {
  local show_manual_hint="${1:-true}"
  local home_url dash_url app_up=false grafana_up=false
  local opened_any=false

  if [[ -z "$APP_URL" ]]; then
    resolve_app_url || true
  fi
  home_url="$(grafana_home_url)"
  dash_url="$(grafana_dash_url)"

  if [[ -n "$APP_URL" ]] && curl -fsS --max-time 2 "$APP_URL/api/v1/health" >/dev/null 2>&1; then
    app_up=true
  fi
  if curl -fsS --max-time 2 "http://127.0.0.1:${GRAFANA_PORT}/api/health" >/dev/null 2>&1; then
    grafana_up=true
  fi

  echo
  cat <<'EOT'
========================================
          NETSCOPE DEMO LINKS
========================================
EOT
  echo
  echo "NETSCOPE APPLICATION"
  if [[ -n "$APP_URL" ]]; then
    echo "  $APP_URL"
    $app_up || echo "  (not currently accessible)"
  else
    echo "  (not currently accessible — NodePort URL unavailable)"
  fi
  echo
  echo "GRAFANA DASHBOARD"
  echo "  $dash_url"
  if ! $grafana_up; then
    echo "  (not currently accessible — run: monitoring/scripts/grafana-access.sh)"
  elif [[ "$GF_OWNED" == "true" && "$show_manual_hint" == "false" ]]; then
    echo "  (port-forward stops on exit — restart: monitoring/scripts/grafana-access.sh)"
  fi
  echo
  echo "GRAFANA HOME"
  echo "  $home_url"
  if ! $grafana_up; then
    echo "  (not currently accessible)"
  fi
  echo
  echo "========================================"

  if [[ "$show_manual_hint" == "true" ]]; then
    echo
    if $app_up && [[ "$OPENED_APP_URL" == "false" ]]; then
      if open_demo_url "NetScope" "$APP_URL"; then
        OPENED_APP_URL=true
        opened_any=true
      fi
    fi
    if $grafana_up && [[ "$OPENED_GRAFANA_URL" == "false" ]]; then
      if open_demo_url "Grafana dashboard" "$dash_url"; then
        OPENED_GRAFANA_URL=true
        opened_any=true
      fi
    fi
    if ! $opened_any; then
      echo "Open these links manually in your browser."
    fi
    echo "Use two separate browser sessions for the Free and Pro accounts."
  fi
  echo
}

cleanup() {
  local rc=$?
  trap - EXIT INT TERM
  $CLEANED && exit "$rc"
  CLEANED=true
  set +e

  if [[ "$INTERRUPTED" == "true" && "$FINAL_LINKS_PRINTED" == "false" ]]; then
    if [[ -n "$APP_URL" || -n "$GF_PID" ]] || curl -fsS --max-time 1 "http://127.0.0.1:${GRAFANA_PORT}/api/health" >/dev/null 2>&1; then
      print_demo_links "false"
      FINAL_LINKS_PRINTED=true
    fi
  fi

  if [[ -n "$LOCUST_PID" || "${#WATCH_PIDS[@]}" -gt 0 || ( "$GF_OWNED" == "true" && -n "$GF_PID" ) ]]; then
    echo "Cleaning up processes started by full-demo.sh..."
  fi
  stop_locust
  stop_watch_processes
  if $GF_OWNED && [[ -n "$GF_PID" ]]; then
    stop_pid "$GF_PID" "Grafana port-forward"
    GF_PID=""
  fi
  exit "$rc"
}

on_signal() {
  INTERRUPTED=true
  local sig="$1" code="$2"
  echo
  warn "Received $sig — stopping active demo processes safely."
  exit "$code"
}

trap cleanup EXIT
trap 'on_signal INT 130' INT
trap 'on_signal TERM 143' TERM

# ----------------------------------------------------------------- Stages

stage_preflight() {
  stage "1/8" "Preflight checks"
  local missing=0
  local cmd
  for cmd in docker minikube kubectl ansible ansible-playbook helm diff openssl jq curl; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      fail "Missing required command: $cmd"
      missing=$((missing + 1))
    fi
  done

  if [[ -x "$ROOT/.venv-locust/bin/locust" ]]; then
    LOCUST_BIN="$ROOT/.venv-locust/bin/locust"
  else
    fail "Missing Locust venv (.venv-locust/bin/locust). Fix: python3 -m venv .venv-locust && .venv-locust/bin/pip install -r load-testing/requirements.txt"
    missing=$((missing + 1))
  fi

  local rf
  for rf in \
    ansible/ansible.cfg ansible/inventory.ini \
    ansible/playbooks/prerequisites.yml ansible/playbooks/deploy.yml ansible/playbooks/verify.yml \
    monitoring/scripts/install.sh monitoring/scripts/verify.sh monitoring/scripts/grafana-access.sh \
    load-testing/locustfile.py load-testing/locust_demo_shape.py; do
    if [[ ! -f "$ROOT/$rf" ]]; then
      fail "Missing required project file: $rf"
      missing=$((missing + 1))
    fi
  done

  if (( missing > 0 )); then
    die "$missing prerequisite check(s) failed."
  fi

  mkdir -p "$RUNTIME"
  ok "All tools, Locust ($("$LOCUST_BIN" --version 2>/dev/null | head -n1)), and project files present"
  if command -v docker >/dev/null 2>&1 && ! docker info >/dev/null 2>&1; then
    warn "Docker daemon is not answering (needed if Minikube uses the Docker driver)"
  fi
}

stage_infrastructure() {
  stage "2/8" "Minikube and Metrics Server"

  local host_state
  host_state="$(minikube status -f '{{.Host}}' 2>/dev/null || true)"
  if [[ "$host_state" == "Running" ]]; then
    ok "Minikube is already running"
  else
    echo "Starting Minikube..."
    minikube start || die "minikube start failed."
    ok "Minikube started"
  fi

  local ctx
  ctx="$(kubectl config current-context 2>/dev/null || true)"
  if [[ "$ctx" != "$KUBE_CONTEXT" ]]; then
    kubectl config use-context "$KUBE_CONTEXT" >/dev/null ||
      die "Could not switch kubectl context to '$KUBE_CONTEXT'."
  fi
  require_context
  ok "Context '$KUBE_CONTEXT' active"

  if metrics_api_available; then
    ok "Metrics Server available"
  else
    echo "Enabling metrics-server addon..."
    minikube addons enable metrics-server || die "Could not enable metrics-server."
    local ready=false
    for _ in $(seq 1 36); do
      if metrics_api_available; then ready=true; break; fi
      sleep 5
    done
    $ready || die "Metrics Server did not become available within 3 minutes."
    ok "Metrics Server ready"
  fi
}

stage_deploy() {
  stage "3/8" "Ansible prerequisites, deploy, and verify"
  export ANSIBLE_CONFIG="$ANSIBLE_DIR/ansible.cfg"

  kubectl get namespace "$NAMESPACE" >/dev/null 2>&1 ||
    die "Namespace '$NAMESPACE' does not exist. Run: kubectl apply -f k8s/namespace.yaml"
  kubectl get secret netscope-secrets -n "$NAMESPACE" -o name >/dev/null 2>&1 ||
    die "Secret 'netscope-secrets' not found in '$NAMESPACE'. Create it first (see docs/DEMO_GUIDE.md Step 3)."

  local deploy_extra=()
  if [[ "$FORCE_BUILD_IMAGE" == "1" ]]; then
    echo "Building and loading netscope:local (--build-image)..."
    deploy_extra+=(-e build_image=true -e load_image=true)
  elif ! minikube image ls 2>/dev/null | grep -Eq '(^|/)netscope:local([[:space:]]|$)'; then
    echo "Image netscope:local missing in Minikube; building and loading it..."
    deploy_extra+=(-e build_image=true -e load_image=true)
  else
    ok "Image netscope:local present in Minikube (pass --build-image to rebuild)"
  fi

  local svc_type
  svc_type="$(kubectl get svc "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.spec.type}' 2>/dev/null || true)"
  if [[ "$svc_type" == "ClusterIP" ]]; then
    die "Service '$SERVICE' is ClusterIP. Patch it once to NodePort and re-run: kubectl patch svc $SERVICE -n $NAMESPACE -p '{\"spec\":{\"type\":\"NodePort\"}}'"
  fi

  run_ansible_playbook playbooks/prerequisites.yml
  run_ansible_playbook playbooks/deploy.yml "${deploy_extra[@]}"
  run_ansible_playbook playbooks/verify.yml

  resolve_app_url || die "Could not resolve NodePort URL for service '$SERVICE'."
  local web_rep
  web_rep="$(kubectl get deploy "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || echo 'unknown')"
  ok "NetScope deployed (web replicas: $web_rep, URL: $APP_URL)"
}

monitoring_needs_install() {
  local status chart
  status="$(helm status "$RELEASE_NAME" -n "$MONITORING_NAMESPACE" -o json 2>/dev/null | jq -r '.info.status // "missing"' || true)"
  [[ "$status" == "deployed" ]] || { echo "release status is '${status:-missing}'"; return 0; }
  chart="$(helm list -n "$MONITORING_NAMESPACE" -f "^${RELEASE_NAME}\$" -o json 2>/dev/null | jq -r '.[0].chart // "none"' || true)"
  [[ "$chart" == "$CHART_NAME-$CHART_VERSION" ]] || { echo "chart is '$chart', pinned '$CHART_NAME-$CHART_VERSION'"; return 0; }
  grafana_anonymous_configured || { echo "Grafana anonymous Viewer access is not configured"; return 0; }
  return 1
}

stage_monitoring() {
  stage "4/8" "Prometheus and Grafana"
  if [[ "$SKIP_MONITORING" == "1" ]]; then
    ok "Skipped (--skip-monitoring)"
    return 0
  fi

  local reason=""
  if reason="$(monitoring_needs_install)"; then
    run_monitoring_step "monitoring/scripts/install.sh ($reason)" \
      "$RUNTIME/monitoring-install.log" "$ROOT/monitoring/scripts/install.sh"
  else
    kubectl apply -k "$ROOT/monitoring/grafana" >/dev/null || die "Failed to apply monitoring/grafana dashboard."
    ok "Monitoring stack installed ($CHART_NAME-$CHART_VERSION); dashboard applied"
  fi

  run_monitoring_step "monitoring/scripts/verify.sh" \
    "$RUNTIME/monitoring-verify.log" "$ROOT/monitoring/scripts/verify.sh"

  if port_in_use "$GRAFANA_PORT"; then
    if curl -fsS --max-time 3 "http://127.0.0.1:$GRAFANA_PORT/api/health" 2>/dev/null | grep -q '"database"'; then
      GF_PID=""
      GF_OWNED=false
      ok "Reusing existing Grafana port-forward on http://127.0.0.1:$GRAFANA_PORT"
    else
      die "Port $GRAFANA_PORT is in use by a non-Grafana process. Pass --grafana-port <PORT>."
    fi
  else
    GRAFANA_LOCAL_PORT="$GRAFANA_PORT" "$ROOT/monitoring/scripts/grafana-access.sh" \
      >>"$RUNTIME/grafana-access.log" 2>&1 &
    GF_PID=$!
    GF_OWNED=true
    local ready=false
    for _ in $(seq 1 40); do
      if curl -fsS --max-time 2 "http://127.0.0.1:$GRAFANA_PORT/api/health" >/dev/null 2>&1; then
        ready=true; break
      fi
      kill -0 "$GF_PID" 2>/dev/null || break
      sleep 1
    done
    $ready || { cat "$RUNTIME/grafana-access.log" >&2 || true; die "Grafana did not answer on 127.0.0.1:$GRAFANA_PORT"; }
    ok "Grafana port-forward active on http://localhost:$GRAFANA_PORT"
  fi

  local anon_log="$RUNTIME/grafana-anon-check.log"
  if check_grafana_anonymous "http://localhost:$GRAFANA_PORT" >"$anon_log" 2>&1; then
    ok "Grafana anonymous Viewer access verified"
  else
    fail "Grafana anonymous Viewer check failed:"
    cat "$anon_log" >&2
    die "Stopping because Grafana anonymous Viewer check failed."
  fi
}

stage_worker_info() {
  stage "5/8" "Worker and HPA status"
  echo "HPA (scales netscope-web only — NOT per-user workers):"
  kubectl get hpa "$HPA" -n "$NAMESPACE"
  echo

  local pods p
  pods="$(kubectl get pods -n "$NAMESPACE" -l "netscope.io/managed-by=worker-manager" \
    -o jsonpath='{.items[*].metadata.name}' 2>/dev/null || true)"
  if [[ -z "$pods" ]]; then
    echo "Per-user worker Pods: none currently running (created automatically on login)."
    return 0
  fi

  echo "Per-user worker Pods:"
  kubectl get pods -n "$NAMESPACE" -l "netscope.io/managed-by=worker-manager" \
    -L "netscope.io/plan" -o wide
  echo
  for p in $pods; do
    echo "  $p"
    kubectl get pod "$p" -n "$NAMESPACE" \
      -o jsonpath='    plan={.metadata.labels.netscope\.io/plan}  ready={.status.containerStatuses[0].ready}  requests={.spec.containers[0].resources.requests}  limits={.spec.containers[0].resources.limits}{"\n"}' \
      2>/dev/null || warn "Could not inspect $p"
  done
}

stage_pcap_info() {
  stage "6/8" "PCAP analysis monitoring info"
  local first_worker
  first_worker="$(kubectl get pods -n "$NAMESPACE" -l "netscope.io/managed-by=worker-manager" \
    -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
  echo "Upload your local .pcap/.pcapng file manually in the browser (/dashboard or /captures)."
  echo "Watch Live Activity Terminal on /dashboard, or tail worker logs in another terminal:"
  if [[ -n "$first_worker" ]]; then
    echo "  kubectl logs -f $first_worker -n $NAMESPACE -c worker --tail=30"
  else
    echo "  kubectl logs -f -l netscope.io/managed-by=worker-manager -n $NAMESPACE -c worker --tail=30"
  fi
  echo "  kubectl get pods -n $NAMESPACE -l netscope.io/managed-by=worker-manager -L netscope.io/plan -w"
}

stage_locust_hpa() {
  stage "7/8" "Locust HPA demonstration"

  local reply=""
  read -r -p "Run the Locust HPA demonstration? [y/N] " reply || reply="N"
  if [[ ! "$reply" =~ ^[Yy]$ ]]; then
    LOCUST_STATUS="skipped"
    ok "Skipping Locust HPA demonstration."
    return 0
  fi

  resolve_app_url || die "Could not resolve NetScope NodePort URL."
  build_locust_cmd "$APP_URL"

  local locust_log="$RUNTIME/locust.log"
  local progress_file="$RUNTIME/locust-progress.json"
  local stage_file="$RUNTIME/locust-stage.json"
  local hpa_watch_log="$RUNTIME/hpa-watch.log"
  local pod_watch_log="$RUNTIME/web-pods-watch.log"
  : >"$locust_log"
  : >"$hpa_watch_log"
  : >"$pod_watch_log"
  rm -f "$progress_file" "$stage_file"

  HPA_START_REPLICAS="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.status.currentReplicas}' 2>/dev/null || echo 1)"
  HPA_START_REPLICAS="${HPA_START_REPLICAS:-1}"
  HPA_MAX_REPLICAS="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.spec.maxReplicas}' 2>/dev/null || echo "")"
  HPA_PEAK_REPLICAS="$HPA_START_REPLICAS"
  HPA_PEAK_CPU_PCT=0
  HPA_REACHED_MAX="no"

  echo "Running single continuous Locust process (330s gradual ramp profile, 45s peak at 200 users):"
  echo "  ${LOCUST_CMD[*]}"
  echo

  kubectl get hpa "$HPA" -n "$NAMESPACE" -w >>"$hpa_watch_log" 2>&1 &
  WATCH_PIDS+=($!)
  kubectl get pods -n "$NAMESPACE" -l app=netscope-web -w >>"$pod_watch_log" 2>&1 &
  WATCH_PIDS+=($!)

  NETSCOPE_LOCUST_PROGRESS_FILE="$progress_file" \
  NETSCOPE_LOCUST_STAGE_FILE="$stage_file" \
    "${LOCUST_CMD[@]}" >>"$locust_log" 2>&1 &
  LOCUST_PID=$!
  LOCUST_STATUS="running"

  local target_cpu
  target_cpu="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.spec.metrics[0].resource.target.averageUtilization}' 2>/dev/null || echo "50")"
  target_cpu="${target_cpu:-50}"

  local stopped_early=false
  local prev_stage=""
  local first_scale_up_time="n/a"
  local max_reached_time="n/a"
  local max_reached_epoch=0
  local max_sustained_s=0
  local in_max=false
  trap 'stopped_early=true; stop_locust' INT

  printf '%-10s %-26s %-8s %-14s %-13s %-16s\n' "TIME" "STAGE" "USERS" "CPU / TARGET" "HPA DES/CUR" "WEB PODS READY"
  while [[ -n "$LOCUST_PID" ]] && kill -0 "$LOCUST_PID" 2>/dev/null; do
    local now_ts now_epoch stage_label="Starting..." user_count="0" cpu_pct cur_rep des_rep ready_pods note=""
    now_ts="$(date +%H:%M:%S)"
    now_epoch="$(date +%s)"
    if [[ -r "$stage_file" ]]; then
      stage_label="$(jq -r '.stage // "Starting..."' "$stage_file" 2>/dev/null || echo "Starting...")"
    fi
    if [[ -r "$progress_file" ]]; then
      user_count="$(jq -r '.user_count // 0' "$progress_file" 2>/dev/null || echo "0")"
    fi
    cpu_pct="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.status.currentMetrics[0].resource.current.averageUtilization}' 2>/dev/null || echo "?")"
    des_rep="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.status.desiredReplicas}' 2>/dev/null || echo "?")"
    cur_rep="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.status.currentReplicas}' 2>/dev/null || echo "?")"
    ready_pods="$(kubectl get deploy "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.status.readyReplicas}' 2>/dev/null || echo "0")"
    ready_pods="${ready_pods:-0}"

    if [[ "$stage_label" != "$prev_stage" ]]; then
      printf -- '--- [%s] Stage: %s ---\n' "$now_ts" "$stage_label"
      prev_stage="$stage_label"
    fi

    if [[ "$cpu_pct" =~ ^[0-9]+$ ]] && (( cpu_pct > HPA_PEAK_CPU_PCT )); then
      HPA_PEAK_CPU_PCT="$cpu_pct"
    fi
    if [[ "$des_rep" =~ ^[0-9]+$ ]] && (( des_rep > HPA_PEAK_REPLICAS )); then
      HPA_PEAK_REPLICAS="$des_rep"
    fi
    if [[ "$cur_rep" =~ ^[0-9]+$ ]] && (( cur_rep > HPA_PEAK_REPLICAS )); then
      HPA_PEAK_REPLICAS="$cur_rep"
    fi

    if [[ "$first_scale_up_time" == "n/a" && "$HPA_START_REPLICAS" =~ ^[0-9]+$ ]]; then
      if ( [[ "$des_rep" =~ ^[0-9]+$ ]] && (( des_rep > HPA_START_REPLICAS )) ) || \
         ( [[ "$cur_rep" =~ ^[0-9]+$ ]] && (( cur_rep > HPA_START_REPLICAS )) ); then
        first_scale_up_time="$now_ts"
      fi
    fi

    if [[ "$HPA_MAX_REPLICAS" =~ ^[0-9]+$ && "$cur_rep" =~ ^[0-9]+$ ]] && (( cur_rep >= HPA_MAX_REPLICAS )); then
      if [[ "$max_reached_time" == "n/a" ]]; then
        max_reached_time="$now_ts"
      fi
      if ! $in_max; then
        in_max=true
        max_reached_epoch="$now_epoch"
        note=" [MAX REPLICAS]"
      fi
    elif $in_max; then
      max_sustained_s=$(( max_sustained_s + now_epoch - max_reached_epoch ))
      in_max=false
    fi

    printf '%-10s %-26s %-8s %-14s %-13s %-16s%s\n' \
      "$now_ts" "$stage_label" "$user_count" "${cpu_pct}% / ${target_cpu}%" "${des_rep} / ${cur_rep}" "${ready_pods}" "$note"
    sleep 5
  done

  local traffic_zero_time
  traffic_zero_time="$(date +%H:%M:%S)"

  local locust_rc=0
  if [[ -n "$LOCUST_PID" ]]; then
    wait "$LOCUST_PID" || locust_rc=$?
    LOCUST_PID=""
  fi
  trap 'on_signal INT 130' INT

  if $stopped_early; then
    LOCUST_STATUS="stopped early"
    ok "Locust stopped safely."
  elif [[ "$locust_rc" -eq 0 ]]; then
    LOCUST_STATUS="completed"
    ok "Locust run completed (traffic reached 0 at $traffic_zero_time)."
  else
    LOCUST_STATUS="failed (exit $locust_rc)"
    warn "Locust exited with code $locust_rc."
  fi

  if [[ "$HPA_MAX_REPLICAS" =~ ^[0-9]+$ ]] && (( HPA_PEAK_REPLICAS >= HPA_MAX_REPLICAS )); then
    HPA_REACHED_MAX="yes"
  else
    HPA_REACHED_MAX="no"
  fi

  tail -n 12 "$locust_log" || true
  echo

  local watch_steps=$(( (SCALE_DOWN_WATCH_SECONDS + 4) / 5 ))
  local watch_mins=$(( (SCALE_DOWN_WATCH_SECONDS + 59) / 60 ))
  local first_scale_down_time="n/a"
  local one_replica_time="n/a"
  local returned_to_one=false
  local min_rep
  min_rep="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.spec.minReplicas}' 2>/dev/null || echo "1")"
  min_rep="${min_rep:-1}"

  echo "Observing natural scale-down (up to ${watch_mins} min / ${SCALE_DOWN_WATCH_SECONDS}s; waiting for 120s stabilization + progressive 1 Pod/15s removal until $min_rep ready replica; Ctrl+C to finish early)..."
  printf '%-10s %-26s %-8s %-14s %-13s %-16s\n' "TIME" "STAGE" "USERS" "CPU / TARGET" "HPA DES/CUR" "WEB PODS READY"
  local stop_watch=false
  trap 'stop_watch=true' INT
  for _ in $(seq 1 "$watch_steps"); do
    $stop_watch && break
    local now_ts now_epoch cpu_now des_now cur_now ready_now note=""
    now_ts="$(date +%H:%M:%S)"
    now_epoch="$(date +%s)"
    cpu_now="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.status.currentMetrics[0].resource.current.averageUtilization}' 2>/dev/null || echo "?")"
    des_now="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.status.desiredReplicas}' 2>/dev/null || echo "?")"
    cur_now="$(kubectl get hpa "$HPA" -n "$NAMESPACE" -o jsonpath='{.status.currentReplicas}' 2>/dev/null || echo "?")"
    ready_now="$(kubectl get deploy "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.status.readyReplicas}' 2>/dev/null || echo "0")"
    ready_now="${ready_now:-0}"

    if [[ "$cpu_now" =~ ^[0-9]+$ ]] && (( cpu_now > HPA_PEAK_CPU_PCT )); then
      HPA_PEAK_CPU_PCT="$cpu_now"
    fi
    if $in_max && [[ "$cur_now" =~ ^[0-9]+$ && "$HPA_MAX_REPLICAS" =~ ^[0-9]+$ ]] && (( cur_now < HPA_MAX_REPLICAS )); then
      max_sustained_s=$(( max_sustained_s + now_epoch - max_reached_epoch ))
      in_max=false
    fi
    if [[ "$first_scale_down_time" == "n/a" && "$HPA_PEAK_REPLICAS" =~ ^[0-9]+$ ]]; then
      if ( [[ "$des_now" =~ ^[0-9]+$ ]] && (( des_now < HPA_PEAK_REPLICAS )) ) || \
         ( [[ "$cur_now" =~ ^[0-9]+$ ]] && (( cur_now < HPA_PEAK_REPLICAS )) ); then
        first_scale_down_time="$now_ts"
      fi
    fi
    if [[ "$des_now" =~ ^[0-9]+$ && "$cur_now" =~ ^[0-9]+$ && "$ready_now" =~ ^[0-9]+$ ]] && \
       (( des_now == min_rep && cur_now == min_rep && ready_now == min_rep )); then
      one_replica_time="$now_ts"
      returned_to_one=true
      note=" [RETURNED TO ${min_rep} REPLICA]"
    fi

    printf '%-10s %-26s %-8s %-14s %-13s %-16s%s\n' \
      "$now_ts" "Scale-down watch" "0" "${cpu_now}% / ${target_cpu}%" "${des_now} / ${cur_now}" "${ready_now}" "$note"
    if $returned_to_one; then
      ok "Deployment returned naturally to $min_rep ready replica at $one_replica_time."
      break
    fi
    sleep 5
  done
  trap 'on_signal INT 130' INT

  if $in_max; then
    max_sustained_s=$(( max_sustained_s + $(date +%s) - max_reached_epoch ))
    in_max=false
  fi

  echo
  echo "HPA summary:"
  echo "  Initial replicas:        $HPA_START_REPLICAS"
  echo "  First scale-up time:     $first_scale_up_time"
  echo "  Peak replicas:           $HPA_PEAK_REPLICAS (max=${HPA_MAX_REPLICAS:-unknown}, reached max=$HPA_REACHED_MAX)"
  echo "  Max replicas reached at: $max_reached_time (sustained ~${max_sustained_s}s)"
  echo "  Peak CPU utilization:    ${HPA_PEAK_CPU_PCT}% (target=${target_cpu}%)"
  echo "  Traffic zero time:       $traffic_zero_time"
  echo "  First scale-down time:   $first_scale_down_time"
  echo "  Returned to $min_rep replica:   $one_replica_time"

  if (( HPA_PEAK_REPLICAS > HPA_START_REPLICAS )); then
    ok "Scale-up occurred: replicas $HPA_START_REPLICAS -> peak $HPA_PEAK_REPLICAS (peak CPU: ${HPA_PEAK_CPU_PCT}%, reached max: $HPA_REACHED_MAX)."
  else
    warn "No scale-up occurred (initial=$HPA_START_REPLICAS, peak=$HPA_PEAK_REPLICAS, max=${HPA_MAX_REPLICAS:-unknown}, peak CPU=${HPA_PEAK_CPU_PCT}%, reached max=$HPA_REACHED_MAX)."
  fi

  if ! $returned_to_one; then
    warn "Deployment did not return to $min_rep replica within ${SCALE_DOWN_WATCH_SECONDS}s (never forced down). Collecting read-only diagnostics:"
    kubectl describe hpa "$HPA" -n "$NAMESPACE" || true
    kubectl get pods -n "$NAMESPACE" -l app=netscope-web -o wide || true
    kubectl top pods -n "$NAMESPACE" -l app=netscope-web || true
  fi

  stop_watch_processes
}

stage_final_summary() {
  stage "8/8" "Final status"
  local mk_state web_ready pg_ready vk_ready user_worker_count hpa_line

  mk_state="$(minikube status -f '{{.Host}}' 2>/dev/null || echo 'unknown')"
  resolve_app_url || true
  web_ready="$(kubectl get deploy "$SERVICE" -n "$NAMESPACE" -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || echo 'unknown')"
  pg_ready="$(kubectl get sts postgres -n "$NAMESPACE" -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || echo 'unknown')"
  vk_ready="$(kubectl get deploy valkey -n "$NAMESPACE" -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || echo 'unknown')"
  user_worker_count="$(kubectl get pods -n "$NAMESPACE" -l "netscope.io/managed-by=worker-manager" --no-headers 2>/dev/null | wc -l | tr -d ' ')"
  hpa_line="$(kubectl get hpa "$HPA" -n "$NAMESPACE" --no-headers 2>/dev/null || echo 'unavailable')"

  cat <<EOT
  Minikube:            $mk_state
  Web replicas:        $web_ready
  PostgreSQL ready:    $pg_ready
  Valkey ready:        $vk_ready
  Per-user workers:    $user_worker_count Pod(s)
  HPA:                 $hpa_line
  Locust test:         $LOCUST_STATUS (initial=$HPA_START_REPLICAS, peak=$HPA_PEAK_REPLICAS, max=${HPA_MAX_REPLICAS:-unknown}, peak CPU=${HPA_PEAK_CPU_PCT}%, reached max=$HPA_REACHED_MAX)
  Diagnostics:         ansible-playbook -i ansible/inventory.ini ansible/playbooks/diagnostics.yml
EOT

  print_demo_links "false"
  FINAL_LINKS_PRINTED=true
}

# ----------------------------------------------------------------- main

main() {
  parse_args "$@"
  stage_preflight
  stage_infrastructure
  stage_deploy
  stage_monitoring
  stage_worker_info
  stage_pcap_info
  print_demo_links "true"
  stage_locust_hpa
  stage_final_summary
}

# Allow sourcing this file in unit tests without running main().
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
