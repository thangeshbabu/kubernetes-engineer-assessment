#!/usr/bin/env python3
"""
k8s_inventory_crawler.py — Kubernetes Workload Inventory & Dependency Crawler

Crawls a Kubernetes cluster (or specific namespace) using kubectl and produces
structured inventory artifacts for migration assessment purposes.

Outputs:
  - workload_inventory.json   : Full structured inventory with migration annotations
  - workload_inventory.csv    : Tabular summary suitable for spreadsheet review
  - dependency_summary.json   : Detected inter-workload dependencies and external flows
  - network_flows.csv         : Auto-generated network flow matrix from detected deps
  - dependency_graph.mmd      : Mermaid flowchart of the full dependency graph
  - migration_flags.json      : Security and compatibility flags per workload

Usage:
  # Crawl all namespaces using current kubectl context:
  python3 k8s_inventory_crawler.py --output-dir ./discovery/

  # Crawl a specific namespace:
  python3 k8s_inventory_crawler.py --namespace petclinic --output-dir ./discovery/

  # Crawl using a named kubectl context:
  python3 k8s_inventory_crawler.py --context rancher-prod-petclinic --namespace petclinic --output-dir ./discovery/

  # Re-run dependency analysis from an existing inventory JSON (no cluster access needed):
  python3 k8s_inventory_crawler.py --from-json ./discovery/workload_inventory.json --output-dir ./discovery/

  # Dry-run (validate kubectl connectivity only):
  python3 k8s_inventory_crawler.py --namespace petclinic --dry-run

  # Verbose logging:
  python3 k8s_inventory_crawler.py --namespace petclinic --output-dir ./discovery/ --log-level DEBUG

Requirements:
  - Python 3.9+
  - kubectl configured and in PATH
  - Cluster access with at minimum: get/list on Deployments, StatefulSets, DaemonSets,
    Services, Ingress, ConfigMaps, Secrets (metadata only), PVCs, ServiceAccounts,
    Roles, RoleBindings, ClusterRoles, ClusterRoleBindings, NetworkPolicies, HPAs
"""

import argparse
import csv
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CRAWLER_VERSION = "1.4.0"

# Environment variable key patterns that contain sensitive values.
# Matched case-insensitively against the env var name.
SENSITIVE_ENV_PATTERNS = re.compile(
    r"(PASSWORD|SECRET|KEY|TOKEN|CREDENTIAL|CRED|AUTH|API_KEY|PRIVATE|CERT"
    r"|DSN|CONNECTION_STRING|JDBC_URL|DATABASE_URL|DB_URL|PWD|PASS|APIKEY"
    r"|ACCESS_KEY|CLIENT_SECRET|CLIENT_ID|ACCOUNT_KEY)",
    re.IGNORECASE,
)

# Annotation patterns that may carry sensitive information
SENSITIVE_ANNOTATION_PATTERNS = re.compile(
    r"(kubectl\.kubernetes\.io/last-applied-configuration)",
    re.IGNORECASE,
)

# URL patterns in env var VALUES that indicate an external service dependency
EXTERNAL_URL_PATTERN = re.compile(
    r"(jdbc:[a-z0-9+]+://[^\s\"\'&;]+"
    r"|https?://[^\s\"\'&;]+"
    r"|smtp[s]?://[^\s\"\'&;]+"
    r"|amqp[s]?://[^\s\"\'&;]+"
    r"|redis://[^\s\"\'&;]+"
    r"|mongodb(?:\+srv)?://[^\s\"\'&;]+)",
    re.IGNORECASE,
)

# Env var NAME patterns that suggest a bare hostname value
ENDPOINT_ENV_NAME_PATTERN = re.compile(
    r"^.*(HOST|HOSTNAME|ENDPOINT|SERVER|ADDR|ADDRESS|BROKER|HUB|RELAY"
    r"|SMTP_HOST|MAIL_HOST|DB_HOST|DATABASE_HOST|REDIS_HOST|KAFKA_BOOTSTRAP).*$",
    re.IGNORECASE,
)

# Resource kinds to crawl
RESOURCE_KINDS = [
    "deployments",
    "statefulsets",
    "daemonsets",
    "services",
    "ingresses",
    "configmaps",
    "secrets",
    "persistentvolumeclaims",
    "serviceaccounts",
    "roles",
    "rolebindings",
    "networkpolicies",
    "horizontalpodautoscalers",
]

# Complexity flags — conditions that increase migration risk
COMPLEXITY_FLAGS = {
    "host_network": "Uses hostNetwork: true — requires special AKS configuration",
    "host_pid": "Uses hostPID: true — elevated privilege, review before migration",
    "host_ipc": "Uses hostIPC: true — elevated privilege, review before migration",
    "privileged_container": "Container runs in privileged mode — blocked by restricted PSA",
    "host_path_mount": "Uses hostPath volume — node-local path, not portable to AKS",
    "run_as_root": "Container runs as UID 0 (root) — violates restricted Pod Security Admission",
    "custom_node_selector": "Has custom nodeSelector beyond kubernetes.io/os — requires node pool label mapping",
    "custom_scheduler": "Uses a non-default scheduler — scheduler may not exist on AKS",
    "internal_registry": "Image from non-public registry — must be pushed to ACR",
    "nfs_pvc": "PVC uses NFS StorageClass — cannot be migrated directly to AKS",
    "empty_service_account": "Uses default ServiceAccount — review for least-privilege RBAC",
    "allow_privilege_escalation": "allowPrivilegeEscalation not explicitly set to false",
    "no_resource_limits": "Container has no CPU or memory limits — risk of noisy-neighbour on AKS",
    "no_readiness_probe": "No readiness probe — pod will receive traffic before ready",
    "no_liveness_probe": "No liveness probe — unhealthy pods will not be restarted",
}

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def setup_logging(level: str) -> logging.Logger:
    """Configure structured logging with timestamp and level prefix."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s  %(levelname)-8s  %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
        stream=sys.stderr,
    )
    return logging.getLogger("k8s-crawler")


# ---------------------------------------------------------------------------
# kubectl helpers
# ---------------------------------------------------------------------------

def run_kubectl(
    args: List[str],
    context: Optional[str],
    namespace: Optional[str],
    log: logging.Logger,
) -> Optional[Dict]:
    """
    Execute a kubectl command and return parsed JSON output.

    Returns None on failure rather than raising, so the caller can skip
    resource types that are not available (e.g. CRDs not installed).
    """
    cmd = ["kubectl"]
    if context:
        cmd += ["--context", context]
    if namespace:
        cmd += ["-n", namespace]
    cmd += args + ["-o", "json"]

    log.debug("Running: %s", " ".join(cmd))

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        log.warning("kubectl command timed out: %s", " ".join(cmd))
        return None
    except FileNotFoundError:
        log.error("kubectl not found in PATH. Please install kubectl.")
        sys.exit(1)

    if result.returncode != 0:
        stderr = result.stderr.strip()
        # Tolerate "not found" for CRDs that may not be installed
        if "no matches for kind" in stderr or "the server doesn't have a resource type" in stderr:
            log.debug("Resource type not available: %s", " ".join(args))
            return None
        log.warning("kubectl error (rc=%d): %s — cmd: %s", result.returncode, stderr, " ".join(cmd))
        return None

    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        log.warning("Failed to parse kubectl JSON output: %s", exc)
        return None


def get_server_version(context: Optional[str], log: logging.Logger) -> str:
    """Return the Kubernetes server version string."""
    cmd = ["kubectl", "version", "-o", "json"]
    if context:
        cmd += ["--context", context]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            data = json.loads(result.stdout)
            sv = data.get("serverVersion", {})
            return sv.get("gitVersion", "unknown")
    except Exception:
        pass
    return "unknown"


def get_current_context(log: logging.Logger) -> str:
    """Return the currently active kubectl context name."""
    try:
        result = subprocess.run(
            ["kubectl", "config", "current-context"],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return "unknown"


# ---------------------------------------------------------------------------
# Redaction helpers
# ---------------------------------------------------------------------------

def redact_env_vars(env_list: List[Dict]) -> List[Dict]:
    """
    Walk a container env list and redact values whose names match
    SENSITIVE_ENV_PATTERNS. Returns a new list (does not mutate input).
    """
    redacted = []
    for env in env_list:
        entry = dict(env)
        name = entry.get("name", "")
        if SENSITIVE_ENV_PATTERNS.search(name):
            # Preserve the source reference (secretKeyRef / configMapKeyRef) but wipe any literal value
            if "value" in entry:
                entry["value"] = "REDACTED"
            if "valueFrom" in entry:
                entry["valueFrom"] = {"REDACTED": True}
        redacted.append(entry)
    return redacted


def redact_annotations(annotations: Dict[str, str]) -> Dict[str, str]:
    """Remove or redact annotations that may contain configuration blobs."""
    cleaned = {}
    for k, v in annotations.items():
        if SENSITIVE_ANNOTATION_PATTERNS.search(k):
            cleaned[k] = "REDACTED"
        else:
            cleaned[k] = v
    return cleaned


# ---------------------------------------------------------------------------
# Complexity / flag detection
# ---------------------------------------------------------------------------

def detect_pod_spec_flags(pod_spec: Dict) -> List[str]:
    """
    Inspect a pod spec (template.spec) and return a list of complexity flag keys
    that apply to this workload.
    """
    flags = []

    if pod_spec.get("hostNetwork", False):
        flags.append("host_network")
    if pod_spec.get("hostPID", False):
        flags.append("host_pid")
    if pod_spec.get("hostIPC", False):
        flags.append("host_ipc")

    # Custom scheduler
    scheduler = pod_spec.get("schedulerName", "default-scheduler")
    if scheduler not in ("default-scheduler", "", None):
        flags.append("custom_scheduler")

    # Node selector — flag if it has custom labels beyond kubernetes.io/os
    node_selector = pod_spec.get("nodeSelector", {})
    non_standard = {k: v for k, v in node_selector.items() if not k.startswith("kubernetes.io/")}
    if non_standard:
        flags.append("custom_node_selector")

    # Volume checks
    for vol in pod_spec.get("volumes", []):
        if "hostPath" in vol:
            flags.append("host_path_mount")
            break

    # Container-level checks
    all_containers = pod_spec.get("containers", []) + pod_spec.get("initContainers", [])
    for container in all_containers:
        sec = container.get("securityContext", {})

        # Privileged
        if sec.get("privileged", False):
            flags.append("privileged_container")

        # Running as root
        run_as_user = sec.get("runAsUser")
        run_as_non_root = sec.get("runAsNonRoot", False)
        if run_as_user == 0 or (run_as_user is None and not run_as_non_root):
            if "run_as_root" not in flags:
                flags.append("run_as_root")

        # allowPrivilegeEscalation not explicitly false
        if sec.get("allowPrivilegeEscalation") is not False:
            if "allow_privilege_escalation" not in flags:
                flags.append("allow_privilege_escalation")

        # No resource limits
        resources = container.get("resources", {})
        limits = resources.get("limits", {})
        if not limits.get("cpu") or not limits.get("memory"):
            if "no_resource_limits" not in flags:
                flags.append("no_resource_limits")

        # Probes
        if not container.get("readinessProbe"):
            if "no_readiness_probe" not in flags:
                flags.append("no_readiness_probe")
        if not container.get("livenessProbe"):
            if "no_liveness_probe" not in flags:
                flags.append("no_liveness_probe")

        # Internal registry detection
        image = container.get("image", "")
        if _is_internal_registry(image):
            if "internal_registry" not in flags:
                flags.append("internal_registry")

    # Default service account
    sa = pod_spec.get("serviceAccountName", "default")
    if sa in ("default", "", None):
        flags.append("empty_service_account")

    return list(set(flags))  # deduplicate


def _is_internal_registry(image: str) -> bool:
    """
    Heuristically determine if an image is from an internal/private registry
    as opposed to Docker Hub or a well-known public registry.
    """
    public_registries = (
        "docker.io", "gcr.io", "ghcr.io", "quay.io",
        "mcr.microsoft.com", "k8s.gcr.io", "registry.k8s.io",
        "public.ecr.aws",
    )
    # Images with no host prefix come from Docker Hub
    if "/" not in image.split(":")[0]:
        return False
    host = image.split("/")[0]
    if "." not in host and ":" not in host:
        return False  # Likely a Docker Hub org/repo (no host)
    for pub in public_registries:
        if host == pub or host.endswith("." + pub):
            return False
    return True


def assess_migration_complexity(flags: List[str]) -> Tuple[str, str]:
    """
    Given a list of flag keys, return (risk_tier, replatform_type).
    risk_tier: low | medium | high
    replatform_type: lift-and-shift | replatform | replace
    """
    high_risk = {"host_network", "host_pid", "privileged_container", "host_path_mount", "nfs_pvc"}
    medium_risk = {"run_as_root", "custom_node_selector", "internal_registry", "custom_scheduler"}

    flag_set = set(flags)
    if flag_set & high_risk:
        risk = "high"
    elif flag_set & medium_risk:
        risk = "medium"
    else:
        risk = "low"

    if "host_path_mount" in flag_set or "nfs_pvc" in flag_set:
        replatform = "replace"
    elif risk in ("medium", "high"):
        replatform = "replatform"
    else:
        replatform = "lift-and-shift"

    return risk, replatform


# ---------------------------------------------------------------------------
# Workload extractors
# ---------------------------------------------------------------------------

def extract_workload(item: Dict, kind: str, pvc_map: Dict, log: logging.Logger) -> Dict:
    """
    Extract a normalised workload record from a raw kubectl item dict.
    Works for Deployments, StatefulSets, and DaemonSets.
    """
    meta = item.get("metadata", {})
    spec = item.get("spec", {})
    status = item.get("status", {})
    template_spec = spec.get("template", {}).get("spec", {})

    name = meta.get("name", "unknown")
    namespace = meta.get("namespace", "unknown")

    # Containers
    containers = template_spec.get("containers", [])
    init_containers = template_spec.get("initContainers", [])
    all_containers = containers + init_containers

    container_records = []
    for c in containers:
        env = redact_env_vars(c.get("env", []))
        image_full = c.get("image", "")
        image_parts = image_full.rsplit(":", 1)
        image_name = image_parts[0] if image_parts else image_full
        image_tag = image_parts[1] if len(image_parts) == 2 else "latest"

        resources = c.get("resources", {})
        requests = resources.get("requests", {})
        limits = resources.get("limits", {})

        ports = [
            {"name": p.get("name"), "containerPort": p.get("containerPort"), "protocol": p.get("protocol", "TCP")}
            for p in c.get("ports", [])
        ]

        container_records.append({
            "name": c.get("name"),
            "image": image_name,
            "image_tag": image_tag,
            "image_pull_policy": c.get("imagePullPolicy", "IfNotPresent"),
            "ports": ports,
            "env": env,
            "resources": {
                "requests": {"cpu": requests.get("cpu", ""), "memory": requests.get("memory", "")},
                "limits": {"cpu": limits.get("cpu", ""), "memory": limits.get("memory", "")},
            },
            "volume_mounts": c.get("volumeMounts", []),
            "readiness_probe": bool(c.get("readinessProbe")),
            "liveness_probe": bool(c.get("livenessProbe")),
            "startup_probe": bool(c.get("startupProbe")),
            "security_context": c.get("securityContext", {}),
        })

    # PVC usage for this workload
    volumes = template_spec.get("volumes", [])
    pvc_claims = [
        v["persistentVolumeClaim"]["claimName"]
        for v in volumes
        if "persistentVolumeClaim" in v
    ]
    pvc_details = [pvc_map.get(claimName, {"name": claimName}) for claimName in pvc_claims]

    # Flags
    flags = detect_pod_spec_flags(template_spec)

    # Check PVC storage classes for NFS
    for pvc in pvc_details:
        sc = pvc.get("storage_class", "")
        if sc and ("nfs" in sc.lower() or "efs" in sc.lower()):
            flags.append("nfs_pvc")

    risk_tier, replatform_type = assess_migration_complexity(flags)

    # Annotations — redact last-applied-configuration
    annotations = redact_annotations(meta.get("annotations", {}))

    record = {
        "name": name,
        "namespace": namespace,
        "kind": kind,
        "uid": meta.get("uid", ""),
        "created_at": meta.get("creationTimestamp", ""),
        "labels": meta.get("labels", {}),
        "annotations": annotations,
        "replicas": spec.get("replicas", 1) if kind != "DaemonSet" else "N/A (DaemonSet)",
        "selector": spec.get("selector", {}).get("matchLabels", {}),
        "node_selector": template_spec.get("nodeSelector", {}),
        "service_account": template_spec.get("serviceAccountName", "default"),
        "containers": container_records,
        "init_containers": [
            {"name": c.get("name"), "image": c.get("image", "")}
            for c in init_containers
        ],
        "volumes": [
            {
                "name": v.get("name"),
                "type": _volume_type(v),
                "source": _volume_source(v),
            }
            for v in volumes
        ],
        "pvcs": pvc_details,
        "image_pull_secrets": [s.get("name") for s in template_spec.get("imagePullSecrets", [])],
        "status": {
            "replicas": status.get("replicas", 0),
            "ready_replicas": status.get("readyReplicas", 0),
            "available_replicas": status.get("availableReplicas", 0),
            "updated_replicas": status.get("updatedReplicas", 0),
        },
        "complexity_flags": flags,
        "flag_descriptions": {f: COMPLEXITY_FLAGS.get(f, f) for f in flags},
        "migration": {
            "risk_tier": risk_tier,
            "replatform_type": replatform_type,
            "migration_wave": _suggest_wave(kind, risk_tier, pvc_details),
            "flagged_issues": [COMPLEXITY_FLAGS.get(f, f) for f in flags],
            "blockers": [COMPLEXITY_FLAGS.get(f, f) for f in flags if f in {"host_path_mount", "nfs_pvc", "privileged_container"}],
        },
    }

    log.debug("Extracted %s/%s — risk=%s flags=%s", namespace, name, risk_tier, flags)
    return record


def _volume_type(volume: Dict) -> str:
    known_types = [
        "configMap", "secret", "persistentVolumeClaim", "emptyDir",
        "hostPath", "nfs", "projected", "csi", "downwardAPI",
    ]
    for t in known_types:
        if t in volume:
            return t
    return "unknown"


def _volume_source(volume: Dict) -> str:
    vtype = _volume_type(volume)
    v = volume.get(vtype, {})
    if vtype == "configMap":
        return v.get("name", "")
    if vtype == "secret":
        return v.get("secretName", "")
    if vtype == "persistentVolumeClaim":
        return v.get("claimName", "")
    if vtype == "hostPath":
        return v.get("path", "")
    if vtype == "nfs":
        return "{}:{}".format(v.get("server", ""), v.get("path", ""))
    return str(v)[:120]


def _suggest_wave(kind: str, risk_tier: str, pvcs: List[Dict]) -> int:
    """Heuristically suggest a migration wave number."""
    if pvcs:  # Stateful workloads first
        return 1
    if risk_tier == "high":
        return 1
    if kind == "DaemonSet":
        return 1  # Infra/monitoring daemonsets go early
    if risk_tier == "medium":
        return 2
    return 3


# ---------------------------------------------------------------------------
# Service extractor
# ---------------------------------------------------------------------------

def extract_service(item: Dict) -> Dict:
    meta = item.get("metadata", {})
    spec = item.get("spec", {})
    return {
        "name": meta.get("name"),
        "namespace": meta.get("namespace"),
        "type": spec.get("type", "ClusterIP"),
        "cluster_ip": spec.get("clusterIP"),
        "external_ips": spec.get("externalIPs", []),
        "load_balancer_ip": spec.get("loadBalancerIP"),
        "ingress_ips": [
            i.get("ip", i.get("hostname"))
            for i in item.get("status", {}).get("loadBalancer", {}).get("ingress", [])
        ],
        "ports": [
            {
                "name": p.get("name"),
                "port": p.get("port"),
                "targetPort": p.get("targetPort"),
                "protocol": p.get("protocol", "TCP"),
                "nodePort": p.get("nodePort"),
            }
            for p in spec.get("ports", [])
        ],
        "selector": spec.get("selector", {}),
        "labels": meta.get("labels", {}),
    }


# ---------------------------------------------------------------------------
# PVC extractor — builds name->detail map used by workload extractor
# ---------------------------------------------------------------------------

def extract_pvcs(raw_list: Dict) -> Dict[str, Dict]:
    pvc_map = {}
    for item in raw_list.get("items", []):
        meta = item.get("metadata", {})
        spec = item.get("spec", {})
        status = item.get("status", {})
        name = meta.get("name", "")
        pvc_map[name] = {
            "name": name,
            "namespace": meta.get("namespace"),
            "storage_class": spec.get("storageClassName", ""),
            "access_modes": spec.get("accessModes", []),
            "storage_request": spec.get("resources", {}).get("requests", {}).get("storage", ""),
            "volume_name": spec.get("volumeName", ""),
            "phase": status.get("phase", ""),
        }
    return pvc_map


# ---------------------------------------------------------------------------
# Dependency detection — original method (env var + service selector)
# ---------------------------------------------------------------------------

def detect_dependencies(workloads: List[Dict], services: List[Dict]) -> List[Dict]:
    """
    Build dependency edges between workloads based on:
    1. Environment variable values matching known service names (DNS-style)
    2. Service selectors matching workload labels
    """
    deps = []

    # Map service name -> selector
    svc_selector_map = {s["name"]: s.get("selector", {}) for s in services}

    # Map label set -> workload name (for reverse lookup)
    workload_label_map = []
    for w in workloads:
        workload_label_map.append((w["name"], _get_labels(w)))

    for workload in workloads:
        wns = workload.get("namespace", workload.get("metadata", {}).get("namespace", "unknown"))
        for container in _get_containers(workload):
            for env in container.get("env", []):
                val = env.get("value", "")
                if val in ("REDACTED", "", None):
                    continue
                # Look for env vars that reference another service by name
                for svc_name in svc_selector_map:
                    if svc_name in str(val):
                        deps.append({
                            "source": workload["name"],
                            "source_namespace": wns,
                            "destination": svc_name,
                            "dep_type": "internal_service",
                            "detection_method": "env_var_reference",
                            "env_var": env.get("name"),
                            "port": None,
                            "protocol": None,
                            "confidence": "high",
                            "aks_note": "Internal ClusterIP service — recreate in AKS namespace.",
                        })

    # Service-selector based dependencies
    for svc_name, selector in svc_selector_map.items():
        if not selector:
            continue
        matched_workloads = []
        for wname, labels in workload_label_map:
            if all(labels.get(k) == v for k, v in selector.items()):
                matched_workloads.append(wname)
        for target in matched_workloads:
            ns = next((s["namespace"] for s in services if s["name"] == svc_name), "unknown")
            deps.append({
                "source": f"service/{svc_name}",
                "source_namespace": ns,
                "destination": target,
                "dep_type": "internal_service",
                "detection_method": "service_selector_match",
                "env_var": None,
                "port": None,
                "protocol": None,
                "confidence": "high",
                "aks_note": "Service selector maps to this workload. Verify label parity in AKS manifests.",
            })

    return deps


# ---------------------------------------------------------------------------
# Extended dependency detection — new detection strategies (v1.4.0)
# ---------------------------------------------------------------------------

def detect_external_endpoints(workloads: List[Dict]) -> List[Dict]:
    """
    Scan container env vars for external service references:
    - Full URL values (JDBC, HTTP/S, SMTP, AMQP, Redis, MongoDB)
    - Bare hostname values in endpoint-named env vars
    Returns dependency edges with dep_type="external_endpoint".
    """
    deps = []
    seen: set = set()

    for workload in workloads:
        for container in _get_containers(workload):
            for env in container.get("env", []):
                name = env.get("name", "")
                val = env.get("value", "")
                if val in ("REDACTED", "", None):
                    continue
                val_str = str(val)

                # Full URL patterns
                for match in EXTERNAL_URL_PATTERN.finditer(val_str):
                    url = match.group(1)
                    try:
                        parsed = urlparse(url)
                        host = parsed.hostname or ""
                        port = parsed.port
                        scheme = parsed.scheme.lower()
                    except Exception:
                        host = url
                        port = None
                        scheme = "unknown"

                    if not host:
                        continue
                    key = (workload["name"], host, "url")
                    if key in seen:
                        continue
                    seen.add(key)

                    deps.append({
                        "source": workload["name"],
                        "source_namespace": workload["namespace"],
                        "destination": host,
                        "dep_type": "external_endpoint",
                        "detection_method": "env_var_url",
                        "env_var": name,
                        "port": port,
                        "protocol": _scheme_to_protocol(scheme),
                        "confidence": "high",
                        "aks_note": _external_endpoint_aks_note(host, scheme),
                    })

                # Bare hostname in endpoint-named vars
                if (
                    ENDPOINT_ENV_NAME_PATTERN.match(name)
                    and "." in val_str
                    and " " not in val_str
                    and len(val_str) < 255
                ):
                    key = (workload["name"], val_str, "hostname")
                    if key not in seen:
                        seen.add(key)
                        deps.append({
                            "source": workload["name"],
                            "source_namespace": workload["namespace"],
                            "destination": val_str,
                            "dep_type": "external_endpoint",
                            "detection_method": "env_var_hostname",
                            "env_var": name,
                            "port": None,
                            "protocol": "TCP",
                            "confidence": "medium",
                            "aks_note": _external_endpoint_aks_note(val_str, "tcp"),
                        })

    return deps


def _scheme_to_protocol(scheme: str) -> str:
    mapping = {
        "jdbc": "TCP", "mysql": "TCP", "postgresql": "TCP", "oracle": "TCP",
        "http": "HTTP", "https": "HTTPS",
        "smtp": "SMTP", "smtps": "SMTPS",
        "amqp": "AMQP", "amqps": "AMQP",
        "redis": "TCP", "mongodb": "TCP",
    }
    for prefix, proto in mapping.items():
        if scheme.startswith(prefix):
            return proto
    return "TCP"


def _external_endpoint_aks_note(host: str, scheme: str) -> str:
    host_l = host.lower()
    scheme_l = scheme.lower()
    if "mysql" in scheme_l or "3306" in host_l:
        return "Consider Azure MySQL Flexible Server. Update JDBC URL and ensure private endpoint in AKS VNet."
    if "smtp" in scheme_l or "mail" in host_l or "smtp" in host_l:
        return "On-prem SMTP may not be reachable from AKS. Consider Azure Communication Services or add explicit egress to SMTP host."
    if "registry" in host_l or "harbor" in host_l:
        return "Internal container registry. Push image to ACR; update image reference and imagePullSecrets in Deployment manifest."
    if host_l.endswith(".svc.cluster.local") or host_l.endswith(".svc"):
        return "In-cluster DNS name — will resolve in AKS automatically. Verify service and namespace names match."
    if any(host_l.endswith(d) for d in [".internal", ".local", ".company.com", ".corp"]):
        return "Corporate-internal hostname. Verify reachability from AKS VNet via Private DNS Zone or VPN/ExpressRoute."
    if "redis" in scheme_l or "redis" in host_l:
        return "Consider Azure Cache for Redis. Update connection string and ensure private endpoint in AKS VNet."
    if "mongo" in scheme_l or "mongo" in host_l:
        return "Consider Azure Cosmos DB (Mongo API). Update connection string and ensure private endpoint."
    return "Verify reachability from AKS VNet. Add explicit egress NetworkPolicy rule and ensure DNS resolution."


def detect_configmap_secret_consumers(workloads: List[Dict]) -> List[Dict]:
    """
    Map workloads to the ConfigMaps and Secrets they consume via:
    - Volume mounts (configMap / secret volume types)
    - Env var secretKeyRef / configMapKeyRef references
    Returns dep_type="configmap_consumer" or "secret_consumer" edges.
    """
    deps = []

    for workload in workloads:
        # Volume-based mounts
        for vol in _get_volumes(workload):
            vtype = vol.get("type")
            source = vol.get("source", "")
            if not source:
                continue
            if vtype == "configMap":
                deps.append({
                    "source": workload["name"],
                    "source_namespace": workload.get("namespace", workload.get("metadata", {}).get("namespace", "unknown")),
                    "destination": source,
                    "dep_type": "configmap_consumer",
                    "detection_method": "volume_mount",
                    "env_var": None,
                    "port": None,
                    "protocol": None,
                    "confidence": "high",
                    "aks_note": "Recreate ConfigMap in AKS namespace before deploying workload. Verify data keys and no on-prem-specific values.",
                })
            elif vtype == "secret":
                deps.append({
                    "source": workload["name"],
                    "source_namespace": workload.get("namespace", workload.get("metadata", {}).get("namespace", "unknown")),
                    "destination": source,
                    "dep_type": "secret_consumer",
                    "detection_method": "volume_mount",
                    "env_var": None,
                    "port": None,
                    "protocol": None,
                    "confidence": "high",
                    "aks_note": "Recreate Secret in AKS. Consider Azure Key Vault + CSI Secret Store Driver for rotation and audit.",
                })

        # Env-var secretKeyRef / configMapKeyRef references
        for container in _get_containers(workload):
            for env in container.get("env", []):
                val_from = env.get("valueFrom", {})
                if not isinstance(val_from, dict) or val_from.get("REDACTED"):
                    continue

                skr = val_from.get("secretKeyRef", {})
                if skr.get("name"):
                    deps.append({
                        "source": workload["name"],
                        "source_namespace": workload["namespace"],
                        "destination": skr["name"],
                        "dep_type": "secret_consumer",
                        "detection_method": "env_secretKeyRef",
                        "env_var": env.get("name"),
                        "port": None,
                        "protocol": None,
                        "confidence": "high",
                        "aks_note": "Secret must exist in AKS namespace before pod starts. Consider AKV CSI Driver for lifecycle management.",
                    })

                cmkr = val_from.get("configMapKeyRef", {})
                if cmkr.get("name"):
                    deps.append({
                        "source": workload["name"],
                        "source_namespace": workload["namespace"],
                        "destination": cmkr["name"],
                        "dep_type": "configmap_consumer",
                        "detection_method": "env_configMapKeyRef",
                        "env_var": env.get("name"),
                        "port": None,
                        "protocol": None,
                        "confidence": "high",
                        "aks_note": "ConfigMap must exist in AKS namespace. Verify no on-prem-specific values remain.",
                    })

    return _dedup_deps(deps)


def detect_ingress_chains(
    ingresses: List[Dict],
    services: List[Dict],
    workloads: List[Dict],
) -> List[Dict]:
    """
    Resolve Ingress → Service → Workload chains.
    Produces dep_type="ingress_route" edges (external client → service via ingress) and
    "service_backend" edges (service → workload via pod selector).
    """
    deps = []

    svc_selector_map = {s["name"]: s.get("selector", {}) for s in services}
    workload_label_map = [(w["name"], _get_labels(w)) for w in workloads]

    for ing in ingresses:
        ing_name = ing.get("name", "unknown-ingress")
        ing_ns = ing.get("namespace", "unknown")
        has_tls = bool(ing.get("tls"))

        for rule in ing.get("rules", []):
            host = rule.get("host", "*")
            # Support both pre-normalised (paths list) and raw kubectl format
            path_entries = rule.get("paths", rule.get("http", {}).get("paths", []))
            for path_entry in path_entries:
                backend_svc = (
                    path_entry.get("backend_service")
                    or (path_entry.get("backend", {}) or {}).get("service", {}).get("name")
                )
                if not backend_svc:
                    continue

                backend_port = (
                    path_entry.get("backend_port")
                    or (path_entry.get("backend", {}) or {}).get("service", {}).get("port", {}).get("number")
                )

                deps.append({
                    "source": f"external/{host}",
                    "source_namespace": "external",
                    "destination": backend_svc,
                    "dep_type": "ingress_route",
                    "detection_method": "ingress_rule",
                    "env_var": None,
                    "port": backend_port,
                    "protocol": "HTTPS" if has_tls else "HTTP",
                    "confidence": "high",
                    "aks_note": (
                        f"Ingress '{ing_name}' routes {host} → {backend_svc}. "
                        "On AKS: recreate with AGIC or nginx-ingress-controller. "
                        "Replace TLS cert with cert-manager (Let's Encrypt or AKV)."
                    ),
                })

                # Resolve service selector → workload
                selector = svc_selector_map.get(backend_svc, {})
                for wname, labels in workload_label_map:
                    if selector and all(labels.get(k) == v for k, v in selector.items()):
                        deps.append({
                            "source": backend_svc,
                            "source_namespace": ing_ns,
                            "destination": wname,
                            "dep_type": "service_backend",
                            "detection_method": "ingress_service_selector",
                            "env_var": None,
                            "port": backend_port,
                            "protocol": None,
                            "confidence": "high",
                            "aks_note": "Service backend routes traffic to this workload. Verify label parity in AKS manifests.",
                        })

    return _dedup_deps(deps)


def detect_hpa_targets(hpas: List[Dict]) -> List[Dict]:
    """
    Map HPA resources to their target workloads.
    Returns dep_type="hpa_target" edges.
    """
    deps = []
    for hpa in hpas:
        target_ref = hpa.get("target_ref", {})
        target_name = target_ref.get("name", "")
        target_kind = target_ref.get("kind", "")
        if not target_name:
            continue
        deps.append({
            "source": hpa["name"],
            "source_namespace": hpa.get("namespace", "unknown"),
            "destination": target_name,
            "dep_type": "hpa_target",
            "detection_method": "hpa_scale_target_ref",
            "env_var": None,
            "port": None,
            "protocol": None,
            "confidence": "high",
            "aks_note": (
                f"HPA targets {target_kind}/{target_name} "
                f"(min={hpa.get('min_replicas')}, max={hpa.get('max_replicas')}). "
                "metrics-server is pre-installed on AKS — HPA is compatible. "
                "Validate CPU/memory thresholds after migration; AKS node SKU baselines may differ."
            ),
        })
    return deps


def detect_prometheus_targets(workloads: List[Dict]) -> List[Dict]:
    """
    Detect workloads annotated with prometheus.io/scrape=true and emit
    dep_type="prometheus_scrape" edges representing a monitoring dependency.
    """
    deps = []
    for workload in workloads:
        annotations = _get_annotations(workload)
        if annotations.get("prometheus.io/scrape") != "true":
            continue
        port_str = annotations.get("prometheus.io/port", "")
        path = annotations.get("prometheus.io/path", "/metrics")
        try:
            port_val: Optional[int] = int(port_str) if port_str else None
        except ValueError:
            port_val = None

        deps.append({
            "source": "prometheus",
            "source_namespace": "monitoring",
            "destination": workload["name"],
            "dep_type": "prometheus_scrape",
            "detection_method": "prometheus_annotation",
            "env_var": None,
            "port": port_val,
            "protocol": "HTTP",
            "confidence": "high",
            "aks_note": (
                f"Prometheus scrapes {workload['name']} at "
                f":{port_str}{path}. "
                "On AKS: configure Azure Monitor managed Prometheus or self-hosted "
                "Prometheus with a matching PodMonitor / scrape config. "
                "Ensure monitoring namespace has NetworkPolicy ingress access to this port."
            ),
        })
    return deps


def detect_rbac_chains(
    workloads: List[Dict],
    role_bindings: List[Dict],
    roles: List[Dict],
) -> List[Dict]:
    """
    Build ServiceAccount → RoleBinding → Role dependency chains.
    Returns dep_type="rbac_binding" edges connecting workloads to
    the RBAC roles they exercise via their service accounts.
    """
    deps = []
    role_map = {r["name"]: r for r in roles}

    for rb in role_bindings:
        role_ref = rb.get("role_ref", {})
        role_ref_name = role_ref.get("name", "") if isinstance(role_ref, dict) else str(role_ref)
        rb_name = rb.get("name", "unknown-rb")
        rb_ns = rb.get("namespace", "unknown")

        for subject in rb.get("subjects", []):
            if subject.get("kind") != "ServiceAccount":
                continue
            sa_name = subject.get("name", "")
            sa_ns = subject.get("namespace", rb_ns)

            for workload in workloads:
                if _get_sa(workload) == sa_name and workload.get("namespace", workload.get("metadata", {}).get("namespace")) == sa_ns:
                    role = role_map.get(role_ref_name, {})
                    rules_count = len(role.get("rules", []))
                    deps.append({
                        "source": workload["name"],
                        "source_namespace": sa_ns,
                        "destination": f"role/{role_ref_name}",
                        "dep_type": "rbac_binding",
                        "detection_method": "rolebinding_subject_match",
                        "env_var": None,
                        "port": None,
                        "protocol": None,
                        "confidence": "high",
                        "aks_note": (
                            f"ServiceAccount '{sa_name}' bound to Role '{role_ref_name}' "
                            f"({rules_count} rule(s)) via RoleBinding '{rb_name}'. "
                            "Recreate Role and RoleBinding in AKS namespace. "
                            "Review rules for least-privilege compliance before migration."
                        ),
                    })
    return deps


def _get_containers(workload: Dict) -> List[Dict]:
    """Return the containers list from either crawler-normalized or raw kubectl format."""
    containers = workload.get("containers")
    if containers is not None:
        return containers
    return (
        workload.get("spec", {})
        .get("template", {})
        .get("spec", {})
        .get("containers", [])
    )


def _get_volumes(workload: Dict) -> List[Dict]:
    """Return normalized volumes from either crawler format or raw kubectl format."""
    volumes = workload.get("volumes")
    if volumes:
        return volumes
    raw = (
        workload.get("spec", {})
        .get("template", {})
        .get("spec", {})
        .get("volumes", [])
    )
    return [{"name": v.get("name"), "type": _volume_type(v), "source": _volume_source(v)} for v in raw]


def _get_labels(workload: Dict) -> Dict:
    """Return pod labels from either crawler or raw kubectl format."""
    labels = workload.get("labels")
    if labels is not None:
        return labels
    return workload.get("metadata", {}).get("labels", {})


def _get_annotations(workload: Dict) -> Dict:
    """Return annotations from either crawler or raw kubectl format."""
    ann = workload.get("annotations")
    if ann is not None:
        return ann
    return workload.get("metadata", {}).get("annotations", {})


def _get_sa(workload: Dict) -> str:
    """Return serviceAccountName from either crawler or raw kubectl format."""
    sa = workload.get("service_account")
    if sa is not None:
        return sa
    return (
        workload.get("spec", {})
        .get("template", {})
        .get("spec", {})
        .get("serviceAccountName", "default")
    )


def _dedup_deps(deps: List[Dict]) -> List[Dict]:
    """Deduplicate dependency edges by (source, destination, dep_type, detection_method)."""
    seen: set = set()
    result = []
    for d in deps:
        key = (d.get("source"), d.get("destination"), d.get("dep_type"), d.get("detection_method"))
        if key not in seen:
            seen.add(key)
            result.append(d)
    return result


def detect_all_dependencies(
    workloads: List[Dict],
    services: List[Dict],
    ingresses: List[Dict],
    hpas: List[Dict],
    role_bindings: List[Dict],
    roles: List[Dict],
) -> List[Dict]:
    """
    Run all dependency detection strategies and return a unified,
    deduplicated list of edges. Each edge carries:
    source, source_namespace, destination, dep_type, detection_method,
    env_var, port, protocol, confidence, aks_note.

    Detection strategies (v1.4.0):
      1. env_var_reference     — env var value contains a known service name
      2. service_selector_match — service selector matches workload labels
      3. env_var_url           — env var value contains an external URL (JDBC, HTTP, SMTP…)
      4. env_var_hostname      — endpoint-named env var holds a bare hostname
      5. volume_mount          — configmap/secret volume consumed by workload
      6. env_secretKeyRef      — env var sourced from a Secret key
      7. env_configMapKeyRef   — env var sourced from a ConfigMap key
      8. ingress_rule          — Ingress rule routes external traffic to a service
      9. ingress_service_selector — service backend resolves to a workload
     10. hpa_scale_target_ref  — HPA scaleTargetRef points to a workload
     11. prometheus_annotation — workload has prometheus.io/scrape=true annotation
     12. rolebinding_subject_match — SA bound to role via RoleBinding
    """
    all_deps: List[Dict] = []

    all_deps.extend(detect_dependencies(workloads, services))
    all_deps.extend(detect_external_endpoints(workloads))
    all_deps.extend(detect_configmap_secret_consumers(workloads))
    all_deps.extend(detect_ingress_chains(ingresses, services, workloads))
    all_deps.extend(detect_hpa_targets(hpas))
    all_deps.extend(detect_prometheus_targets(workloads))
    all_deps.extend(detect_rbac_chains(workloads, role_bindings, roles))

    return _dedup_deps(all_deps)


# ---------------------------------------------------------------------------
# Mermaid diagram generator
# ---------------------------------------------------------------------------

def generate_mermaid_diagram(
    workloads: List[Dict],
    services: List[Dict],
    dependencies: List[Dict],
) -> str:
    """
    Generate a Mermaid flowchart of the full dependency graph.
    Nodes are colour-coded by type; edges labelled by protocol/port.
    """
    lines = [
        "```mermaid",
        "flowchart LR",
        "    classDef workload fill:#4a90d9,stroke:#2c6fad,color:#fff",
        "    classDef svc     fill:#5ba85f,stroke:#3d7a41,color:#fff",
        "    classDef ext     fill:#e8a838,stroke:#b07828,color:#fff",
        "    classDef config  fill:#9b59b6,stroke:#7d3c98,color:#fff",
        "    classDef monitor fill:#e74c3c,stroke:#c0392b,color:#fff",
        "    classDef rbac    fill:#95a5a6,stroke:#717d7e,color:#fff",
    ]

    def _nid(label: str) -> str:
        """Sanitise a label to a valid Mermaid node ID."""
        return re.sub(r"[^a-zA-Z0-9_]", "_", label)

    workload_ids: set = set()
    service_ids: set = set()
    ext_ids: set = set()
    config_ids: set = set()
    monitor_ids: set = set()
    rbac_ids: set = set()
    declared: set = set()

    def _declare(nid: str, label: str, shape: str) -> None:
        if nid in declared:
            return
        declared.add(nid)
        lines.append(f"    {nid}{shape}")

    # Declare workload nodes
    for w in workloads:
        nid = _nid(w["name"])
        workload_ids.add(nid)
        _declare(nid, w["name"], f'["{w["name"]}\\n{w.get("kind","Deployment")}"]')

    # Declare service nodes
    for s in services:
        nid = _nid("svc_" + s["name"])
        service_ids.add(nid)
        _declare(nid, s["name"], f'("{s["name"]}\\n{s.get("type","ClusterIP")}")')

    added_edges: set = set()

    for dep in dependencies:
        src_raw = dep.get("source", "")
        dst_raw = dep.get("destination", "")
        dep_type = dep.get("dep_type", "internal_service")

        src = _nid(src_raw.replace("service/", "svc_").replace("external/", "ext_"))
        dst = _nid(dst_raw.replace("service/", "svc_").replace("role/", "role_"))

        edge_key = (src, dst, dep_type)
        if edge_key in added_edges:
            continue
        added_edges.add(edge_key)

        # Declare unknown nodes
        all_known = workload_ids | service_ids | ext_ids | config_ids | monitor_ids | rbac_ids
        if src not in all_known:
            if dep_type == "prometheus_scrape" or src_raw == "prometheus":
                _declare(src, src_raw, '(("Prometheus"))')
                monitor_ids.add(src)
            elif src_raw.startswith("external/"):
                _declare(src, src_raw, f'[/"Internet: {src_raw[9:40]}"/]')
                ext_ids.add(src)
            elif dep_type == "external_endpoint":
                _declare(src, src_raw, f'["{src_raw[:40]}"]')
            else:
                _declare(src, src_raw, f'["{src_raw[:40]}"]')

        if dst not in (workload_ids | service_ids | ext_ids | config_ids | monitor_ids | rbac_ids):
            if dep_type == "configmap_consumer":
                _declare(dst, dst_raw, f'[("{dst_raw[:30]}\\nConfigMap")]')
                config_ids.add(dst)
            elif dep_type == "secret_consumer":
                _declare(dst, dst_raw, f'[("{dst_raw[:30]}\\nSecret")]')
                config_ids.add(dst)
            elif dep_type == "rbac_binding":
                _declare(dst, dst_raw, f'[("{dst_raw[:30]}\\nRole")]')
                rbac_ids.add(dst)
            elif dep_type == "external_endpoint":
                _declare(dst, dst_raw, f'[/"ext:{dst_raw[:35]}"/]')
                ext_ids.add(dst)
            else:
                _declare(dst, dst_raw, f'["{dst_raw[:40]}"]')

        # Edge label
        parts = []
        if dep.get("port"):
            parts.append(f":{dep['port']}")
        if dep.get("protocol"):
            parts.append(dep["protocol"])
        edge_label = " ".join(parts) if parts else dep_type.replace("_", " ")

        # Arrow style by dep_type
        if dep_type in ("configmap_consumer", "secret_consumer"):
            lines.append(f'    {src} -.->|"{edge_label}"| {dst}')
        elif dep_type == "rbac_binding":
            lines.append(f'    {src} -..->|"RBAC"| {dst}')
        elif dep_type == "hpa_target":
            lines.append(f'    {src} -->|"scales"| {dst}')
        elif dep_type == "prometheus_scrape":
            lines.append(f'    {src} -->|"scrape {edge_label}"| {dst}')
        else:
            lines.append(f'    {src} -->|"{edge_label}"| {dst}')

    # Apply class styles
    if workload_ids:
        lines.append(f'    class {",".join(sorted(workload_ids))} workload')
    if service_ids:
        lines.append(f'    class {",".join(sorted(service_ids))} svc')
    if ext_ids:
        lines.append(f'    class {",".join(sorted(ext_ids))} ext')
    if config_ids:
        lines.append(f'    class {",".join(sorted(config_ids))} config')
    if monitor_ids:
        lines.append(f'    class {",".join(sorted(monitor_ids))} monitor')
    if rbac_ids:
        lines.append(f'    class {",".join(sorted(rbac_ids))} rbac')

    lines.append("```")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Network flows CSV writer (auto-generated from detected dependencies)
# ---------------------------------------------------------------------------

def write_network_flows_csv(dependencies: List[Dict], output_path: Path, log: logging.Logger):
    """
    Write network_flows.csv from the detected dependency edges.
    Mirrors the format of a manually-produced network flow matrix but
    generated automatically from crawler detection results.
    """
    fieldnames = [
        "source_namespace", "source_workload", "destination",
        "destination_port", "protocol", "direction",
        "dep_type", "detection_method", "confidence", "aks_note",
    ]
    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for dep in dependencies:
            src = dep.get("source", "")
            direction = "ingress" if (src.startswith("external/") or src == "prometheus") else "egress"
            writer.writerow({
                "source_namespace": dep.get("source_namespace", ""),
                "source_workload": src,
                "destination": dep.get("destination", ""),
                "destination_port": dep.get("port", ""),
                "protocol": dep.get("protocol", ""),
                "direction": direction,
                "dep_type": dep.get("dep_type", ""),
                "detection_method": dep.get("detection_method", ""),
                "confidence": dep.get("confidence", ""),
                "aks_note": dep.get("aks_note", ""),
            })
    log.info("Network flows CSV written: %s (%d rows)", output_path, len(dependencies))


# ---------------------------------------------------------------------------
# Dependency output helper (shared by crawl and analyse_from_json)
# ---------------------------------------------------------------------------

def _write_dep_outputs(
    dependencies: List[Dict],
    workloads: List[Dict],
    services: List[Dict],
    output_dir: Path,
    log: logging.Logger,
) -> None:
    """Write dependency_summary.json, network_flows.csv, and dependency_graph.mmd."""
    by_type: Dict[str, int] = {}
    for d in dependencies:
        key = d.get("dep_type", "unknown")
        by_type[key] = by_type.get(key, 0) + 1

    dep_path = output_dir / "dependency_summary.json"
    with open(dep_path, "w", encoding="utf-8") as f:
        json.dump(
            {"dependencies": dependencies, "total": len(dependencies), "by_type": by_type},
            f, indent=2,
        )
    log.info("Dependency summary written: %s", dep_path)

    flows_path = output_dir / "network_flows.csv"
    write_network_flows_csv(dependencies, flows_path, log)

    mmd_path = output_dir / "dependency_graph.mmd"
    mermaid_text = generate_mermaid_diagram(workloads, services, dependencies)
    with open(mmd_path, "w", encoding="utf-8") as f:
        f.write(mermaid_text)
    log.info("Mermaid diagram written: %s", mmd_path)


def _log_dep_summary(dependencies: List[Dict], log: logging.Logger) -> None:
    by_type: Dict[str, int] = {}
    for d in dependencies:
        key = d.get("dep_type", "unknown")
        by_type[key] = by_type.get(key, 0) + 1
    log.info("  Dependency breakdown by type:")
    for dtype, count in sorted(by_type.items()):
        log.info("    %-35s  %d edge(s)", dtype, count)


# ---------------------------------------------------------------------------
# Offline analysis from existing inventory JSON
# ---------------------------------------------------------------------------

def analyse_from_json(json_path: Path, output_dir: Path, log: logging.Logger) -> int:
    """
    Load an existing workload_inventory.json and re-run the full dependency
    analysis without needing cluster access.

    Useful for:
    - Offline / air-gapped post-processing
    - Re-analysing saved inventories after adding new detection rules
    - Generating Mermaid diagrams from historical snapshots
    """
    log.info("Offline analysis mode — loading: %s", json_path)
    if not json_path.exists():
        log.error("Inventory file not found: %s", json_path)
        return 1

    with open(json_path, encoding="utf-8") as f:
        inventory = json.load(f)

    # Support both the crawler's own output format and the richer static format
    workloads = (
        inventory.get("workloads")
        or inventory.get("deployments", [])
        + inventory.get("statefulsets", [])
        + inventory.get("daemonsets", [])
    )
    services = inventory.get("services", [])
    ingresses = inventory.get("ingress", [])
    hpas = inventory.get("horizontal_pod_autoscalers", [])
    role_bindings = inventory.get("role_bindings", [])
    roles = inventory.get("roles", [])

    if not workloads:
        log.error("No workloads found in %s. Is this a valid crawler inventory?", json_path)
        return 1

    log.info(
        "Loaded %d workloads, %d services, %d ingresses from %s",
        len(workloads), len(services), len(ingresses), json_path,
    )

    output_dir.mkdir(parents=True, exist_ok=True)

    log.info("Running extended dependency detection (v%s)...", CRAWLER_VERSION)
    dependencies = detect_all_dependencies(
        workloads, services, ingresses, hpas, role_bindings, roles
    )
    methods_used = len({d["detection_method"] for d in dependencies})
    log.info(
        "  Detected %d dependency edges via %d detection method(s)",
        len(dependencies), methods_used,
    )
    _log_dep_summary(dependencies, log)

    # Update inventory with enriched dependencies and write back
    inventory["dependencies"] = dependencies
    inventory.setdefault("metadata", {})
    inventory["metadata"]["dependency_reanalysis_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    inventory["metadata"]["crawler_version"] = CRAWLER_VERSION

    json_out = output_dir / "workload_inventory.json"
    with open(json_out, "w", encoding="utf-8") as f:
        json.dump(inventory, f, indent=2, default=str)
    log.info("Updated inventory written: %s", json_out)

    _write_dep_outputs(dependencies, workloads, services, output_dir, log)
    return 0


# ---------------------------------------------------------------------------
# CSV writer
# ---------------------------------------------------------------------------

def write_csv(workloads: List[Dict], output_path: Path, log: logging.Logger):
    """Write workload_inventory.csv from the list of normalised workload records."""
    fieldnames = [
        "namespace", "workload_name", "workload_type", "image", "image_tag",
        "replicas", "cpu_request", "cpu_limit", "mem_request", "mem_limit",
        "exposed_ports", "pvc_count", "secret_count", "migration_wave",
        "risk_tier", "replatform_type", "complexity_flags", "notes",
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()

        for w in workloads:
            containers = w.get("containers", [])
            primary = containers[0] if containers else {}

            # Aggregate all ports across all containers
            all_ports = []
            secret_count = 0
            for c in containers:
                for p in c.get("ports", []):
                    all_ports.append("{}/{}".format(p.get("containerPort"), p.get("protocol", "TCP")))
            for vol in w.get("volumes", []):
                if vol.get("type") == "secret":
                    secret_count += 1

            resources = primary.get("resources", {})
            requests = resources.get("requests", {})
            limits = resources.get("limits", {})

            migration = w.get("migration", {})
            flags = w.get("complexity_flags", [])

            row = {
                "namespace": w.get("namespace", ""),
                "workload_name": w.get("name", ""),
                "workload_type": w.get("kind", ""),
                "image": primary.get("image", ""),
                "image_tag": primary.get("image_tag", ""),
                "replicas": w.get("replicas", ""),
                "cpu_request": requests.get("cpu", ""),
                "cpu_limit": limits.get("cpu", ""),
                "mem_request": requests.get("memory", ""),
                "mem_limit": limits.get("memory", ""),
                "exposed_ports": "|".join(all_ports) if all_ports else "",
                "pvc_count": len(w.get("pvcs", [])),
                "secret_count": secret_count,
                "migration_wave": migration.get("migration_wave", ""),
                "risk_tier": migration.get("risk_tier", ""),
                "replatform_type": migration.get("replatform_type", ""),
                "complexity_flags": "|".join(flags),
                "notes": "; ".join(migration.get("flagged_issues", []))[:300],
            }
            writer.writerow(row)

    log.info("CSV written: %s (%d rows)", output_path, len(workloads))


# ---------------------------------------------------------------------------
# Summary printer
# ---------------------------------------------------------------------------

def print_summary(inventory: Dict, log: logging.Logger):
    """Print a human-readable summary to stderr after crawl completion."""
    workloads = inventory.get("workloads", [])
    total = len(workloads)
    risk_counts = {"high": 0, "medium": 0, "low": 0}
    flag_counts: Dict[str, int] = {}

    for w in workloads:
        rt = w.get("migration", {}).get("risk_tier", "low")
        risk_counts[rt] = risk_counts.get(rt, 0) + 1
        for f in w.get("complexity_flags", []):
            flag_counts[f] = flag_counts.get(f, 0) + 1

    log.info("=" * 60)
    log.info("CRAWL COMPLETE — %s", inventory.get("metadata", {}).get("cluster", "unknown"))
    log.info("  Namespace(s) : %s", inventory.get("metadata", {}).get("namespaces_crawled", []))
    log.info("  Workloads    : %d total", total)
    log.info("  Risk HIGH    : %d", risk_counts["high"])
    log.info("  Risk MEDIUM  : %d", risk_counts["medium"])
    log.info("  Risk LOW     : %d", risk_counts["low"])
    if flag_counts:
        log.info("  Top flags    :")
        for flag, count in sorted(flag_counts.items(), key=lambda x: -x[1])[:5]:
            log.info("    %-35s  %d workload(s)", flag, count)
    log.info("=" * 60)


# ---------------------------------------------------------------------------
# Main crawl orchestration
# ---------------------------------------------------------------------------

def crawl(
    namespace: Optional[str],
    context: Optional[str],
    output_dir: Path,
    dry_run: bool,
    log: logging.Logger,
) -> int:
    """
    Main crawl entry point. Returns 0 on success, non-zero on failure.
    """
    log.info("k8s-inventory-crawler v%s starting", CRAWLER_VERSION)
    log.info("Context  : %s", context or get_current_context(log))
    log.info("Namespace: %s", namespace or "ALL")
    log.info("Output   : %s", output_dir)

    if dry_run:
        log.info("DRY RUN — connectivity check only")
        version = get_server_version(context, log)
        log.info("Server version: %s", version)
        if version == "unknown":
            log.error("Could not reach cluster. Check kubectl context and credentials.")
            return 1
        log.info("Cluster reachable. Dry run complete.")
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)

    # Determine namespaces to crawl
    if namespace:
        namespaces = [namespace]
    else:
        ns_raw = run_kubectl(["get", "namespaces"], context, None, log)
        if ns_raw is None:
            log.error("Cannot list namespaces. Check RBAC permissions.")
            return 1
        namespaces = [item["metadata"]["name"] for item in ns_raw.get("items", [])]
        log.info("Discovered %d namespaces", len(namespaces))

    server_version = get_server_version(context, log)

    all_workloads: List[Dict] = []
    all_services: List[Dict] = []
    all_configmaps: List[Dict] = []
    all_secrets_meta: List[Dict] = []
    all_pvcs: Dict[str, Dict] = {}
    all_ingress: List[Dict] = []
    all_network_policies: List[Dict] = []
    all_hpas: List[Dict] = []
    all_service_accounts: List[Dict] = []
    all_roles: List[Dict] = []
    all_role_bindings: List[Dict] = []

    for ns in namespaces:
        log.info("Crawling namespace: %s", ns)

        # --- PVCs first (needed for workload enrichment) ---
        pvc_raw = run_kubectl(["get", "persistentvolumeclaims"], context, ns, log)
        if pvc_raw:
            ns_pvc_map = extract_pvcs(pvc_raw)
            all_pvcs.update(ns_pvc_map)
            log.debug("  PVCs: %d", len(ns_pvc_map))
        else:
            ns_pvc_map = {}

        # --- Deployments ---
        dep_raw = run_kubectl(["get", "deployments"], context, ns, log)
        if dep_raw:
            for item in dep_raw.get("items", []):
                all_workloads.append(extract_workload(item, "Deployment", ns_pvc_map, log))
            log.debug("  Deployments: %d", len(dep_raw.get("items", [])))

        # --- StatefulSets ---
        ss_raw = run_kubectl(["get", "statefulsets"], context, ns, log)
        if ss_raw:
            for item in ss_raw.get("items", []):
                all_workloads.append(extract_workload(item, "StatefulSet", ns_pvc_map, log))
            log.debug("  StatefulSets: %d", len(ss_raw.get("items", [])))

        # --- DaemonSets ---
        ds_raw = run_kubectl(["get", "daemonsets"], context, ns, log)
        if ds_raw:
            for item in ds_raw.get("items", []):
                all_workloads.append(extract_workload(item, "DaemonSet", ns_pvc_map, log))
            log.debug("  DaemonSets: %d", len(ds_raw.get("items", [])))

        # --- Services ---
        svc_raw = run_kubectl(["get", "services"], context, ns, log)
        if svc_raw:
            for item in svc_raw.get("items", []):
                all_services.append(extract_service(item))
            log.debug("  Services: %d", len(svc_raw.get("items", [])))

        # --- Ingress ---
        ing_raw = run_kubectl(["get", "ingresses"], context, ns, log)
        if ing_raw:
            for item in ing_raw.get("items", []):
                meta = item.get("metadata", {})
                spec = item.get("spec", {})
                all_ingress.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "ingress_class": spec.get("ingressClassName") or meta.get("annotations", {}).get("kubernetes.io/ingress.class"),
                    "rules": spec.get("rules", []),
                    "tls": spec.get("tls", []),
                    "annotations": redact_annotations(meta.get("annotations", {})),
                })

        # --- ConfigMaps ---
        cm_raw = run_kubectl(["get", "configmaps"], context, ns, log)
        if cm_raw:
            for item in cm_raw.get("items", []):
                meta = item.get("metadata", {})
                data = item.get("data", {})
                all_configmaps.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "data_keys": list(data.keys()),
                    "size_bytes": sum(len(str(v)) for v in data.values()),
                })

        # --- Secrets (metadata + type only, no values) ---
        sec_raw = run_kubectl(["get", "secrets"], context, ns, log)
        if sec_raw:
            for item in sec_raw.get("items", []):
                meta = item.get("metadata", {})
                all_secrets_meta.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "type": item.get("type"),
                    "keys": list(item.get("data", {}).keys()),
                    "values": "REDACTED",
                    "annotations": redact_annotations(meta.get("annotations", {})),
                })

        # --- NetworkPolicies ---
        np_raw = run_kubectl(["get", "networkpolicies"], context, ns, log)
        if np_raw:
            for item in np_raw.get("items", []):
                meta = item.get("metadata", {})
                spec = item.get("spec", {})
                all_network_policies.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "pod_selector": spec.get("podSelector", {}),
                    "policy_types": spec.get("policyTypes", []),
                    "ingress_rules_count": len(spec.get("ingress", [])),
                    "egress_rules_count": len(spec.get("egress", [])),
                })

        # --- HPAs ---
        hpa_raw = run_kubectl(["get", "horizontalpodautoscalers"], context, ns, log)
        if hpa_raw:
            for item in hpa_raw.get("items", []):
                meta = item.get("metadata", {})
                spec = item.get("spec", {})
                status = item.get("status", {})
                all_hpas.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "target_ref": spec.get("scaleTargetRef", {}),
                    "min_replicas": spec.get("minReplicas"),
                    "max_replicas": spec.get("maxReplicas"),
                    "metrics": spec.get("metrics", []),
                    "current_replicas": status.get("currentReplicas"),
                    "desired_replicas": status.get("desiredReplicas"),
                })

        # --- ServiceAccounts ---
        sa_raw = run_kubectl(["get", "serviceaccounts"], context, ns, log)
        if sa_raw:
            for item in sa_raw.get("items", []):
                meta = item.get("metadata", {})
                all_service_accounts.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "image_pull_secrets": [s.get("name") for s in item.get("imagePullSecrets", [])],
                })

        # --- Roles ---
        role_raw = run_kubectl(["get", "roles"], context, ns, log)
        if role_raw:
            for item in role_raw.get("items", []):
                meta = item.get("metadata", {})
                all_roles.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "rules_count": len(item.get("rules", [])),
                    "rules": item.get("rules", []),
                })

        # --- RoleBindings ---
        rb_raw = run_kubectl(["get", "rolebindings"], context, ns, log)
        if rb_raw:
            for item in rb_raw.get("items", []):
                meta = item.get("metadata", {})
                all_role_bindings.append({
                    "name": meta.get("name"),
                    "namespace": meta.get("namespace"),
                    "role_ref": item.get("roleRef", {}),
                    "subjects": item.get("subjects", []),
                })

    # Extended dependency detection
    log.info("Running extended dependency detection (v%s)...", CRAWLER_VERSION)
    dependencies = detect_all_dependencies(
        all_workloads, all_services, all_ingress,
        all_hpas, all_role_bindings, all_roles,
    )
    log.info("  Detected %d dependency edges", len(dependencies))
    _log_dep_summary(dependencies, log)

    # Assemble final inventory document
    inventory = {
        "metadata": {
            "crawler_version": CRAWLER_VERSION,
            "crawled_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "kubectl_context": context or get_current_context(log),
            "k8s_server_version": server_version,
            "namespaces_crawled": namespaces,
        },
        "summary": {
            "total_workloads": len(all_workloads),
            "total_services": len(all_services),
            "total_configmaps": len(all_configmaps),
            "total_secrets": len(all_secrets_meta),
            "total_pvcs": len(all_pvcs),
            "total_ingress": len(all_ingress),
            "total_network_policies": len(all_network_policies),
            "total_hpas": len(all_hpas),
            "total_dependencies": len(dependencies),
            "risk_distribution": _count_risk(all_workloads),
            "replatform_distribution": _count_replatform(all_workloads),
            "migration_waves": _build_wave_map(all_workloads),
            "complexity_flag_distribution": _count_flags(all_workloads),
        },
        "workloads": all_workloads,
        "services": all_services,
        "configmaps": all_configmaps,
        "secrets": all_secrets_meta,
        "pvcs": list(all_pvcs.values()),
        "ingress": all_ingress,
        "network_policies": all_network_policies,
        "horizontal_pod_autoscalers": all_hpas,
        "service_accounts": all_service_accounts,
        "roles": all_roles,
        "role_bindings": all_role_bindings,
        "dependencies": dependencies,
    }

    # Write JSON
    json_path = output_dir / "workload_inventory.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(inventory, f, indent=2, default=str)
    log.info("JSON written: %s", json_path)

    # Write workload CSV
    csv_path = output_dir / "workload_inventory.csv"
    write_csv(all_workloads, csv_path, log)

    # Write dependency outputs (summary JSON + network_flows.csv + Mermaid diagram)
    _write_dep_outputs(dependencies, all_workloads, all_services, output_dir, log)

    # Write migration flags JSON
    flags_path = output_dir / "migration_flags.json"
    flags_report = [
        {
            "namespace": w["namespace"],
            "workload": w["name"],
            "kind": w["kind"],
            "risk_tier": w["migration"]["risk_tier"],
            "flags": w["complexity_flags"],
            "blockers": w["migration"]["blockers"],
        }
        for w in all_workloads
        if w.get("complexity_flags")
    ]
    with open(flags_path, "w", encoding="utf-8") as f:
        json.dump(flags_report, f, indent=2)
    log.info("Migration flags written: %s", flags_path)

    print_summary(inventory, log)
    return 0


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------

def _count_risk(workloads: List[Dict]) -> Dict[str, int]:
    counts: Dict[str, int] = {"high": 0, "medium": 0, "low": 0}
    for w in workloads:
        rt = w.get("migration", {}).get("risk_tier", "low")
        counts[rt] = counts.get(rt, 0) + 1
    return counts


def _count_replatform(workloads: List[Dict]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for w in workloads:
        rt = w.get("migration", {}).get("replatform_type", "lift-and-shift")
        counts[rt] = counts.get(rt, 0) + 1
    return counts


def _build_wave_map(workloads: List[Dict]) -> Dict[str, List[str]]:
    wave_map: Dict[str, List[str]] = {}
    for w in workloads:
        wave = str(w.get("migration", {}).get("migration_wave", 3))
        key = f"wave_{wave}"
        wave_map.setdefault(key, []).append(w["name"])
    return wave_map


def _count_flags(workloads: List[Dict]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for w in workloads:
        for f in w.get("complexity_flags", []):
            counts[f] = counts.get(f, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: -x[1]))


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Kubernetes workload inventory crawler for migration assessment",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "-n", "--namespace",
        help="Namespace to crawl. If omitted, all namespaces are crawled.",
        default=None,
    )
    parser.add_argument(
        "--context",
        help="kubectl context to use. Defaults to current context.",
        default=None,
    )
    parser.add_argument(
        "--output-dir",
        help="Directory to write output files (default: ./discovery-output)",
        default="./discovery-output",
        type=Path,
    )
    parser.add_argument(
        "--from-json",
        help=(
            "Path to an existing workload_inventory.json. "
            "Re-runs dependency analysis offline without cluster access. "
            "Useful after adding new detection rules or for air-gapped environments."
        ),
        default=None,
        type=Path,
        metavar="INVENTORY_JSON",
    )
    parser.add_argument(
        "--dry-run",
        help="Only test cluster connectivity, do not crawl or write files.",
        action="store_true",
        default=False,
    )
    parser.add_argument(
        "--log-level",
        help="Logging verbosity (default: INFO)",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()
    log = setup_logging(args.log_level)

    if args.from_json:
        return analyse_from_json(
            json_path=args.from_json,
            output_dir=Path(args.output_dir),
            log=log,
        )

    return crawl(
        namespace=args.namespace,
        context=args.context,
        output_dir=Path(args.output_dir),
        dry_run=args.dry_run,
        log=log,
    )


if __name__ == "__main__":
    sys.exit(main())
