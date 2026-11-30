# Installs the cluster-wide operators with Helm.
# Usage: $env:KUBECONFIG = "<repo>\k3s.kubeconfig"; powershell -ExecutionPolicy Bypass -File infra\install-operators.ps1
$ErrorActionPreference = 'Stop'

helm repo add jetstack https://charts.jetstack.io --force-update
helm repo add cnpg https://cloudnative-pg.github.io/charts --force-update
helm repo update jetstack cnpg

# cert-manager: issues the TLS certificates the Barman Cloud plugin uses to talk to the CNPG operator
helm upgrade --install cert-manager jetstack/cert-manager `
  --namespace cert-manager --create-namespace --version v1.21.3 `
  --set crds.enabled=true --wait

# CloudNativePG operator: CRDs Cluster, Backup, ScheduledBackup, Pooler, ...
helm upgrade --install cnpg cnpg/cloudnative-pg `
  --namespace cnpg-system --create-namespace --version 0.29.2 --wait

# Barman Cloud plugin: CRD ObjectStore, WAL archiving and base backups to S3 (must live next to the operator)
helm upgrade --install barman-cloud cnpg/plugin-barman-cloud `
  --namespace cnpg-system --version 0.9.0 --wait

kubectl get pods -n cert-manager
kubectl get pods -n cnpg-system
