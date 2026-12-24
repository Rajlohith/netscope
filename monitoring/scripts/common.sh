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

# --- Grafana dashboard URL and anonymous Viewer access (Phase 3) -------------

GRAFANA_DASHBOARD_UID="netscope-autoscaling"
GRAFANA_DASHBOARD_SLUG="netscope-kubernetes-autoscaling"
GRAFANA_DASHBOARD_QUERY="from=now-30m&to=now&timezone=browser&refresh=5s"
GRAFANA_LOCAL_PORT_DEFAULT=3000

# The exact URL opened in the browser. Grafana is reached only through a
# port-forward bound to 127.0.0.1.
grafana_dashboard_url() {
  printf 'http://localhost:%s/d/%s/%s?%s' "${1:-$GRAFANA_LOCAL_PORT_DEFAULT}" \
    "$GRAFANA_DASHBOARD_UID" "$GRAFANA_DASHBOARD_SLUG" "$GRAFANA_DASHBOARD_QUERY"
}

# Reads the live grafana.ini from the cluster and succeeds only when anonymous
# access is enabled with the Viewer role.
grafana_anonymous_configured() {
  kubectl get configmap -n "$MONITORING_NAMESPACE" \
    -l "app.kubernetes.io/name=grafana,app.kubernetes.io/instance=$RELEASE_NAME" -o json 2>/dev/null |
    jq -r '[.items[].data["grafana.ini"] // empty][0] // ""' 2>/dev/null |
    awk '
      /^\[/ { in_anon = ($0 == "[auth.anonymous]"); next }
      in_anon && /^enabled[ ]*=[ ]*true[ ]*$/ { en = 1 }
      in_anon && /^org_role[ ]*=[ ]*Viewer[ ]*$/ { vw = 1 }
      END { exit !(en && vw) }'
}

# Sets GF_USER and GF_PASS (globals) from the local credential file, or else
# from the Kubernetes Secret. Values are never printed.
load_grafana_credentials() {
  GF_USER="" GF_PASS=""
  if [[ -r "$CREDENTIALS_FILE" ]]; then
    GF_USER="$(sed -n 's/^GRAFANA_USER=//p' "$CREDENTIALS_FILE" | head -n1)"
    GF_PASS="$(sed -n 's/^GRAFANA_PASSWORD=//p' "$CREDENTIALS_FILE" | head -n1)"
  fi
  if [[ -z "$GF_PASS" ]]; then
    GF_USER="$(kubectl get secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" -o jsonpath='{.data.admin-user}' 2>/dev/null | base64 -d 2>/dev/null || true)"
    GF_PASS="$(kubectl get secret "$GRAFANA_SECRET" -n "$MONITORING_NAMESPACE" -o jsonpath='{.data.admin-password}' 2>/dev/null | base64 -d 2>/dev/null || true)"
  fi
  [[ -n "$GF_USER" && -n "$GF_PASS" ]]
}

# check_grafana_anonymous BASE_URL
# Talks to Grafana at BASE_URL (for example http://localhost:3000) and prints one
# line per check. Returns 0 when every check passed, 1 otherwise.
#   1. The exact dashboard URL answers 200 with no redirect to the login page.
#   2. An anonymous request can read the dashboard, and the dashboard metadata
#      does not allow editing or administration.
#   3. Anonymous requests are refused (401/403) on a write endpoint and an admin
#      endpoint. The write probe sends an empty body, so nothing can be created
#      even if the check were to fail.
#   4. The login page still exists and the admin account still signs in.
check_grafana_anonymous() {
  local base="${1%/}" bad=0 url code redirect body
  local port="${base##*:}"
  url="$(grafana_dashboard_url "$port")"
  url="${base}${url#http://localhost:"$port"}"

  read -r code redirect < <(curl -sS -o /dev/null --max-time 15 --max-redirs 0 \
    -w '%{http_code} %{redirect_url}\n' "$url" 2>/dev/null || echo "000 -")
  if [[ "$code" == "200" ]]; then
    ok "Dashboard URL opens without a login redirect (HTTP 200)"
  else
    fail "Dashboard URL answered HTTP $code${redirect:+ (redirect to $redirect)}; anonymous access is not working"
    bad=1
  fi

  body="$(curl -sS --max-time 15 "$base/api/dashboards/uid/$GRAFANA_DASHBOARD_UID" 2>/dev/null || true)"
  if [[ "$(jq -r '.dashboard.uid // empty' <<<"$body" 2>/dev/null)" == "$GRAFANA_DASHBOARD_UID" ]]; then
    ok "Anonymous request can read dashboard uid=$GRAFANA_DASHBOARD_UID"
    if [[ "$(jq -r '(.meta.canEdit // false) or (.meta.canAdmin // false)' <<<"$body" 2>/dev/null)" == "false" ]]; then
      ok "Anonymous dashboard permissions: view only (canEdit=false, canAdmin=false)"
    else
      fail "Anonymous visitors can edit or administer the dashboard (must be Viewer only)"
      bad=1
    fi
  else
    fail "Anonymous request could not read the dashboard"
    bad=1
  fi

  code="$(curl -sS -o /dev/null --max-time 15 -X POST -H 'Content-Type: application/json' -d '{}' \
    -w '%{http_code}' "$base/api/dashboards/db" 2>/dev/null || echo 000)"
  if [[ "$code" == "401" || "$code" == "403" ]]; then
    ok "Anonymous write attempt refused (HTTP $code)"
  else
    fail "Anonymous write endpoint answered HTTP $code (expected 401 or 403): anonymous role is above Viewer"
    bad=1
  fi
  code="$(curl -sS -o /dev/null --max-time 15 -w '%{http_code}' "$base/api/admin/settings" 2>/dev/null || echo 000)"
  if [[ "$code" == "401" || "$code" == "403" ]]; then
    ok "Anonymous admin endpoint refused (HTTP $code)"
  else
    fail "Anonymous admin endpoint answered HTTP $code (expected 401 or 403)"
    bad=1
  fi

  code="$(curl -sS -o /dev/null --max-time 15 -w '%{http_code}' "$base/login" 2>/dev/null || echo 000)"
  if [[ "$code" == "200" ]]; then
    ok "Login page still available (HTTP 200)"
  else
    fail "Login page answered HTTP $code; the administrative login must stay functional"
    bad=1
  fi

  if load_grafana_credentials; then
    # Credentials go through stdin, never the command line or the log.
    body="$(printf 'user = "%s:%s"\n' "$GF_USER" "$GF_PASS" |
      curl -sS --max-time 15 -K - "$base/api/user" 2>/dev/null || true)"
    if [[ "$(jq -r '.isGrafanaAdmin // false' <<<"$body" 2>/dev/null)" == "true" ]]; then
      ok "Admin login works (Grafana server admin)"
    else
      fail "Admin login failed with the stored credentials"
      bad=1
    fi
  else
    fail "Grafana admin credentials not found (local file or Secret '$GRAFANA_SECRET')"
    bad=1
  fi
  GF_USER="" GF_PASS=""
  return "$bad"
}
