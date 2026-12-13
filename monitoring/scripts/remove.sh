#!/usr/bin/env bash
# Removes the monitoring stack. Never touches Metrics Server or the netscope namespace.
#
#   scripts/remove.sh [--yes] [--keep-credentials] [--purge-crds]
#
#   --yes               do not ask for confirmation
#   --keep-credentials  keep the Grafana Secret and the local credentials file
#   --purge-crds        also delete the Prometheus Operator CRDs (*.monitoring.coreos.com).
#                       Helm never removes CRDs itself. Deleting them deletes every
#                       ServiceMonitor, PrometheusRule, etc. in the whole cluster.
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

assume_yes=false; keep_creds=false; purge_crds=false
for arg in "$@"; do
  case "$arg" in
    --yes) assume_yes=true ;;
    --keep-credentials) keep_creds=true ;;
    --purge-crds) purge_crds=true ;;
    -h|--help) sed -n '2,11p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) die "Unknown argument: $arg" ;;
  esac
done

require_cmd kubectl helm
require_context

log "This removes release '$RELEASE_NAME' and namespace '$MONITORING_NAMESPACE' (Prometheus data included)."
$keep_creds || log "It also deletes the Grafana login (Secret and $CREDENTIALS_FILE)."
$purge_crds && log "It also deletes the Prometheus Operator CRDs cluster-wide."
if ! $assume_yes; then
  read -r -p "Continue? [y/N] " answer
  [[ "$answer" =~ ^[Yy]$ ]] || { log "Aborted."; exit 1; }
fi

kubectl delete -k "$DASHBOARD_DIR" --ignore-not-found >/dev/null 2>&1 || true
ok "Dashboard ConfigMap removed"

if helm status "$RELEASE_NAME" -n "$MONITORING_NAMESPACE" >/dev/null 2>&1; then
  helm uninstall "$RELEASE_NAME" -n "$MONITORING_NAMESPACE" --wait >/dev/null
  ok "Helm release uninstalled"
else
  ok "Helm release was not installed"
fi

if ! $keep_creds; then
  kubectl delete secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" --ignore-not-found >/dev/null 2>&1 || true
  rm -f "$CREDENTIALS_FILE"
  ok "Grafana credentials removed"
fi

# Delete the namespace only if no other Helm release lives in it and credentials
# are not being kept.
if $keep_creds; then
  ok "Namespace '$MONITORING_NAMESPACE' kept (credentials kept)"
elif [[ -n "$(helm list -n "$MONITORING_NAMESPACE" -q 2>/dev/null)" ]]; then
  warn "Namespace '$MONITORING_NAMESPACE' still has other Helm releases; not deleted"
else
  kubectl delete namespace "$MONITORING_NAMESPACE" --ignore-not-found --wait=true >/dev/null
  ok "Namespace '$MONITORING_NAMESPACE' deleted"
fi

if $purge_crds; then
  mapfile -t crds < <(kubectl get crd -o name | grep -E '\.monitoring\.coreos\.com$' || true)
  if ((${#crds[@]})); then
    kubectl delete "${crds[@]}" >/dev/null
    ok "Deleted ${#crds[@]} Prometheus Operator CRDs"
  fi
else
  log "  (Prometheus Operator CRDs were left in place; use --purge-crds to remove them.)"
fi

if metrics_api_available; then
  ok "Metrics Server is untouched and still serves the Metrics API (HPA unaffected)"
else
  warn "Metrics API is not available; this script does not manage Metrics Server (minikube addons enable metrics-server)"
fi
