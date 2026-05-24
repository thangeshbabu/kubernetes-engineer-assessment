# Test Evidence

---

## 1. Workload Discovery



![alt text](./evidence-images/workload-discovery.png)



---

## 2. Container Build

Built the image locally and verified it starts as a non-root user.
### docker build
![alt text](./evidence-images/docker-build.png)
### Docker-compose up
![alt text](./evidence-images/docker-compose.png)

### curl health check

![alt text](./evidence-images/health-check.png)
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

