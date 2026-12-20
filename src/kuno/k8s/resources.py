"""Kubernetes resource listing, parsing and rendering over raw API JSON.

Rows are parsed straight out of the API's JSON into the frozen dataclasses from
:mod:`kuno.models`, so a listing costs one request per view (plus one for pod
metrics). Parsing is defensive: a malformed item is logged and skipped.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import fnmatch
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Generic, Protocol, TypeAlias, TypeVar, cast

import yaml

from kuno.ext import ResourceApiSpec, get_registry, preferred_crd_version
from kuno.k8s.client import KubeApiError
from kuno.k8s.cluster_parsers import (
    cluster_detail_fields,
    parse_clusterrole,
    parse_clusterrolebinding,
    parse_endpointslice,
    parse_hpa,
    parse_ingress,
    parse_netpol,
    parse_node,
    parse_node_metrics,
    parse_pdb,
    parse_pv,
    parse_role,
    parse_rolebinding,
    parse_serviceaccount,
    parse_storageclass,
)
from kuno.k8s.kubeconfig import load_context_summaries
from kuno.k8s.quantities import (
    format_age,
    format_cpu,
    format_memory,
    format_use_req,
    parse_cpu_millicores,
    parse_iso_age_seconds,
    parse_memory_bytes,
    usage_percent,
)
from kuno.k8s.workload_parsers import (
    build_cronjob_manual_job,
    parse_cronjob,
    parse_daemonset,
    parse_job,
    parse_replicaset,
    workload_detail_fields,
)
from kuno.models import (
    ClusterRoleBindingRow,
    ClusterRoleRow,
    ConfigMapRow,
    ContainerRow,
    ContextRow,
    CrdRow,
    CronJobRow,
    CustomRow,
    DaemonSetRow,
    DeploymentRow,
    EndpointSliceRow,
    EventSummary,
    ExplorerView,
    HpaRow,
    IngressRow,
    JobRow,
    NamespaceRow,
    NetPolRow,
    NodeRow,
    PdbRow,
    PodRow,
    PortForwardRow,
    PvcRow,
    PvRow,
    ReplicaSetRow,
    ResourceRow,
    RoleBindingRow,
    RoleRow,
    SecretRow,
    ServiceAccountRow,
    ServiceRow,
    StatefulSetRow,
    StorageClassRow,
    ViewId,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Sequence

    from kuno.k8s.client import WatchEvent

logger = logging.getLogger(__name__)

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
METRICS_RETRY_SECONDS = 60.0
RESTART_ANNOTATION = "kubectl.kubernetes.io/restartedAt"
STRATEGIC_MERGE_PATCH = "application/strategic-merge-patch+json"

MAX_PORTS = 32
MAX_SELECTOR = 40
MAX_ACCESS_MODES = 24
MAX_ANNOTATION = 80
MAX_DESCRIBE_MESSAGE = 300

_SAFE_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)
_CONTAINER_STATES = (("running", "Running"), ("waiting", "Waiting"), ("terminated", "Terminated"))
_Params: TypeAlias = "Mapping[str, str] | None"

RowT = TypeVar("RowT")


class KubeTransport(Protocol):
    """The slice of :class:`kuno.k8s.client.KubeClient` these helpers need."""

    metrics_unavailable_until: float

    async def get_json(self, path: str, *, params: _Params = None) -> dict[str, object]: ...

    async def get_text(self, path: str, *, params: _Params = None) -> str: ...

    async def delete(self, path: str) -> None: ...

    async def patch_json(
        self, path: str, body: Mapping[str, object], *, content_type: str = ...
    ) -> dict[str, object]: ...

    async def post_json(
        self, path: str, body: Mapping[str, object], *, content_type: str = ...
    ) -> dict[str, object]: ...

    def stream_lines(
        self, path: str, *, params: _Params = None, read_timeout: float = ...
    ) -> AsyncIterator[str]: ...

    def watch(
        self,
        path: str,
        *,
        resource_version: str,
        params: _Params = None,
        read_timeout: float = ...,
    ) -> AsyncIterator[WatchEvent]: ...


RESOURCE_SPECS: Mapping[ExplorerView, ResourceApiSpec] = {
    ExplorerView.PODS: ResourceApiSpec(CORE_API, "pods", "Pod"),
    ExplorerView.CONTAINERS: ResourceApiSpec(
        CORE_API, "pods", "Pod", watchable=False, deletable=False
    ),
    ExplorerView.DEPLOYMENTS: ResourceApiSpec(
        APPS_API, "deployments", "Deployment", restartable=True
    ),
    ExplorerView.STATEFULSETS: ResourceApiSpec(
        APPS_API, "statefulsets", "StatefulSet", restartable=True
    ),
    ExplorerView.SERVICES: ResourceApiSpec(CORE_API, "services", "Service"),
    ExplorerView.PVC: ResourceApiSpec(CORE_API, "persistentvolumeclaims", "PersistentVolumeClaim"),
    ExplorerView.SECRETS: ResourceApiSpec(CORE_API, "secrets", "Secret"),
    ExplorerView.CONFIGMAPS: ResourceApiSpec(CORE_API, "configmaps", "ConfigMap"),
    ExplorerView.NAMESPACES: ResourceApiSpec(
        CORE_API, "namespaces", "Namespace", namespaced=False, deletable=False
    ),
    ExplorerView.CRDS: ResourceApiSpec(
        "/apis/apiextensions.k8s.io/v1",
        "customresourcedefinitions",
        "CustomResourceDefinition",
        namespaced=False,
        deletable=False,
    ),
    ExplorerView.JOBS: ResourceApiSpec(BATCH_API, "jobs", "Job"),
    ExplorerView.CRONJOBS: ResourceApiSpec(BATCH_API, "cronjobs", "CronJob"),
    ExplorerView.DAEMONSETS: ResourceApiSpec(APPS_API, "daemonsets", "DaemonSet", restartable=True),
    ExplorerView.REPLICASETS: ResourceApiSpec(APPS_API, "replicasets", "ReplicaSet"),
    ExplorerView.NODES: ResourceApiSpec(
        CORE_API, "nodes", "Node", namespaced=False, deletable=False
    ),
    ExplorerView.INGRESSES: ResourceApiSpec(NETWORKING_API, "ingresses", "Ingress"),
    ExplorerView.HPA: ResourceApiSpec(
        AUTOSCALING_API, "horizontalpodautoscalers", "HorizontalPodAutoscaler"
    ),
    ExplorerView.PV: ResourceApiSpec(
        CORE_API, "persistentvolumes", "PersistentVolume", namespaced=False, deletable=False
    ),
    ExplorerView.STORAGECLASSES: ResourceApiSpec(
        STORAGE_API, "storageclasses", "StorageClass", namespaced=False, deletable=False
    ),
    ExplorerView.ENDPOINTS: ResourceApiSpec(
        DISCOVERY_API, "endpointslices", "EndpointSlice", deletable=False
    ),
    ExplorerView.PDB: ResourceApiSpec(POLICY_API, "poddisruptionbudgets", "PodDisruptionBudget"),
    ExplorerView.NETPOL: ResourceApiSpec(NETWORKING_API, "networkpolicies", "NetworkPolicy"),
    ExplorerView.SERVICEACCOUNTS: ResourceApiSpec(
        CORE_API, "serviceaccounts", "ServiceAccount", deletable=False
    ),
    ExplorerView.ROLES: ResourceApiSpec(RBAC_API, "roles", "Role", deletable=False),
    ExplorerView.CLUSTERROLES: ResourceApiSpec(
        RBAC_API, "clusterroles", "ClusterRole", namespaced=False, deletable=False
    ),
    ExplorerView.ROLEBINDINGS: ResourceApiSpec(
        RBAC_API, "rolebindings", "RoleBinding", deletable=False
    ),
    ExplorerView.CLUSTERROLEBINDINGS: ResourceApiSpec(
        RBAC_API,
        "clusterrolebindings",
        "ClusterRoleBinding",
        namespaced=False,
        deletable=False,
    ),
}


def _view_label(view: ViewId) -> str:
    return view.value if isinstance(view, ExplorerView) else view


def maybe_resource_spec(view: ViewId) -> ResourceApiSpec | None:
    """Return the API spec for a built-in, extra, or dynamic CRD view, if any."""
    if isinstance(view, ExplorerView):
        return RESOURCE_SPECS.get(view)
    extra = get_registry().get_view(view)
    return None if extra is None else extra.api_spec


def resource_spec(view: ViewId) -> ResourceApiSpec:
    """The API spec for a view, or ``ValueError`` for non-resource views."""
    spec = maybe_resource_spec(view)
    if spec is None:
        raise ValueError(f"{_view_label(view)} is not a Kubernetes resource")
    return spec


def resource_path(spec: ResourceApiSpec, namespace: str | None, name: str | None = None) -> str:
    """Build the collection (or item) path for a spec."""
    path = f"{spec.api_prefix}/namespaces/{namespace}" if spec.namespaced else spec.api_prefix
    if namespace is None or not spec.namespaced:
        path = spec.api_prefix
    path = f"{path}/{spec.plural}"
    return path if name is None else f"{path}/{name}"


@dataclass(frozen=True, slots=True)
class ListResult(Generic[RowT]):
    """A parsed listing plus the resource version and raw object cache."""

    items: list[RowT]
    resource_version: str
    raw_by_key: dict[str, dict[str, object]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeletePodsResult:
    """Outcome of a bulk pod delete: what went, and what failed with why."""

    deleted: tuple[str, ...]
    failed: tuple[tuple[str, str], ...]


def _map(value: object) -> Mapping[str, object]:
    """Zero-copy view of a decoded JSON object (JSON keys are strings)."""
    if isinstance(value, dict):
        return cast("Mapping[str, object]", value)
    return {}


def _seq(value: object) -> list[object]:
    """Zero-copy view of a decoded JSON array."""
    if isinstance(value, list):
        return cast("list[object]", value)
    return []


def _get(obj: object, *keys: str) -> object:
    """Walk nested mapping keys, yielding ``None`` when any step is missing."""
    current = obj
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _str(value: object, default: str | None = None) -> str | None:
    return value if isinstance(value, str) and value else default


def _int(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _text(value: object, default: str = "-") -> str:
    text = _str(value)
    return default if text is None else text


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def is_namespace_hidden(name: str, patterns: Sequence[str]) -> bool:
    """Whether a namespace name matches one of the hidden glob patterns."""
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def _sum(
    sources: Sequence[Mapping[str, object]],
    key: str,
    parser: Callable[[object], int | None],
) -> int | None:
    """Sum one resource quantity across containers (``None`` when nobody sets it)."""
    total = 0
    found = False
    for source in sources:
        parsed = parser(source.get(key))
        if parsed is not None:
            total += parsed
            found = True
    return total if found else None


def _declared(
    containers: Sequence[Mapping[str, object]], section: str
) -> list[Mapping[str, object]]:
    """The ``requests``/``limits`` mappings of every container, in order."""
    return [_map(_get(container, "resources", section)) for container in containers]


def _containers(raw: Mapping[str, object]) -> list[Mapping[str, object]]:
    """Pod containers, or the pod-template containers of a workload."""
    found = _seq(_get(raw, "spec", "containers"))
    if not found:
        found = _seq(_get(raw, "spec", "template", "spec", "containers"))
    return [_map(item) for item in found]


def _names(containers: Sequence[Mapping[str, object]]) -> tuple[str, ...]:
    names = (_str(container.get("name")) for container in containers)
    return tuple(name for name in names if name is not None)


def _statuses_for(raw: Mapping[str, object], field_name: str) -> dict[str, Mapping[str, object]]:
    """Container statuses from ``status.<field_name>`` keyed by container name."""
    found: dict[str, Mapping[str, object]] = {}
    for entry in _seq(_get(raw, "status", field_name)):
        status = _map(entry)
        name = _str(status.get("name"))
        if name is not None:
            found[name] = status
    return found


def _statuses(raw: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    """Container statuses keyed by container name."""
    return _statuses_for(raw, "containerStatuses")


@dataclass(frozen=True, slots=True)
class _ParseContext:
    now: datetime
    current_namespace: str | None = None
    hidden_patterns: Sequence[str] = ()
    metrics: Mapping[str, Mapping[str, str]] | None = None
    node_metrics: Mapping[str, str] | None = None

    def age(self, raw: Mapping[str, object]) -> int | None:
        return parse_iso_age_seconds(_get(raw, "metadata", "creationTimestamp"), self.now)


def _container_state(status: Mapping[str, object]) -> str:
    state = _map(status.get("state"))
    for key, label in _CONTAINER_STATES:
        if _map(state.get(key)):
            return label
    return "Unknown"


def _state_detail(status: Mapping[str, object]) -> str | None:
    """The k9s-style reason behind a container that is not simply running."""
    waiting = _map(_get(status, "state", "waiting"))
    if waiting:
        reason = _str(waiting.get("reason"))
        return "ContainerCreating" if reason is None else reason
    terminated = _map(_get(status, "state", "terminated"))
    if not terminated:
        return None
    reason = _str(terminated.get("reason"))
    if reason is not None:
        return reason
    code = _int(terminated.get("exitCode"))
    return "Completed" if code == 0 else f"Error:{code}"


def _init_detail(raw: Mapping[str, object]) -> str | None:
    """The first init container that is not ready, as an ``Init:x`` status."""
    for entry in _seq(_get(raw, "status", "initContainerStatuses")):
        status = _map(entry)
        if status.get("ready") is True:
            continue
        if _map(_get(status, "state", "running")):
            return "Init:Running"
        waiting = _map(_get(status, "state", "waiting"))
        if waiting:
            reason = _str(waiting.get("reason"))
            return "Init:Error" if reason is None else f"Init:{reason}"
        return "Init:Error"
    return None


def _pod_status(raw: Mapping[str, object]) -> str:
    """Derive a detailed pod status (CrashLoopBackOff, Init:x, Terminating, ...)."""
    if _get(raw, "metadata", "deletionTimestamp") is not None:
        return "Terminating"
    init_detail = _init_detail(raw)
    if init_detail is not None:
        return init_detail
    status = _map(raw.get("status"))
    phase = _str(status.get("phase"))
    if phase in ("Running", "Pending"):
        for entry in _seq(status.get("containerStatuses")):
            container = _map(entry)
            if container.get("ready") is True:
                continue
            detail = _state_detail(container)
            if detail is not None:
                return detail
    reason = _str(status.get("reason"))
    if reason is not None:
        return reason
    return "Unknown" if phase is None else phase


def _conditions(raw: Mapping[str, object]) -> tuple[str, ...]:
    lines: list[str] = []
    for entry in _seq(_get(raw, "status", "conditions")):
        condition = _map(entry)
        kind = _text(condition.get("type"), "Unknown")
        line = f"{kind}: {_text(condition.get('status'), 'Unknown')}"
        reason = _str(condition.get("reason"))
        lines.append(line if reason is None else f"{line} ({reason})")
    return tuple(lines)


def _owners(raw: Mapping[str, object]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for entry in _seq(_get(raw, "metadata", "ownerReferences")):
        owner = _map(entry)
        kind, name = _str(owner.get("kind")), _str(owner.get("name"))
        if kind is not None and name is not None:
            found.append((kind, name))
    return found


def _controller_owner(raw: Mapping[str, object]) -> tuple[str, str] | None:
    for entry in _seq(_get(raw, "metadata", "ownerReferences")):
        owner = _map(entry)
        kind, name = _str(owner.get("kind")), _str(owner.get("name"))
        if owner.get("controller") is not False and kind is not None and name is not None:
            return kind, name
    return None


def _parse_pod(raw: Mapping[str, object], context: _ParseContext) -> PodRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    spec, status = _map(raw.get("spec")), _map(raw.get("status"))
    containers = _containers(raw)
    init_containers = [_map(item) for item in _seq(spec.get("initContainers"))]
    ephemeral_containers = [_map(item) for item in _seq(spec.get("ephemeralContainers"))]
    statuses = [_map(entry) for entry in _seq(status.get("containerStatuses"))]
    usage = () if context.metrics is None else tuple(context.metrics.values())
    requests, limits = _declared(containers, "requests"), _declared(containers, "limits")
    priority = spec.get("priority")
    return PodRow(
        name=name,
        ready_count=sum(1 for item in statuses if item.get("ready") is True),
        total_count=len(statuses) or len(containers),
        status=_pod_status(raw),
        restarts=sum(_int(item.get("restartCount")) for item in statuses),
        age_seconds=context.age(raw),
        containers=_names(containers),
        cpu_use_m=_sum(usage, "cpu", parse_cpu_millicores),
        cpu_req_m=_sum(requests, "cpu", parse_cpu_millicores),
        cpu_lim_m=_sum(limits, "cpu", parse_cpu_millicores),
        mem_use_b=_sum(usage, "memory", parse_memory_bytes),
        mem_req_b=_sum(requests, "memory", parse_memory_bytes),
        mem_lim_b=_sum(limits, "memory", parse_memory_bytes),
        node=_text(spec.get("nodeName")),
        pod_ip=_text(status.get("podIP")),
        host_ip=_text(status.get("hostIP")),
        qos_class=_text(status.get("qosClass")),
        priority=str(priority) if isinstance(priority, int) else "-",
        created=_text(_get(raw, "metadata", "creationTimestamp")),
        started=_text(status.get("startTime")),
        conditions=_conditions(raw),
        owners=tuple(f"{kind.lower()}/{owner}" for kind, owner in _owners(raw)),
        init_containers=_names(init_containers),
        ephemeral_containers=_names(ephemeral_containers),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def container_rows(raw: Mapping[str, object]) -> list[ContainerRow]:
    """Flatten one pod's containers into rows for the CONTAINERS view."""
    return _container_rows(raw)


def _container_rows(raw: Mapping[str, object]) -> list[ContainerRow]:
    """Flatten one pod's regular, init, and ephemeral containers into rows."""
    pod_name = _str(_get(raw, "metadata", "name"))
    if pod_name is None:
        return []
    namespace = _text(_get(raw, "metadata", "namespace"), "")
    spec = _map(raw.get("spec"))
    groups = (
        (_containers(raw), "containerStatuses", "container"),
        (
            [_map(item) for item in _seq(spec.get("initContainers"))],
            "initContainerStatuses",
            "init",
        ),
        (
            [_map(item) for item in _seq(spec.get("ephemeralContainers"))],
            "ephemeralContainerStatuses",
            "ephemeral",
        ),
    )
    rows: list[ContainerRow] = []
    for containers, status_field, container_kind in groups:
        statuses = _statuses_for(raw, status_field)
        for container in containers:
            name = _str(container.get("name"))
            if name is None:
                continue
            status = statuses.get(name, {})
            requests = _declared([container], "requests")
            rows.append(
                ContainerRow(
                    name=name,
                    pod=pod_name,
                    ready=status.get("ready") is True,
                    state=_container_state(status),
                    restarts=_int(status.get("restartCount")),
                    image=_text(container.get("image")),
                    cpu_req_m=_sum(requests, "cpu", parse_cpu_millicores),
                    mem_req_b=_sum(requests, "memory", parse_memory_bytes),
                    container_kind=container_kind,
                    namespace=namespace,
                )
            )
    return rows


def _parse_containers(raw: Mapping[str, object], _context: _ParseContext) -> ContainerRow | None:
    rows = _container_rows(raw)
    return rows[0] if rows else None


def _parse_deployment(raw: Mapping[str, object], context: _ParseContext) -> DeploymentRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    containers = _containers(raw)
    requests = _declared(containers, "requests")
    return DeploymentRow(
        name=name,
        ready_count=_int(_get(raw, "status", "readyReplicas")),
        desired_count=_int(_get(raw, "spec", "replicas"), 1),
        up_to_date=_int(_get(raw, "status", "updatedReplicas")),
        available=_int(_get(raw, "status", "availableReplicas")),
        age_seconds=context.age(raw),
        containers=_names(containers),
        cpu_req_m=_sum(requests, "cpu", parse_cpu_millicores),
        mem_req_b=_sum(requests, "memory", parse_memory_bytes),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def _parse_statefulset(raw: Mapping[str, object], context: _ParseContext) -> StatefulSetRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    containers = _containers(raw)
    requests = _declared(containers, "requests")
    return StatefulSetRow(
        name=name,
        ready_count=_int(_get(raw, "status", "readyReplicas")),
        desired_count=_int(_get(raw, "spec", "replicas"), 1),
        updated=_int(_get(raw, "status", "updatedReplicas")),
        current=_int(_get(raw, "status", "currentReplicas")),
        age_seconds=context.age(raw),
        containers=_names(containers),
        cpu_req_m=_sum(requests, "cpu", parse_cpu_millicores),
        mem_req_b=_sum(requests, "memory", parse_memory_bytes),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def _join_limited(parts: Sequence[str], limit: int) -> str:
    return "-" if not parts else _short(",".join(parts), limit)


def _selector_text(selector: Mapping[str, object]) -> str:
    pairs = [f"{key}={value}" for key, value in sorted(selector.items()) if isinstance(value, str)]
    return _join_limited(pairs, MAX_SELECTOR)


def _parse_service(raw: Mapping[str, object], context: _ParseContext) -> ServiceRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    ports: list[str] = []
    for entry in _seq(spec.get("ports")):
        port = _map(entry)
        number = port.get("port")
        if isinstance(number, int) and not isinstance(number, bool):
            ports.append(f"{number}/{_text(port.get('protocol'), 'TCP')}")
    return ServiceRow(
        name=name,
        service_type=_text(spec.get("type"), "ClusterIP"),
        cluster_ip=_text(spec.get("clusterIP")),
        ports=_join_limited(ports, MAX_PORTS),
        age_seconds=context.age(raw),
        selector=_selector_text(_map(spec.get("selector"))),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def _parse_pvc(raw: Mapping[str, object], context: _ParseContext) -> PvcRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    modes = [mode for mode in _seq(spec.get("accessModes")) if isinstance(mode, str)]
    return PvcRow(
        name=name,
        status=_text(_get(raw, "status", "phase"), "Unknown"),
        volume=_text(spec.get("volumeName")),
        capacity=_text(_get(raw, "status", "capacity", "storage")),
        access=_join_limited(modes, MAX_ACCESS_MODES),
        storage_class=_text(spec.get("storageClassName")),
        age_seconds=context.age(raw),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def _parse_secret(raw: Mapping[str, object], context: _ParseContext) -> SecretRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    return SecretRow(
        name=name,
        secret_type=_text(raw.get("type"), "Opaque"),
        data_items=len(_map(raw.get("data"))),
        immutable=raw.get("immutable") is True,
        age_seconds=context.age(raw),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def _parse_configmap(raw: Mapping[str, object], context: _ParseContext) -> ConfigMapRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    return ConfigMapRow(
        name=name,
        data_items=len(_map(raw.get("data"))) + len(_map(raw.get("binaryData"))),
        immutable=raw.get("immutable") is True,
        age_seconds=context.age(raw),
        namespace=_text(_get(raw, "metadata", "namespace"), ""),
    )


def _parse_namespace(raw: Mapping[str, object], context: _ParseContext) -> NamespaceRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    return NamespaceRow(
        name=name,
        status=_text(_get(raw, "status", "phase"), "Active"),
        age_seconds=context.age(raw),
        current=name == context.current_namespace,
        hidden=is_namespace_hidden(name, context.hidden_patterns),
    )


def _parse_crd(raw: Mapping[str, object], context: _ParseContext) -> CrdRow | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    names = _map(spec.get("names"))
    chosen = preferred_crd_version(_seq(spec.get("versions")))
    version = "-" if chosen is None else _text(chosen.get("name"))
    return CrdRow(
        name=name,
        group=_text(spec.get("group")),
        version=version,
        crd_kind=_text(names.get("kind")),
        plural=_text(names.get("plural")),
        scope=_text(spec.get("scope"), "Namespaced"),
        age_seconds=context.age(raw),
    )


_RowParser: TypeAlias = "Callable[[Mapping[str, object], _ParseContext], ResourceRow | None]"

_ROW_PARSERS: Mapping[ExplorerView, _RowParser] = {
    ExplorerView.PODS: _parse_pod,
    ExplorerView.CONTAINERS: _parse_containers,
    ExplorerView.DEPLOYMENTS: _parse_deployment,
    ExplorerView.STATEFULSETS: _parse_statefulset,
    ExplorerView.SERVICES: _parse_service,
    ExplorerView.PVC: _parse_pvc,
    ExplorerView.SECRETS: _parse_secret,
    ExplorerView.CONFIGMAPS: _parse_configmap,
    ExplorerView.NAMESPACES: _parse_namespace,
    ExplorerView.CRDS: _parse_crd,
    ExplorerView.JOBS: lambda raw, ctx: parse_job(raw, ctx.now),
    ExplorerView.CRONJOBS: lambda raw, ctx: parse_cronjob(raw, ctx.now),
    ExplorerView.DAEMONSETS: lambda raw, ctx: parse_daemonset(raw, ctx.now),
    ExplorerView.REPLICASETS: lambda raw, ctx: parse_replicaset(raw, ctx.now),
    ExplorerView.NODES: lambda raw, ctx: parse_node(raw, ctx.now, metrics=ctx.node_metrics),
    ExplorerView.INGRESSES: lambda raw, ctx: parse_ingress(raw, ctx.now),
    ExplorerView.HPA: lambda raw, ctx: parse_hpa(raw, ctx.now),
    ExplorerView.PV: lambda raw, ctx: parse_pv(raw, ctx.now),
    ExplorerView.STORAGECLASSES: lambda raw, ctx: parse_storageclass(raw, ctx.now),
    ExplorerView.ENDPOINTS: lambda raw, ctx: parse_endpointslice(raw, ctx.now),
    ExplorerView.PDB: lambda raw, ctx: parse_pdb(raw, ctx.now),
    ExplorerView.NETPOL: lambda raw, ctx: parse_netpol(raw, ctx.now),
    ExplorerView.SERVICEACCOUNTS: lambda raw, ctx: parse_serviceaccount(raw, ctx.now),
    ExplorerView.ROLES: lambda raw, ctx: parse_role(raw, ctx.now),
    ExplorerView.CLUSTERROLES: lambda raw, ctx: parse_clusterrole(raw, ctx.now),
    ExplorerView.ROLEBINDINGS: lambda raw, ctx: parse_rolebinding(raw, ctx.now),
    ExplorerView.CLUSTERROLEBINDINGS: lambda raw, ctx: parse_clusterrolebinding(raw, ctx.now),
}


def parse_row(
    view: ViewId,
    raw: Mapping[str, object],
    *,
    now: datetime | None = None,
    current_namespace: str | None = None,
    hidden_patterns: Sequence[str] = (),
    metrics: Mapping[str, Mapping[str, str]] | None = None,
    node_metrics: Mapping[str, str] | None = None,
) -> ResourceRow | None:
    """Parse one raw API object into a typed row (``None`` when unusable)."""
    resolved_now = datetime.now(UTC) if now is None else now
    if not isinstance(view, ExplorerView):
        extra = get_registry().get_view(view)
        if extra is None:
            raise ValueError(f"{view} rows are not Kubernetes resources")
        return extra.parse_row(raw, resolved_now)
    parser = _ROW_PARSERS.get(view)
    if parser is None:
        raise ValueError(f"{view.value} rows are not Kubernetes resources")
    context = _ParseContext(
        now=resolved_now,
        current_namespace=current_namespace,
        hidden_patterns=hidden_patterns,
        metrics=metrics,
        node_metrics=node_metrics,
    )
    return parser(raw, context)


def _resource_version(payload: Mapping[str, object]) -> str:
    return _str(_get(payload, "metadata", "resourceVersion"), "") or ""


async def _pod_metrics(
    client: KubeTransport,
    namespace: str | None,
) -> dict[str, Mapping[str, Mapping[str, str]]]:
    """Pod metrics by pod name (or ``ns/name`` when ``namespace`` is ``None``)."""
    if client.metrics_unavailable_until > time.monotonic():
        return {}
    path = (
        f"{METRICS_API}/pods" if namespace is None else f"{METRICS_API}/namespaces/{namespace}/pods"
    )
    try:
        payload = await client.get_json(path)
    except KubeApiError as error:
        if error.status in (403, 404):
            client.metrics_unavailable_until = time.monotonic() + METRICS_RETRY_SECONDS
        else:
            logger.debug("Pod metrics unavailable: %s", error.message)
        return {}
    collected: dict[str, Mapping[str, Mapping[str, str]]] = {}
    for entry in _seq(payload.get("items")):
        item = _map(entry)
        pod_name = _str(_get(item, "metadata", "name"))
        if pod_name is None:
            continue
        containers: dict[str, Mapping[str, str]] = {}
        for usage in _seq(item.get("containers")):
            container = _map(usage)
            container_name = _str(container.get("name"))
            values = {
                key: value
                for key, value in _map(container.get("usage")).items()
                if isinstance(value, str)
            }
            if container_name is not None and values:
                containers[container_name] = values
        item_ns = _str(_get(item, "metadata", "namespace"), "") or ""
        key = f"{item_ns}/{pod_name}" if namespace is None and item_ns else pod_name
        collected[key] = containers
    return collected


async def _node_metrics(client: KubeTransport) -> dict[str, Mapping[str, str]]:
    """Node metrics by node name (empty when metrics-server is unavailable)."""
    if client.metrics_unavailable_until > time.monotonic():
        return {}
    try:
        payload = await client.get_json(f"{METRICS_API}/nodes")
    except KubeApiError as error:
        if error.status in (403, 404):
            client.metrics_unavailable_until = time.monotonic() + METRICS_RETRY_SECONDS
        else:
            logger.debug("Node metrics unavailable: %s", error.message)
        return {}
    return parse_node_metrics(payload)


async def list_resources(
    client: KubeTransport,
    view: ViewId,
    namespace: str | None,
    *,
    current_namespace: str | None = None,
    hidden_patterns: Sequence[str] = (),
    show_hidden: bool = False,
    container_pod_name: str | None = None,
    label_selector: str | None = None,
    field_selector: str | None = None,
    config_file: str | None = None,
    favorite_contexts: Sequence[str] = (),
    favorite_namespaces: Sequence[str] = (),
) -> ListResult[ResourceRow]:
    """List one explorer view for a namespace (or all namespaces when ``None``)."""
    if view == ExplorerView.CONTEXTS:
        context_rows = load_context_summaries(config_file)
        context_favorites = {name.strip() for name in favorite_contexts if name.strip()}
        if context_favorites:
            context_rows = [
                replace(row, favorite=row.name in context_favorites) for row in context_rows
            ]
            context_rows.sort(key=lambda row: (not row.favorite, row.name.lower()))
        return ListResult(items=list(context_rows), resource_version="")
    spec = resource_spec(view)
    if view == ExplorerView.CONTAINERS:
        return await _list_containers(client, namespace, pod_name=container_pod_name)
    path = resource_path(spec, namespace)
    params: dict[str, str] = dict(spec.list_params)
    if label_selector is not None and label_selector != "":
        params["labelSelector"] = label_selector
    if field_selector is not None and field_selector != "":
        params["fieldSelector"] = field_selector
    list_coro = client.get_json(path, params=params) if params else client.get_json(path)
    metrics: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None
    node_metrics: Mapping[str, Mapping[str, str]] | None = None
    payload: dict[str, object]
    if view == ExplorerView.PODS:
        payload, metrics = await asyncio.gather(list_coro, _pod_metrics(client, namespace))
    elif view == ExplorerView.NODES:
        payload, node_metrics = await asyncio.gather(list_coro, _node_metrics(client))
    else:
        payload = await list_coro
    if not isinstance(view, ExplorerView):
        extra = get_registry().get_view(view)
        if extra is not None and extra.list_rows is not None:
            raw_items = [_map(entry) for entry in _seq(payload.get("items"))]
            rows = extra.list_rows(raw_items, datetime.now(UTC))
            extra_raw: dict[str, dict[str, object]] = {
                (
                    f"{row.namespace}/{row.name}"
                    if namespace is None and spec.namespaced and row.namespace
                    else row.name
                ): dict(row.raw)
                for row in rows
            }
            return ListResult(
                items=list(rows),
                resource_version=_resource_version(payload),
                raw_by_key=extra_raw,
            )
    items, raw_by_key = _parse_listed_rows(
        view,
        payload,
        spec,
        namespace,
        current_namespace=current_namespace,
        hidden_patterns=hidden_patterns,
        show_hidden=show_hidden,
        metrics=metrics,
        node_metrics=node_metrics,
    )
    if view == ExplorerView.NAMESPACES:
        namespace_favorites = {name.strip() for name in favorite_namespaces if name.strip()}
        if namespace_favorites:
            items = [
                replace(row, favorite=row.name in namespace_favorites)
                if isinstance(row, NamespaceRow)
                else row
                for row in items
            ]
            items.sort(
                key=lambda row: (
                    not (row.favorite if isinstance(row, NamespaceRow) else False),
                    row.name.lower(),
                )
            )
    return ListResult(
        items=items,
        resource_version=_resource_version(payload),
        raw_by_key=raw_by_key,
    )


def _parse_listed_rows(
    view: ViewId,
    payload: Mapping[str, object],
    spec: ResourceApiSpec,
    namespace: str | None,
    *,
    current_namespace: str | None,
    hidden_patterns: Sequence[str],
    show_hidden: bool,
    metrics: Mapping[str, Mapping[str, Mapping[str, str]]] | None,
    node_metrics: Mapping[str, Mapping[str, str]] | None,
) -> tuple[list[ResourceRow], dict[str, dict[str, object]]]:
    items: list[ResourceRow] = []
    raw_by_key: dict[str, dict[str, object]] = {}
    for entry in _seq(payload.get("items")):
        raw = _map(entry)
        name = _str(_get(raw, "metadata", "name"))
        row_ns = _str(_get(raw, "metadata", "namespace"), "") or ""
        metrics_key = (
            f"{row_ns}/{name}"
            if view == ExplorerView.PODS and namespace is None and row_ns and name is not None
            else name
        )
        usage = None if metrics is None or metrics_key is None else metrics.get(metrics_key)
        node_usage = None if node_metrics is None or name is None else node_metrics.get(name)
        try:
            row = parse_row(
                view,
                raw,
                current_namespace=current_namespace,
                hidden_patterns=hidden_patterns,
                metrics=usage,
                node_metrics=node_usage,
            )
        except (KeyError, TypeError, ValueError) as error:
            logger.warning(
                "Skipping malformed %s %s: %s", _view_label(view), _text(name, "?"), error
            )
            continue
        if isinstance(row, NamespaceRow) and row.hidden and not row.current and not show_hidden:
            continue
        if row is not None:
            items.append(row)
            if name is not None:
                raw_key = (
                    f"{row_ns}/{name}" if namespace is None and spec.namespaced and row_ns else name
                )
                raw_by_key[raw_key] = dict(raw)
    return items, raw_by_key


async def _list_containers(
    client: KubeTransport,
    namespace: str | None,
    *,
    pod_name: str | None,
) -> ListResult[ResourceRow]:
    spec = resource_spec(ExplorerView.CONTAINERS)
    if pod_name is not None:
        raw = await client.get_json(resource_path(spec, namespace, pod_name))
        rows: list[ResourceRow] = []
        rows.extend(_container_rows(raw))
        return ListResult(
            items=rows,
            resource_version=_resource_version(raw),
            raw_by_key={pod_name: dict(raw)},
        )
    payload = await client.get_json(resource_path(spec, namespace))
    items: list[ResourceRow] = []
    raw_by_key: dict[str, dict[str, object]] = {}
    for entry in _seq(payload.get("items")):
        raw = _map(entry)
        items.extend(_container_rows(raw))
        if (name := _str(_get(raw, "metadata", "name"))) is not None:
            row_ns = _str(_get(raw, "metadata", "namespace"), "") or ""
            raw_key = f"{row_ns}/{name}" if namespace is None and row_ns else name
            raw_by_key[raw_key] = dict(raw)
    return ListResult(
        items=items,
        resource_version=_resource_version(payload),
        raw_by_key=raw_by_key,
    )


async def list_namespaces(
    client: KubeTransport,
    *,
    hidden_patterns: Sequence[str] = (),
    protected: Sequence[str] | None = None,
) -> list[str]:
    """Namespace names, minus the hidden ones (``protected`` always survive)."""
    payload = await client.get_json(resource_path(resource_spec(ExplorerView.NAMESPACES), None))
    keep = set(protected or ())
    names = [
        name
        for name in (_str(_get(entry, "metadata", "name")) for entry in _seq(payload.get("items")))
        if name is not None and (name in keep or not is_namespace_hidden(name, hidden_patterns))
    ]
    return sorted(names)


async def read_resource_raw(
    client: KubeTransport,
    view: ViewId,
    namespace: str,
    name: str,
) -> dict[str, object]:
    """Read one resource's raw JSON."""
    return await client.get_json(resource_path(resource_spec(view), namespace, name))


def dump_resource_yaml(raw: Mapping[str, object], *, strip_managed_fields: bool = False) -> str:
    """Serialize one Kubernetes object as YAML (full fidelity, C-accelerated dump)."""
    payload = dict(raw)
    if strip_managed_fields and isinstance(metadata := payload.get("metadata"), Mapping):
        payload["metadata"] = {
            key: value for key, value in metadata.items() if key != "managedFields"
        }
    return str(yaml.dump(payload, Dumper=_SAFE_DUMPER, default_flow_style=False, sort_keys=False))


async def get_resource_yaml(
    client: KubeTransport,
    view: ViewId,
    namespace: str,
    name: str,
    *,
    strip_managed_fields: bool = False,
) -> str:
    """The resource's manifest as YAML (full fidelity, C-accelerated dump)."""
    return dump_resource_yaml(
        await read_resource_raw(client, view, namespace, name),
        strip_managed_fields=strip_managed_fields,
    )


def decode_secret_entries(raw: Mapping[str, object]) -> list[tuple[str, str, bool]]:
    """Decode Secret ``data`` and ``stringData`` as sorted ``(key, value, is_binary_or_err)``.

    When a key is present in both ``data`` and ``stringData``, ``data`` takes precedence.
    """
    data = _map(raw.get("data"))
    string_data = _map(raw.get("stringData"))
    entries: list[tuple[str, str, bool]] = []
    for key in sorted({*data, *string_data}):
        if key in data:
            encoded = data[key]
            if not isinstance(encoded, str):
                entries.append((key, "<invalid base64>", True))
                continue
            try:
                decoded_bytes = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                entries.append((key, "<invalid base64>", True))
                continue
            try:
                entries.append((key, decoded_bytes.decode("utf-8", errors="strict"), False))
            except UnicodeDecodeError:
                entries.append((key, f"<binary: {len(decoded_bytes)} bytes>", True))
        else:
            value = string_data[key]
            entries.append((key, value if isinstance(value, str) else str(value), False))
    return entries


def format_configmap_entries(raw: Mapping[str, object]) -> list[tuple[str, str, bool]]:
    """Format ConfigMap ``data`` and ``binaryData`` as sorted ``(key, value, is_binary)``.

    When a key is present in both ``data`` and ``binaryData``, ``data`` takes precedence.
    """
    data = _map(raw.get("data"))
    binary_data = _map(raw.get("binaryData"))
    entries: list[tuple[str, str, bool]] = []
    for key in sorted({*data, *binary_data}):
        if key in data:
            value = data[key]
            entries.append((key, value if isinstance(value, str) else str(value), False))
        else:
            encoded = binary_data[key]
            if isinstance(encoded, str):
                try:
                    size = len(base64.b64decode(encoded, validate=True))
                except (binascii.Error, ValueError):
                    size = len(encoded)
            else:
                size = 0
            entries.append((key, f"<binary: {size} bytes>", True))
    return entries


def _event_summary(raw: Mapping[str, object], now: datetime) -> EventSummary | None:
    name = _str(_get(raw, "metadata", "name"))
    if name is None:
        return None
    stamps = (
        raw.get("eventTime"),
        raw.get("lastTimestamp"),
        _get(raw, "metadata", "creationTimestamp"),
    )
    first = next((stamp for stamp in stamps if isinstance(stamp, str) and stamp), None)
    age = parse_iso_age_seconds(first, now)
    return EventSummary(
        name=name,
        event_type=_text(raw.get("type"), "Normal"),
        reason=_text(raw.get("reason"), ""),
        message=_text(raw.get("message"), ""),
        age_seconds=0 if age is None else age,
        object_kind=_text(_get(raw, "involvedObject", "kind"), ""),
        object_name=_text(_get(raw, "involvedObject", "name"), ""),
        count=_int(raw.get("count"), 1),
    )


def parse_event_summary(
    raw: Mapping[str, object], now: datetime | None = None
) -> EventSummary | None:
    """Parse one raw event object into a summary (``None`` when it has no name)."""
    resolved_now = datetime.now(UTC) if now is None else now
    return _event_summary(raw, resolved_now)


def events_path(namespace: str | None) -> str:
    """The events collection path for a namespace (cluster-wide when ``None``)."""
    if namespace is None or not namespace.strip():
        return f"{CORE_API}/events"
    return f"{CORE_API}/namespaces/{namespace}/events"


async def list_events_with_version(
    client: KubeTransport,
    namespace: str | None,
    *,
    field_selector: str | None = None,
) -> tuple[list[EventSummary], str]:
    """Events oldest-first (the key ``_events`` always used), plus the resource version."""
    params = None if field_selector is None else {"fieldSelector": field_selector}
    payload = await client.get_json(events_path(namespace), params=params)
    now = datetime.now(UTC)
    events = [
        event
        for event in (_event_summary(_map(entry), now) for entry in _seq(payload.get("items")))
        if event is not None
    ]
    events.sort(key=lambda event: (-(event.age_seconds or 0), event.name))
    return events, _resource_version(payload)


async def _events(
    client: KubeTransport,
    namespace: str,
    field_selector: str | None,
) -> list[EventSummary]:
    events, _ = await list_events_with_version(client, namespace, field_selector=field_selector)
    return events


async def get_resource_events(
    client: KubeTransport,
    view: ViewId,
    namespace: str,
    name: str,
) -> list[EventSummary]:
    """Events for one object, matched on its real Kubernetes kind."""
    events, _ = await get_resource_events_with_version(client, view, namespace, name)
    return events


async def get_resource_events_with_version(
    client: KubeTransport,
    view: ViewId,
    namespace: str,
    name: str,
) -> tuple[list[EventSummary], str]:
    """Events for one object (matched on its kind), plus the listing's resource version."""
    selector = f"involvedObject.name={name},involvedObject.kind={resource_spec(view).k8s_kind}"
    return await list_events_with_version(client, namespace, field_selector=selector)


async def list_namespace_events(client: KubeTransport, namespace: str) -> list[EventSummary]:
    """Every event in a namespace, oldest first."""
    return await _events(client, namespace, None)


async def delete_resource(
    client: KubeTransport,
    view: ViewId,
    namespace: str,
    name: str,
) -> None:
    """Delete one object (deleting a container row deletes its pod)."""
    spec = resource_spec(view)
    if not spec.deletable:
        raise ValueError(f"Delete is not supported for {_view_label(view)}")
    await client.delete(resource_path(spec, namespace, name))


def rollout_restart_patch(now: datetime | None = None) -> dict[str, object]:
    """The kubectl rollout-restart patch body."""
    timestamp = datetime.now(UTC) if now is None else now
    annotations = {RESTART_ANNOTATION: timestamp.isoformat()}
    return {"spec": {"template": {"metadata": {"annotations": annotations}}}}


async def restart_resource(
    client: KubeTransport,
    view: ExplorerView,
    namespace: str,
    name: str,
) -> None:
    """Rollout-restart a deployment or statefulset."""
    spec = resource_spec(view)
    if not spec.restartable:
        raise ValueError(f"Restart is not supported for {view.value}")
    await client.patch_json(
        resource_path(spec, namespace, name),
        rollout_restart_patch(),
        content_type=STRATEGIC_MERGE_PATCH,
    )


async def delete_pods(
    client: KubeTransport,
    namespace: str,
    names: Sequence[str],
    *,
    max_concurrency: int = 10,
) -> DeletePodsResult:
    """Delete many pods concurrently, collecting per-pod failures."""
    unique = sorted({name for name in names if name})
    if not unique:
        return DeletePodsResult(deleted=(), failed=())
    semaphore = asyncio.Semaphore(max_concurrency)
    prefix = f"{CORE_API}/namespaces/{namespace}/pods/"

    async def _delete_one(name: str) -> str:
        async with semaphore:
            await client.delete(f"{prefix}{name}")
        return name

    results = await asyncio.gather(*(_delete_one(name) for name in unique), return_exceptions=True)
    deleted: list[str] = []
    failed: list[tuple[str, str]] = []
    for name, result in zip(unique, results, strict=True):
        if isinstance(result, BaseException):
            failed.append((name, str(result)))
        else:
            deleted.append(name)
    return DeletePodsResult(deleted=tuple(deleted), failed=tuple(failed))


def _log_params(
    *,
    container_name: str | None,
    since_seconds: int | None,
    timestamps: bool,
    tail_lines: int | None,
    follow: bool,
    limit_bytes: int | None = None,
    previous: bool = False,
) -> dict[str, str]:
    params = {"follow": str(follow).lower(), "timestamps": str(timestamps).lower()}
    extras = {
        "container": container_name,
        "sinceSeconds": since_seconds,
        "tailLines": tail_lines,
        "limitBytes": limit_bytes,
    }
    params.update({key: str(value) for key, value in extras.items() if value is not None})
    if previous:
        params["previous"] = "true"
    return params


async def read_pod_logs(
    client: KubeTransport,
    namespace: str,
    pod_name: str,
    *,
    container_name: str | None = None,
    tail_lines: int = 500,
    since_seconds: int | None = None,
    timestamps: bool = False,
    limit_bytes: int | None = 5 * 1024 * 1024,
    previous: bool = False,
) -> str:
    """Read the tail of a pod's log."""
    params = _log_params(
        container_name=container_name,
        since_seconds=since_seconds,
        timestamps=timestamps,
        tail_lines=tail_lines,
        follow=False,
        limit_bytes=limit_bytes,
        previous=previous,
    )
    return await client.get_text(
        f"{CORE_API}/namespaces/{namespace}/pods/{pod_name}/log", params=params
    )


async def stream_pod_logs(
    client: KubeTransport,
    namespace: str,
    pod_name: str,
    *,
    container_name: str | None = None,
    since_seconds: int | None = None,
    timestamps: bool = False,
    tail_lines: int | None = None,
    follow: bool = True,
) -> AsyncIterator[str]:
    """Follow a pod's log line by line."""
    params = _log_params(
        container_name=container_name,
        since_seconds=since_seconds,
        timestamps=timestamps,
        tail_lines=tail_lines,
        follow=follow,
    )
    async for line in client.stream_lines(
        f"{CORE_API}/namespaces/{namespace}/pods/{pod_name}/log", params=params
    ):
        yield line


async def list_pods_for_workload(
    client: KubeTransport,
    namespace: str,
    view: ExplorerView,
    name: str,
) -> list[str]:
    """The names of the pods selected by a deployment/statefulset."""
    raw = await read_resource_raw(client, view, namespace, name)
    labels = _map(_get(raw, "spec", "selector", "matchLabels"))
    selector = ",".join(
        f"{key}={value}" for key, value in sorted(labels.items()) if isinstance(value, str)
    )
    if not selector and view is ExplorerView.JOBS:
        selector = f"job-name={name}"
    if not selector:
        return []
    payload = await client.get_json(
        resource_path(resource_spec(ExplorerView.PODS), namespace),
        params={"labelSelector": selector},
    )
    names = (_str(_get(entry, "metadata", "name")) for entry in _seq(payload.get("items")))
    return sorted(name for name in names if name is not None)


async def get_pod_workload(
    client: KubeTransport,
    namespace: str,
    pod_name: str,
    *,
    raw_pod: Mapping[str, object] | None = None,
) -> tuple[ExplorerView, str] | None:
    """Resolve the workload owning a pod, following ReplicaSet to Deployment."""
    raw = (
        await read_resource_raw(client, ExplorerView.PODS, namespace, pod_name)
        if raw_pod is None
        else raw_pod
    )
    owner = _controller_owner(raw)
    if owner is None:
        return None
    kind, name = owner
    if kind == "Deployment":
        return (ExplorerView.DEPLOYMENTS, name)
    if kind == "StatefulSet":
        return (ExplorerView.STATEFULSETS, name)
    if kind == "DaemonSet":
        return (ExplorerView.DAEMONSETS, name)
    if kind == "Job":
        return (ExplorerView.JOBS, name)
    if kind != "ReplicaSet":
        return None
    replica_set = await client.get_json(f"{APPS_API}/namespaces/{namespace}/replicasets/{name}")
    parent = _controller_owner(replica_set)
    if parent is None or parent[0] != "Deployment":
        return None
    return (ExplorerView.DEPLOYMENTS, parent[1])


async def trigger_cronjob(
    client: KubeTransport,
    namespace: str,
    name: str,
    *,
    raw_cronjob: Mapping[str, object] | None = None,
) -> str:
    """Create a Job from a CronJob's jobTemplate, returning its name."""
    raw = (
        await read_resource_raw(client, ExplorerView.CRONJOBS, namespace, name)
        if raw_cronjob is None
        else raw_cronjob
    )
    manifest = build_cronjob_manual_job(raw)
    created = await client.post_json(f"{BATCH_API}/namespaces/{namespace}/jobs", manifest)
    return _str(_get(created, "metadata", "name")) or str(_get(manifest, "metadata", "name"))


async def set_cronjob_suspended(
    client: KubeTransport,
    namespace: str,
    name: str,
    *,
    suspend: bool,
) -> dict[str, object]:
    """Patch a CronJob's ``spec.suspend`` flag."""
    return await client.patch_json(
        resource_path(resource_spec(ExplorerView.CRONJOBS), namespace, name),
        {"spec": {"suspend": suspend}},
    )


def _render_block(title: str, fields: Sequence[tuple[str, str]]) -> str:
    width = max((len(label) for label, _ in fields), default=0)
    lines = [title]
    lines.extend(f"{label.ljust(width)}  {value}" for label, value in fields)
    return "\n".join(lines)


def _use_limit(
    use: int | None,
    request: int | None,
    limit: int | None,
    fmt: Callable[[int | None], str],
) -> str:
    """``use/request  lim <limit>`` for one resource, with the limit percentage."""
    pct = None if use is None or limit is None else usage_percent(use, limit)
    suffix = "" if pct is None else f" ({pct}%)"
    return f"{format_use_req(use, request, fmt)}  lim {fmt(limit)}{suffix}"


def _request_limit(
    requests: Sequence[Mapping[str, object]],
    limits: Sequence[Mapping[str, object]],
    key: str,
    parser: Callable[[object], int | None],
    fmt: Callable[[int | None], str],
) -> str:
    """``req <sum>  lim <sum>`` for one resource of one container."""
    return f"req {fmt(_sum(requests, key, parser))}  lim {fmt(_sum(limits, key, parser))}"


def _workload_fields(row: DeploymentRow | StatefulSetRow) -> list[tuple[str, str]]:
    scaled = (
        (("up-to-date", str(row.up_to_date)), ("available", str(row.available)))
        if isinstance(row, DeploymentRow)
        else (("updated", str(row.updated)), ("current", str(row.current)))
    )
    return [
        ("ready", f"{row.ready_count}/{row.desired_count}"),
        *scaled,
        ("age", format_age(row.age_seconds)),
        ("containers", ", ".join(row.containers) or "-"),
        ("cpu", f"req {format_cpu(row.cpu_req_m)}"),
        ("memory", f"req {format_memory(row.mem_req_b)}"),
    ]


def _special_detail_fields(row: ResourceRow) -> list[tuple[str, str]] | None:
    match row:
        case JobRow() | CronJobRow() | DaemonSetRow() | ReplicaSetRow():
            return workload_detail_fields(row)
        case (
            NodeRow()
            | IngressRow()
            | HpaRow()
            | PvRow()
            | StorageClassRow()
            | EndpointSliceRow()
            | PdbRow()
            | NetPolRow()
            | ServiceAccountRow()
            | RoleRow()
            | ClusterRoleRow()
            | RoleBindingRow()
            | ClusterRoleBindingRow()
        ):
            return cluster_detail_fields(row)
        case CustomRow():
            return list(row.details) or [("kind", row.kind)]
        case ContextRow():
            return _context_fields(row)
        case _:
            return None


def _detail_fields(row: ResourceRow) -> list[tuple[str, str]]:
    """The label/value pairs of the detail pane for one row variant."""
    special = _special_detail_fields(row)
    if special is not None:
        return special
    match row:
        case PodRow():
            fields = [
                ("status", row.status),
                ("ready", f"{row.ready_count}/{row.total_count}"),
                ("restarts", str(row.restarts)),
                ("age", format_age(row.age_seconds)),
                ("node", row.node),
                ("pod ip", row.pod_ip),
                ("host ip", row.host_ip),
                ("qos", row.qos_class),
                ("priority", row.priority),
                ("containers", ", ".join(row.containers) or "-"),
                ("cpu", _use_limit(row.cpu_use_m, row.cpu_req_m, row.cpu_lim_m, format_cpu)),
                ("memory", _use_limit(row.mem_use_b, row.mem_req_b, row.mem_lim_b, format_memory)),
                ("created", row.created),
                ("started", row.started),
                ("conditions", "; ".join(row.conditions) or "-"),
                ("owners", ", ".join(row.owners) or "-"),
            ]
        case DeploymentRow() | StatefulSetRow():
            fields = _workload_fields(row)
        case ContainerRow():
            fields = [
                ("pod", row.pod),
                ("ready", "yes" if row.ready else "no"),
                ("state", row.state),
                ("restarts", str(row.restarts)),
                ("image", row.image),
                ("cpu", f"req {format_cpu(row.cpu_req_m)}"),
                ("memory", f"req {format_memory(row.mem_req_b)}"),
            ]
        case ServiceRow():
            fields = [
                ("type", row.service_type),
                ("cluster ip", row.cluster_ip),
                ("ports", row.ports),
                ("selector", row.selector),
                ("age", format_age(row.age_seconds)),
            ]
        case PvcRow():
            fields = [
                ("status", row.status),
                ("volume", row.volume),
                ("capacity", row.capacity),
                ("access", row.access),
                ("class", row.storage_class),
                ("age", format_age(row.age_seconds)),
            ]
        case SecretRow():
            fields = [
                ("type", row.secret_type),
                ("data items", str(row.data_items)),
                ("immutable", "yes" if row.immutable else "no"),
                ("age", format_age(row.age_seconds)),
            ]
        case ConfigMapRow():
            fields = [
                ("data items", str(row.data_items)),
                ("immutable", "yes" if row.immutable else "no"),
                ("age", format_age(row.age_seconds)),
            ]
        case NamespaceRow():
            fields = [
                ("status", row.status),
                ("age", format_age(row.age_seconds)),
                ("current", "yes" if row.current else "no"),
                ("hidden", "yes" if row.hidden else "no"),
            ]
        case CrdRow():
            fields = [
                ("group", row.group),
                ("version", row.version),
                ("kind", row.crd_kind),
                ("plural", row.plural),
                ("scope", row.scope),
                ("age", format_age(row.age_seconds)),
            ]
        case PortForwardRow():
            fields = _portforward_fields(row)
        case _:
            fields = [("kind", str(row.kind))]
    return fields


def _portforward_fields(row: PortForwardRow) -> list[tuple[str, str]]:
    fields = [
        ("id", row.tunnel_id),
        ("context", row.context),
        ("namespace", row.namespace or "-"),
        ("address", row.address),
        ("local port", str(row.local_port) if row.local_port else "auto"),
        ("remote port", str(row.remote_port)),
        ("status", row.status),
        ("age", format_age(row.age_seconds)),
    ]
    if row.error:
        fields.append(("error", row.error))
    return fields


def _context_fields(row: ContextRow) -> list[tuple[str, str]]:
    return [
        ("cluster", row.cluster),
        ("user", row.user),
        ("namespace", row.namespace),
        ("current", "yes" if row.current else "no"),
    ]


def _pod_container_details(raw_pod: Mapping[str, object]) -> str:
    statuses = _statuses(raw_pod)
    lines: list[str] = []
    for container in _containers(raw_pod):
        name = _str(container.get("name"))
        if name is None:
            continue
        status = statuses.get(name, {})
        requests, limits = _declared([container], "requests"), _declared([container], "limits")
        cpu = _request_limit(requests, limits, "cpu", parse_cpu_millicores, format_cpu)
        memory = _request_limit(requests, limits, "memory", parse_memory_bytes, format_memory)
        lines.extend(
            (
                name,
                f"  state     {_container_state(status)}",
                f"  ready     {'yes' if status.get('ready') is True else 'no'}",
                f"  restarts  {_int(status.get('restartCount'))}",
                f"  image     {_text(container.get('image'))}",
                f"  cpu       {cpu}",
                f"  memory    {memory}",
            )
        )
    return "\n".join(lines)


def render_row_details(row: ResourceRow, raw_pod: Mapping[str, object] | None = None) -> str:
    """Render the detail pane for one row, with lazily loaded container detail."""
    block = _render_block(f"{row.kind}/{row.name}", _detail_fields(row))
    if not isinstance(row, PodRow) or raw_pod is None:
        return block
    details = _pod_container_details(raw_pod)
    return block if not details else f"{block}\n\ncontainers\n{details}"


def _labelled_lines(
    title: str,
    values: Mapping[str, object],
    limit: int | None = None,
) -> list[str]:
    if not values:
        return []
    lines = [f"{title}:"]
    for key in sorted(values):
        text = _text(values[key])
        lines.append(f"  {key}={text if limit is None else _short(text, limit)}")
    return lines


def _container_describe_lines(container: Mapping[str, object]) -> list[str]:
    lines = [f"  {_text(container.get('name'))}: {_text(container.get('image'))}"]
    resources = _map(container.get("resources"))
    for section in ("requests", "limits"):
        values = _map(resources.get(section))
        if values:
            pairs = ", ".join(f"{key}={_text(values[key])}" for key in sorted(values))
            lines.append(f"    {section}: {pairs}")
    ports = [str(_int(_map(entry).get("containerPort"))) for entry in _seq(container.get("ports"))]
    if ports:
        lines.append(f"    ports: {', '.join(ports)}")
    return lines


def _status_describe_lines(status: Mapping[str, object]) -> list[str]:
    lines: list[str] = []
    phase = _str(status.get("phase"))
    if phase is not None:
        lines.append(f"Phase:       {phase}")
    for key, label in (("podIP", "Pod IP"), ("hostIP", "Host IP"), ("qosClass", "QoS Class")):
        value = _str(status.get(key))
        if value is not None:
            lines.append(f"{label}: {value}")
    conditions = _seq(status.get("conditions"))
    if conditions:
        lines.append("Conditions:")
        lines.extend(
            f"  {_text(_map(entry).get('type'))}: {_text(_map(entry).get('status'))}"
            for entry in conditions
        )
    return lines


def render_describe_text(raw: Mapping[str, object]) -> str:
    """A kubectl-describe-style summary rendered from raw JSON."""
    metadata = _map(raw.get("metadata"))
    age = parse_iso_age_seconds(metadata.get("creationTimestamp"), datetime.now(UTC))
    lines = [
        f"Name:        {_text(metadata.get('name'))}",
        f"Namespace:   {_text(metadata.get('namespace'))}",
        f"Age:         {format_age(age)}",
    ]
    lines.extend(_labelled_lines("Labels", _map(metadata.get("labels"))))
    annotations = _map(metadata.get("annotations"))
    lines.extend(_labelled_lines("Annotations", annotations, MAX_ANNOTATION))
    containers = _containers(raw)
    if containers:
        lines.append("Containers:")
        for container in containers:
            lines.extend(_container_describe_lines(container))
    replicas = _get(raw, "spec", "replicas")
    if isinstance(replicas, int) and not isinstance(replicas, bool):
        lines.append(f"Replicas:    {replicas}")
    selector = _selector_text(_map(_get(raw, "spec", "selector", "matchLabels")))
    if selector != "-":
        lines.append(f"Selector:    {selector}")
    lines.extend(_status_describe_lines(_map(raw.get("status"))))
    return "\n".join(lines)


def render_event_details(event: EventSummary) -> str:
    """Render one event as a short block."""
    message = _short(event.message.strip(), MAX_DESCRIBE_MESSAGE)
    return "\n".join(
        (
            f"{event.event_type}  {event.reason}  ({format_age(event.age_seconds)})",
            f"object: {event.object_kind}/{event.object_name}",
            f"count: {event.count}",
            f"name: {event.name}",
            "",
            message or "-",
        )
    )
