# Rancher to AKS Cutover Runbook
## spring-petclinic Production Migration

---

## Document Control

| Field | Value |
|-------|-------|
| Document Title | Rancher RKE2 to AKS Cutover Runbook — spring-petclinic |
| Version | 1.3 |
| Date | 2025-05-22 |
| Owner | Platform Engineering Team |
| Primary Author | Senior Platform Engineer |
| Reviewers | SRE Lead, Security Engineer, DBA, Application Owner |
| Approvers | Engineering Manager, CTO |
| Classification | Internal — Restricted |
| Next Review | 2025-11-22 |

### Revision History

| Version | Date | Author | Changes |
|---------|------|--------|---------|
| 1.0 | 2025-04-01 | Platform Engineer | Initial draft |
| 1.1 | 2025-04-15 | SRE Lead | Added rollback criteria, improved smoke tests |
| 1.2 | 2025-05-01 | DBA | Updated MySQL migration commands, added validation queries |
| 1.3 | 2025-05-22 | Platform Engineer | Incorporated review feedback, final pre-cutover revision |

---

## Table of Contents

1. Pre-Requisites and Access Requirements
2. Migration Wave Plan
3. Pre-Cutover Checklist
4. Cutover Execution Steps
5. Smoke Tests and Validation
6. Performance Validation
7. Rollback Decision Criteria and Steps
8. Post-Cutover Tasks
9. Communication Templates
10. Appendix: Reference Commands

---

## 1. Pre-Requisites and Access Requirements

### 1.1 Team Availability

All personnel listed below MUST be available (online or on-call) during the cutover window.

| Role | Name | Contact | Responsibility |
|------|------|---------|----------------|
| Incident Commander | TBD | Slack: @ic-oncall | Overall decision authority |
| Platform Engineer (lead) | TBD | Slack: @platform-lead | Execute AKS deployment steps |
| Platform Engineer (assist) | TBD | Slack: @platform-assist | Monitor, execute secondary steps |
| DBA | TBD | Slack: @dba-oncall | MySQL dump, import, validation |
| Application Owner | TBD | Slack: @app-owner | Business validation sign-off |
| Network Engineer | TBD | Slack: @network-oncall | DNS cutover, firewall changes |
| Security Engineer | TBD | Slack: @security-oncall | Tetragon monitoring, incident response |
| Communications | TBD | Slack: @comms | Stakeholder updates |

### 1.2 Tool and Access Pre-checks

All tools must be installed and validated **before** the cutover window begins.

```bash
# Verify tools are installed and at correct versions
az --version         # >= 2.58.0
kubectl version      # >= 1.29.0
helm version         # >= 3.14.0
psql --version       # >= 15.0
pg_dump --version    # >= 15.0
curl --version
jq --version

# Verify Azure login
az account show
az account set --subscription "<SUBSCRIPTION_ID>"

# Verify AKS access (prod cluster)
az aks get-credentials \
  --resource-group rg-petclinic-prod \
  --name aks-petclinic-prod \
  --overwrite-existing
kubectl get nodes
kubectl get ns

# Verify Rancher access (source cluster)
kubectl config use-context rancher-rke2-prod
kubectl get nodes
kubectl get pods -n petclinic

# Verify PostgreSQL connectivity (source)
psql "host=<RANCHER_PG_HOST> user=petclinic dbname=petclinic sslmode=require" \
  -c "SELECT COUNT(*) FROM owners;"

# Verify Azure PostgreSQL connectivity (target)
psql "host=petclinic-postgres.postgres.database.azure.com user=petclinic_admin dbname=petclinic sslmode=require" \
  -c "SELECT version();"

# Verify ACR access
az acr login --name petclinicacrprod
docker pull petclinicacrprod.azurecr.io/spring-petclinic:latest
```

### 1.3 Required Permissions

| System | Required Access Level |
|--------|-----------------------|
| Azure Portal | Contributor on rg-petclinic-prod |
| AKS cluster (prod) | Cluster Admin (Azure Kubernetes Service Cluster Admin Role) |
| Azure Database for PostgreSQL Flexible Server | Contributor + PostgreSQL Admin |
| Azure DNS Zone | DNS Zone Contributor |
| GitHub (CI/CD) | Repo Admin (for secret management) |
| Rancher (source) | Cluster Owner |
| Monitoring (Grafana / Azure Monitor) | Viewer or Editor |

### 1.4 Pre-Requisite Infrastructure

Confirm the following are deployed and healthy before cutover:

- [x] AKS cluster `aks-petclinic-prod` is running (deployed via Bicep)
- [x] Azure Database for PostgreSQL Flexible Server `petclinic-postgres` is running
- [x] Azure Container Registry `petclinicacrprod` is provisioned, AcrPull role assigned
- [x] Azure Key Vault `kv-petclinic-prod` is provisioned, secrets loaded
- [x] NGINX Ingress Controller is installed in `ingress-nginx` namespace on AKS
- [x] TLS certificate for `petclinic.yourdomain.com` is provisioned in Key Vault
- [x] Workload Identity webhook is installed on AKS
- [x] Cilium network policies are applied to petclinic namespace
- [x] Tetragon is installed and TracingPolicies are applied
- [x] Azure DNS zone `yourdomain.com` is accessible and manageable
- [x] Application has been deployed to dev (petclinic-dev) and validated
- [x] Load test run against dev passed (response time <500ms p95)

---

## 2. Migration Wave Plan

The migration is structured in three waves to minimise risk and allow course correction.

### Wave 0: Non-Production Workloads (T-14 days — COMPLETED)

**Scope:** Migrate petclinic-dev from Rancher to AKS petclinic-dev namespace.

**Objective:** Validate the end-to-end pipeline, Helm chart, Cilium policies, Workload Identity, and MySQL connectivity in a non-production environment.

**Success criteria:**
- Application deploys via GitHub Actions without errors
- All smoke tests pass
- Tetragon events visible in `tetra getevents`
- No CRITICAL Trivy findings in container image
- Load test shows no regression vs. Rancher baseline

**Status:** COMPLETED — Wave 0 validated on 2025-05-08. All success criteria met.

### Wave 1: Production petclinic-app with PostgreSQL Migration (THIS RUNBOOK)

**Scope:** Migrate production petclinic application and MySQL database from Rancher RKE2 to AKS.

**Objective:** Zero-downtime (or <5 minute downtime window for DB migration) cutover of the production workload.

**Cutover window:** Saturday 2025-06-07, 22:00 AEST — 03:00 AEST (Sunday)

**Rollback deadline:** If production is not validated by 01:30 AEST, execute rollback. No exceptions.

### Wave 2: Rancher Decommission (T+30 days)

**Scope:** Decomission the Rancher RKE2 cluster and associated on-premises infrastructure after 30-day hypercare period.

**Dependencies:** Wave 1 success + 30-day hypercare sign-off.

---

## 3. Pre-Cutover Checklist

### T-7 Days (2025-05-31)

- [ ] **Confirm cutover window** with all stakeholders — Application Owner, Engineering Manager — Owner: Incident Commander — Verify: calendar invite sent to all parties
- [ ] **Freeze feature deployments** to Rancher production — Owner: Application Owner — Verify: `git log --oneline main..HEAD` shows no new commits to main after freeze
- [ ] **Run final Wave 0 regression test** — Owner: Platform Engineer — Verify: all smoke tests pass on petclinic-dev on AKS
- [ ] **Validate Azure MySQL Flexible Server** is sized correctly — Owner: DBA — Verify: `az mysql flexible-server show --name petclinic-mysql --resource-group rg-petclinic-prod`
- [ ] **Confirm TLS certificate** is valid and will not expire within 90 days — Owner: Platform Engineer — Verify: `az keyvault certificate show --vault-name kv-petclinic-prod --name petclinic-tls`
- [ ] **Confirm DNS TTL is set to 60 seconds** on petclinic.yourdomain.com — Owner: Network Engineer — Verify: `dig petclinic.yourdomain.com +short` and check TTL in output
- [ ] **Test MySQL dump and restore** in non-prod — Owner: DBA — Verify: dump completes in <5 minutes, restore verified against dev MySQL
- [ ] **Review Tetragon TracingPolicies** for false positives — Owner: Security Engineer — Verify: `tetra getevents -o compact --namespace petclinic-dev` shows no unexpected kills

### T-3 Days (2025-06-04)

- [ ] **Distribute runbook** to all team members — Owner: Incident Commander — Verify: acknowledgement received from all roles
- [ ] **Set up war room** (Slack channel #petclinic-cutover, Zoom bridge) — Owner: Incident Commander — Verify: all team members can access and post to channel
- [ ] **Conduct dry-run of MySQL migration** — Owner: DBA — Verify: `SELECT COUNT(*) FROM owners;` on Azure MySQL matches source after restore
- [ ] **Validate GitHub Actions pipeline** can deploy to prod namespace — Owner: Platform Engineer — Verify: manual workflow dispatch to petclinic namespace succeeds (with placeholder image)
- [ ] **Confirm monitoring dashboards** are ready — Owner: SRE Lead — Verify: Azure Monitor → Workbook → Container Insights shows petclinic-dev metrics
- [ ] **Verify alert routing** — Owner: SRE Lead — Verify: test alert fires in PagerDuty/OpsGenie and routes to on-call
- [ ] **Confirm rollback automation** is tested — Owner: Platform Engineer — Verify: `helm rollback petclinic` command tested in dev, rollback completed in <3 minutes

### T-1 Day (2025-06-06)

- [ ] **Send internal maintenance notification** — Owner: Communications — Verify: email sent to petclinic-users distribution list, status page updated
- [ ] **Final check: source cluster health** — Owner: SRE Lead — Verify: `kubectl get pods -n petclinic` on Rancher shows all pods Running
- [ ] **Final check: target cluster health** — Owner: Platform Engineer — Verify: `kubectl get nodes --context aks-petclinic-prod` shows all nodes Ready
- [ ] **Pre-stage Helm chart** and values on deployment machine — Owner: Platform Engineer — Verify: `helm template` renders without errors
- [ ] **Verify on-call schedule** for the cutover night — Owner: Incident Commander — Verify: all required personnel confirm availability
- [ ] **Confirm rollback decision authority** — Owner: Engineering Manager — Decision authority delegated to Incident Commander for cutover night

### T-4 Hours (2025-06-07 18:00 AEST)

- [ ] **Re-verify all access** (AKS, Azure MySQL, Rancher, DNS) — Owner: Platform Engineer — Verify: all kubectl contexts work, MySQL connects
- [ ] **Take baseline metrics** from Rancher — Owner: SRE Lead — Verify: screenshot Grafana dashboard, record: req/s, p95 latency, error rate
- [ ] **Verify DNS TTL** has propagated at 60 seconds — Owner: Network Engineer — Verify: `dig petclinic.yourdomain.com | grep TTL`
- [ ] **Confirm GitHub Actions secrets** are correct for prod — Owner: Platform Engineer — Verify: manual test deploy to petclinic namespace with latest image tag
- [ ] **Assemble war room** — Owner: Incident Commander — Verify: all team members on Zoom, Slack channel active
- [ ] **Start Tetragon event stream** in separate terminal — Owner: Security Engineer — Verify: `tetra getevents -o compact --namespace petclinic` running

---

## 4. Cutover Execution Steps

**IMPORTANT:** All steps are executed in sequence. Do not skip or reorder steps. Each step has an owner and an estimated duration. Record actual start/end times in the war room Slack channel.

### Step 0: Open Maintenance Window (T+0, 22:00 AEST)

**Owner:** Communications | **Duration:** 5 minutes

```
ACTION: Post to status page:
  "petclinic.yourdomain.com is undergoing scheduled maintenance.
   Expected duration: 2 hours. We will post updates every 30 minutes."

ACTION: Send Slack message to #engineering:
  "@channel: petclinic AKS migration maintenance window is now open.
   War room: #petclinic-cutover | Zoom: <link>
   Expected completion: 00:00 AEST"
```

Record time: `MAINTENANCE_START=$(date -u +%Y%m%dT%H%M%SZ)`

### Step 1: Scale Down Rancher Deployment (T+5 min)

**Owner:** Platform Engineer (lead) | **Duration:** 5 minutes

**Purpose:** Stop new traffic to the Rancher deployment. Scaling to 0 preserves the Deployment spec and PVCs — we can scale back up for rollback without re-deploying.

```bash
# Switch to Rancher context
kubectl config use-context rancher-rke2-prod

# Verify current pod count
kubectl get deployment petclinic-app -n petclinic
# Expected: 3/3 AVAILABLE

# Scale to 0 — this is the start of the maintenance/downtime window
kubectl scale deployment petclinic-app --replicas=0 -n petclinic

# Verify scaled down
kubectl get pods -n petclinic
# Expected: No resources found in petclinic namespace. (or Terminating)

# Wait for all pods to terminate
kubectl wait --for=delete pod -l app=petclinic-app -n petclinic --timeout=60s
echo "Rancher deployment scaled to 0 at $(date)"
```

**Checkpoint:** Verify zero pods running on Rancher before proceeding.

### Step 2: Final PostgreSQL Dump from Rancher Source Database (T+10 min)

**Owner:** DBA | **Duration:** 15 minutes

```bash
# Set environment variables
SOURCE_PG_HOST="<RANCHER_PG_HOST>"
PG_USER="petclinic"
PGPASSWORD="<SOURCE_DB_PASSWORD>"    # Retrieve from Rancher Secret
DB_NAME="petclinic"
DUMP_FILE="/tmp/petclinic_cutover_$(date +%Y%m%d_%H%M%S).dump"

# Take final dump in custom format (compressed, supports parallel restore)
pg_dump \
  --host="${SOURCE_PG_HOST}" \
  --username="${PG_USER}" \
  --dbname="${DB_NAME}" \
  --format=custom \
  --file="${DUMP_FILE}"

echo "Dump completed: ${DUMP_FILE}"
ls -lh "${DUMP_FILE}"

# Verify dump is non-empty
[ -s "${DUMP_FILE}" ] && echo "Dump file is non-empty — OK" || echo "ERROR: Dump file is empty"

# List tables in dump to confirm expected schema
pg_restore --list "${DUMP_FILE}" | grep "TABLE DATA" | awk '{print $NF}'
# Expected: owners, pets, visits, vets, specialties, vet_specialties, types

# Record row counts for post-migration validation
PGPASSWORD="${PGPASSWORD}" psql \
  "host=${SOURCE_PG_HOST} user=${PG_USER} dbname=${DB_NAME} sslmode=require" \
  -t -c "SELECT 'owners', COUNT(*) FROM owners UNION ALL
          SELECT 'pets', COUNT(*) FROM pets UNION ALL
          SELECT 'visits', COUNT(*) FROM visits UNION ALL
          SELECT 'vets', COUNT(*) FROM vets;" \
  > /tmp/row_counts_source.txt

cat /tmp/row_counts_source.txt
echo "Source row counts recorded at $(date)"
```

**Checkpoint:** Confirm dump file size >0, row counts recorded.

### Step 3: Restore Dump to Azure Database for PostgreSQL (T+25 min)

**Owner:** DBA | **Duration:** 15 minutes

```bash
# Target PostgreSQL configuration
TARGET_PG_HOST="petclinic-postgres.postgres.database.azure.com"
TARGET_ADMIN_USER="petclinic_admin"
# Retrieve password from Azure Key Vault
TARGET_ADMIN_PASSWORD=$(az keyvault secret show \
  --vault-name kv-petclinic-prod \
  --name postgres-admin-password \
  --query value -o tsv)

# Restore dump to target
PGPASSWORD="${TARGET_ADMIN_PASSWORD}" pg_restore \
  --host="${TARGET_PG_HOST}" \
  --username="${TARGET_ADMIN_USER}" \
  --dbname="${DB_NAME}" \
  --no-owner \
  --no-privileges \
  --format=custom \
  "${DUMP_FILE}"

echo "Restore completed at $(date)"

# Validate row counts match source
PGPASSWORD="${TARGET_ADMIN_PASSWORD}" psql \
  "host=${TARGET_PG_HOST} user=${TARGET_ADMIN_USER} dbname=${DB_NAME} sslmode=require" \
  -t -c "SELECT 'owners', COUNT(*) FROM owners UNION ALL
          SELECT 'pets', COUNT(*) FROM pets UNION ALL
          SELECT 'visits', COUNT(*) FROM visits UNION ALL
          SELECT 'vets', COUNT(*) FROM vets;" \
  > /tmp/row_counts_target.txt

echo "=== Row count comparison ==="
echo "SOURCE:"; cat /tmp/row_counts_source.txt
echo "TARGET:"; cat /tmp/row_counts_target.txt

diff /tmp/row_counts_source.txt /tmp/row_counts_target.txt \
  && echo "ROW COUNTS MATCH — data integrity confirmed" \
  || echo "ROW COUNT MISMATCH — INVESTIGATE BEFORE PROCEEDING"
```

**Checkpoint:** Row counts must match exactly. If they differ, DO NOT PROCEED — investigate and re-import.

### Step 4: Update Connection Strings in AKS Secret (T+40 min)

**Owner:** Platform Engineer | **Duration:** 5 minutes

The database connection secret in AKS needs to reference the Azure MySQL endpoint.

```bash
# Switch to AKS context
kubectl config use-context aks-petclinic-prod

# Retrieve current DB password from Key Vault
DB_PASSWORD=$(az keyvault secret show \
  --vault-name kv-petclinic-prod \
  --name petclinic-db-password \
  --query value -o tsv)

# Update or create the database Secret in AKS
# (Key Vault CSI provider syncs this, but we ensure it is current)
kubectl create secret generic petclinic-db-secret \
  --namespace petclinic \
  --from-literal=SPRING_DATASOURCE_URL="jdbc:postgresql://petclinic-postgres.postgres.database.azure.com:5432/petclinic?sslmode=require" \
  --from-literal=SPRING_DATASOURCE_USERNAME="petclinic" \
  --from-literal=SPRING_DATASOURCE_PASSWORD="${DB_PASSWORD}" \
  --dry-run=client -o yaml | kubectl apply -f -

# Verify secret was created/updated
kubectl get secret petclinic-db-secret -n petclinic
echo "DB secret updated at $(date)"
```

**Checkpoint:** Secret exists in petclinic namespace.

### Step 5: Deploy petclinic-app to AKS (T+45 min)

**Owner:** Platform Engineer | **Duration:** 10 minutes

```bash
# Confirm we are on the correct context
kubectl config current-context
# Expected: aks-petclinic-prod (or equivalent)

# Get the image tag from the last successful CI/CD run
IMAGE_TAG=$(az acr repository show-tags \
  --name petclinicacrprod \
  --repository spring-petclinic \
  --orderby time_desc \
  --top 1 \
  --output tsv)
echo "Deploying image tag: ${IMAGE_TAG}"

# Deploy using Helm
helm upgrade --install petclinic ./helm/petclinic \
  --namespace petclinic \
  --create-namespace \
  --set image.repository=petclinicacrprod.azurecr.io/spring-petclinic \
  --set image.tag="${IMAGE_TAG}" \
  --set environment=prod \
  --set replicaCount=3 \
  -f ./helm/petclinic/values-prod.yaml \
  --timeout 8m0s \
  --wait \
  --atomic

echo "Helm deploy completed at $(date)"
```

**Checkpoint:** `helm upgrade` completes without error.

### Step 6: Validate Pods and Rollout (T+55 min)

**Owner:** Platform Engineer | **Duration:** 5 minutes

```bash
# Check rollout status
kubectl rollout status deployment/petclinic \
  --namespace petclinic \
  --timeout=300s

# Verify all pods are Running and Ready
kubectl get pods -n petclinic -l app.kubernetes.io/name=petclinic-app -o wide
# Expected: 3/3 Running, all containers Ready 1/1

# Check pod events for any issues
kubectl describe pods -n petclinic -l app.kubernetes.io/name=petclinic-app \
  | grep -A10 "Events:"

# Verify HPA
kubectl get hpa -n petclinic

# Verify PDB
kubectl get pdb -n petclinic
```

**Checkpoint:** All 3 pods Running and Ready. No CrashLoopBackOff or ImagePullBackOff.

### Step 7: Internal Smoke Tests (T+60 min)

**Owner:** Platform Engineer + Application Owner | **Duration:** 10 minutes

Run all smoke tests from Section 5 of this runbook. All tests MUST pass before DNS cutover.

```bash
# Execute smoke test script
./scripts/smoke_test.sh --namespace petclinic --environment prod
```

See Section 5 for full smoke test details.

**Checkpoint:** All smoke tests PASS (HTTP 200, correct response bodies, no DB errors).

### Step 8: DNS Cutover (T+70 min)

**Owner:** Network Engineer | **Duration:** 5 minutes

**This is the moment of external traffic cutover.** Once DNS is updated, external users will start hitting AKS.

```bash
# Get the AKS NGINX Ingress Controller external IP
AKS_INGRESS_IP=$(kubectl get svc -n ingress-nginx \
  ingress-nginx-controller \
  -o jsonpath='{.status.loadBalancer.ingress[0].ip}')
echo "AKS Ingress IP: ${AKS_INGRESS_IP}"

# Update DNS A record (Azure DNS)
az network dns record-set a update \
  --resource-group rg-dns \
  --zone-name yourdomain.com \
  --record-set-name petclinic \
  --set "aRecords[0].ipv4Address=${AKS_INGRESS_IP}" \
  --if-match "*"

# Or if using CNAME to Ingress:
# az network dns record-set cname set-record \
#   --resource-group rg-dns \
#   --zone-name yourdomain.com \
#   --record-set-name petclinic \
#   --cname "${AKS_INGRESS_IP}.nip.io"

# Verify DNS update
az network dns record-set a show \
  --resource-group rg-dns \
  --zone-name yourdomain.com \
  --name petclinic

echo "DNS updated at $(date)"
```

**Note:** DNS propagation at 60 second TTL typically takes 1-2 minutes globally. During this window, some users may still hit the old Rancher IP (which is scaled to 0). If rollback is needed, DNS must be reverted first.

**Checkpoint:** `dig petclinic.yourdomain.com +short` returns AKS Ingress IP.

### Step 9: TLS Certificate Validation (T+75 min)

**Owner:** Platform Engineer | **Duration:** 5 minutes

```bash
# Verify TLS certificate is served correctly
openssl s_client -connect petclinic.yourdomain.com:443 \
  -servername petclinic.yourdomain.com \
  < /dev/null 2>/dev/null \
  | openssl x509 -noout -subject -dates

# Check certificate issuer and expiry
echo | openssl s_client -connect petclinic.yourdomain.com:443 2>/dev/null \
  | openssl x509 -text \
  | grep -E "Subject:|Issuer:|Not After"

# Verify HTTPS returns 200
curl -I https://petclinic.yourdomain.com
# Expected: HTTP/2 200

# Check for HSTS header
curl -I https://petclinic.yourdomain.com \
  | grep -i strict-transport-security
```

**Checkpoint:** HTTPS returns 200, certificate is valid, not expired.

### Step 10: External Smoke Tests and 30-Minute Monitoring (T+80 min)

**Owner:** All | **Duration:** 30 minutes

```bash
# External smoke tests (from outside the cluster)
curl -sf https://petclinic.yourdomain.com/actuator/health | jq '.status'
# Expected: "UP"

curl -sf https://petclinic.yourdomain.com/ | grep -i "petclinic"
# Expected: page contains "PetClinic" in title

curl -sf https://petclinic.yourdomain.com/owners?lastName= | grep -i "owner"
# Expected: owners list page rendered

# Monitor Azure Monitor for 30 minutes:
# - Request rate (should match pre-cutover baseline)
# - Error rate (should be <0.1%)
# - P95 response time (should be <500ms)
# - Pod CPU/memory usage (should be within normal range)

echo "Monitoring period: $(date) to $(date -d '+30 minutes')"
echo "Watch: https://portal.azure.com → Monitor → Workbooks → Container Insights"
```

**Monitor the following metrics for 30 minutes:**

| Metric | Threshold | Action if Breached |
|--------|-----------|-------------------|
| HTTP 5xx error rate | > 1% over 5 minutes | Initiate rollback |
| P95 response time | > 2000ms over 5 minutes | Investigate; rollback if not resolved in 15 min |
| Pod restart count | > 3 restarts in 10 min | Investigate; rollback if root cause unknown |
| DB connection errors | > 0 sustained | Rollback immediately |
| Tetragon SIGKILL events | Any | Investigate immediately |

**Success declaration:** If no thresholds are breached after 30 minutes, the cutover is declared successful.

Record: `CUTOVER_SUCCESS_TIME=$(date -u +%Y%m%dT%H%M%SZ)`

---

## 5. Smoke Tests

### 5.1 Internal Smoke Tests (from within the cluster)

```bash
# Get a pod name
POD=$(kubectl get pods -n petclinic \
  -l app.kubernetes.io/name=petclinic-app \
  -o jsonpath='{.items[0].metadata.name}')

# Test 1: Spring Boot Actuator health
echo "=== Test 1: /actuator/health ==="
RESPONSE=$(kubectl exec -n petclinic $POD -- \
  curl -sf http://localhost:8080/actuator/health)
echo "$RESPONSE" | jq '.'
echo "$RESPONSE" | grep -q '"status":"UP"' && echo "PASS" || echo "FAIL"

# Test 2: Spring Boot Actuator readiness
echo "=== Test 2: /actuator/health/readiness ==="
kubectl exec -n petclinic $POD -- \
  curl -sf http://localhost:8080/actuator/health/readiness | jq '.status'
# Expected: "UP"

# Test 3: Database health component
echo "=== Test 3: DB health component ==="
kubectl exec -n petclinic $POD -- \
  curl -sf http://localhost:8080/actuator/health | jq '.components.db'
# Expected: {"status":"UP","details":{"database":"PostgreSQL","validationQuery":"isValid()"}}

# Test 4: Application homepage
echo "=== Test 4: Homepage ==="
STATUS=$(kubectl exec -n petclinic $POD -- \
  curl -s -o /dev/null -w "%{http_code}" http://localhost:8080/)
echo "Homepage status: $STATUS"
[ "$STATUS" = "200" ] && echo "PASS" || echo "FAIL"

# Test 5: Owners list (database read)
echo "=== Test 5: Owners list (DB read) ==="
STATUS=$(kubectl exec -n petclinic $POD -- \
  curl -s -o /dev/null -w "%{http_code}" \
  "http://localhost:8080/owners?lastName=")
echo "Owners endpoint status: $STATUS"
[ "$STATUS" = "200" ] && echo "PASS" || echo "FAIL"

# Test 6: Create an owner (database write)
echo "=== Test 6: Create owner (DB write) ==="
STATUS=$(kubectl exec -n petclinic $POD -- \
  curl -s -o /dev/null -w "%{http_code}" \
  -X POST http://localhost:8080/owners/new \
  -d "firstName=Smoke&lastName=Test&address=123+Test+St&city=TestCity&telephone=5555551234")
echo "Create owner status: $STATUS"
[ "$STATUS" = "200" ] || [ "$STATUS" = "302" ] && echo "PASS" || echo "FAIL"

echo "=== All internal smoke tests completed ==="
```

### 5.2 External Smoke Tests (from internet)

```bash
# External tests — run from a machine outside the cluster
BASE_URL="https://petclinic.yourdomain.com"

echo "=== External Test 1: HTTPS health ==="
curl -sf "${BASE_URL}/actuator/health" | jq '.status'

echo "=== External Test 2: Homepage loads ==="
STATUS=$(curl -s -o /dev/null -w "%{http_code}" "${BASE_URL}/")
[ "$STATUS" = "200" ] && echo "PASS (200)" || echo "FAIL ($STATUS)"

echo "=== External Test 3: TLS verification ==="
curl -sv "${BASE_URL}/" 2>&1 | grep -E "SSL connection|TLS|cipher"

echo "=== External Test 4: Response time ==="
curl -w "DNS: %{time_namelookup}s\nConnect: %{time_connect}s\nTTFB: %{time_starttransfer}s\nTotal: %{time_total}s\n" \
  -o /dev/null -s "${BASE_URL}/"
```

---

## 6. Performance Validation

### 6.1 Baseline Metrics (from Rancher pre-cutover)

Record these from Grafana/Azure Monitor before the cutover window:

| Metric | Rancher Baseline | AKS Target | AKS Actual |
|--------|-----------------|------------|------------|
| Avg response time (ms) | ___ | <500ms | ___ |
| P95 response time (ms) | ___ | <1000ms | ___ |
| P99 response time (ms) | ___ | <2000ms | ___ |
| Request rate (req/s) | ___ | >= baseline | ___ |
| HTTP 5xx rate (%) | ___ | <0.1% | ___ |
| Pod CPU usage (%) | ___ | <70% | ___ |
| Pod memory (MB) | ___ | <512MB | ___ |
| DB query time avg (ms) | ___ | <50ms | ___ |

### 6.2 Post-Cutover Performance Validation

```bash
# Quick load test using Apache Bench (ab)
ab -n 1000 -c 20 https://petclinic.yourdomain.com/ 2>&1 \
  | grep -E "Requests per second|Time per request|Failed requests"

# Or using k6 (if available)
k6 run --vus 20 --duration 60s \
  -e BASE_URL=https://petclinic.yourdomain.com \
  ./tests/k6-load-test.js
```

---

## 7. Rollback Decision Criteria and Steps

### 7.1 Automatic Rollback Triggers (no human decision required)

- Any Helm deployment fails (--atomic handles this automatically)
- Pod CrashLoopBackOff with > 3 restarts in 5 minutes
- `kubectl rollout status` reports failed rollout

### 7.2 Human-Decided Rollback Criteria

**Rollback immediately if:**
- HTTP 5xx error rate > 5% sustained for more than 2 minutes
- Database connection errors (any sustained errors, not transient)
- Data integrity issues found during validation
- Security incident triggered by Tetragon (shell execution, unexpected egress)

**Rollback at Incident Commander discretion if:**
- P95 response time > 2000ms sustained for > 10 minutes, no fix identified
- Pod restarts > 3 in 10 minutes, root cause unknown
- Any critical alert firing that cannot be resolved within 15 minutes

**Rollback deadline:** 01:30 AEST. If cutover is not declared successful by then, rollback regardless of state.

### 7.3 Rollback Steps

```bash
# STEP R1: Announce rollback decision
# Post in #petclinic-cutover: "ROLLBACK INITIATED at $(date). Reason: <reason>"

# STEP R2: Revert DNS immediately (restores traffic to Rancher — even if scaled to 0,
# it is better to show "no service" than a broken AKS deployment)
RANCHER_IP="<ORIGINAL_RANCHER_INGRESS_IP>"
az network dns record-set a update \
  --resource-group rg-dns \
  --zone-name yourdomain.com \
  --record-set-name petclinic \
  --set "aRecords[0].ipv4Address=${RANCHER_IP}"

# STEP R3: Scale Rancher deployment back up
kubectl config use-context rancher-rke2-prod
kubectl scale deployment petclinic-app --replicas=3 -n petclinic
kubectl rollout status deployment/petclinic-app -n petclinic --timeout=120s
kubectl get pods -n petclinic

# STEP R4: Validate Rancher is serving traffic
curl -sf https://petclinic.yourdomain.com/actuator/health | jq '.status'

# STEP R5: Rollback Helm release on AKS (optional — leave for forensics)
# kubectl config use-context aks-petclinic-prod
# helm rollback petclinic --namespace petclinic

echo "Rollback completed at $(date)"
```

---

## 8. Post-Cutover Tasks

### T+1 Hour (00:00 AEST)

- [ ] Post success/failure update to status page
- [ ] Send summary email to stakeholders (see communication template below)
- [ ] Archive MySQL dump file to Azure Blob Storage: `az storage blob upload --account-name <SA> --container-name backups --file ${DUMP_FILE}`
- [ ] Confirm monitoring dashboards showing healthy metrics
- [ ] Document actual row counts and compare with expected

### T+24 Hours (Sunday 22:00 AEST)

- [ ] Review Azure Monitor logs for any anomalies from the past 24 hours
- [ ] Review Tetragon events: `tetra getevents -o compact --namespace petclinic`
- [ ] Confirm no error spikes in Application Insights
- [ ] Verify HPA has not triggered unexpected scaling events
- [ ] Update DNS TTL back to 3600 seconds (reduce DNS propagation costs)
- [ ] Validate TLS certificate auto-renewal is configured (cert-manager or Key Vault rotation)

### T+1 Week (2025-06-14)

- [ ] Conduct post-migration retrospective with all stakeholders
- [ ] Update ADRs with actual outcomes vs. decisions made
- [ ] Begin Wave 2 planning (Rancher decommission) if hypercare criteria met
- [ ] Close migration project JIRA ticket
- [ ] Archive all runbook versions to Confluence

---

## 9. Communication Templates

### Pre-cutover announcement (T-24 hours)

```
Subject: [Action Required] petclinic Scheduled Maintenance — Saturday 22:00 AEST

Team,

We are migrating the petclinic application from Rancher to Azure Kubernetes Service
this Saturday (2025-06-07) starting at 22:00 AEST.

Expected duration: 2 hours
Expected impact: <5 minutes downtime for database migration

We will post status updates in #petclinic-cutover every 30 minutes.
Status page: https://status.yourdomain.com

Questions? Contact @platform-lead on Slack.
```

### Success announcement

```
Subject: [Complete] petclinic AKS Migration — SUCCESSFUL

Team,

The petclinic AKS migration completed successfully at <TIME>.

Summary:
- Application is running on AKS (aks-petclinic-prod)
- All smoke tests passed
- Database migrated with 0 data loss
- Total downtime: <X> minutes
- Performance: comparable to Rancher baseline

The application is now available at https://petclinic.yourdomain.com

Thank you to all team members who participated.
```

### Rollback announcement

```
Subject: [Rollback] petclinic AKS Migration — ROLLED BACK

Team,

The petclinic AKS migration has been rolled back at <TIME>.
Reason: <REASON>

The application is running normally on the Rancher platform.
Impact: <X> minutes of degraded service.

We will reschedule the migration after investigating the root cause.
Post-mortem to follow within 48 hours.
```

---

## 10. Appendix: Reference Commands

```bash
# Get all petclinic pods with node assignments
kubectl get pods -n petclinic -o wide

# Watch pods in real time
kubectl get pods -n petclinic -w

# View pod logs (last 100 lines)
kubectl logs -n petclinic -l app.kubernetes.io/name=petclinic-app --tail=100

# View events in namespace (sorted by time)
kubectl get events -n petclinic --sort-by='.lastTimestamp'

# Check HPA status
kubectl get hpa -n petclinic
kubectl describe hpa petclinic -n petclinic

# Check Cilium network policy status
kubectl get ciliumnetworkpolicy -n petclinic

# Check Tetragon policy status
kubectl get tracingpolicy -A

# View recent Helm deployments
helm history petclinic -n petclinic

# Force pod restart (e.g., after secret update)
kubectl rollout restart deployment/petclinic -n petclinic

# Connect directly to PostgreSQL from within the cluster
kubectl run psql-client --image=postgres:16 -it --rm \
  --namespace petclinic -- \
  psql "host=petclinic-postgres.postgres.database.azure.com user=petclinic dbname=petclinic sslmode=require"

# Check Azure Monitor Container Insights
az monitor log-analytics query \
  --workspace law-petclinic-prod \
  --analytics-query "KubePodInventory | where Namespace == 'petclinic' | summarize count() by PodStatus" \
  --timespan PT1H
```
