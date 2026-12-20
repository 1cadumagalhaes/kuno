"""Shared test doubles and raw Kubernetes JSON fixtures."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeAlias

from kuno.k8s.client import JSON_CONTENT_TYPE, PATCH_CONTENT_TYPE, KubeApiError, WatchEvent

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping, Sequence

_Params: TypeAlias = "Mapping[str, str] | None"
_JsonRoute: TypeAlias = "dict[str, object] | Exception | Callable[[_Params], dict[str, object]]"
_TextRoute: TypeAlias = "str | Exception | Callable[[_Params], str]"
_PatchRoute: TypeAlias = "dict[str, object] | Exception"
_StreamRoute: TypeAlias = "list[str] | Exception"
_WatchRoute: TypeAlias = "list[WatchEvent] | Exception"

SAMPLE_KUBECONFIG_YAML = """apiVersion: v1
kind: Config
current-context: prod
clusters:
  - name: prod-cluster
    cluster:
      server: https://prod.example:6443
  - name: staging-cluster
    cluster:
      server: https://staging.example:6443
contexts:
  - name: prod
    context:
      cluster: prod-cluster
      user: prod-user
      namespace: payments
  - name: staging
    context:
      cluster: staging-cluster
      user: staging-user
      namespace: default
users:
  - name: prod-user
    user:
      token: tok-prod
  - name: staging-user
    user:
      token: tok-staging
"""


@dataclass(slots=True)
class FakeKubeClient:
    """In-memory stand-in implementing :class:`~kuno.k8s.resources.KubeTransport`."""

    context: str = "prod"
    config_file: str | None = None
    reusable: bool = False
    metrics_unavailable_until: float = 0.0
    json_routes: dict[str, _JsonRoute] = field(default_factory=dict)
    text_routes: dict[str, _TextRoute] = field(default_factory=dict)
    delete_errors: dict[str, Exception] = field(default_factory=dict)
    patch_routes: dict[str, _PatchRoute] = field(default_factory=dict)
    post_routes: dict[str, _PatchRoute] = field(default_factory=dict)
    log_streams: dict[str, _StreamRoute] = field(default_factory=dict)
    watch_events: dict[str, _WatchRoute] = field(default_factory=dict)
    calls: list[tuple[str, str, _Params]] = field(default_factory=list)
    patches: list[tuple[str, dict[str, object], str]] = field(default_factory=list)
    posts: list[tuple[str, dict[str, object], str]] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    stream_calls: list[tuple[str, _Params]] = field(default_factory=list)
    watch_calls: list[tuple[str, str, _Params]] = field(default_factory=list)
    connect_calls: int = 0
    closed: bool = False
    invalidated: bool = False

    async def connect(self) -> None:
        self.connect_calls += 1

    async def invalidate(self) -> None:
        self.invalidated = True
        await self.close(force=True)

    async def close(self, *, force: bool = False) -> None:
        if not self.reusable or force:
            self.closed = True

    async def __aenter__(self) -> FakeKubeClient:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def get_json(self, path: str, *, params: _Params = None) -> dict[str, object]:
        self.calls.append(("GET_JSON", path, None if params is None else dict(params)))
        route = self.json_routes.get(path)
        if route is None:
            raise KubeApiError(f"Not found: {path}", status=404, reason="NotFound")
        if isinstance(route, Exception):
            raise route
        return dict(route if isinstance(route, dict) else route(params))

    async def get_text(self, path: str, *, params: _Params = None) -> str:
        self.calls.append(("GET_TEXT", path, None if params is None else dict(params)))
        route = self.text_routes.get(path)
        if route is None:
            raise KubeApiError(f"Not found: {path}", status=404, reason="NotFound")
        if isinstance(route, Exception):
            raise route
        return route if isinstance(route, str) else route(params)

    async def delete(self, path: str) -> None:
        self.calls.append(("DELETE", path, None))
        self.deletes.append(path)
        error = self.delete_errors.get(path)
        if error is not None:
            raise error

    async def patch_json(
        self,
        path: str,
        body: Mapping[str, object],
        *,
        content_type: str = PATCH_CONTENT_TYPE,
    ) -> dict[str, object]:
        self.calls.append(("PATCH", path, None))
        self.patches.append((path, dict(body), content_type))
        route = self.patch_routes.get(path)
        if isinstance(route, Exception):
            raise route
        return {} if route is None else dict(route)

    async def post_json(
        self,
        path: str,
        body: Mapping[str, object],
        *,
        content_type: str = JSON_CONTENT_TYPE,
    ) -> dict[str, object]:
        self.calls.append(("POST", path, None))
        self.posts.append((path, dict(body), content_type))
        route = self.post_routes.get(path)
        if isinstance(route, Exception):
            raise route
        return {} if route is None else dict(route)

    async def stream_lines(
        self,
        path: str,
        *,
        params: _Params = None,
        read_timeout: float = 60.0,
    ) -> AsyncIterator[str]:
        self.calls.append(("STREAM", path, None if params is None else dict(params)))
        self.stream_calls.append((path, None if params is None else dict(params)))
        route = self.log_streams.get(path, [])
        if isinstance(route, Exception):
            raise route
        for line in route:
            yield line

    async def watch(
        self,
        path: str,
        *,
        resource_version: str,
        params: _Params = None,
        read_timeout: float = 60.0,
    ) -> AsyncIterator[WatchEvent]:
        copied = None if params is None else dict(params)
        self.calls.append(("WATCH", path, copied))
        self.watch_calls.append((path, resource_version, copied))
        route = self.watch_events.get(path, [])
        if isinstance(route, Exception):
            raise route
        for event in route:
            yield event


def raw_pod(
    name: str = "api-0",
    *,
    phase: str = "Running",
    ready: bool = True,
    restarts: int = 0,
    containers: Sequence[str] = ("app",),
    cpu_req: str | None = "100m",
    mem_req: str | None = "128Mi",
    cpu_lim: str | None = None,
    mem_lim: str | None = None,
    created: str = "2026-01-01T00:00:00Z",
    deletion_timestamp: str | None = None,
    owners: Sequence[tuple[str, str]] = (),
    waiting_reason: str | None = None,
    init_statuses: Sequence[dict[str, object]] = (),
) -> dict[str, object]:
    """Build a raw Pod JSON object for parser and explorer tests."""
    requests = {key: val for key, val in (("cpu", cpu_req), ("memory", mem_req)) if val is not None}
    limits = {key: val for key, val in (("cpu", cpu_lim), ("memory", mem_lim)) if val is not None}
    resources = {k: v for k, v in (("requests", requests), ("limits", limits)) if v}
    container_specs = [
        {"name": cname, "image": "nginx:1.27", "resources": resources} for cname in containers
    ]
    statuses: list[dict[str, object]] = []
    for index, cname in enumerate(containers):
        state: dict[str, object] = (
            {"waiting": {"reason": waiting_reason}}
            if index == 0 and waiting_reason is not None
            else {"running": {"startedAt": created}}
        )
        statuses.append(
            {
                "name": cname,
                "ready": ready,
                "restartCount": restarts if index == 0 else 0,
                "state": state,
            }
        )
    metadata: dict[str, object] = {
        "name": name,
        "namespace": "payments",
        "creationTimestamp": created,
    }
    if deletion_timestamp is not None:
        metadata["deletionTimestamp"] = deletion_timestamp
    if owners:
        metadata["ownerReferences"] = [
            {"kind": kind, "name": owner, "controller": True} for kind, owner in owners
        ]
    status_obj: dict[str, object] = {
        "phase": phase,
        "podIP": "10.0.0.2",
        "hostIP": "192.168.1.2",
        "qosClass": "Burstable",
        "startTime": created,
        "containerStatuses": statuses,
    }
    if init_statuses:
        status_obj["initContainerStatuses"] = list(init_statuses)
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": metadata,
        "spec": {"nodeName": "node-a", "priority": 0, "containers": container_specs},
        "status": status_obj,
    }


def raw_deployment(
    name: str = "api",
    *,
    ready: int = 2,
    replicas: int = 2,
    updated: int = 2,
    available: int = 2,
    containers: Sequence[str] = ("app",),
    selector: Mapping[str, str] | None = None,
    created: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    """Build a raw Deployment JSON object."""
    match_labels = {"app": name} if selector is None else dict(selector)
    specs = [
        {
            "name": cname,
            "image": "nginx:1.27",
            "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}},
        }
        for cname in containers
    ]
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": "payments", "creationTimestamp": created},
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": match_labels},
            "template": {"spec": {"containers": specs}},
        },
        "status": {
            "readyReplicas": ready,
            "updatedReplicas": updated,
            "availableReplicas": available,
        },
    }


def raw_statefulset(
    name: str = "db",
    *,
    ready: int = 1,
    replicas: int = 1,
    updated: int = 1,
    current: int = 1,
    containers: Sequence[str] = ("pg",),
    selector: Mapping[str, str] | None = None,
    created: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    """Build a raw StatefulSet JSON object."""
    match_labels = {"app": name} if selector is None else dict(selector)
    specs = [
        {
            "name": cname,
            "image": "postgres:17",
            "resources": {"requests": {"cpu": "250m", "memory": "256Mi"}},
        }
        for cname in containers
    ]
    return {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": name, "namespace": "payments", "creationTimestamp": created},
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": match_labels},
            "template": {"spec": {"containers": specs}},
        },
        "status": {"readyReplicas": ready, "updatedReplicas": updated, "currentReplicas": current},
    }


def raw_service(
    name: str = "api-svc",
    *,
    svc_type: str = "ClusterIP",
    cluster_ip: str = "10.0.0.1",
    port: int = 80,
    selector: Mapping[str, str] | None = None,
    created: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    """Build a raw Service JSON object."""
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": "payments", "creationTimestamp": created},
        "spec": {
            "type": svc_type,
            "clusterIP": cluster_ip,
            "ports": [{"port": port, "protocol": "TCP"}],
            "selector": {"app": "api"} if selector is None else dict(selector),
        },
    }


def raw_pvc(
    name: str = "data-0",
    *,
    phase: str = "Bound",
    volume: str = "pv-1",
    capacity: str = "10Gi",
    access: Sequence[str] = ("ReadWriteOnce",),
    storage_class: str = "standard",
    created: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    """Build a raw PersistentVolumeClaim JSON object."""
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": name, "namespace": "payments", "creationTimestamp": created},
        "spec": {
            "volumeName": volume,
            "accessModes": list(access),
            "storageClassName": storage_class,
        },
        "status": {"phase": phase, "capacity": {"storage": capacity}},
    }


def raw_secret(
    name: str = "tls-cert",
    *,
    kind: str = "Opaque",
    data: Mapping[str, str] | None = None,
    immutable: bool = False,
    created: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    """Build a raw Secret JSON object."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": "payments", "creationTimestamp": created},
        "type": kind,
        "immutable": immutable,
        "data": {"k": "djE="} if data is None else dict(data),
    }


def raw_namespace(
    name: str = "default",
    *,
    phase: str = "Active",
    created: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    """Build a raw Namespace JSON object."""
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": name, "creationTimestamp": created},
        "status": {"phase": phase},
    }


def raw_event(
    name: str = "evt-1",
    *,
    event_type: str = "Normal",
    reason: str = "Scheduled",
    message: str = "Assigned",
    kind: str = "Pod",
    obj_name: str = "api-0",
    count: int = 1,
    ts: str = "2026-01-01T00:00:00Z",
) -> dict[str, object]:
    """Build a raw Event JSON object."""
    return {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": {"name": name, "namespace": "payments", "creationTimestamp": ts},
        "type": event_type,
        "reason": reason,
        "message": message,
        "count": count,
        "lastTimestamp": ts,
        "involvedObject": {"kind": kind, "name": obj_name},
    }
