# Migration Decisions

Decisions made during this migration and the reasoning behind them.

---

## NGINX over HAProxy on AKS

HAProxy works well as an on-premises edge but managing it on Kubernetes adds operational overhead — it runs outside the cluster config lifecycle. NGINX Ingress Controller on AKS keeps routing config in the same repo as everything else, integrates with cert-manager for automatic TLS, and is supported natively in AKS.

HAProxy stays running on-prem during cutover as the rollback path. Cutover is a DNS change only.

---

## Terraform over Bicep

The official AKS Terraform module handles workload identity, OIDC issuer, Key Vault CSI, and Cilium in a small config surface. Doing the same in Bicep from scratch requires significantly more effort and testing. Terraform also gives a single consistent workflow across all resources — VNet, NSGs, ACR, Key Vault, and AKS in one plan.

---

## Azure CNI Overlay with Cilium

Standard Azure CNI reserves IP addresses per node, which runs out quickly at scale. Overlay avoids that. Cilium adds FQDN-based egress policy — the only practical way to restrict a pod to a specific Azure service hostname without managing IP ranges manually.

---

## Helm for packaging

Three deployment targets with mostly the same config — just different image tags, replica counts, resource sizes and hostnames. Helm values files handle this without duplicating templates. Kustomize would work too but adds another tool for the same outcome.

---

## Azure PostgreSQL over in-cluster database

Running PostgreSQL in-cluster means owning backup, HA, and security hardening. The source database runs as root and fails the target security policy. Azure Database for PostgreSQL Flexible Server handles all of that — managed backups, point-in-time restore, enforced TLS, private endpoint. Migration is a standard `pg_dump` / `pg_restore`.

---

## Workload Identity over Service Principal

Service Principal credentials expire and need rotation. Workload Identity uses short-lived federated tokens from the AKS OIDC issuer — nothing to store or rotate. Access is scoped to a specific ServiceAccount in a specific namespace, which is the right security boundary for this workload.
