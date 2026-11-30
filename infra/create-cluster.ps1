# Creates a 3-node k3s cluster on Windows (Hyper-V + Multipass): 1 server + 2 agents.
# Usage (from the repo root):  powershell -ExecutionPolicy Bypass -File infra\create-cluster.ps1 [-SkipLaunch]
param([switch]$SkipLaunch)
$ErrorActionPreference = 'Stop'
$K3S_VERSION = 'v1.37.2+k3s1'
$agents = 'k3s-agent-1', 'k3s-agent-2'

if (-not $SkipLaunch) {
    multipass launch 24.04 --name k3s-server --cpus 2 --memory 4G --disk 20G --cloud-init infra/cloud-init.yaml
    foreach ($a in $agents) {
        multipass launch 24.04 --name $a --cpus 2 --memory 3G --disk 20G --cloud-init infra/cloud-init.yaml
    }
}

function Get-VmIp($name) { (multipass info $name --format json | ConvertFrom-Json).info.$name.ipv4[0] }
$serverIp = Get-VmIp 'k3s-server'
Write-Host "==> k3s server on $serverIp"

# 1. control plane (+ traefik ingress, servicelb, local-path storage, metrics-server shipped with k3s)
multipass exec k3s-server -- bash -c "curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION='$K3S_VERSION' sh -s - server --write-kubeconfig-mode 644 --tls-san $serverIp --node-ip $serverIp"
$token = (multipass exec k3s-server -- sudo cat /var/lib/rancher/k3s/server/node-token).Trim()

# 2. workers join the server with the node token
foreach ($a in $agents) {
    $ip = Get-VmIp $a
    Write-Host "==> agent $a ($ip)"
    multipass exec $a -- bash -c "curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION='$K3S_VERSION' K3S_URL='https://${serverIp}:6443' K3S_TOKEN='$token' sh -s - agent --node-ip $ip"
}

# 3. kubeconfig for kubectl/helm on the host
$kubeconfig = Join-Path (Get-Location) 'k3s.kubeconfig'
(multipass exec k3s-server -- cat /etc/rancher/k3s/k3s.yaml) -replace '127.0.0.1', $serverIp | Set-Content $kubeconfig -Encoding ascii
Write-Host "==> `$env:KUBECONFIG = '$kubeconfig'"
$env:KUBECONFIG = $kubeconfig
kubectl get nodes -o wide
