# RootCite: create the local cluster and install everything it needs.
# Run in PowerShell from the RootCite folder, with Docker Desktop running:
#     powershell -ExecutionPolicy Bypass -File .\setup_cluster.ps1
$ErrorActionPreference = "Stop"

Write-Host "1/5 Creating kind cluster 'rootcite' (skips if it exists)..." -ForegroundColor Cyan
$clusters = kind get clusters 2>$null
if ($clusters -notcontains "rootcite") { kind create cluster --name rootcite } else { Write-Host "   already exists" }
kubectl config use-context kind-rootcite

Write-Host "2/5 Deploying Online Boutique (Google's demo shop, ready-made images)..." -ForegroundColor Cyan
kubectl apply -f https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/main/release/kubernetes-manifests.yaml

Write-Host "3/5 Installing metrics-server (for CPU/memory evidence)..." -ForegroundColor Cyan
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl patch deployment metrics-server -n kube-system --type=json --patch-file metrics-server-patch.json

Write-Host "4/5 Installing Chaos Mesh (for latency faults; needs Helm)..." -ForegroundColor Cyan
if (Get-Command helm -ErrorAction SilentlyContinue) {
    helm repo add chaos-mesh https://charts.chaos-mesh.org
    helm repo update
    helm upgrade --install chaos-mesh chaos-mesh/chaos-mesh -n chaos-mesh --create-namespace `
        --set chaosDaemon.runtime=containerd --set chaosDaemon.socketPath=/run/containerd/containerd.sock
} else {
    Write-Host "   Helm not found. Install it with: winget install -e --id Helm.Helm  then rerun this script." -ForegroundColor Yellow
    Write-Host "   (Crash, config and memory scenarios work without Chaos Mesh.)" -ForegroundColor Yellow
}

Write-Host "5/5 Waiting for the shop to start (first time can take 5-10 minutes)..." -ForegroundColor Cyan
kubectl wait --for=condition=available deployment --all --timeout=900s
kubectl get pods
Write-Host "`nDone. Open the shop with:  kubectl port-forward deployment/frontend 8080:8080  then visit http://localhost:8080" -ForegroundColor Green
