# RootCite: create the local cluster and install everything it needs.
# Run in PowerShell from the RootCite folder, with Docker Desktop running:
#     powershell -ExecutionPolicy Bypass -File .\setup_cluster.ps1
#
# Windows PowerShell 5.1 treats any text a tool writes to stderr as an error, so we do not use
# "Stop" here. Instead each important step checks the tool's exit code.
$ErrorActionPreference = "Continue"

function Fail($msg) {
    Write-Host "`nSTOPPED: $msg" -ForegroundColor Red
    exit 1
}

Write-Host "0/5 Checking Docker..." -ForegroundColor Cyan
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Fail "Docker is not running. Open Docker Desktop, wait until it says 'Engine running', then run this script again."
}
Write-Host "   Docker is running"

Write-Host "1/5 Creating kind cluster 'rootcite' (skips if it exists)..." -ForegroundColor Cyan
$clusters = (kind get clusters 2>&1 | Out-String)
if ($clusters -match "(?m)^rootcite\s*$") {
    Write-Host "   already exists"
} else {
    kind create cluster --name rootcite
    if ($LASTEXITCODE -ne 0) { Fail "kind could not create the cluster. Copy the messages above and ask for help." }
}
kubectl config use-context kind-rootcite
if ($LASTEXITCODE -ne 0) { Fail "Could not switch kubectl to the rootcite cluster." }

Write-Host "2/5 Deploying Online Boutique (Google's demo shop, ready-made images)..." -ForegroundColor Cyan
kubectl apply -f https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/v0.10.7/release/kubernetes-manifests.yaml
if ($LASTEXITCODE -ne 0) { Fail "Could not deploy Online Boutique. Check your internet connection and try again." }

Write-Host "3/5 Installing metrics-server (for CPU/memory evidence)..." -ForegroundColor Cyan
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.9.1/components.yaml
if ($LASTEXITCODE -eq 0) {
    kubectl patch deployment metrics-server -n kube-system --type=json --patch-file metrics-server-patch.json
} else {
    Write-Host "   metrics-server failed to install (optional, continuing)" -ForegroundColor Yellow
}

Write-Host "4/5 Installing Chaos Mesh (for latency faults; needs Helm)..." -ForegroundColor Cyan
if (Get-Command helm -ErrorAction SilentlyContinue) {
    helm repo add chaos-mesh https://charts.chaos-mesh.org 2>&1 | Out-Null
    helm repo update 2>&1 | Out-Null
    helm upgrade --install chaos-mesh chaos-mesh/chaos-mesh --version 2.8.9 -n chaos-mesh --create-namespace `
        --set chaosDaemon.runtime=containerd --set chaosDaemon.socketPath=/run/containerd/containerd.sock
    if ($LASTEXITCODE -ne 0) { Write-Host "   Chaos Mesh failed (optional; only latency scenarios need it)" -ForegroundColor Yellow }
} else {
    Write-Host "   Helm not found. Install with: winget install -e --id Helm.Helm  (only latency scenarios need it)" -ForegroundColor Yellow
}

Write-Host "5/5 Waiting for the shop to start (first time can take 5-15 minutes while images download)..." -ForegroundColor Cyan
kubectl wait --for=condition=available deployment --all --timeout=900s
if ($LASTEXITCODE -ne 0) {
    Write-Host "   Not every service is ready yet. Check with: kubectl get pods" -ForegroundColor Yellow
}
kubectl get pods
Write-Host "`nDone. Next: .\.venv\Scripts\Activate.ps1  then  python check_setup.py" -ForegroundColor Green
Write-Host "To see the shop: kubectl port-forward deployment/frontend 8080:8080  then open http://localhost:8080" -ForegroundColor Green
