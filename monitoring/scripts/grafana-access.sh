#!/usr/bin/env bash
# Opens a local port-forward to Grafana, or prints the generated login.
#
#   scripts/grafana-access.sh          # http://localhost:3000 (Ctrl+C to stop)
#   scripts/grafana-access.sh --show   # print the admin user and password
#   GRAFANA_LOCAL_PORT=3100 scripts/grafana-access.sh
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

require_cmd kubectl
require_context

svc="$(kubectl get svc -n "$MONITORING_NAMESPACE" \
  -l "app.kubernetes.io/name=grafana,app.kubernetes.io/instance=$RELEASE_NAME" \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
[[ -n "$svc" ]] || die "Grafana service not found. Run monitoring/scripts/install.sh first."

if [[ "${1:-}" == "--show" ]]; then
  user="$(kubectl get secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" -o jsonpath='{.data.admin-user}' | base64 -d)"
  pass="$(kubectl get secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" -o jsonpath='{.data.admin-password}' | base64 -d)"
  printf 'user:     %s\npassword: %s\n' "$user" "$pass"
  exit 0
fi

port="${GRAFANA_LOCAL_PORT:-3000}"
log "Grafana (127.0.0.1 only): http://localhost:$port   (dashboard opens without login; admin password: run with --show)"
log "Dashboard: NetScope Kubernetes Autoscaling.  Press Ctrl+C to stop."
exec kubectl port-forward --address 127.0.0.1 -n "$MONITORING_NAMESPACE" "svc/$svc" "$port:80"
