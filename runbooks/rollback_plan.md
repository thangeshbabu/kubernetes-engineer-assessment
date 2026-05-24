# Rollback Plan — spring-petclinic AKS Migration

## Document Control

| Field | Value |
|-------|-------|
| Document Title | AKS Migration Rollback Plan |
| Version | 1.1 |
| Date | 2025-05-22 |
| Owner | Platform Engineering + SRE |
| Approver | Engineering Manager |

---

## 1. Rollback Triggers

Rollback MUST be initiated if any of the following conditions are met:

### 1.1 Automatic Triggers (no human decision required)

| Trigger | Detection Method | Auto-Action |
|---------|-----------------|-------------|
| `helm upgrade --atomic` fails | Helm exit code != 0 | Helm auto-rollback to previous revision |
| `kubectl rollout status` times out (>8 min) | CI/CD pipeline step | Pipeline exits; manual rollback required |
| More than 3 pod CrashLoopBackOff in 5 minutes | Azure Monitor alert | Page on-call SRE; escalate to Incident Commander |

### 1.2 Human-Decided Triggers

| Condition | Threshold | Measurement Window | Decision Time |
|-----------|-----------|-------------------|---------------|
| HTTP 5xx error rate | > 2% | 5 minutes | Immediate |
| HTTP 5xx error rate | > 0.5% | 15 minutes | 10 minutes to resolve or rollback |
| P95 response latency | > 2000ms | 5 minutes | 15 minutes to resolve or rollback |
| Database connection errors | Any sustained | 2 minutes | Immediate |
| Data integrity mismatch | Row count discrepancy | At validation step | Block cutover; rollback to Rancher |
| Tetragon SIGKILL alert | Any in prod | Instantaneous | Investigate; rollback if root cause unknown |
| TLS handshake failures | > 1% of requests | 5 minutes | Immediate |
| Pod OOMKill events | Any | — | Investigate; rollback if memory leak suspected |

### 1.3 No-Go Criteria (Pre-Deployment)

Rollback or abort the cutover if these conditions exist at any checkpoint:

- Source PostgreSQL row counts do not match target after restore
- AKS pods fail to reach Running state within 5 minutes of deployment
- Any smoke test fails and cannot be resolved within 15 minutes
- DNS update not confirmed within 10 minutes of update command

---

## 2. Rollback Decision Matrix

### Who Decides?

| Scenario | Decision Authority | Consultation Required |
|----------|-------------------|----------------------|
| Automatic trigger (helm atomic) | No human needed | Notify Incident Commander |
| 5xx > 2% for 5 min | Incident Commander | Application Owner (if available) |
| Data integrity failure | DBA + Incident Commander | Engineering Manager must be notified |
| Security incident (Tetragon) | Security Engineer + Incident Commander | CISO notification within 30 min |
| Post-rollback-deadline (01:30 AEST) | Incident Commander — mandatory rollback | No consultation required |

### RTO Targets

| Component | RTO Target | Method |
|-----------|-----------|--------|
| DNS revert | < 5 minutes | `az network dns record-set a update` |
| Rancher deployment restore | < 5 minutes | `kubectl scale --replicas=3` |
| Full service restoration | < 15 minutes | DNS + Rancher combined |
| PostgreSQL data rollback (if restored) | < 30 minutes | Point-in-time restore or re-dump from backup |

---

## 3. Step-by-Step Rollback Procedure

**Pre-condition:** Incident Commander has made the rollback decision and announced in the war room.

### Step R1: Announce Rollback

```
Slack message to #petclinic-cutover and #incidents:

"ROLLBACK INITIATED
Time: $(date)
Reason: <specific reason>
ETA for service restoration: $(date -d '+15 minutes')
Incident Commander: <name>
DRI: <name>"
```

Update status page to: "We are experiencing issues and rolling back. ETA 15 minutes."

### Step R2: Revert DNS (Priority 1)

DNS revert must happen FIRST, even before Rancher is scaled up. It is better for users to see connection failures briefly than to continue hitting a broken AKS deployment.

```bash
# Retrieve the original Rancher ingress IP
RANCHER_INGRESS_IP="<ORIGINAL_RANCHER_INGRESS_IP>"
# This should be documented in the war room Slack channel during Step 8

# Revert DNS A record
az network dns record-set a update \
  --resource-group rg-dns \
  --zone-name yourdomain.com \
  --record-set-name petclinic \
  --set "aRecords[0].ipv4Address=${RANCHER_INGRESS_IP}"

# Verify DNS revert
az network dns record-set a show \
  --resource-group rg-dns \
  --zone-name yourdomain.com \
  --name petclinic \
  --query "aRecords[0].ipv4Address" -o tsv

# Wait for propagation and confirm
sleep 30
dig petclinic.yourdomain.com +short
# Expected: <RANCHER_INGRESS_IP>
```

### Step R3: Restore Rancher Deployment

```bash
kubectl config use-context rancher-rke2-prod

# Scale back to original replica count (3 for production)
kubectl scale deployment petclinic-app \
  --replicas=3 \
  --namespace petclinic

# Monitor rollout
kubectl rollout status deployment/petclinic-app \
  --namespace petclinic \
  --timeout=180s

# Verify pods are running
kubectl get pods -n petclinic -l app=petclinic-app
# Expected: 3/3 Running

echo "Rancher deployment restored at $(date)"
```

### Step R4: Validate Rancher Service Health

```bash
# Wait for DNS propagation (60s TTL + pod startup)
sleep 90

# External validation
curl -sf https://petclinic.yourdomain.com/actuator/health | jq '.status'
# Expected: "UP"

curl -sf "https://petclinic.yourdomain.com/owners?lastName=" | grep -c "owner"
# Expected: > 0

echo "Service restored on Rancher at $(date)"
```

### Step R5: Rollback Helm Release on AKS (if deployed)

If the AKS deployment was completed before rollback, roll back the Helm release to prevent further deployments from succeeding to a broken state.

```bash
kubectl config use-context aks-petclinic-prod

# View Helm history
helm history petclinic --namespace petclinic

# Roll back to previous revision (if applicable)
# --wait: block until pods are healthy
helm rollback petclinic 1 \
  --namespace petclinic \
  --wait \
  --timeout 5m0s \
  || echo "Rollback not needed or no previous revision exists"
```

### Step R6: Post-Rollback Validation Checklist

- [ ] DNS resolves to Rancher IP — `dig petclinic.yourdomain.com +short`
- [ ] HTTPS returns 200 — `curl -I https://petclinic.yourdomain.com`
- [ ] Health endpoint shows UP — `/actuator/health`
- [ ] Owners list loads (DB connectivity) — `/owners?lastName=`
- [ ] No new 5xx errors in past 5 minutes (check Grafana / Azure Monitor)
- [ ] Incident Commander declares "service restored"
- [ ] Status page updated: "Service has been restored. We are investigating."

---

## 4. Data Rollback Considerations for PostgreSQL

### Scenario A: Rollback before PostgreSQL restore completed

No data migration occurred. Rancher PostgreSQL is unchanged. No data rollback needed.

### Scenario B: Rollback after restore, before any writes on AKS

Azure PostgreSQL has data from the dump, but the application was not yet serving traffic. Rancher PostgreSQL is unchanged. No data rollback needed.

### Scenario C: Rollback after AKS served traffic (writes occurred on Azure PostgreSQL)

If user data was written to Azure PostgreSQL before rollback, it will be lost when traffic reverts to Rancher.

**Decision:** Assess writes on Azure PostgreSQL since migration:

```bash
# Check rows created after the migration timestamp
PGPASSWORD="${TARGET_ADMIN_PASSWORD}" psql \
  "host=petclinic-postgres.postgres.database.azure.com user=petclinic_admin dbname=petclinic sslmode=require" \
  -c "SELECT COUNT(*) FROM owners WHERE created_date > '${MIGRATION_TIMESTAMP}';"
```

If writes occurred:
1. If < 10 records: manually re-enter on Rancher after rollback (acceptable loss)
2. If > 10 records: export delta from Azure PostgreSQL, import to Rancher before scaling up

```bash
# Export delta rows and import to Rancher PostgreSQL
PGPASSWORD="${TARGET_ADMIN_PASSWORD}" psql \
  "host=petclinic-postgres.postgres.database.azure.com user=petclinic_admin dbname=petclinic sslmode=require" \
  -c "COPY (SELECT * FROM owners WHERE created_date > '${MIGRATION_TIMESTAMP}') TO '/tmp/delta_owners.csv' CSV HEADER;"

PGPASSWORD="${RANCHER_PG_PASSWORD}" psql \
  "host=${RANCHER_PG_HOST} user=petclinic dbname=petclinic sslmode=require" \
  -c "\COPY owners FROM '/tmp/delta_owners.csv' CSV HEADER;"
```

### Scenario D: Azure PostgreSQL Flexible Server Point-in-Time Restore

If data corruption is suspected, use PITR:

```bash
az postgres flexible-server restore \
  --resource-group rg-petclinic-prod \
  --name petclinic-postgres-restored \
  --source-server petclinic-postgres \
  --restore-time "${MIGRATION_TIMESTAMP}" \
  --location australiaeast
```

Note: PITR creates a NEW server; update connection strings to point to the restored server.

---

## 5. Communication Plan During Rollback

| Time | Action | Owner | Channel |
|------|--------|-------|---------|
| T+0 (rollback decision) | "ROLLBACK INITIATED" announcement | Incident Commander | #petclinic-cutover, #incidents |
| T+2 min | Status page update: "Investigating issues, rolling back" | Communications | Status page |
| T+5 min | Slack update: DNS reverted | Incident Commander | #petclinic-cutover |
| T+10 min | Slack update: Rancher restored, validating | Platform Engineer | #petclinic-cutover |
| T+15 min | "SERVICE RESTORED" announcement (if successful) | Incident Commander | All channels |
| T+30 min | Engineering Manager notification with summary | Incident Commander | Email + Slack DM |
| T+2 hrs | Initial incident summary posted | SRE Lead | #incidents |
| T+48 hrs | Post-mortem document shared | Incident Commander | Confluence |

---

## 6. Post-Rollback Review Process

### Immediate Actions (within 2 hours of rollback)

1. Capture all logs and evidence before they roll out of retention:
   ```bash
   # Capture AKS pod logs
   kubectl logs -n petclinic -l app.kubernetes.io/name=petclinic-app \
     --all-containers --timestamps > /tmp/aks_logs_rollback_$(date +%Y%m%d).txt

   # Export Azure Monitor metrics
   az monitor log-analytics query \
     --workspace law-petclinic-prod \
     --analytics-query "ContainerLog | where TimeGenerated > ago(2h) | where Namespace == 'petclinic'" \
     --timespan PT2H > /tmp/aks_container_logs.json

   # Export Tetragon events
   tetra getevents -o json --namespace petclinic \
     > /tmp/tetragon_events_rollback.json
   ```

2. Preserve Helm release state: `helm get all petclinic -n petclinic > /tmp/helm_state.yaml`

3. Open a JIRA incident ticket with all evidence attached.

### Post-Mortem (within 48 hours)

The post-mortem document must include:

- Timeline of events (with exact timestamps)
- Root cause analysis (5 Whys)
- Contributing factors
- What went well
- What did not go well
- Action items with owners and due dates
- Decision to retry migration: date, scope changes, additional safeguards

### Re-migration Criteria

Before attempting the migration again:

- Root cause is identified and resolved
- Fix is tested in dev environment
- Rollback procedure updated based on lessons learned
- All stakeholders re-confirm availability for new cutover window
- Engineering Manager approves re-attempt
