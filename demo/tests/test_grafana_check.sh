#!/usr/bin/env bash
# Runs check_grafana_anonymous (monitoring/scripts/common.sh) against a fake Grafana.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$TMP"' EXIT
export NETSCOPE_MONITORING_SECRETS_DIR="$TMP/cfg"
mkdir -p "$TMP/cfg"
printf 'GRAFANA_USER=admin\nGRAFANA_PASSWORD=s3cret\n' >"$TMP/cfg/grafana-admin.env"
# shellcheck source=/dev/null
source "$ROOT/monitoring/scripts/common.sh"
fails=0
expect() { # expect MODE EXPECTED_RC [creds-file-state]
  local port=$((30000 + RANDOM % 20000))
  python3 "$HERE/fake_grafana.py" "$port" "$1" &
  local pid=$!
  for _ in $(seq 1 50); do curl -fs "http://127.0.0.1:$port/api/health" >/dev/null 2>&1 && break; sleep 0.1; done
  echo "--- mode=$1 (expect rc=$2)"
  check_grafana_anonymous "http://127.0.0.1:$port"
  local rc=$?
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
  if [[ "$rc" != "$2" ]]; then echo "UNEXPECTED rc=$rc"; fails=$((fails + 1)); fi
}
expect viewer 0
expect login 1
expect editor 1
printf 'GRAFANA_USER=admin\nGRAFANA_PASSWORD=wrong\n' >"$TMP/cfg/grafana-admin.env"
expect viewer 1
[[ "$(grafana_dashboard_url)" == "http://localhost:3000/d/netscope-autoscaling/netscope-kubernetes-autoscaling?from=now-30m&to=now&timezone=browser&refresh=5s" ]] || { echo "dashboard URL mismatch"; fails=$((fails + 1)); }
echo "failures: $fails"
exit "$fails"
