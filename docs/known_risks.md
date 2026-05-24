# Known Risks

Ordered by operational impact.

---

## 1. Downtime window during database migration

The data migration requires scaling the source to zero before taking a `pg_dump`. This is a hard downtime window — there is no way to do it live without risking inconsistent data.

Scheduled for a low-traffic window. Target under 5 minutes. The source deployment is kept at zero replicas (not deleted) throughout so rollback is a scale-up, not a redeploy.

---

## 2. DNS propagation gap at cutover

After the DNS A record is updated, clients with cached DNS continue hitting the old source for up to 60 seconds. During that window the source is already scaled down.

DNS TTL is reduced to 60 seconds 24 hours before the cutover window. The DNS change happens only after AKS smoke tests pass — so the new environment is confirmed healthy before traffic is redirected.

---

## 3. Workloads running as root violate target security policy

Both workloads in the source run as UID 0. The target cluster enforces a restricted Pod Security profile that rejects root containers. Deploying without addressing this will fail admission.

Fixed in the Dockerfile and deployment manifests. Database concern is eliminated by moving to a managed PostgreSQL service.

---

## 4. No availability guarantee during rollout without probes

The source deployment has no readiness probes. During a rollout, pods receive traffic before the application is ready, causing request failures until the JVM and Spring context are fully initialised (~60 seconds).

Startup and readiness probes are configured on the AKS deployment. Traffic is only routed after the health endpoint confirms ready.

---

## 5. Single point of failure — one replica in source

The source runs at one replica. Any pod restart or node event causes downtime with no automatic recovery.

AKS target runs a minimum of two replicas with a PodDisruptionBudget. A single pod failure or voluntary node drain does not take the service down.

---

## 6. Unpinned image tag

The source image is tagged `:latest`. A pod restart can pull a different version silently, making it impossible to reliably reproduce a known-good state.

All images built by the CI pipeline are tagged with the Git commit SHA. Deployments reference the SHA tag. `:latest` is not used in any manifest.
