#!/bin/bash
# Deploy the Nudge to Kubernetes
# Prerequisites:
#   - kubectl configured with cluster access
#   - Docker image built and pushed to your registry
#   - Secrets created (see below)

set -euo pipefail

NAMESPACE="nudge"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Deploying Round-Robin Nudge ==="

# 1. Create namespace
echo "→ Creating namespace..."
kubectl apply -f "$SCRIPT_DIR/namespace.yaml"

# 2. Create secrets (remind user)
echo ""
echo "⚠️  Create secrets if not already done:"
echo "   kubectl create secret generic nudge-secrets \\"
echo "     --namespace $NAMESPACE \\"
echo "     --from-literal=ado-pat='YOUR_ADO_PAT' \\"
echo "     --from-literal=graph-access-token='YOUR_GRAPH_TOKEN'"
echo ""

# 3. Apply manifests
echo "→ Applying ConfigMap..."
kubectl apply -f "$SCRIPT_DIR/configmap.yaml"

echo "→ Applying PVC..."
kubectl apply -f "$SCRIPT_DIR/pvc.yaml"

echo "→ Applying Deployment..."
kubectl apply -f "$SCRIPT_DIR/deployment.yaml"

echo "→ Applying Service..."
kubectl apply -f "$SCRIPT_DIR/service.yaml"

# 4. Monitoring (optional — only if Prometheus Operator CRDs exist)
if kubectl get crd servicemonitors.monitoring.coreos.com &>/dev/null; then
    echo "→ Applying ServiceMonitor (Prometheus)..."
    kubectl apply -f "$SCRIPT_DIR/servicemonitor.yaml"
else
    echo "⚠️  ServiceMonitor CRD not found — skipping Prometheus integration"
    echo "   Apply k8s/servicemonitor.yaml after installing Prometheus Operator"
fi

# 5. Grafana dashboard
echo "→ Applying Grafana dashboard ConfigMap..."
kubectl apply -f "$SCRIPT_DIR/grafana-dashboard.yaml"

echo ""
echo "=== Deployment complete ==="
echo ""
echo "Check status:  kubectl get pods -n $NAMESPACE"
echo "View logs:     kubectl logs -f -n $NAMESPACE deployment/nudge"
echo "Port-forward:  kubectl port-forward -n $NAMESPACE svc/nudge 51032:51032"
echo "Dashboard:     http://localhost:51032"
echo "Metrics:       http://localhost:51032/metrics"
