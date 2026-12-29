#!/usr/bin/env bash
# shellcheck disable=SC2015,SC2034
# Verifies the monitoring stack against a running cluster. Read-only.
#
# Checks: Metrics Server untouched, Helm release and pinned version, workloads
# ready, Alertmanager/Node Exporter absent, Prometheus readiness, kube-state-metrics
# and kubelet/cAdvisor scrape targets up, every metric used by the dashboard
# exists, every dashboard query executes (and returns data once NetScope and its
# HPA are deployed), Grafana health, Prometheus datasource and dashboard
# provisioning.
#
# Exit status: 0 if there were no failures, 1 otherwise. Warnings do not fail.
set -Euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

require_cmd kubectl helm jq curl
require_context

failures=0
pass()  { ok "$*"; }
flunk() { fail "$*"; failures=$((failures + 1)); }
check() { # check "description" command...
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then pass "$desc"; else flunk "$desc"; fi
}

log "== Metrics Server (must keep serving the HPA) =="
if kubectl get deployment metrics-server -n kube-system >/dev/null 2>&1; then
  pass "Deployment metrics-server exists in kube-system"
else
  warn "Deployment metrics-server not found in kube-system (is the API served by something else?)"
fi
check "Metrics API v1beta1.metrics.k8s.io is Available and 'kubectl top nodes' works" metrics_api_available

log "== Helm release =="
status="$(helm status "$RELEASE_NAME" -n "$MONITORING_NAMESPACE" -o json 2>/dev/null | jq -r '.info.status // "missing"')"
[[ "$status" == "deployed" ]] && pass "Release '$RELEASE_NAME' status: deployed" || flunk "Release '$RELEASE_NAME' status: $status"
chart="$(helm list -n "$MONITORING_NAMESPACE" -f "^${RELEASE_NAME}\$" -o json 2>/dev/null | jq -r '.[0].chart // "none"')"
[[ "$chart" == "$CHART_NAME-$CHART_VERSION" ]] && pass "Chart version matches pin: $chart" ||
  flunk "Chart is '$chart', pinned version is '$CHART_NAME-$CHART_VERSION'"

log "== Workloads in namespace '$MONITORING_NAMESPACE' =="
not_ready="$(kubectl get deployments,statefulsets -n "$MONITORING_NAMESPACE" -o json 2>/dev/null |
  jq -r '.items[] | select((.status.readyReplicas // 0) < (.spec.replicas // 1)) | .kind + "/" + .metadata.name')"
[[ -z "$not_ready" ]] && pass "All Deployments and StatefulSets are ready" || flunk "Not ready: $(echo "$not_ready" | tr '\n' ' ')"
check "Prometheus pod is Ready" kubectl wait --for=condition=Ready pod -l app.kubernetes.io/name=prometheus -n "$MONITORING_NAMESPACE" --timeout=5s
check "kube-state-metrics pod is Ready" kubectl wait --for=condition=Ready pod -l app.kubernetes.io/name=kube-state-metrics -n "$MONITORING_NAMESPACE" --timeout=5s
check "Grafana pod is Ready" kubectl wait --for=condition=Ready pod -l app.kubernetes.io/name=grafana -n "$MONITORING_NAMESPACE" --timeout=5s
for unwanted in alertmanager prometheus-node-exporter; do
  if [[ -z "$(kubectl get pods -n "$MONITORING_NAMESPACE" -l "app.kubernetes.io/name=$unwanted" -o name 2>/dev/null)" ]]; then
    pass "No $unwanted pods (disabled)"
  else
    flunk "$unwanted pods are running but should be disabled"
  fi
done
if ! kubectl get pods -n "$MONITORING_NAMESPACE" -o name 2>/dev/null | grep -qi loki; then
  pass "No Loki pods"
else
  flunk "Loki pods found"
fi

log "== Prometheus =="
ready="$(kubectl get --raw "/api/v1/namespaces/$MONITORING_NAMESPACE/services/prometheus-operated:9090/proxy/-/ready" 2>/dev/null || true)"
[[ "$ready" == *Ready* ]] && pass "Prometheus /-/ready answers Ready" || flunk "Prometheus /-/ready: '${ready:-no answer}'"

# target_up "description" 'promql'  -> passes when at least one series has value 1 and none has 0
target_up() {
  local desc="$1" query="$2" out n up down
  for _ in 1 2 3 4; do
    out="$(prom_query "$query" 2>/dev/null || true)"
    n="$(jq -r '.data.result | length' <<<"$out" 2>/dev/null || echo 0)"
    [[ "$n" -gt 0 ]] && break
    sleep 10
  done
  up="$(jq -r '[.data.result[]? | select(.value[1]=="1")] | length' <<<"$out" 2>/dev/null || echo 0)"
  down="$(jq -r '[.data.result[]? | select(.value[1]!="1")] | length' <<<"$out" 2>/dev/null || echo 0)"
  if [[ "$up" -gt 0 && "$down" -eq 0 ]]; then pass "$desc ($up target up)"; else flunk "$desc (up=$up, down=$down)"; fi
}
target_up "Prometheus scrapes kube-state-metrics" 'up{job="kube-state-metrics"}'
target_up "Prometheus scrapes kubelet cAdvisor"   'up{job="kubelet", metrics_path="/metrics/cadvisor"}'

ksm_image="$(kubectl get deployment -n "$MONITORING_NAMESPACE" -l app.kubernetes.io/name=kube-state-metrics \
  -o jsonpath='{.items[0].spec.template.spec.containers[0].image}' 2>/dev/null || true)"
log "  kube-state-metrics image: ${ksm_image:-unknown} (dashboard queries were written against v2.21.0 metric names)"

log "== Dashboard queries =="
[[ -f "$DASHBOARD_JSON" ]] || { flunk "Dashboard JSON not found: $DASHBOARD_JSON"; }
app_present=false
if kubectl get deployment "$APP_DEPLOYMENT" -n "$APP_NAMESPACE" >/dev/null 2>&1 &&
   kubectl get hpa "$APP_HPA" -n "$APP_NAMESPACE" >/dev/null 2>&1; then
  app_present=true
  pass "NetScope Deployment '$APP_DEPLOYMENT' and HPA '$APP_HPA' exist in '$APP_NAMESPACE'"
else
  warn "NetScope Deployment/HPA not found in '$APP_NAMESPACE'; queries are checked for syntax only, empty results are not failures"
fi

# Metric names referenced by the dashboard must exist in this Prometheus.
mapfile -t exprs < <(jq -r '.panels[] | select(.targets) | .targets[].expr' "$DASHBOARD_JSON")
mapfile -t metric_names < <(printf '%s\n' "${exprs[@]}" | grep -oE '\b(kube|container)_[a-z_]+' | sort -u)
for m in "${metric_names[@]}"; do
  c="0"
  for attempt in 1 2 3 4; do
    c="$(prom_query "count($m)" 2>/dev/null | jq -r '.data.result[0].value[1] // "0"' 2>/dev/null || echo 0)"
    [[ "$c" != "0" ]] && break
    $app_present && [[ $attempt -lt 4 ]] && sleep 10
    ! $app_present && break
  done
  if [[ "$c" != "0" ]]; then
    pass "metric exists: $m"
  elif $app_present; then
    flunk "metric missing: $m"
  else
    warn "metric has no series yet: $m"
  fi
done

# Execute every query exactly as the dashboard defines it. Grafana's
# $__rate_interval is replaced by a fixed 1m window.
i=0
while IFS=$'\t' read -r title expr; do
  i=$((i + 1))
  q="${expr//\$__rate_interval/1m}"
  result=""
  for attempt in 1 2 3; do
    result="$(prom_query "$q" 2>/dev/null || true)"
    [[ "$(jq -r '.status // "error"' <<<"$result" 2>/dev/null)" == "success" ]] || break
    [[ "$(jq -r '.data.result | length' <<<"$result")" -gt 0 ]] && break
    $app_present && [[ $attempt -lt 3 ]] && sleep 15
    ! $app_present && break
  done
  st="$(jq -r '.status // "error"' <<<"$result" 2>/dev/null || echo error)"
  n="$(jq -r '.data.result | length' <<<"$result" 2>/dev/null || echo 0)"
  if [[ "$st" != "success" ]]; then
    flunk "query $i [$title] failed: $(jq -r '.error // "no response"' <<<"$result" 2>/dev/null)"
  elif [[ "$n" -eq 0 ]]; then
    if $app_present; then flunk "query $i [$title] returned no series"; else warn "query $i [$title] ran, no series (NetScope not deployed)"; fi
  else
    pass "query $i [$title] returned $n series"
  fi
done < <(jq -r '.panels[] | select(.targets) | .title as $t | .targets[] | [$t, .expr] | @tsv' "$DASHBOARD_JSON")

# Every query must be scoped to the NetScope namespace, and the original
# autoscaling panels (id <= 5) must stay scoped to the web deployment (or its HPA).
unscoped="$(jq -r --arg ns "$APP_NAMESPACE" \
  '.panels[] | select(.targets) | .targets[] | select((.expr | contains("namespace=\"" + $ns + "\"")) | not) | .expr' "$DASHBOARD_JSON")"
[[ -z "$unscoped" ]] && pass "All queries filter on namespace=$APP_NAMESPACE" || flunk "Unscoped queries: $unscoped"

unscoped_hpa="$(jq -r --arg ns "$APP_NAMESPACE" --arg dep "$APP_DEPLOYMENT" \
  '.panels[] | select((.id <= 5) and .targets) | .targets[] | select((.expr | contains("namespace=\"" + $ns + "\"") and contains($dep)) | not) | .expr' "$DASHBOARD_JSON")"
[[ -z "$unscoped_hpa" ]] && pass "All autoscaling panels (id 1-5) filter on namespace=$APP_NAMESPACE and $APP_DEPLOYMENT" || flunk "Unscoped autoscaling queries: $unscoped_hpa"

# Per-user worker pod names contain user UUIDs; reject any target that exposes
# raw pod labels on per-user worker UUID queries.
uuid_leak="$(jq -r \
  '.panels[] | select(.targets) | .title as $t | .targets[] | select((.expr | contains("0-9a-f")) and ((.legendFormat // "") | test("\\{\\{\\s*pod\\s*\\}\\}"))) | [$t, .legendFormat] | @tsv' "$DASHBOARD_JSON")"
[[ -z "$uuid_leak" ]] && pass "No per-user worker queries expose raw pod/user-ID labels" || flunk "Potential user-ID label exposure: $uuid_leak"

log "== Grafana =="
svc="$(kubectl get svc -n "$MONITORING_NAMESPACE" -l "app.kubernetes.io/name=grafana,app.kubernetes.io/instance=$RELEASE_NAME" \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [[ -z "$svc" ]]; then
  flunk "Grafana service not found"
else
  port=13000
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    flunk "Local port $port is in use; cannot check Grafana (free it and retry)"
  else
    kubectl port-forward --address 127.0.0.1 -n "$MONITORING_NAMESPACE" "svc/$svc" "$port:80" >/dev/null 2>&1 &
    pf_pid=$!
    trap 'kill "$pf_pid" 2>/dev/null || true' EXIT
    for _ in $(seq 1 20); do curl -fsS "http://127.0.0.1:$port/api/health" >/dev/null 2>&1 && break; sleep 1; done
    health="$(curl -fsS "http://127.0.0.1:$port/api/health" 2>/dev/null || true)"
    [[ "$(jq -r '.database // empty' <<<"$health" 2>/dev/null)" == "ok" ]] && pass "Grafana /api/health: database ok" || flunk "Grafana /api/health: ${health:-no answer}"

    gpass="$(kubectl get secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" -o jsonpath='{.data.admin-password}' 2>/dev/null | base64 -d || true)"
    guser="$(kubectl get secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" -o jsonpath='{.data.admin-user}' 2>/dev/null | base64 -d || true)"
    if [[ -z "$gpass" ]]; then
      flunk "Grafana Secret '$GRAFANA_SECRET' missing or empty"
    else
      # Credentials go through stdin, not the command line.
      gcurl() { printf 'user = "%s:%s"\n' "$guser" "$gpass" | curl -fsS -K - "http://127.0.0.1:$port$1" 2>/dev/null; }
      ds="$(gcurl /api/datasources/uid/prometheus || true)"
      [[ "$(jq -r '.type // empty' <<<"$ds" 2>/dev/null)" == "prometheus" ]] && pass "Grafana datasource uid=prometheus exists (type prometheus)" || flunk "Prometheus datasource (uid prometheus) not found"
      dsh="$(gcurl /api/datasources/uid/prometheus/health || true)"
      [[ "$(jq -r '.status // empty' <<<"$dsh" 2>/dev/null)" == "OK" ]] && pass "Grafana can query Prometheus (datasource health OK)" || flunk "Datasource health: ${dsh:-no answer}"
      found=""
      for _ in $(seq 1 12); do
        found="$(gcurl "/api/dashboards/uid/netscope-autoscaling" | jq -r '.dashboard.title // empty' 2>/dev/null || true)"
        [[ -n "$found" ]] && break
        sleep 5
      done
      [[ "$found" == "NetScope Kubernetes Autoscaling" ]] && pass "Dashboard provisioned: '$found'" || flunk "Dashboard 'NetScope Kubernetes Autoscaling' not provisioned yet"
      # Run the dashboard's first query through Grafana's own datasource proxy.
      gq="$(jq -rn --arg q "$(jq -r '.panels[0].targets[0].expr' "$DASHBOARD_JSON")" '$q|@uri')"
      via="$(gcurl "/api/datasources/proxy/uid/prometheus/api/v1/query?query=$gq" || true)"
      [[ "$(jq -r '.status // empty' <<<"$via" 2>/dev/null)" == "success" ]] && pass "Query through Grafana's datasource proxy succeeded" || flunk "Query through Grafana failed: ${via:-no answer}"
    fi
    log "== Grafana anonymous Viewer access and admin login =="
    check_grafana_anonymous "http://127.0.0.1:$port" || failures=$((failures + 1))
    kill "$pf_pid" 2>/dev/null || true
  fi
fi

log
if [[ "$failures" -eq 0 ]]; then
  log "RESULT: all checks passed."
else
  log "RESULT: $failures check(s) failed."
  exit 1
fi
