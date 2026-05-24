# Migration Blockers

Workloads with complexity flags that require remediation before or during AKS migration.
Assign an **Owner** column to your team before using this as a tracking document.

| Workload | Namespace | Flag | Risk | Remediation Step | Owner |
|---------|-----------|------|------|-----------------|-------|
| postgres | petclinic | `run_as_root` | **MEDIUM** | Add runAsNonRoot: true and a non-zero runAsUser to securityContext. Update Dockerfile USER directive. | — |
| postgres | petclinic | `allow_privilege_escalation` | **LOW** | Add allowPrivilegeEscalation: false to container securityContext. Drop all capabilities; add only required ones. | — |
| postgres | petclinic | `empty_service_account` | **LOW** | Create a dedicated ServiceAccount. Apply least-privilege Role and RoleBinding. | — |
| spring-petclinic | petclinic | `run_as_root` | **MEDIUM** | Add runAsNonRoot: true and a non-zero runAsUser to securityContext. Update Dockerfile USER directive. | — |
| spring-petclinic | petclinic | `allow_privilege_escalation` | **LOW** | Add allowPrivilegeEscalation: false to container securityContext. Drop all capabilities; add only required ones. | — |
| spring-petclinic | petclinic | `no_resource_limits` | **LOW** | Add resources.requests and resources.limits for CPU and memory. Use VPA or profiling data to size correctly. | — |
| spring-petclinic | petclinic | `no_readiness_probe` | **LOW** | Add readinessProbe (HTTP, TCP or exec) aligned to the app health endpoint. | — |
| spring-petclinic | petclinic | `no_liveness_probe` | **LOW** | Add livenessProbe to trigger automatic pod restart on failure. | — |
| spring-petclinic | petclinic | `empty_service_account` | **LOW** | Create a dedicated ServiceAccount. Apply least-privilege Role and RoleBinding. | — |

## Summary

- Total workloads with flags: 2
- Total workloads clean: 0

> **Note:** HIGH risk flags are hard blockers that must be resolved before cutover. MEDIUM flags should be resolved in the migration wave. LOW flags are best-practice items.