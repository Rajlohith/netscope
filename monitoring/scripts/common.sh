#!/usr/bin/env bash
# shellcheck disable=SC2015,SC2034
# Shared helpers for the monitoring scripts. Source this file; do not run it.

MON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../versions.env
source "$MON_DIR/versions.env"
VALUES_FILE="$MON_DIR/helm/kube-prometheus-stack-values.yaml"
DASHBOARD_DIR="$MON_DIR/grafana"
DASHBOARD_JSON="$MON_DIR/grafana/dashboards/netscope-autoscaling.json"

# Local, per-user credential copy. Deliberately outside the repository so it is
# never committed or packaged.
SECRETS_DIR="${NETSCOPE_MONITORING_SECRETS_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/netscope-monitoring}"
CREDENTIALS_FILE="$SECRETS_DIR/grafana-admin.env"

log()  { printf '%s\n' "$*"; }
ok()   { printf '  [ OK ] %s\n' "$*"; }
warn() { printf '  [WARN] %s\n' "$*" >&2; }
fail() { printf '  [FAIL] %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

require_cmd() {
  local c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || die "Required command not found: $c"
  done
}

require_context() {
  local current
  current="$(kubectl config current-context 2>/dev/null || true)"
  [[ "$current" == "$KUBE_CONTEXT" ]] ||
    die "kubectl context is '${current:-none}', expected '$KUBE_CONTEXT'. Run: kubectl config use-context $KUBE_CONTEXT (or set NETSCOPE_KUBE_CONTEXT)."
  kubectl get nodes >/dev/null 2>&1 || die "Cannot reach the cluster. Is Minikube running? (minikube start)"
}

# Metrics Server must keep serving the Kubernetes Metrics API: the HPA reads CPU
# from it. Prometheus does not replace it and these scripts never modify it.
metrics_api_available() {
  [[ "$(kubectl get apiservice v1beta1.metrics.k8s.io \
      -o jsonpath='{.status.conditions[?(@.type=="Available")].status}' 2>/dev/null)" == "True" ]] &&
    kubectl top nodes >/dev/null 2>&1
}

require_metrics_server() {
  metrics_api_available ||
    die "The Kubernetes Metrics API (Metrics Server) is not available. The HPA needs it. Run: minikube addons enable metrics-server"
}

add_helm_repo() {
  helm repo add "$HELM_REPO_NAME" "$HELM_REPO_URL" --force-update >/dev/null
  helm repo update "$HELM_REPO_NAME" >/dev/null
  helm search repo "$HELM_REPO_NAME/$CHART_NAME" --version "$CHART_VERSION" 2>/dev/null |
    grep -q "$CHART_NAME" ||
    die "Chart $HELM_REPO_NAME/$CHART_NAME version $CHART_VERSION was not found in the repository. Check CHART_VERSION in monitoring/versions.env (list: helm search repo $HELM_REPO_NAME/$CHART_NAME --versions)."
}

ensure_namespace() {
  kubectl create namespace "$MONITORING_NAMESPACE" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
}

# Creates the Grafana admin Secret with a random password the first time only.
# An existing Secret is never overwritten, so upgrades keep the same login.
ensure_grafana_secret() {
  if kubectl get secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" >/dev/null 2>&1; then
    ok "Grafana admin Secret '$GRAFANA_SECRET' already exists (kept)"
    return
  fi
  local password
  password="$(openssl rand -hex 16)"
  kubectl create secret generic "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" \
    --from-literal=admin-user=admin \
    --from-literal=admin-password="$password" >/dev/null
  # Local copy for the operator, outside the repository, readable only by you.
  umask 077
  mkdir -p "$SECRETS_DIR"
  printf 'GRAFANA_USER=admin\nGRAFANA_PASSWORD=%s\n' "$password" >"$CREDENTIALS_FILE"
  chmod 600 "$CREDENTIALS_FILE"
  ok "Generated Grafana credentials; local copy: $CREDENTIALS_FILE"
}

apply_dashboard() {
  kubectl apply -k "$DASHBOARD_DIR" >/dev/null
  ok "Dashboard ConfigMap applied (label grafana_dashboard=1)"
}

helm_deploy() {
  helm upgrade --install "$RELEASE_NAME" "$HELM_REPO_NAME/$CHART_NAME" \
    --namespace "$MONITORING_NAMESPACE" \
    --version "$CHART_VERSION" \
    --values "$VALUES_FILE" \
    --wait --timeout 10m
}

# Query Prometheus through the Kubernetes API server's service proxy, so no
# port-forward is needed. Prints the raw JSON response.
prom_query() {
  local encoded
  encoded="$(jq -rn --arg q "$1" '$q|@uri')"
  kubectl get --raw \
    "/api/v1/namespaces/$MONITORING_NAMESPACE/services/prometheus-operated:9090/proxy/api/v1/query?query=$encoded"
}

print_access_instructions() {
  cat <<EOT

Grafana access (ClusterIP service; nothing is exposed outside the cluster):
  monitoring/scripts/grafana-access.sh          # port-forward on http://localhost:3000
  monitoring/scripts/grafana-access.sh --show   # print the login

Dashboard: "NetScope Kubernetes Autoscaling" (folder: General)
EOT
}
