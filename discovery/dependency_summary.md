# Dependency Summary

**Generated:** 2026-05-24T11:33:18Z  
**Cluster:** rancher-desktop  
**Server:** v1.35.5+k3s1  
**Namespaces:** petclinic

## Overview

| Metric | Count |
| ------ | ----- |
| Total workloads | 2 |
| Total services | 2 |
| Total dependency edges | 8 |
| Risk HIGH | 0 |
| Risk MEDIUM | 2 |
| Risk LOW | 0 |

## Dependency Breakdown by Type

| Dependency Type | Edges |
| --------------- | ----- |
| Internal Service | 3 |
| Secret Consumer | 2 |
| Configmap Consumer | 1 |
| Ingress Route | 1 |
| Service Backend | 1 |

## Dependency Graph

```mermaid
flowchart LR
    postgres["postgres\nDeployment"]
    spring_petclinic["spring-petclinic\nDeployment"]
    postgres -->|"internal service"| postgres
    svc_postgres -->|"internal service"| postgres
    svc_spring_petclinic -->|"internal service"| spring_petclinic
    ext_petclinic_local -->|"HTTP"| spring_petclinic
    spring_petclinic -->|"service backend"| spring_petclinic
```

## Ingress Routes (External Traffic)

| Host | Backend Service | Port | Protocol | TLS | AKS Action |
| ---- | --------------- | ---- | -------- | ---- | ---------- |
| petclinic.local | spring-petclinic | 8080 | HTTP | No | Ingress 'spring-petclinic-ingress' routes petclinic.local → spring-petclinic. On |

## Service-to-Service Dependencies

| Source | Destination | Detection Method | AKS Action |
| ------ | ----------- | ---------------- | ---------- |
| postgres | postgres | env_var_reference | Internal ClusterIP service — recreate in AKS namespace. |
| service/postgres | postgres | service_selector_match | Service selector maps to this workload. Verify label parity in AKS manifests. |
| service/spring-petclinic | spring-petclinic | service_selector_match | Service selector maps to this workload. Verify label parity in AKS manifests. |
| spring-petclinic | spring-petclinic | ingress_service_selector | Service backend routes to this workload. Verify label parity. |

## Secret Dependencies

| Workload | Secret | Detection Method | AKS Action |
| -------- | ------ | ---------------- | ---------- |
| postgres | postgres-secret | env_secretKeyRef | Secret must exist in AKS before pod starts. Consider AKV CSI Driver. |
| spring-petclinic | postgres-secret | env_secretKeyRef | Secret must exist in AKS before pod starts. Consider AKV CSI Driver. |

## ConfigMap Dependencies

| Workload | ConfigMap | Detection Method | AKS Action |
| -------- | --------- | ---------------- | ---------- |
| spring-petclinic | petclinic-config | env_configMapKeyRef | ConfigMap must exist in AKS namespace. |

## Migration Wave Summary

### Wave 1

- **postgres** (Deployment, ns: `petclinic`) — Risk: `MEDIUM` — Type: `replatform`

### Wave 2

- **spring-petclinic** (Deployment, ns: `petclinic`) — Risk: `MEDIUM` — Type: `replatform`
