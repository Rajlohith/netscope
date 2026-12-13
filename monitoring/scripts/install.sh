#!/usr/bin/env bash
# shellcheck disable=SC2015,SC2034
# Installs (or re-applies) the NetScope monitoring stack: Prometheus, Grafana and
# kube-state-metrics via the pinned kube-prometheus-stack Helm chart, plus the
# provisioned "NetScope Kubernetes Autoscaling" dashboard.
# Safe to run again: it is idempotent and keeps an existing Grafana login.
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

require_cmd kubectl helm openssl jq
require_context
require_metrics_server

log "Installing $CHART_NAME $CHART_VERSION as release '$RELEASE_NAME' in namespace '$MONITORING_NAMESPACE'"

add_helm_repo
ok "Chart $CHART_VERSION found in $HELM_REPO_URL"
ensure_namespace
ensure_grafana_secret
helm_deploy
apply_dashboard

# Wait for Prometheus (created by the operator after the chart is installed).
# Hard limit: 5 minutes (300 s). PROMETHEUS_READY_TIMEOUT may lower it for testing.
timeout_s="${PROMETHEUS_READY_TIMEOUT:-300}"
(( timeout_s <= 300 )) || timeout_s=300
log "Waiting up to ${timeout_s}s for Prometheus to become ready (the operator creates it after the chart is installed)..."
deadline=$(( $(date +%s) + timeout_s ))
prometheus_ready=false
while :; do
  remaining=$(( deadline - $(date +%s) ))
  (( remaining > 0 )) || break
  step=$(( remaining < 10 ? remaining : 10 ))
  if kubectl wait --for=condition=Ready pod -l app.kubernetes.io/name=prometheus \
       -n "$MONITORING_NAMESPACE" --timeout="${step}s" >/dev/null 2>&1; then
    prometheus_ready=true
    break
  fi
  # 'kubectl wait' returns at once while the pod does not exist yet; avoid a busy loop.
  remaining=$(( deadline - $(date +%s) ))
  (( remaining > 0 )) && sleep $(( remaining < 5 ? remaining : 5 ))
done
if $prometheus_ready; then
  ok "Prometheus is ready"
else
  fail "Prometheus did not become Ready within ${timeout_s}s"
  kubectl get pods -n "$MONITORING_NAMESPACE" -l app.kubernetes.io/name=prometheus -o wide >&2 || true
  kubectl describe pods -n "$MONITORING_NAMESPACE" -l app.kubernetes.io/name=prometheus 2>&1 | tail -n 25 >&2 || true
  kubectl get events -n "$MONITORING_NAMESPACE" --sort-by=.lastTimestamp 2>&1 | tail -n 10 >&2 || true
  die "Timed out waiting for Prometheus. The Helm release is installed; fix the cause above (often not enough Minikube memory) and re-run monitoring/scripts/install.sh, which is safe to repeat."
fi

metrics_api_available && ok "Metrics Server still serves the Kubernetes Metrics API (HPA unaffected)" ||
  warn "Metrics API not available; check Metrics Server (kubectl top nodes)"

print_access_instructions
log
log "Next: monitoring/scripts/verify.sh"
