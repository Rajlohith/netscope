#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAMESPACE="netscope"
SERVICE="netscope-web"
HPA="netscope-web-hpa"
ANSIBLE_DIR="$ROOT/ansible"
INVENTORY="$ANSIBLE_DIR/inventory.ini"
LOCUST="$ROOT/.venv-locust/bin/locust"

echo "=========================================="
echo "     NETSCOPE KUBERNETES DEMO"
echo "=========================================="

# Check required commands
for cmd in kubectl minikube ansible ansible-playbook diff curl konsole xdg-open; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERROR: Required command not found: $cmd"
        exit 1
    fi
done

if [[ ! -x "$LOCUST" ]]; then
    echo "ERROR: Locust not found: $LOCUST"
    exit 1
fi

for file in ansible.cfg inventory.ini \
    playbooks/prerequisites.yml playbooks/deploy.yml playbooks/verify.yml; do
    if [[ ! -f "$ANSIBLE_DIR/$file" ]]; then
        echo "ERROR: Missing Ansible file: $ANSIBLE_DIR/$file"
        exit 1
    fi
done

# Set explicitly: Ansible only auto-loads ansible.cfg from the current directory,
# and ignores it there if the directory is world-writable.
export ANSIBLE_CONFIG="$ANSIBLE_DIR/ansible.cfg"

if ! ansible local -i "$INVENTORY" --list-hosts | grep -qw localhost; then
    echo "ERROR: Host pattern 'local' matches no hosts in $INVENTORY"
    exit 1
fi

# 1. Kubernetes check
echo
echo "[1/7] Checking Kubernetes..."

if ! minikube status | grep -q "host: Running"; then
    echo "Minikube is not running. Run: minikube start"
    exit 1
fi

if [[ "$(kubectl config current-context)" != "minikube" ]]; then
    echo "ERROR: kubectl context is not 'minikube'. Run: kubectl config use-context minikube"
    exit 1
fi

kubectl get nodes

if ! kubectl top nodes; then
    echo "ERROR: Metrics are unavailable. Run: minikube addons enable metrics-server"
    exit 1
fi

# 2. Ansible deployment
echo
echo "[2/7] Running Ansible playbooks..."

cd "$ANSIBLE_DIR"

ansible-playbook -i inventory.ini playbooks/prerequisites.yml
ansible-playbook -i inventory.ini playbooks/deploy.yml
ansible-playbook -i inventory.ini playbooks/verify.yml

cd "$ROOT"

# 3. Configure browser access
echo
echo "[3/7] Preparing NetScope service..."

SERVICE_TYPE="$(kubectl get svc "$SERVICE" -n "$NAMESPACE" \
    -o jsonpath='{.spec.type}')"

if [[ "$SERVICE_TYPE" != "NodePort" ]]; then
    kubectl patch svc "$SERVICE" -n "$NAMESPACE" \
        -p '{"spec":{"type":"NodePort"}}'
fi

NODE_PORT="$(kubectl get svc "$SERVICE" -n "$NAMESPACE" \
    -o jsonpath='{.spec.ports[0].nodePort}')"

MINIKUBE_IP="$(minikube ip)"
APP_URL="http://${MINIKUBE_IP}:${NODE_PORT}"

echo "NetScope URL: $APP_URL"

# 4. Health check
echo
echo "[4/7] Waiting for NetScope application..."

HEALTHY=false

for attempt in {1..30}; do
    if curl --max-time 3 -fsS "$APP_URL/api/v1/health"; then
        HEALTHY=true
        echo
        break
    fi

    echo "Waiting for application... $attempt/30"
    sleep 3
done

if [[ "$HEALTHY" != true ]]; then
    echo "ERROR: NetScope health check failed."
    kubectl get pods -n "$NAMESPACE"
    exit 1
fi

# 5. Open browser and monitoring terminals
echo
echo "[5/7] Opening demo windows..."

xdg-open "$APP_URL" >/dev/null 2>&1 &

konsole --new-window -e bash -lc \
"watch -n 2 'kubectl get hpa -n $NAMESPACE'; exec bash" \
>/dev/null 2>&1 &

konsole --new-window -e bash -lc \
"watch -n 2 'kubectl get deployments,pods -n $NAMESPACE -o wide'; exec bash" \
>/dev/null 2>&1 &

sleep 4

# 6. Locust load test
echo
echo "[6/7] Starting Locust load test..."
echo "Users: 50"
echo "Spawn rate: 5 users/second"
echo "Duration: 2 minutes"
echo
echo "Watch the HPA and pod monitoring terminals."
echo

"$LOCUST" \
    -f "$ROOT/load-testing/locustfile.py" \
    --host "$APP_URL" \
    --users 50 \
    --spawn-rate 5 \
    --run-time 2m \
    --headless

# 7. Wait for scale-down
echo
echo "[7/7] Load test completed."
echo "Waiting for Kubernetes to scale down..."

for attempt in {1..40}; do

    DESIRED="$(kubectl get hpa "$HPA" -n "$NAMESPACE" \
        -o jsonpath='{.status.desiredReplicas}' 2>/dev/null || echo 0)"

    READY="$(kubectl get deployment "$SERVICE" -n "$NAMESPACE" \
        -o jsonpath='{.status.readyReplicas}' 2>/dev/null || echo 0)"

    echo "Desired replicas: ${DESIRED:-0} | Ready pods: ${READY:-0}"

    if [[ "$DESIRED" == "1" && "$READY" == "1" ]]; then
        echo "Application scaled back down to one pod."
        break
    fi

    sleep 15
done

echo
echo "=========================================="
echo "          DEMO COMPLETED"
echo "=========================================="

echo
echo "Final HPA status:"
kubectl get hpa -n "$NAMESPACE"

echo
echo "Final deployment and pod status:"
kubectl get deployments,pods -n "$NAMESPACE"

echo
echo "NetScope browser: $APP_URL"
echo
echo "Monitoring terminals remain open."
echo "You can close them when your presentation is finished."
