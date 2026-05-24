# Migration Architecture — Rancher to AKS

## Overview

Migrating Spring PetClinic and its PostgreSQL database from an on-premises Rancher-managed cluster to AKS. The application is a Java Spring Boot monolith backed by PostgreSQL. No code changes are required — the migration is entirely infrastructure and packaging.

## Source

Two workloads in the `petclinic` namespace — the application and the database. Both exposed via NGINX ingress on a single host. Secrets stored as plain Kubernetes Secrets. No resource limits, no probes, both containers running as root.

## Target

| | |
|---|---|
| Cluster | AKS, Southeast Asia, Kubernetes 1.33 |
| Networking | Azure CNI overlay, Cilium eBPF dataplane |
| Registry | Azure Container Registry |
| Database | Azure Database for PostgreSQL Flexible Server |
| Secrets | Azure Key Vault via CSI Secret Store driver |
| Ingress | NGINX Ingress Controller with cert-manager |
| Identity | Azure Workload Identity |

## Traffic flow

```
Internet
   ↓  HTTPS
Azure Load Balancer
   ↓
NGINX Ingress Controller  (assesment.thangeshbabu.xyz)
   ↓
spring-petclinic :8080
   ↓  PostgreSQL / private endpoint
Azure Database for PostgreSQL
```

Application pods are allowed to reach only PostgreSQL and Key Vault. All other outbound traffic is blocked by default — enforced at the namespace level with NetworkPolicy and at the FQDN level with CiliumNetworkPolicy.

## Ingress

NGINX Ingress Controller handles traffic on AKS. HAProxy is the on-premises edge and stays running through the cutover window. Both route identically — the cutover is a DNS record change only, no configuration changes needed on either side.

## Secrets

The application reads database credentials from a Kubernetes Secret named `postgres-secret`. On AKS, this secret is provisioned by the Key Vault CSI driver — same name, same keys, same format. The application manifest is unchanged between environments.

## Outbound strategy

Standard Azure Load Balancer SNAT for outbound. No internet egress is required — both PostgreSQL and Key Vault are on private endpoints within the VNet. CiliumNetworkPolicy enforces that at the pod level regardless.

## Observability

Tetragon runs on every node and monitors the `petclinic` namespace for unexpected shell execution and outbound connections. Events stream to stdout and are collected by Azure Monitor. During the hypercare period this is reviewed daily.
