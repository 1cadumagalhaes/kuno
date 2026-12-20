"""Self-contained real-terminal tests for Wave 2 (v0.5) TUI features."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest
from typing_extensions import override

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

pytestmark = pytest.mark.terminal

JsonObject = dict[str, Any]

REPO_ROOT = Path(__file__).resolve().parent.parent
NAMESPACE = "storefront"
OTHER_NAMESPACE = "payments"
CONTEXT_NAME = "demo-cluster"
TERMINAL_SIZE = "118x36"

CORE_API = "/api/v1"
APPS_API = "/apis/apps/v1"
BATCH_API = "/apis/batch/v1"
NETWORKING_API = "/apis/networking.k8s.io/v1"
AUTOSCALING_API = "/apis/autoscaling/v2"
STORAGE_API = "/apis/storage.k8s.io/v1"
DISCOVERY_API = "/apis/discovery.k8s.io/v1"
POLICY_API = "/apis/policy/v1"
RBAC_API = "/apis/rbac.authorization.k8s.io/v1"
METRICS_API = "/apis/metrics.k8s.io/v1beta1"

NAMESPACES_PATH = f"{CORE_API}/namespaces"
PODS_ALL_PATH = f"{CORE_API}/pods"
PODS_NS_PATH = f"{CORE_API}/namespaces/{NAMESPACE}/pods"
FLUENTD_LOG_PATH = f"{PODS_NS_PATH}/fluentd-ds-1/log"
JOBS_PATH = f"{BATCH_API}/namespaces/{NAMESPACE}/jobs"
CRONJOBS_PATH = f"{BATCH_API}/namespaces/{NAMESPACE}/cronjobs"
NODE_METRICS_PATH = f"{METRICS_API}/nodes"
POD_METRICS_NS_PATH = f"{METRICS_API}/namespaces/{NAMESPACE}/pods"


def _iso_ago(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _status_404(message: str) -> JsonObject:
    return {
        "kind": "Status",
        "apiVersion": "v1",
        "status": "Failure",
        "message": message,
        "reason": "NotFound",
        "code": 404,
    }


def _meta(
    name: str,
    *,
    namespace: str | None = NAMESPACE,
    minutes_ago: int = 15,
    labels: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    uid: str | None = None,
    owners: list[JsonObject] | None = None,
) -> JsonObject:
    metadata: JsonObject = {
        "name": name,
        "uid": f"uid-{name}" if uid is None else uid,
        "creationTimestamp": _iso_ago(minutes_ago),
    }
    if namespace is not None:
        metadata["namespace"] = namespace
    if labels is not None:
        metadata["labels"] = dict(labels)
    if annotations is not None:
        metadata["annotations"] = dict(annotations)
    if owners is not None:
        metadata["ownerReferences"] = owners
    return metadata


def _owner(kind: str, name: str, *, uid: str | None = None) -> JsonObject:
    owner: JsonObject = {
        "apiVersion": "batch/v1" if kind == "CronJob" else "apps/v1",
        "kind": kind,
        "name": name,
        "controller": True,
    }
    if uid is not None:
        owner["uid"] = uid
    return owner


def _pod(
    name: str,
    *,
    namespace: str = NAMESPACE,
    container: str,
    labels: dict[str, str],
    node: str = "node-1",
    owners: list[JsonObject] | None = None,
    pod_ip: str = "10.244.0.10",
    minutes_ago: int = 25,
) -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": _meta(
            name,
            namespace=namespace,
            minutes_ago=minutes_ago,
            labels=labels,
            owners=owners,
        ),
        "spec": {
            "nodeName": node,
            "containers": [{"name": container, "image": "app:latest"}],
        },
        "status": {
            "phase": "Running",
            "podIP": pod_ip,
            "containerStatuses": [{"name": container, "ready": True, "restartCount": 0}],
        },
    }


def _deployment() -> JsonObject:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": _meta("storefront-web", minutes_ago=90),
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "storefront"}},
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "web",
                            "image": "nginx:1.27",
                            "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}},
                        }
                    ]
                }
            },
        },
        "status": {"readyReplicas": 1, "updatedReplicas": 1, "availableReplicas": 1},
    }


def _service(name: str, selector: dict[str, str]) -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _meta(name, minutes_ago=60),
        "spec": {
            "type": "ClusterIP",
            "clusterIP": "10.96.0.10",
            "selector": selector,
            "ports": [{"port": 80, "targetPort": 8080, "protocol": "TCP"}],
        },
    }


def _job(name: str, *, running: bool, owners: list[JsonObject] | None = None) -> JsonObject:
    container = "migrate" if running else "backup"
    status: JsonObject = (
        {"active": 1, "startTime": _iso_ago(4)}
        if running
        else {
            "succeeded": 1,
            "startTime": _iso_ago(180),
            "completionTime": _iso_ago(175),
            "conditions": [{"type": "Complete", "status": "True"}],
        }
    )
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": _meta(name, minutes_ago=4 if running else 190, owners=owners),
        "spec": {
            "completions": 1,
            "selector": {"matchLabels": {"job-name": name}},
            "template": {"spec": {"containers": [{"name": container, "image": "alpine:3.20"}]}},
        },
        "status": status,
    }


def _cronjob() -> JsonObject:
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": _meta("nightly-backup", minutes_ago=240, uid="uid-cj-nightly"),
        "spec": {
            "schedule": "0 2 * * *",
            "suspend": False,
            "jobTemplate": {
                "metadata": {"labels": {"cron": "nightly-backup"}},
                "spec": {
                    "template": {
                        "spec": {"containers": [{"name": "backup", "image": "alpine:3.20"}]}
                    }
                },
            },
        },
        "status": {"lastScheduleTime": _iso_ago(120), "active": []},
    }


def _daemonset() -> JsonObject:
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": _meta("fluentd", minutes_ago=200),
        "spec": {
            "selector": {"matchLabels": {"app": "fluentd"}},
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "fluentd",
                            "image": "fluentd:v1",
                            "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}},
                        }
                    ]
                }
            },
        },
        "status": {
            "desiredNumberScheduled": 2,
            "currentNumberScheduled": 2,
            "numberReady": 2,
            "updatedNumberScheduled": 2,
            "numberAvailable": 2,
        },
    }


def _replicaset() -> JsonObject:
    return {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "metadata": _meta(
            "storefront-web-7d9f",
            minutes_ago=90,
            owners=[_owner("Deployment", "storefront-web")],
        ),
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "storefront"}},
            "template": {"spec": {"containers": [{"name": "web", "image": "nginx:1.27"}]}},
        },
        "status": {"replicas": 1, "readyReplicas": 1},
    }


def _node(
    name: str,
    *,
    labels: dict[str, str],
    taints: list[JsonObject],
    ip: str,
) -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": _meta(
            name,
            namespace=None,
            minutes_ago=1440,
            labels={"kubernetes.io/os": "linux", **labels},
        ),
        "spec": {"taints": taints},
        "status": {
            "conditions": [{"type": "Ready", "status": "True"}],
            "allocatable": {"cpu": "4", "memory": "16Gi"},
            "capacity": {"cpu": "8", "memory": "32Gi"},
            "addresses": [{"type": "InternalIP", "address": ip}],
            "nodeInfo": {
                "kubeletVersion": "v1.31.2",
                "osImage": "Ubuntu 24.04",
                "containerRuntimeVersion": "containerd://2.0.0",
            },
        },
    }


def _ingress() -> JsonObject:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "Ingress",
        "metadata": _meta("public-ingress", minutes_ago=75),
        "spec": {
            "ingressClassName": "nginx",
            "tls": [{"hosts": ["shop.example.com"], "secretName": "shop-tls"}],
            "rules": [
                {
                    "host": "shop.example.com",
                    "http": {
                        "paths": [
                            {
                                "path": "/",
                                "pathType": "Prefix",
                                "backend": {
                                    "service": {"name": "storefront-svc", "port": {"number": 80}}
                                },
                            }
                        ]
                    },
                }
            ],
        },
        "status": {"loadBalancer": {"ingress": [{"ip": "203.0.113.10"}]}},
    }


def _hpa() -> JsonObject:
    return {
        "apiVersion": "autoscaling/v2",
        "kind": "HorizontalPodAutoscaler",
        "metadata": _meta("storefront-hpa", minutes_ago=50),
        "spec": {
            "scaleTargetRef": {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "name": "storefront-web",
            },
            "minReplicas": 2,
            "maxReplicas": 10,
            "metrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "cpu",
                        "target": {"type": "Utilization", "averageUtilization": 80},
                    },
                }
            ],
        },
        "status": {
            "currentReplicas": 3,
            "desiredReplicas": 3,
            "currentMetrics": [
                {
                    "type": "Resource",
                    "resource": {"name": "cpu", "current": {"averageUtilization": 45}},
                }
            ],
        },
    }


def _pv() -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": _meta("pv-data-01", namespace=None, minutes_ago=300),
        "spec": {
            "capacity": {"storage": "10Gi"},
            "accessModes": ["ReadWriteOnce"],
            "persistentVolumeReclaimPolicy": "Retain",
            "storageClassName": "fast-ssd",
            "claimRef": {"namespace": NAMESPACE, "name": "data-0"},
        },
        "status": {"phase": "Bound"},
    }


def _storageclass() -> JsonObject:
    return {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "StorageClass",
        "metadata": _meta(
            "fast-ssd",
            namespace=None,
            minutes_ago=500,
            annotations={"storageclass.kubernetes.io/is-default-class": "true"},
        ),
        "provisioner": "ebs.csi.aws.com",
        "reclaimPolicy": "Delete",
        "volumeBindingMode": "WaitForFirstConsumer",
        "allowVolumeExpansion": True,
    }


def _endpointslice() -> JsonObject:
    return {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": _meta(
            "storefront-svc-abc",
            minutes_ago=40,
            labels={"kubernetes.io/service-name": "storefront-svc"},
        ),
        "addressType": "IPv4",
        "ports": [{"name": "http", "port": 80, "protocol": "TCP"}],
        "endpoints": [
            {"addresses": ["10.244.0.10"], "conditions": {"ready": True}},
            {"addresses": ["10.244.0.11"], "conditions": {"ready": True}},
        ],
    }


def _pdb() -> JsonObject:
    return {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": _meta("storefront-pdb", minutes_ago=110),
        "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app": "storefront"}}},
        "status": {"disruptionsAllowed": 1, "currentHealthy": 2, "desiredHealthy": 2},
    }


def _netpol() -> JsonObject:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": _meta("deny-except-web", minutes_ago=130),
        "spec": {
            "podSelector": {"matchLabels": {"app": "storefront"}},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [{"ports": [{"port": 80, "protocol": "TCP"}]}],
            "egress": [{"ports": [{"port": 443, "protocol": "TCP"}]}],
        },
    }


def _serviceaccount() -> JsonObject:
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": _meta("storefront-sa", minutes_ago=260),
        "secrets": [{"name": "storefront-sa-token-abc"}],
    }


def _role() -> JsonObject:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "Role",
        "metadata": _meta("pod-reader", minutes_ago=220),
        "rules": [
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]},
            {"apiGroups": [""], "resources": ["pods/log"], "verbs": ["get"]},
        ],
    }


def _clusterrole() -> JsonObject:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRole",
        "metadata": _meta("cluster-auditor", namespace=None, minutes_ago=230),
        "aggregationRule": {
            "clusterRoleSelectors": [{"matchLabels": {"rbac.example.com/aggregate": "true"}}]
        },
        "rules": [
            {"apiGroups": [""], "resources": ["nodes"], "verbs": ["get", "list"]},
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]},
            {"apiGroups": [""], "resources": ["events"], "verbs": ["get", "list"]},
        ],
    }


def _rolebinding() -> JsonObject:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "RoleBinding",
        "metadata": _meta("read-pods-binding", minutes_ago=210),
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "Role",
            "name": "pod-reader",
        },
        "subjects": [{"kind": "ServiceAccount", "name": "storefront-sa", "namespace": NAMESPACE}],
    }


def _clusterrolebinding() -> JsonObject:
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRoleBinding",
        "metadata": _meta("auditors-binding", namespace=None, minutes_ago=220),
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "ClusterRole",
            "name": "cluster-auditor",
        },
        "subjects": [
            {"apiGroup": "rbac.authorization.k8s.io", "kind": "Group", "name": "sre-team"}
        ],
    }


def _build_fixtures() -> dict[str, list[JsonObject]]:
    return {
        "namespaces": [
            _meta("default", namespace=None, minutes_ago=600),
            _meta(NAMESPACE, namespace=None, minutes_ago=600),
            _meta(OTHER_NAMESPACE, namespace=None, minutes_ago=600),
        ],
        "pods": [
            _pod(
                "storefront-web-1",
                container="web",
                labels={"app": "storefront"},
                pod_ip="10.244.0.10",
            ),
            _pod(
                "fluentd-ds-1",
                container="fluentd",
                labels={"app": "fluentd"},
                owners=[_owner("DaemonSet", "fluentd")],
                pod_ip="10.244.0.11",
            ),
            _pod(
                "other-node-pod",
                container="other",
                labels={"app": "other"},
                node="node-2",
                pod_ip="10.244.0.13",
            ),
            _pod(
                "payments-api-1",
                namespace=OTHER_NAMESPACE,
                container="api",
                labels={"app": "payments"},
                pod_ip="10.244.0.12",
            ),
        ],
        "deployments": [_deployment()],
        "services": [
            _service("payments-svc", {"app": "payments"}),
            _service("storefront-svc", {"app": "storefront"}),
        ],
        "jobs": [
            _job(
                "nightly-backup-1",
                running=False,
                owners=[_owner("CronJob", "nightly-backup", uid="uid-cj-nightly")],
            ),
            _job("adhoc-migrate", running=True),
        ],
        "cronjobs": [_cronjob()],
        "daemonsets": [_daemonset()],
        "replicasets": [_replicaset()],
        "nodes": [
            _node(
                "node-1",
                labels={"node-role.kubernetes.io/control-plane": ""},
                taints=[{"key": "node-role.kubernetes.io/control-plane", "effect": "NoSchedule"}],
                ip="10.0.0.1",
            ),
            _node(
                "node-2",
                labels={"kubernetes.io/role": "worker"},
                taints=[],
                ip="10.0.0.2",
            ),
        ],
        "node_metrics": [
            {"metadata": {"name": "node-1"}, "usage": {"cpu": "500m", "memory": "2Gi"}},
            {"metadata": {"name": "node-2"}, "usage": {"cpu": "250m", "memory": "1Gi"}},
        ],
        "ingresses": [_ingress()],
        "hpas": [_hpa()],
        "pvs": [_pv()],
        "storageclasses": [_storageclass()],
        "endpointslices": [_endpointslice()],
        "pdbs": [_pdb()],
        "netpols": [_netpol()],
        "serviceaccounts": [_serviceaccount()],
        "roles": [_role()],
        "clusterroles": [_clusterrole()],
        "rolebindings": [_rolebinding()],
        "clusterrolebindings": [_clusterrolebinding()],
    }


def _matches_label_selector(metadata: object, selector: str) -> bool:
    labels: object = metadata.get("labels") if isinstance(metadata, dict) else None
    if not isinstance(labels, dict):
        labels = {}
    for raw_part in selector.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "!=" in part:
            key, value = part.split("!=", 1)
            if labels.get(key) == value:
                return False
        elif "=" in part:
            key, value = part.split("=", 1)
            if labels.get(key) != value:
                return False
        elif part not in labels:
            return False
    return True


def _matches_field_selector(item: JsonObject, selector: str) -> bool:
    for raw_part in selector.split(","):
        part = raw_part.strip()
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        current: object = item
        for segment in key.split("."):
            if not isinstance(current, dict):
                return False
            current = current.get(segment)
        if str(current) != value:
            return False
    return True


def _filter_items(
    items: list[JsonObject],
    *,
    namespace: str | None,
    query: dict[str, list[str]],
) -> list[JsonObject]:
    label_selector = query.get("labelSelector", [""])[0]
    field_selector = query.get("fieldSelector", [""])[0]
    selected: list[JsonObject] = []
    for item in items:
        metadata = item.get("metadata")
        if namespace is not None and (
            not isinstance(metadata, dict) or metadata.get("namespace") != namespace
        ):
            continue
        if label_selector and not _matches_label_selector(metadata, label_selector):
            continue
        if field_selector and not _matches_field_selector(item, field_selector):
            continue
        selected.append(item)
    return selected


class _Wave2FakeCluster:
    """In-process fake Kubernetes API server for real-terminal Wave 2 TUI tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        data = _build_fixtures()
        self._data = data
        self._jobs = data["jobs"]
        self._cronjobs = data["cronjobs"]
        self._posts: list[tuple[str, JsonObject]] = []
        self._patches: list[tuple[str, JsonObject]] = []
        self._queries: list[tuple[str, dict[str, str]]] = []
        ns = NAMESPACE
        self._routes: dict[str, tuple[list[JsonObject], str | None]] = {
            NAMESPACES_PATH: (data["namespaces"], None),
            PODS_ALL_PATH: (data["pods"], None),
            f"{CORE_API}/namespaces/{ns}/pods": (data["pods"], ns),
            f"{APPS_API}/namespaces/{ns}/deployments": (data["deployments"], ns),
            f"{CORE_API}/namespaces/{ns}/services": (data["services"], ns),
            f"{BATCH_API}/namespaces/{ns}/jobs": (self._jobs, ns),
            f"{BATCH_API}/namespaces/{ns}/cronjobs": (self._cronjobs, ns),
            f"{APPS_API}/namespaces/{ns}/daemonsets": (data["daemonsets"], ns),
            f"{APPS_API}/namespaces/{ns}/replicasets": (data["replicasets"], ns),
            f"{CORE_API}/nodes": (data["nodes"], None),
            NODE_METRICS_PATH: (data["node_metrics"], None),
            POD_METRICS_NS_PATH: ([], None),
            f"{NETWORKING_API}/namespaces/{ns}/ingresses": (data["ingresses"], ns),
            f"{AUTOSCALING_API}/namespaces/{ns}/horizontalpodautoscalers": (data["hpas"], ns),
            f"{CORE_API}/persistentvolumes": (data["pvs"], None),
            f"{STORAGE_API}/storageclasses": (data["storageclasses"], None),
            f"{DISCOVERY_API}/namespaces/{ns}/endpointslices": (data["endpointslices"], ns),
            f"{POLICY_API}/namespaces/{ns}/poddisruptionbudgets": (data["pdbs"], ns),
            f"{NETWORKING_API}/namespaces/{ns}/networkpolicies": (data["netpols"], ns),
            f"{CORE_API}/namespaces/{ns}/serviceaccounts": (data["serviceaccounts"], ns),
            f"{RBAC_API}/namespaces/{ns}/roles": (data["roles"], ns),
            f"{RBAC_API}/clusterroles": (data["clusterroles"], None),
            f"{RBAC_API}/namespaces/{ns}/rolebindings": (data["rolebindings"], ns),
            f"{RBAC_API}/clusterrolebindings": (data["clusterrolebindings"], None),
        }
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        host, port = self._server.server_address[:2]
        self.url = f"http://{host}:{port}"

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def recorded_posts(self) -> list[tuple[str, JsonObject]]:
        with self._lock:
            return list(self._posts)

    def recorded_patches(self) -> list[tuple[str, JsonObject]]:
        with self._lock:
            return list(self._patches)

    def recorded_queries(self) -> list[tuple[str, dict[str, str]]]:
        with self._lock:
            return list(self._queries)

    def _record_query(self, path: str, query: dict[str, list[str]]) -> None:
        params = {key: values[0] for key, values in query.items() if values}
        with self._lock:
            self._queries.append((path, params))

    def _handle_get(self, path: str, query: dict[str, list[str]]) -> tuple[int, str, bytes]:
        if query.get("watch") == ["true"]:
            return 404, "application/json", json.dumps(_status_404("watch disabled")).encode()
        self._record_query(path, query)
        if path.endswith("/log"):
            if query.get("follow") == ["true"]:
                return 200, "text/plain", b""
            if path == FLUENTD_LOG_PATH:
                return 200, "text/plain", b"fluentd collecting logs\n"
            return (
                404,
                "application/json",
                json.dumps(_status_404(f"unknown log path: {path}")).encode(),
            )
        route = self._routes.get(path)
        if route is not None:
            items, ns_filter = route
            with self._lock:
                selected = _filter_items(items, namespace=ns_filter, query=query)
                body = json.dumps({"items": selected}).encode()
            return 200, "application/json", body
        base, _, name = path.rpartition("/")
        route = self._routes.get(base) if base else None
        if route is not None and name:
            items, ns_filter = route
            with self._lock:
                selected = _filter_items(items, namespace=ns_filter, query={})
                for item in selected:
                    metadata = item.get("metadata")
                    if isinstance(metadata, dict) and metadata.get("name") == name:
                        return 200, "application/json", json.dumps(item).encode()
        return (
            404,
            "application/json",
            json.dumps(_status_404(f"unknown path: {path}")).encode(),
        )

    def _handle_post(self, path: str, body: JsonObject) -> tuple[int, JsonObject]:
        with self._lock:
            self._posts.append((path, copy.deepcopy(body)))
        if path != JOBS_PATH:
            return 404, _status_404(f"unknown POST path: {path}")
        created = copy.deepcopy(body)
        metadata = created.setdefault("metadata", {})
        if isinstance(metadata, dict):
            metadata.setdefault("namespace", NAMESPACE)
            metadata.setdefault("creationTimestamp", _iso_ago(0))
            name = metadata.get("name")
            if isinstance(name, str):
                metadata.setdefault("uid", f"uid-{name}")
        created.setdefault("status", {"active": 1, "startTime": _iso_ago(0)})
        with self._lock:
            self._jobs.append(created)
        return 201, created

    def _handle_patch(self, path: str, body: JsonObject) -> tuple[int, JsonObject]:
        with self._lock:
            self._patches.append((path, copy.deepcopy(body)))
        prefix = f"{CRONJOBS_PATH}/"
        if not path.startswith(prefix):
            return 404, _status_404(f"unknown PATCH path: {path}")
        name = path[len(prefix) :]
        with self._lock:
            for cronjob in self._cronjobs:
                metadata = cronjob.get("metadata")
                if not isinstance(metadata, dict) or metadata.get("name") != name:
                    continue
                spec = cronjob.get("spec")
                patch_spec = body.get("spec")
                if isinstance(spec, dict) and isinstance(patch_spec, dict):
                    spec.update(patch_spec)
                return 200, copy.deepcopy(cronjob)
        return 404, _status_404(f"unknown cronjob: {name}")

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        cluster = self

        class _Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, content_type: str, body: bytes) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(body)

            def _read_json(self) -> JsonObject:
                raw_length = self.headers.get("Content-Length", "0")
                length = int(raw_length or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                payload: object = json.loads(raw.decode("utf-8")) if raw else {}
                return payload if isinstance(payload, dict) else {}

            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                code, content_type, body = cluster._handle_get(parts.path, parse_qs(parts.query))
                self._send(code, content_type, body)

            def do_POST(self) -> None:
                parts = urlsplit(self.path)
                code, response = cluster._handle_post(parts.path, self._read_json())
                self._send(code, "application/json", json.dumps(response).encode())

            def do_PATCH(self) -> None:
                parts = urlsplit(self.path)
                code, response = cluster._handle_patch(parts.path, self._read_json())
                self._send(code, "application/json", json.dumps(response).encode())

            @override
            def log_message(self, format: str, *args: object) -> None:
                del format, args

        return _Handler


def _write_kubeconfig(path: Path, server_url: str) -> None:
    content = "\n".join(
        [
            "apiVersion: v1",
            "kind: Config",
            f"current-context: {CONTEXT_NAME}",
            "clusters:",
            f"  - name: {CONTEXT_NAME}",
            "    cluster:",
            f"      server: {server_url}",
            "      insecure-skip-tls-verify: true",
            "users:",
            "  - name: demo-user",
            "    user:",
            "      token: fake-token",
            "contexts:",
            f"  - name: {CONTEXT_NAME}",
            "    context:",
            f"      cluster: {CONTEXT_NAME}",
            "      user: demo-user",
            f"      namespace: {NAMESPACE}",
            "",
        ]
    )
    path.write_text(content, encoding="utf-8")


def _require_tu() -> None:
    if shutil.which("tu") is None:
        if os.environ.get("KUNO_REQUIRE_TU") == "1":
            pytest.fail("terminal-use (tu) is not installed")
        pytest.skip("terminal-use (tu) is not installed")


def _run_tu(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["tu", *args],  # noqa: S607
        check=check,
        capture_output=True,
        text=True,
    )


def _list_sessions() -> list[JsonObject]:
    proc = _run_tu("list", "--json", check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    parsed: object = json.loads(proc.stdout)
    if not isinstance(parsed, list):
        return []
    return [entry for entry in parsed if isinstance(entry, dict)]


class _Wave2TuSession:
    """Thin wrapper around a live `tu` session connected to `_Wave2FakeCluster`."""

    def __init__(self, name: str, cluster: _Wave2FakeCluster) -> None:
        self.name = name
        self.cluster = cluster

    def press(self, *keys: str) -> None:
        _run_tu("press", "--name", self.name, *keys)

    def type_text(self, text: str) -> None:
        _run_tu("type", "--name", self.name, "--", text)

    def screenshot_text(self) -> str:
        proc = _run_tu("screenshot", "--name", self.name, "--json")
        data: object = json.loads(proc.stdout)
        if isinstance(data, dict):
            content = data.get("content", "")
            return content if isinstance(content, str) else ""
        return ""

    def wait_text(self, pattern: str, *, timeout_ms: int = 10_000) -> str:
        proc = _run_tu(
            "wait",
            "--name",
            self.name,
            "--text",
            pattern,
            "--timeout",
            str(timeout_ms),
            check=False,
        )
        screen = self.screenshot_text()
        if proc.returncode != 0:
            raise AssertionError(
                f"Timed out waiting for {pattern!r} after {timeout_ms}ms.\n"
                f"stderr={proc.stderr!r}\nScreen:\n{screen}"
            )
        return screen

    def wait_for_texts(
        self,
        *texts: str,
        absent: tuple[str, ...] = (),
        timeout_ms: int = 10_000,
    ) -> str:
        deadline = time.monotonic() + (timeout_ms / 1000)
        screen = ""
        while time.monotonic() < deadline:
            screen = self.screenshot_text()
            if all(text in screen for text in texts) and all(text not in screen for text in absent):
                return screen
            time.sleep(0.05)
        missing = [text for text in texts if text not in screen]
        still_present = [text for text in absent if text in screen]
        raise AssertionError(
            f"Timed out waiting for {texts!r} after {timeout_ms}ms.\n"
            f"missing={missing!r} still_present={still_present!r}\nScreen:\n{screen}"
        )

    def wait_absent(self, pattern: str, *, timeout_ms: int = 8_000) -> str:
        regex = re.compile(pattern)
        deadline = time.monotonic() + (timeout_ms / 1000)
        screen = ""
        while time.monotonic() < deadline:
            screen = self.screenshot_text()
            if regex.search(screen) is None:
                return screen
            time.sleep(0.05)
        raise AssertionError(
            f"Timed out waiting for {pattern!r} to disappear after {timeout_ms}ms.\n"
            f"Screen:\n{screen}"
        )


def run_command(session: _Wave2TuSession, command: str) -> None:
    """Open the command bar, type ``command``, submit it, and wait for the bar to close."""
    cmd = command.lstrip(":")
    session.press(":")
    session.wait_text(r"│:│.*command")
    session.type_text(cmd)
    session.wait_text(r"│:│.*" + re.escape(cmd))
    session.press("Enter")
    session.wait_absent(r"│:│")


def _wait_until(
    predicate: Callable[[], bool],
    *,
    description: str,
    timeout_s: float = 8.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {description}")


def _get_count(cluster: _Wave2FakeCluster, path: str) -> int:
    return sum(1 for query_path, _ in cluster.recorded_queries() if query_path == path)


def _expect_view(session: _Wave2TuSession, command: str, *expected: str) -> str:
    run_command(session, command)
    screen = session.wait_for_texts(*expected)
    assert "▍" not in screen, f"unexpected horizontal overflow in {command}:\n{screen}"
    return screen


@contextmanager
def open_wave2_session(*, extra_args: tuple[str, ...] = ()) -> Generator[_Wave2TuSession]:
    """Launch `kuno` inside a real `tu` PTY backed by an isolated `_Wave2FakeCluster`."""
    _require_tu()
    cluster = _Wave2FakeCluster()
    cluster.start()
    session_name = f"kuno-wave2-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        with tempfile.TemporaryDirectory(prefix="kuno-wave2-tui-") as tmp:
            tmp_dir = Path(tmp)
            kubeconfig = tmp_dir / "kubeconfig"
            home_dir = tmp_dir / "home"
            cache_dir = tmp_dir / "cache"
            home_dir.mkdir()
            cache_dir.mkdir()
            _write_kubeconfig(kubeconfig, cluster.url)
            _run_tu(
                "run",
                "--name",
                session_name,
                "--size",
                TERMINAL_SIZE,
                "--cwd",
                str(REPO_ROOT),
                "--env",
                f"KUBECONFIG={kubeconfig}",
                "--env",
                f"HOME={home_dir}",
                "--env",
                f"XDG_CACHE_HOME={cache_dir}",
                "--",
                sys.executable,
                "-m",
                "kuno",
                "-c",
                CONTEXT_NAME,
                "-n",
                NAMESPACE,
                *extra_args,
            )
            session = _Wave2TuSession(session_name, cluster)
            session.wait_text("storefront-web-1", timeout_ms=15_000)
            yield session
    finally:
        _run_tu("kill", "--name", session_name, check=False)
        cluster.close()
        active_names = [entry.get("name") for entry in _list_sessions()]
        assert session_name not in active_names, f"tu session leaked: {session_name}"


def test_wave2_tui_workloads_cronjob_actions_and_logs() -> None:
    with open_wave2_session() as session:
        jobs_screen = _expect_view(session, ":jobs", "nightly-backup-1", "Complete")
        assert "adhoc-migrate" in jobs_screen

        cron_screen = _expect_view(session, ":cj", "nightly-backup", "0 2 * * *")
        assert "Suspend" in cron_screen

        before_gets = _get_count(session.cluster, CRONJOBS_PATH)
        session.press("t")
        trigger_dialog = session.wait_text("Trigger cronjob/nightly-backup")
        assert "creates a manual Job in storefront." in trigger_dialog
        session.press("y")
        session.wait_absent("Trigger cronjob/nightly-backup")
        session.wait_text(r"Triggered job/nightly-backup-manual-\d+")
        _wait_until(
            lambda: _get_count(session.cluster, CRONJOBS_PATH) > before_gets,
            description="CronJobs refresh after trigger",
        )

        posts = session.cluster.recorded_posts()
        assert len(posts) == 1, f"expected one POST, got {posts!r}"
        post_path, post_body = posts[0]
        assert post_path == JOBS_PATH
        post_meta = post_body["metadata"]
        assert isinstance(post_meta, dict)
        annotations = post_meta["annotations"]
        assert isinstance(annotations, dict)
        assert annotations["cronjob.kubernetes.io/instantiate"] == "manual"
        owners = post_meta["ownerReferences"]
        assert isinstance(owners, list)
        assert owners[0]["kind"] == "CronJob"
        assert owners[0]["name"] == "nightly-backup"
        assert owners[0]["uid"] == "uid-cj-nightly"

        jobs_after = _expect_view(session, ":jobs", "nightly-backup-manual-")
        assert "nightly-backup-1" in jobs_after
        run_command(session, ":cj")
        session.wait_for_texts("nightly-backup", "0 2 * * *")

        before_gets = _get_count(session.cluster, CRONJOBS_PATH)
        session.press("s")
        suspend_dialog = session.wait_text("Suspend cronjob/nightly-backup")
        assert "pauses scheduled runs in storefront." in suspend_dialog
        session.press("y")
        session.wait_absent("Suspend cronjob/nightly-backup")
        session.wait_text("Suspended cronjob/nightly-backup")
        _wait_until(
            lambda: _get_count(session.cluster, CRONJOBS_PATH) > before_gets,
            description="CronJobs refresh after suspend",
        )
        suspend_screen = session.wait_for_texts("nightly-backup", "0 2 * * *", "yes")
        assert "▍" not in suspend_screen

        patches = session.cluster.recorded_patches()
        assert len(patches) == 1, f"expected one PATCH, got {patches!r}"
        patch_path, patch_body = patches[0]
        assert patch_path == f"{CRONJOBS_PATH}/nightly-backup"
        assert patch_body == {"spec": {"suspend": True}}

        ds_screen = _expect_view(session, ":ds", "fluentd", "DaemonSets")
        assert "▍" not in ds_screen
        session.press("l")
        session.wait_for_texts("Logs — daemonset/fluentd", "fluentd collecting logs")
        session.press("Escape")
        session.wait_for_texts("DaemonSets", "fluentd", absent=("Logs — daemonset/fluentd",))

        _expect_view(session, ":rs", "storefront-web-7d9f")
        session.press("i")
        rs_info = session.wait_for_texts("deployment/storefront-web")
        assert "▍" not in rs_info

    with open_wave2_session(extra_args=("--readonly",)) as ro_session:
        ro_screen = ro_session.screenshot_text()
        assert "[RO]" in ro_screen, f"missing [RO] badge in status line:\n{ro_screen}"
        run_command(ro_session, ":cj")
        ro_session.wait_for_texts("nightly-backup", "0 2 * * *")

        ro_session.press("t")
        ro_session.wait_text("trigger cronjob is disabled")
        ro_session.press("s")
        ro_session.wait_text("suspend cronjob is disabled")
        assert ro_session.cluster.recorded_posts() == []
        assert ro_session.cluster.recorded_patches() == []


def test_wave2_tui_cluster_network_storage_rbac() -> None:
    with open_wave2_session() as session:
        _expect_view(
            session,
            ":nodes",
            "node-1",
            "node-2",
            "Ready",
            "500m/4",
            "2Gi/16Gi",
            "v1.31.2",
        )
        _expect_view(
            session,
            ":ing",
            "public-ingress",
            "shop.example.com",
            "80, 443",
        )
        _expect_view(session, ":hpa", "storefront-hpa")
        _expect_view(session, ":pv", "pv-data-01", "RWO", "Bound")
        _expect_view(session, ":sc", "fast-ssd", "WaitFirst")
        _expect_view(session, ":ep", "storefront-svc-abc", "2/2")
        _expect_view(session, ":pdb", "storefront-pdb")
        _expect_view(session, ":netpol", "deny-except-web")
        _expect_view(session, ":sa", "storefront-sa")
        _expect_view(session, ":roles", "pod-reader")
        _expect_view(session, ":clusterroles", "cluster-auditor")
        _expect_view(session, ":rb", "read-pods-binding")
        _expect_view(session, ":crb", "auditors-binding")


def test_wave2_tui_relational_drilldowns() -> None:
    with open_wave2_session() as session:
        run_command(session, ":deploy")
        session.wait_for_texts("Deployments", "storefront-web")
        session.press("Enter")
        deploy_pods = session.wait_for_texts("Pods (deployment/storefront-web)", "storefront-web-1")
        assert "other-node-pod" not in deploy_pods
        assert "▍" not in deploy_pods
        assert any(
            path == PODS_NS_PATH and params.get("labelSelector") == "app=storefront"
            for path, params in session.cluster.recorded_queries()
        ), f"missing labelSelector query: {session.cluster.recorded_queries()!r}"
        session.press("Backspace")
        session.wait_for_texts(
            "Deployments",
            "storefront-web",
            absent=("Pods (deployment/storefront-web)",),
        )

        run_command(session, ":nodes")
        session.wait_for_texts("Nodes", "node-1", "node-2")
        session.press("Enter")
        node_pods = session.wait_for_texts(
            "Pods (node/node-1)",
            "Namespace",
            "storefront-web-1",
            "payments-api-1",
            "payments",
        )
        assert "other-node-pod" not in node_pods
        assert "▍" not in node_pods
        web_lines = [line for line in node_pods.splitlines() if "storefront-web-1" in line]
        assert any("storefront" in line for line in web_lines), (
            f"expected storefront namespace on storefront-web-1 row:\n{node_pods}"
        )
        payments_lines = [line for line in node_pods.splitlines() if "payments-api-1" in line]
        assert any("payments" in line for line in payments_lines), (
            f"expected payments namespace on payments-api-1 row:\n{node_pods}"
        )
        assert any(
            path == PODS_ALL_PATH and params.get("fieldSelector") == "spec.nodeName=node-1"
            for path, params in session.cluster.recorded_queries()
        ), f"missing fieldSelector query: {session.cluster.recorded_queries()!r}"
        session.press("Backspace")
        session.wait_for_texts(
            "Nodes",
            "node-1",
            "node-2",
            absent=("Pods (node/node-1)",),
        )

        run_command(session, ":cj")
        session.wait_for_texts("CronJobs", "nightly-backup", "0 2 * * *")
        session.press("Enter")
        cron_jobs = session.wait_for_texts("Jobs (cronjob/nightly-backup)", "nightly-backup-1")
        assert "adhoc-migrate" not in cron_jobs
        session.press("Backspace")
        session.wait_for_texts(
            "CronJobs",
            "nightly-backup",
            absent=("Jobs (cronjob/nightly-backup)",),
        )

        run_command(session, ":ing")
        session.wait_for_texts("Ingresses", "public-ingress", "shop.example.com")
        session.press("Enter")
        session.wait_for_texts("Services", "storefront-svc", absent=("Ingresses",))
        before_service_gets = sum(
            1
            for path, params in session.cluster.recorded_queries()
            if path == PODS_NS_PATH and params.get("labelSelector") == "app=storefront"
        )
        session.press("Enter")
        service_pods = session.wait_for_texts("Pods (service/storefront-svc)", "storefront-web-1")
        assert "other-node-pod" not in service_pods
        assert "▍" not in service_pods
        after_service_gets = sum(
            1
            for path, params in session.cluster.recorded_queries()
            if path == PODS_NS_PATH and params.get("labelSelector") == "app=storefront"
        )
        assert after_service_gets > before_service_gets, (
            f"missing service labelSelector query: {session.cluster.recorded_queries()!r}"
        )
