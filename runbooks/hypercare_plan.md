# 30-Day Hypercare Plan — spring-petclinic AKS Migration

## Document Control

| Field | Value |
|-------|-------|
| Document Title | Post-Migration 30-Day Hypercare Plan |
| Version | 1.0 |
| Date | 2025-05-22 |
| Owner | SRE Lead |
| Approvers | Engineering Manager, Application Owner |

---

## 1. Purpose

The hypercare period covers the 30 days following a successful AKS migration cutover. During this period:

- Enhanced monitoring and on-call coverage is maintained
- Daily operational health checks are performed
- Any production issues are treated as P1 and escalated immediately
- Performance baselines are established for the new environment
- The Rancher cluster is kept available (scaled down but not decommissioned) for rapid rollback

The hypercare period ends when all exit criteria are met (see Section 7).

---

## 2. Hypercare Team Roster and On-Call Schedule

### Core Team

| Role | Name | Slack Handle | PagerDuty Policy | Primary Responsibility |
|------|------|-------------|-----------------|----------------------|
| Hypercare Lead (SRE) | TBD | @sre-lead | P1 immediate | Overall hypercare coordination, escalation decisions |
| Platform Engineer | TBD | @platform-eng | P1 immediate | Infrastructure, Kubernetes, Helm, CI/CD |
| Application Support | TBD | @app-support | P2 15-min response | Application-level issues, Spring Boot, DB queries |
| DBA | TBD | @dba-oncall | P1 within 30 min | MySQL performance, backup validation, data integrity |
| Security Engineer | TBD | @security-eng | P1 if Tetragon fires | Tetragon alerts, Cilium policy, security incidents |
| Network Engineer | TBD | @network-eng | P2 30-min response | DNS, ingress, network policies, ACR connectivity |

### On-Call Schedule (Weeks 1-4)

**Week 1 (Days 1-7): Enhanced coverage**

| Day | Primary On-Call | Secondary On-Call | Business Hours Support |
|-----|----------------|------------------|----------------------|
| Mon-Fri | SRE Lead | Platform Engineer | Full team available |
| Sat-Sun | Platform Engineer (rotating) | SRE Lead (backup) | Available via PagerDuty |

**Weeks 2-4 (Days 8-30): Standard enhanced coverage**

| Day | Primary On-Call | Secondary On-Call |
|-----|----------------|------------------|
| Mon-Fri | Rotating SRE | Platform Engineer |
| Sat-Sun | Rotating SRE | On-call backup |

**Escalation path on weekends:**
1. PagerDuty alert → Primary On-Call (5 min response)
2. No response → Secondary On-Call (10 min)
3. No response → SRE Lead (15 min)
4. P0 or data integrity issue → Engineering Manager (immediate)

---

## 3. Monitoring Dashboards

### 3.1 Azure Monitor — Container Insights

Access: Azure Portal → Monitor → Workbooks → Container Insights

Key views:
- **Cluster Health**: Node CPU/memory, pod counts by namespace
- **Node Performance**: Per-node CPU/memory, disk I/O
- **Container Performance**: Per-container CPU/memory vs. requests/limits
- **Container Logs**: Real-time stdout/stderr from petclinic pods
- **Kubernetes Events**: CrashLoopBackOff, OOMKill, scheduling failures

```bash
# Quick CLI check
az aks show \
  --resource-group rg-petclinic-prod \
  --name aks-petclinic-prod \
  --query "powerState" -o tsv
# Expected: Running
```

### 3.2 Grafana Dashboard (if deployed)

Pre-built dashboards to import (Grafana ID in parentheses):

- **Kubernetes Cluster Overview** (ID: 7249): node/pod/container health
- **NGINX Ingress Controller** (ID: 9614): request rate, error rate, latency percentiles
- **JVM Micrometer** (ID: 4701): JVM heap, GC activity, thread count, HTTP request metrics
- **MySQL Overview** (ID: 7362): query rate, slow queries, connections

Key metrics to monitor during hypercare:

```
# HTTP request rate (requests/second)
sum(rate(nginx_ingress_controller_requests{namespace="petclinic"}[5m]))

# HTTP error rate (5xx)
sum(rate(nginx_ingress_controller_requests{namespace="petclinic",status=~"5.."}[5m])) /
sum(rate(nginx_ingress_controller_requests{namespace="petclinic"}[5m])) * 100

# P95 response latency
histogram_quantile(0.95,
  sum(rate(nginx_ingress_controller_request_duration_seconds_bucket{namespace="petclinic"}[5m]))
  by (le))

# JVM heap usage
jvm_memory_used_bytes{area="heap",namespace="petclinic"} / 
jvm_memory_max_bytes{area="heap",namespace="petclinic"} * 100
```

### 3.3 Tetragon Security Events

```bash
# Stream all security events from petclinic namespace
tetra getevents -o compact --namespace petclinic

# Filter for SIGKILL events (shell execution blocked)
tetra getevents -o json --namespace petclinic | \
  jq 'select(.process_kprobe.action == "SIGKILL")'

# Filter for network anomalies (unexpected TCP connections)
tetra getevents -o compact --namespace petclinic | \
  grep "tcp_connect" | grep -v -E ":(3306|53|443|8080)$"
```

### 3.4 Azure Monitor Alerts (Pre-configured)

The following alerts must be configured in Azure Monitor before hypercare begins:

| Alert Name | Condition | Severity | Action Group |
|-----------|-----------|----------|-------------|
| petclinic-high-5xx | 5xx rate > 2% over 5 min | Sev1 | page-oncall |
| petclinic-pod-crash | CrashLoopBackOff count > 2 | Sev1 | page-oncall |
| petclinic-high-latency | P95 > 2000ms over 5 min | Sev2 | alert-slack |
| petclinic-pod-oom | OOMKill event | Sev2 | alert-slack |
| petclinic-db-connection-fail | DB health component DOWN | Sev1 | page-oncall |
| petclinic-node-cpu-high | Node CPU > 80% over 10 min | Sev3 | alert-slack |
| petclinic-node-memory-high | Node memory > 90% over 5 min | Sev2 | alert-slack |
| petclinic-tetragon-sigkill | Tetragon SIGKILL event detected | Sev1 | page-security |
| acr-pull-failures | Image pull errors | Sev2 | alert-slack |

---

## 4. Daily Checklist — Week 1 (Days 1-7)

Run every morning at 09:00 AEST. Record results in the #petclinic-hypercare Slack channel.

```bash
#!/bin/bash
# hypercare_daily_check.sh
echo "=== Hypercare Daily Check: $(date) ==="
echo "Engineer: <name>"
echo ""

# 1. Cluster and node health
echo "--- 1. Node Health ---"
kubectl get nodes --context aks-petclinic-prod
echo ""

# 2. Pod health
echo "--- 2. Pod Health (petclinic namespace) ---"
kubectl get pods -n petclinic -o wide
echo ""

# 3. Recent pod restarts
echo "--- 3. Pod Restart Count (last 24h) ---"
kubectl get pods -n petclinic \
  -o custom-columns="NAME:.metadata.name,RESTARTS:.status.containerStatuses[0].restartCount,LAST_STATE:.status.containerStatuses[0].lastState.terminated.reason"
echo ""

# 4. HPA status
echo "--- 4. HPA Status ---"
kubectl get hpa -n petclinic
echo ""

# 5. Recent events (errors/warnings)
echo "--- 5. Warning Events (last 24h) ---"
kubectl get events -n petclinic \
  --field-selector type=Warning \
  --sort-by='.lastTimestamp' | tail -20
echo ""

# 6. Application health
echo "--- 6. Application Health ---"
POD=$(kubectl get pods -n petclinic \
  -l app.kubernetes.io/name=petclinic-app \
  -o jsonpath='{.items[0].metadata.name}')
kubectl exec -n petclinic $POD -- \
  curl -sf http://localhost:8080/actuator/health | jq '.'
echo ""

# 7. External health
echo "--- 7. External Health Check ---"
curl -sf https://petclinic.yourdomain.com/actuator/health | jq '.status'
echo ""

# 8. MySQL connection check
echo "--- 8. Database Health ---"
kubectl exec -n petclinic $POD -- \
  curl -sf http://localhost:8080/actuator/health | jq '.components.db'
echo ""

# 9. ACR image pull check
echo "--- 9. ACR Image Pull Verification ---"
az acr repository show-tags \
  --name petclinicacrprod \
  --repository spring-petclinic \
  --orderby time_desc \
  --top 3 \
  --output table
echo ""

# 10. Tetragon events (last 24h security events)
echo "--- 10. Tetragon Security Events (last 24h) ---"
# Check for any SIGKILL events
tetra getevents -o compact --namespace petclinic 2>/dev/null | \
  grep "SIGKILL" | wc -l | \
  xargs -I {} echo "SIGKILL events in last 24h: {}"
echo ""

echo "=== Daily check complete: $(date) ==="
echo "Status: OK / INVESTIGATING: <describe any issues>"
```

**Record findings in the daily standup (10 min, 09:30 AEST) covering:**
- Any alerts fired in the past 24 hours
- Performance trends vs. Rancher baseline
- Any anomalies in Tetragon events
- Planned changes for the day

---

## 5. Weekly Review Cadence (Weeks 2-4)

### Week 2 Review (Day 8-14) — Focus: Stability

**Meeting:** Monday 10:00 AEST | Duration: 45 minutes | Owner: SRE Lead

Agenda:
1. Review of Week 1 alerts and incidents (10 min)
2. Performance metrics review: compare to Rancher baseline (10 min)
3. Security events review: Tetragon policy tuning needed? (10 min)
4. Hypercare exit criteria status (5 min)
5. Action items and owners (10 min)

**Metrics to review:**

```bash
# Week 1 average P95 latency
az monitor log-analytics query \
  --workspace law-petclinic-prod \
  --analytics-query "
    InsightsMetrics
    | where Namespace == 'container.azm.ms/controlplane'
    | where Name == 'requests_p95'
    | summarize avg(Val) by bin(TimeGenerated, 1h)
    | render timechart" \
  --timespan P7D

# Pod restart count over week 1
kubectl get pods -n petclinic \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.containerStatuses[0].restartCount}{"\n"}{end}'
```

### Week 3 Review (Day 15-21) — Focus: Optimisation

**Meeting:** Monday 10:00 AEST | Duration: 30 minutes

Agenda:
1. Performance optimisation opportunities (right-sizing pods, HPA tuning)
2. Cost review: AKS vs. Rancher on-prem cost comparison
3. Security posture: any Tetragon policy adjustments
4. Wave 2 (Rancher decommission) planning readiness

### Week 4 Review (Day 22-30) — Focus: Exit Criteria

**Meeting:** Monday 10:00 AEST | Duration: 30 minutes

Agenda:
1. Final review of all exit criteria
2. Formal go/no-go decision for hypercare exit
3. Wave 2 kickoff approval

---

## 6. Escalation Matrix

### L1: On-Call Engineer (First Responder)

**Trigger:** PagerDuty alert fires

**Response time:** 5 minutes (business hours), 15 minutes (after hours)

**Actions:**
- Acknowledge alert
- Assess severity using runbook in `runbooks/` directory
- Apply known remediation steps
- Escalate to L2 if not resolved within 15 minutes

**L1 tools:**
```bash
kubectl get pods -n petclinic
kubectl logs -n petclinic -l app.kubernetes.io/name=petclinic-app --tail=100
kubectl describe pods -n petclinic
kubectl rollout restart deployment/petclinic -n petclinic  # Last resort for L1
```

### L2: SRE Lead / Platform Engineer

**Trigger:** L1 escalation after 15 minutes, or P1 severity (>2% 5xx, DB down)

**Response time:** 10 minutes (any time)

**Actions:**
- Join war room (Slack + Zoom)
- Deeper investigation: Tetragon events, Azure Monitor logs, Cilium policy drops
- Helm rollback if needed
- Coordinate with DBA for DB issues
- Escalate to L3 if root cause involves infrastructure or Azure platform

**L2 tools:**
```bash
# Cilium policy drops
kubectl exec -n kube-system $(kubectl get pods -n kube-system -l k8s-app=cilium \
  -o jsonpath='{.items[0].metadata.name}') -- cilium monitor --type drop

# Tetragon events
tetra getevents -o json --namespace petclinic

# Azure Monitor container logs
az monitor log-analytics query \
  --workspace law-petclinic-prod \
  --analytics-query "ContainerLog | where Namespace == 'petclinic' | where LogEntry contains 'ERROR'" \
  --timespan PT1H

# Helm rollback
helm rollback petclinic 1 --namespace petclinic --wait
```

### L3: Platform Architecture / Cloud Engineering

**Trigger:** L2 escalation for Azure platform issues (AKS, MySQL, networking)

**Response time:** 20 minutes (any time)

**Scope:** AKS control plane issues, Azure MySQL Flexible Server failures, VNet/NSG issues, Azure outages

**Actions:**
- Engage Azure Support (P1 support case) if Azure platform is suspected
- Architectural decisions on rollback vs. workaround

### L4: Vendor Support (Azure)

**Trigger:** L3 determines Azure platform involvement

**Contact:**
- Azure Support: https://portal.azure.com → Help + Support → New Support Request
- Support tier: Premier (if contracted) or Developer/Standard
- Include: subscription ID, cluster resource ID, error messages, timeline

---

## 7. Exit Criteria for Hypercare Phase

The hypercare phase is complete when ALL of the following criteria are met:

### Stability Criteria (required, measured over full 30 days)

- [ ] No P1 or P0 incidents requiring rollback decision
- [ ] HTTP 5xx error rate < 0.1% (rolling 7-day average)
- [ ] P95 response time < 1000ms (rolling 7-day average, matching or better than Rancher baseline)
- [ ] Zero unplanned pod restarts in the final 7 days
- [ ] Zero Tetragon SIGKILL events (or all events investigated and confirmed false positives)
- [ ] MySQL backup validated successfully at least once (restore test)

### Security Criteria (required)

- [ ] Tetragon TracingPolicies reviewed and tuned (no confirmed false positives)
- [ ] Cilium NetworkPolicies reviewed — no legitimate traffic blocked
- [ ] Workload Identity token rotation verified (no expired tokens)
- [ ] TLS certificate rotation tested or confirmed auto-rotating

### Operational Criteria (required)

- [ ] Runbooks updated with lessons learned from hypercare period
- [ ] Monitoring dashboards reviewed and alerts tuned
- [ ] On-call runbooks handed to standard rotation team
- [ ] Azure Monitor alerts confirmed working (no alert fatigue, no missed alerts)
- [ ] Performance baseline documented for future comparison

### Wave 2 Readiness

- [ ] Engineering Manager approves hypercare exit
- [ ] Application Owner provides sign-off
- [ ] Wave 2 (Rancher decommission) plan reviewed and approved
- [ ] Rancher decommission date scheduled (T+30 → T+45 typical)

### Hypercare Exit Sign-Off

| Role | Name | Signature | Date |
|------|------|-----------|------|
| SRE Lead | | | |
| Engineering Manager | | | |
| Application Owner | | | |
| Security Engineer | | | |
| DBA | | | |

---

## Appendix: Quick Reference

### Key URLs

| Resource | URL |
|----------|-----|
| Application | https://petclinic.yourdomain.com |
| Azure Portal | https://portal.azure.com |
| Azure Monitor | https://portal.azure.com → Monitor |
| Grafana | https://grafana.yourdomain.com |
| PagerDuty | https://yourorg.pagerduty.com |
| War Room Slack | #petclinic-hypercare |
| Status Page | https://status.yourdomain.com |
| Confluence Runbooks | https://confluence.yourorg.com/petclinic-migration |

### Critical Commands Quick Reference

```bash
# Check cluster health
kubectl get nodes && kubectl get pods -n petclinic

# Emergency rollback (Helm)
helm rollback petclinic --namespace petclinic --wait

# Emergency rollback (kubectl)
kubectl rollout undo deployment/petclinic -n petclinic

# View real-time logs
kubectl logs -n petclinic -l app.kubernetes.io/name=petclinic-app -f --tail=100

# Security event stream
tetra getevents -o compact --namespace petclinic

# DNS check
dig petclinic.yourdomain.com +short
```
