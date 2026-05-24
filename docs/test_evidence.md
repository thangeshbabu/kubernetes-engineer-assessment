# Test Evidence

---

## 1. Workload Discovery

Ran the discovery script against the source cluster. Output files are in `discovery/`.

![alt text](workload-discovery.png)

Key findings from the scan:
- 2 workloads discovered in the `petclinic` namespace
- Both flagged for `run_as_root` and `allow_privilege_escalation`
- `spring-petclinic` additionally flagged for missing probes and resource limits
- Full blocker list in `discovery/migration_blockers.md`

---

## 2. Container Build

Built the image locally and verified it starts as a non-root user.
### docker build
![alt text](./docker-build.png)
### Docker-compose up
![alt text](docker-compose.png)

### curl health check

![alt text](health-check.png)
---

## 3. Source Cluster — Workloads Running

![kubectl-get-all](./evidence-images/source-workload.png)

![page-hosted-in-rancher](./evidence-images/petclinic-hostedin-rancher.png)

---

## 4. Target Application Accessible via Browser

![alt text](./evidence-images/prod-petclinic-hostedin-aks.png)

---

## 5. Network Policy — Egress Enforcement

Verified allowed and blocked traffic from inside the app pod.

![alt text](./evidence-images/egress-policy.png)
---

## 6. Tetragon — Shell Execution Blocked

Applied the TracingPolicy and attempted to exec a shell into the app pod.
![alt text](./evidence-images/tetrogen-blocking%20execution.png)

---

## 7. CI/CD Pipeline

![alt text](./evidence-images/github-actions-cicd.png)

---

## 8. AKS Deployment

![alt text](./evidence-images/aks-resources.png)

![alt text](./evidence-images/prod-petclinic-hostedin-aks.png)




---

## 9. Helm Lint
![alt text](./evidence-images/cluster-helm-releases.png)

