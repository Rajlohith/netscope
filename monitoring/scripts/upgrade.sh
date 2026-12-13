#!/usr/bin/env bash
# Upgrades the existing release to the chart version pinned in versions.env and
# re-applies the values file and the dashboard. The Grafana login is kept.
#
#   scripts/upgrade.sh                    # use CHART_VERSION from versions.env
#   scripts/upgrade.sh --version 96.3.0   # try another chart version once
#                                         # (then update versions.env to keep it)
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version) [[ $# -ge 2 ]] || die "--version needs a value"; CHART_VERSION="$2"; shift 2 ;;
    -h|--help) sed -n '2,8p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) die "Unknown argument: $1" ;;
  esac
done

require_cmd kubectl helm openssl jq
require_context
require_metrics_server

helm status "$RELEASE_NAME" -n "$MONITORING_NAMESPACE" >/dev/null 2>&1 ||
  die "Release '$RELEASE_NAME' is not installed in '$MONITORING_NAMESPACE'. Run monitoring/scripts/install.sh first."

current="$(helm list -n "$MONITORING_NAMESPACE" -f "^${RELEASE_NAME}\$" -o json | jq -r '.[0].chart')"
log "Installed chart: $current"
log "Target chart:    $CHART_NAME-$CHART_VERSION"
log "Major chart upgrades can change CRDs and values; read the chart's upgrade notes first:"
log "  https://github.com/prometheus-community/helm-charts/blob/main/charts/kube-prometheus-stack/README.md#upgrading-chart"

add_helm_repo
ensure_grafana_secret
helm_deploy
apply_dashboard

log
log "Upgrade finished. Run monitoring/scripts/verify.sh"
