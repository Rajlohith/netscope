#!/usr/bin/env bash
# End-to-end test of demo.sh with stub binaries and a fake cluster (no Minikube).
# It exercises the REAL demo.sh, control panel, runner and HTTP API; kubectl,
# minikube, helm, docker, ansible, xdg-open, Grafana and Locust are test doubles.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "$HERE/../.." && pwd)"
TMP="$(mktemp -d)"
FAILS=0
cleanup_all() { [[ -n "${DEBUG:-}" ]] && { echo "--- demo.out tail"; tail -40 "$TMP/demo.out"; }; pkill -f "$TMP" 2>/dev/null; pkill -f 'fake_grafana.py 3000' 2>/dev/null; rm -rf "$TMP"; }
trap cleanup_all EXIT

mkdir -p "$TMP/proj" "$TMP/bin" "$TMP/cfg"
cp -a "$SRC/." "$TMP/proj/"
rm -rf "$TMP/proj/.demo-runtime"
P="$TMP/proj"
# Test doubles for the scripts that need a real Helm/Prometheus (tested separately).
printf '#!/usr/bin/env bash\necho "stub verify.sh"\nexit "${STUB_VERIFY_RC:-0}"\n' >"$P/monitoring/scripts/verify.sh"
printf '#!/usr/bin/env bash\necho "stub install.sh"\n' >"$P/monitoring/scripts/install.sh"
chmod +x "$P"/monitoring/scripts/*.sh

NODEPORT=$((31000 + RANDOM % 1000))
cat >"$TMP/bin/kubectl" <<STUB
#!/usr/bin/env bash
echo "\$*" >>"$TMP/kubectl-all.log"
case "\$*" in
  "config current-context"|get\ hpa/*|patch\ hpa/*) exec python3 "$P/demo/tests/fake_kubectl.py" "\$@" ;;
  "get nodes") echo "NAME STATUS"; echo "minikube Ready" ;;
  "top nodes") echo "minikube 100m 5%" ;;
  *apiservice*) echo True ;;
  get\ svc\ netscope-web*type*) echo NodePort ;;
  get\ svc\ netscope-web*nodePort*) echo $NODEPORT ;;
  get\ svc\ -n\ monitoring*) echo kube-prometheus-stack-grafana ;;
  get\ configmap*) printf '{"items":[{"data":{"grafana.ini":"[auth.anonymous]\\\\nenabled = true\\\\norg_role = Viewer\\\\n[users]\\\\nviewers_can_edit = false\\\\n"}}]}' ;;
  port-forward*) echo "forwarding \$*" >>"$TMP/portforward-args.log"; exec python3 "$P/demo/tests/fake_grafana.py" 3000 "\${FAKE_GRAFANA_MODE:-viewer}" ;;
  get\ hpa\ *|get\ deployments,pods*) echo "NAME READY"; echo "netscope-web 1/1" ;;
  *) echo "stub kubectl: \$*" >&2; exit 0 ;;
esac
STUB
cat >"$TMP/bin/minikube" <<'STUB'
#!/usr/bin/env bash
case "$*" in status*) echo Running ;; ip) echo 127.0.0.1 ;; esac
STUB
cat >"$TMP/bin/helm" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  status) echo '{"info":{"status":"deployed"}}' ;;
  list) echo '[{"chart":"kube-prometheus-stack-96.2.1"}]' ;;
esac
STUB
printf '#!/usr/bin/env bash\nexit 0\n' >"$TMP/bin/docker"
printf '#!/usr/bin/env bash\necho "ansible-playbook $*" >>"%s/ansible.log"\n' "$TMP" >"$TMP/bin/ansible-playbook"
printf '#!/usr/bin/env bash\necho "    localhost"\n' >"$TMP/bin/ansible"
printf '#!/usr/bin/env bash\necho "xdg-open $*" >>"%s/xdg.log"\n' "$TMP" >"$TMP/bin/xdg-open"
chmod +x "$TMP"/bin/*

printf 'GRAFANA_USER=admin\nGRAFANA_PASSWORD=s3cret\n' >"$TMP/cfg/grafana-admin.env"
cat >"$TMP/health.py" <<EOF2
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length","2"); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self,*a): pass
http.server.ThreadingHTTPServer(("127.0.0.1", $NODEPORT), H).serve_forever()
EOF2
python3 "$TMP/health.py" &

export PATH="$TMP/bin:/home/claude/bin:$PATH"
export NETSCOPE_MONITORING_SECRETS_DIR="$TMP/cfg"
export NETSCOPE_LOCUST="$P/demo/tests/fake_locust.py"
export FAKE_KUBE_STATE="$TMP/state.json" FAKE_LOAD_FLAG="$TMP/load.flag"
export NETSCOPE_DEMO_NO_BROWSER=0 NETSCOPE_DEMO_EXIT_GRACE=2 NETSCOPE_DEMO_PORT=18765
PANEL="http://127.0.0.1:18765"

reset_state() {
  printf '{"calls":[],"context":"minikube","load_flag":"%s","cooldown_polls":3,"hpa":{"min":1,"max":5,"target":50,"desired":1,"current":1},"ready":1}' "$FAKE_LOAD_FLAG" >"$FAKE_KUBE_STATE"
  rm -f "$FAKE_LOAD_FLAG" "$TMP/xdg.log" "$TMP/ansible.log" "$TMP/portforward-args.log" "$P/.demo-runtime/hpa-original.json"
}
hpa() { python3 -c "import json;h=json.load(open('$FAKE_KUBE_STATE'))['hpa'];print(h['max'],h['target'],h['current'])"; }
check() { # check "description" command...
  local d="$1"; shift
  if "$@"; then echo "  PASS  $d"; else echo "  FAIL  $d"; FAILS=$((FAILS + 1)); fi
}
procs_left() { pgrep -f '[f]ake_grafana.py 3000|[c]ontrol_panel.py --app-url|[f]ake_locust.py' >/dev/null; }
wait_panel() { for _ in $(seq 1 60); do curl -fs "$PANEL/api/state" >/dev/null 2>&1 && return 0; sleep 0.5; done; return 1; }
wait_state() { for _ in $(seq 1 "${2:-120}"); do [[ "$(curl -fs "$PANEL/api/state" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])' 2>/dev/null)" == "$1" ]] && return 0; sleep 0.5; done; return 1; }
wait_load() { for _ in $(seq 1 120); do [[ "$(curl -fs "$PANEL/api/state" | python3 -c 'import sys,json;print(json.load(sys.stdin)["load"]["total_requests"])' 2>/dev/null)" -gt 100 ]] 2>/dev/null && return 0; sleep 0.5; done; return 1; }
post() { curl -fs -X POST -H 'Content-Type: application/json' -H "Origin: $PANEL" -d "$2" "$PANEL$1" >/dev/null; }
START='{"users":50,"spawn_rate":5,"duration":30,"max_replicas":3,"cpu_target":40}'

start_demo() {
  rm -f "$TMP/demo.pid"
  (cd "$P" && setsid bash -c 'echo $$ >"$1"; exec ./demo.sh' _ "$TMP/demo.pid" >"$TMP/demo.out" 2>&1 &)
  for _ in $(seq 1 50); do [[ -s "$TMP/demo.pid" ]] && break; sleep 0.1; done
  DPID="$(cat "$TMP/demo.pid")"
}
wait_exit() { for _ in $(seq 1 "${1:-120}"); do kill -0 "$DPID" 2>/dev/null || return 0; sleep 0.5; done; return 1; }
exit_code_of() { # demo.sh was started via setsid in a subshell; recover its rc from the output marker
  tail -n 3 "$TMP/demo.out" >/dev/null; echo "$RC"; }

scenario_A() {
echo "=== A: full run, Stop pressed during load, demo.sh exits by itself ==="
reset_state
start_demo
check "control panel came up" wait_panel
check "three tabs opened (NetScope, exact Grafana URL, control panel)" bash -c "for i in \$(seq 1 40); do [[ \$(grep -c xdg-open '$TMP/xdg.log' 2>/dev/null) == 3 ]] && break; sleep 0.5; done; grep -c xdg-open '$TMP/xdg.log' | grep -qx 3 && grep -q 'http://localhost:3000/d/netscope-autoscaling/netscope-kubernetes-autoscaling?from=now-5m&to=now&timezone=browser&refresh=5s' '$TMP/xdg.log' && grep -q ':$NODEPORT' '$TMP/xdg.log' && grep -q '$PANEL' '$TMP/xdg.log'"
check "port-forward bound to 127.0.0.1" grep -q -- '--address 127.0.0.1' "$TMP/portforward-args.log"
check "NodePort from the cluster used for the app URL" grep -q "127.0.0.1:$NODEPORT" "$TMP/demo.out"
check "Ansible ran prerequisites, deploy and verify with -i inventory.ini" bash -c "grep -c -- '-i inventory.ini' '$TMP/ansible.log' | grep -qx 3"
post /api/start "$START"
check "load reaches Locust" wait_load
check "HPA max/target applied during run" bash -c "[[ \"\$(python3 -c \"import json;h=json.load(open('$FAKE_KUBE_STATE'))['hpa'];print(h['max'],h['target'])\")\" == '3 40' ]]"
post /api/stop '{}'
check "demo.sh exits by itself after scale-down" wait_exit 240
check "original HPA settings restored (max 5, target 50)" bash -c "[[ \"\$(python3 -c \"import json;h=json.load(open('$FAKE_KUBE_STATE'))['hpa'];print(h['max'],h['target'],h['current'])\")\" == '5 50 1' ]]"
check "results printed in the terminal" grep -q "DEMO RESULTS" "$TMP/demo.out"
check "DEMO COMPLETED banner" grep -q "DEMO COMPLETED" "$TMP/demo.out"
pgrep -fa '[f]ake_grafana.py 3000|[c]ontrol_panel.py --app-url|[f]ake_locust.py' | sed "s/^/    left: /"; echo "    xdg:"; cat "$TMP/xdg.log" 2>&1 | sed "s/^/    /"
check "no leftover processes" bash -c "sleep 1; ! pgrep -f '[f]ake_grafana.py 3000|[c]ontrol_panel.py --app-url|[f]ake_locust.py' >/dev/null"
check "no kubectl scale / deployment patch ever issued" bash -c "! grep -E '^(scale|patch deploy|apply|delete)' '$TMP/kubectl-all.log'"
check "admin password never appears in output or logs" bash -c "! grep -rq s3cret '$TMP/demo.out' '$P/.demo-runtime'"

}
scenario_B() {
echo "=== B: Ctrl+C (SIGINT to the process group) during load ==="
reset_state
start_demo
wait_panel; post /api/start "$START"; wait_load
echo "  HPA during load: $(hpa)"
kill -INT -- "-$DPID"
check "demo.sh ends after Ctrl+C" wait_exit 120
check "HPA settings restored after Ctrl+C" bash -c "[[ \"\$(python3 -c \"import json;h=json.load(open('$FAKE_KUBE_STATE'))['hpa'];print(h['max'],h['target'])\")\" == '5 50' ]]"
check "Locust, port-forward and panel all gone" bash -c "sleep 1; ! pgrep -f '[f]ake_grafana.py 3000|[c]ontrol_panel.py --app-url|[f]ake_locust.py' >/dev/null"
check "load flag removed (Locust really stopped)" bash -c "[[ ! -e '$FAKE_LOAD_FLAG' ]]"

}
scenario_C() {
echo "=== C: SIGTERM to demo.sh only (no group signal) during load ==="
reset_state
start_demo
wait_panel; post /api/start "$START"; wait_load
echo "  DPID=$DPID: $(ps -o pid,pgid,stat,cmd -p "$DPID" | tail -1)"; kill -TERM "$DPID"; sleep 1; echo "  after TERM: $(ps -o pid,stat,cmd -p "$DPID" | tail -1)"
check "demo.sh ends after SIGTERM" wait_exit 120
check "HPA settings restored after SIGTERM" bash -c "[[ \"\$(python3 -c \"import json;h=json.load(open('$FAKE_KUBE_STATE'))['hpa'];print(h['max'],h['target'])\")\" == '5 50' ]]"
check "no leftover processes" bash -c "sleep 1; ! pgrep -f '[f]ake_grafana.py 3000|[c]ontrol_panel.py --app-url|[f]ake_locust.py' >/dev/null"

}
scenario_D() {
echo "=== D: Grafana would redirect to login -> demo.sh stops with a clear error and cleans up ==="
reset_state
FAKE_GRAFANA_MODE=login start_demo
check "demo.sh exits" wait_exit 60
check "reports anonymous access failure" grep -q "anonymous access is not working" "$TMP/demo.out"
check "port-forward cleaned up" bash -c "sleep 1; ! pgrep -f '[f]ake_grafana.py 3000' >/dev/null"
check "control panel never started" bash -c "! curl -fs '$PANEL/api/state' >/dev/null 2>&1"

}
scenario_E() {
echo "=== E: monitoring verify.sh failing stops the demo before the panel ==="
reset_state
STUB_VERIFY_RC=1 start_demo
check "demo.sh exits" wait_exit 60
check "reports verification failure" grep -q "Monitoring verification failed" "$TMP/demo.out"
check "no leftover processes" bash -c "sleep 1; ! pgrep -f '[f]ake_grafana.py 3000|[c]ontrol_panel.py --app-url|[f]ake_locust.py' >/dev/null"

}
scenario_F() {
echo "=== F: second complete run works (safe to run repeatedly) ==="
reset_state
start_demo
wait_panel; post /api/start "$START"; wait_load; post /api/stop '{}'
check "second run exits by itself" wait_exit 240
check "second run restored HPA" bash -c "[[ \"\$(python3 -c \"import json;h=json.load(open('$FAKE_KUBE_STATE'))['hpa'];print(h['max'],h['target'])\")\" == '5 50' ]]"
}
[[ -z "${ONLY:-}" || "${ONLY}" == *A* ]] && scenario_A
[[ -z "${ONLY:-}" || "${ONLY}" == *B* ]] && scenario_B
[[ -z "${ONLY:-}" || "${ONLY}" == *C* ]] && scenario_C
[[ -z "${ONLY:-}" || "${ONLY}" == *D* ]] && scenario_D
[[ -z "${ONLY:-}" || "${ONLY}" == *E* ]] && scenario_E
[[ -z "${ONLY:-}" || "${ONLY}" == *F* ]] && scenario_F

echo
echo "e2e failures: $FAILS"
[[ "$FAILS" -eq 0 ]]
