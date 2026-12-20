"""Per-view table registry: columns, cell styling, sorting and capabilities."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeAlias, TypeVar

from kuno import models
from kuno.ext import get_registry
from kuno.k8s.quantities import format_age as _age
from kuno.k8s.quantities import format_cpu as _cpu
from kuno.k8s.quantities import format_memory as _mem
from kuno.k8s.quantities import format_use_limit as _use_limit
from kuno.k8s.quantities import format_use_pct as _use_pct
from kuno.k8s.quantities import usage_percent as _percent
from kuno.k8s.resources import maybe_resource_spec
from kuno.ui.table import CellSpec, ColumnDef

if TYPE_CHECKING:
    from collections.abc import Mapping

View = models.ExplorerView

Capability: TypeAlias = Literal[
    "delete",
    "restart",
    "logs",
    "describe",
    "yaml",
    "events",
    "toggle_hidden",
    "trigger",
    "suspend",
    "shell",
    "portforward",
    "toggle_favorite",
]
SortValue: TypeAlias = int | str | tuple[int, int, int]
SortKey: TypeAlias = Callable[[models.ResourceRow], SortValue]
RowT = TypeVar("RowT")
T = TypeVar("T")
CellOf: TypeAlias = Callable[[models.ResourceRow], CellSpec]
Caps: TypeAlias = frozenset[Capability]
ColumnSpec: TypeAlias = tuple[
    str, str, Callable[[RowT], CellSpec], Callable[[RowT], SortValue] | None
]

NAME_WIDTH = 44
ALL_NS_NAME_WIDTH = 28
NAME_LIMIT = 44
SHORT_LIMIT = 40
ERROR_STYLE = "bold red"
DONE_STYLE = "dim green"
FADE_STYLE = "dim"

_ERROR_STATUSES = frozenset(
    {
        "Error",
        "CrashLoopBackOff",
        "Failed",
        "Evicted",
        "OOMKilled",
        "ImagePullBackOff",
        "ErrImagePull",
    }
)
_DONE_STATUSES = frozenset({"Succeeded", "Completed"})
_ACCEPTED_RANK: Mapping[str, int] = {"Running": 0, "Pending": 1}


@dataclass(frozen=True, slots=True)
class ViewSpec:
    """Everything the explorer needs to render and act on one view."""

    view: models.ViewId
    title: str
    info_title: str
    singular: str
    columns: tuple[ColumnDef[models.ResourceRow], ...]
    name_cell: CellOf
    key_fn: Callable[[models.ResourceRow], str]
    sort_keys: Mapping[str, SortKey]
    capabilities: frozenset[Capability]
    name_width: int = NAME_WIDTH


def _cut(text: str, limit: int = NAME_LIMIT) -> str:
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _tint(text: str, style: str) -> CellSpec:
    return (text, style) if style else text


def _as(row: models.ResourceRow, kind: type[RowT]) -> RowT:
    """Narrow a row to its concrete type (every view lists a single row type)."""
    if not isinstance(row, kind):
        raise TypeError(f"Expected {kind.__name__}, got {type(row).__name__}")
    return row


def _narrow(kind: type[RowT], extract: Callable[[RowT], T]) -> Callable[[models.ResourceRow], T]:
    """Run one view's extractor against the concrete row type of that view."""
    return lambda row: extract(_as(row, kind))


def _secs(value: int | None) -> int:
    return 0 if value is None else value


def _rank(status: str) -> int:
    if status in _ERROR_STATUSES or status.startswith("Init:"):
        return 2
    if status in _DONE_STATUSES:
        return 3
    return _ACCEPTED_RANK.get(status, 99)


def _style(pod: models.PodRow) -> str:
    if pod.status in _ERROR_STATUSES or pod.status.startswith("Init:Error"):
        return ERROR_STYLE
    return DONE_STYLE if pod.status in _DONE_STATUSES else ""


def _dim(pod: models.PodRow, text: str) -> CellSpec:
    """A pod cell, faded out when the pod is done."""
    return _tint(text, FADE_STYLE if pod.status in _DONE_STATUSES else "")


def _pct_style(pct: int | None) -> str:
    """A utilization tint: bold red at 85% and up, yellow from 70%."""
    if pct is not None and pct >= 85:
        return ERROR_STYLE
    if pct is not None and pct >= 70:
        return "yellow"
    return ""


def _pod_metric_cell(
    pod: models.PodRow,
    use: int | None,
    req: int | None,
    lim: int | None,
    fmt: Callable[[int | None], str],
) -> CellSpec:
    """Usage against the limit (else the request), tinted by limit utilization."""
    text = _use_limit(use, req, lim, fmt)
    if pod.status in _DONE_STATUSES:
        return _dim(pod, text)
    return _tint(text, _pct_style(_percent(use, lim)))


def _node_metric_cell(
    use: int | None, cap: int | None, fmt: Callable[[int | None], str]
) -> CellSpec:
    """Usage against capacity, tinted by utilization."""
    return _tint(_use_pct(use, cap, fmt), _pct_style(_percent(use, cap)))


def _metric_sort(use: int | None, total: int | None) -> tuple[int, int, int]:
    """Sort utilization first (when a total exists) and absolute usage second."""
    if (pct := _percent(use, total)) is not None:
        return (2, pct, use or 0)
    if use is not None:
        return (1, 0, use)
    return (0, 0, 0)


def _ns(row: models.ResourceRow, text: str) -> CellSpec:
    return _tint(text, FADE_STYLE if _as(row, models.NamespaceRow).hidden else "")


def _ready(row: models.DeploymentRow | models.StatefulSetRow) -> CellSpec:
    return f"{row.ready_count}/{row.desired_count}"


def _pod_name(row: models.ResourceRow) -> CellSpec:
    pod = _as(row, models.PodRow)
    return _tint(_cut(pod.name, 34), _style(pod))


def _context_name(row: models.ContextRow) -> CellSpec:
    if row.favorite:
        return (f"\u2605 {_cut(row.name, NAME_LIMIT - 2)}", "bold yellow")
    return _cut(row.name)


def _namespace_name(row: models.ResourceRow) -> CellSpec:
    namespace = _as(row, models.NamespaceRow)
    text = _cut(namespace.name)
    if namespace.favorite:
        text = f"\u2605 {_cut(namespace.name, NAME_LIMIT - 2)}"
    if namespace.hidden:
        return (f"{text} (hidden)", FADE_STYLE)
    return _tint(text, "bold yellow" if namespace.favorite else "")


def _container_name(row: models.ContainerRow) -> CellSpec:
    suffix = (
        " (init)"
        if row.container_kind == "init"
        else " (ephemeral)"
        if row.container_kind == "ephemeral"
        else ""
    )
    if suffix:
        return f"{_cut(row.name, NAME_LIMIT - len(suffix))}{suffix}"
    return _cut(row.name)


def _container_key(row: models.ResourceRow) -> str:
    container = _as(row, models.ContainerRow)
    return f"{container.pod}/{container.name}"


def row_namespace(row: models.ResourceRow) -> str:
    """Return the namespace of a namespaced row, or ``""`` for cluster-scoped rows."""
    if isinstance(
        row,
        (
            models.PodRow,
            models.ContainerRow,
            models.DeploymentRow,
            models.StatefulSetRow,
            models.ServiceRow,
            models.PvcRow,
            models.SecretRow,
            models.ConfigMapRow,
            models.CustomRow,
            models.JobRow,
            models.CronJobRow,
            models.DaemonSetRow,
            models.ReplicaSetRow,
            models.IngressRow,
            models.HpaRow,
            models.EndpointSliceRow,
            models.PdbRow,
            models.NetPolRow,
            models.ServiceAccountRow,
            models.RoleRow,
            models.RoleBindingRow,
        ),
    ):
        return row.namespace
    return ""


def _default_name(row: models.ResourceRow) -> CellSpec:
    return _cut(row.name)


def _default_key(row: models.ResourceRow) -> str:
    return row.name


_PODS_CAP: Caps = frozenset(
    {"delete", "logs", "describe", "yaml", "events", "shell", "portforward"}
)
_CONTAINERS_CAP: Caps = frozenset({"logs", "describe", "shell"})
_CRDS_CAP: Caps = frozenset({"describe", "yaml"})
_NAMESPACES_CAP: Caps = frozenset({"toggle_hidden", "toggle_favorite"})
_CONTEXTS_CAP: Caps = frozenset({"toggle_favorite"})
_READ_CAPS: Caps = frozenset({"delete", "describe", "yaml", "events"})
_SERVICES_CAP: Caps = _READ_CAPS | frozenset[Capability]({"portforward"})
_PORTFORWARDS_CAP: Caps = frozenset({"delete"})
_WORKLOAD_CAP: Caps = frozenset({"delete", "restart", "logs", "describe", "yaml", "events"})
_JOB_CAP: Caps = frozenset({"delete", "logs", "describe", "yaml", "events"})
_CRONJOBS_CAP: Caps = frozenset({"delete", "describe", "yaml", "events", "trigger", "suspend"})
_AUDIT_CAPS: Caps = frozenset({"describe", "yaml", "events"})
_CLUSTER_READ_CAPS: Caps = frozenset({"describe", "yaml"})
_SINGULARS: Mapping[models.ExplorerView, str] = {
    models.ExplorerView.INGRESSES: "ingress",
    models.ExplorerView.STORAGECLASSES: "storageclass",
    models.ExplorerView.PORTFORWARDS: "port-forward",
}
_TITLES: Mapping[models.ExplorerView, str] = {
    models.ExplorerView.CONFIGMAPS: "ConfigMaps",
    models.ExplorerView.CRDS: "CRDs",
    models.ExplorerView.STATEFULSETS: "StatefulSets",
    models.ExplorerView.PVC: "PVC",
    models.ExplorerView.CRONJOBS: "CronJobs",
    models.ExplorerView.DAEMONSETS: "DaemonSets",
    models.ExplorerView.REPLICASETS: "ReplicaSets",
    models.ExplorerView.HPA: "HPA",
    models.ExplorerView.PV: "PV",
    models.ExplorerView.STORAGECLASSES: "StorageClasses",
    models.ExplorerView.PDB: "PDB",
    models.ExplorerView.NETPOL: "NetworkPolicies",
    models.ExplorerView.SERVICEACCOUNTS: "ServiceAccounts",
    models.ExplorerView.CLUSTERROLES: "ClusterRoles",
    models.ExplorerView.ROLEBINDINGS: "RoleBindings",
    models.ExplorerView.CLUSTERROLEBINDINGS: "ClusterRoleBindings",
    models.ExplorerView.PORTFORWARDS: "Port-Forwards",
}
_INFO_TITLES: Mapping[models.ExplorerView, str] = {
    models.ExplorerView.CONFIGMAPS: "ConfigMap Info",
    models.ExplorerView.CRDS: "CRD Info",
    models.ExplorerView.PVC: "PVC Info",
    models.ExplorerView.STATEFULSETS: "StatefulSet Info",
    models.ExplorerView.CRONJOBS: "CronJob Info",
    models.ExplorerView.DAEMONSETS: "DaemonSet Info",
    models.ExplorerView.REPLICASETS: "ReplicaSet Info",
    models.ExplorerView.HPA: "HPA Info",
    models.ExplorerView.PV: "PV Info",
    models.ExplorerView.STORAGECLASSES: "StorageClass Info",
    models.ExplorerView.PDB: "PDB Info",
    models.ExplorerView.NETPOL: "NetworkPolicy Info",
    models.ExplorerView.SERVICEACCOUNTS: "ServiceAccount Info",
    models.ExplorerView.CLUSTERROLES: "ClusterRole Info",
    models.ExplorerView.ROLEBINDINGS: "RoleBinding Info",
    models.ExplorerView.CLUSTERROLEBINDINGS: "ClusterRoleBinding Info",
    models.ExplorerView.PORTFORWARDS: "Port-Forward Info",
}

_POD_COLUMNS: tuple[ColumnSpec[models.PodRow], ...] = (
    ("Ready", "ready", lambda r: _dim(r, f"{r.ready_count}/{r.total_count}"), None),
    ("Status", "status", lambda r: _tint(r.status, _style(r)), lambda r: _rank(r.status)),
    ("Restarts", "restarts", lambda r: _dim(r, str(r.restarts)), lambda r: r.restarts),
    ("Age", "age", lambda r: _dim(r, _age(r.age_seconds)), lambda r: _secs(r.age_seconds)),
    (
        "CPU",
        "cpu",
        lambda r: _pod_metric_cell(r, r.cpu_use_m, r.cpu_req_m, r.cpu_lim_m, _cpu),
        lambda r: _metric_sort(r.cpu_use_m, r.cpu_lim_m),
    ),
    (
        "Mem",
        "memory",
        lambda r: _pod_metric_cell(r, r.mem_use_b, r.mem_req_b, r.mem_lim_b, _mem),
        lambda r: _metric_sort(r.mem_use_b, r.mem_lim_b),
    ),
    ("Containers", "containers", lambda r: _dim(r, _cut(", ".join(r.containers))), None),
)
_CONTAINER_COLUMNS: tuple[ColumnSpec[models.ContainerRow], ...] = (
    ("Ready", "ready", lambda r: "1/1" if r.ready else "0/1", None),
    ("State", "state", lambda r: r.state, None),
    ("Restarts", "restarts", lambda r: str(r.restarts), lambda r: r.restarts),
    ("Image", "image", lambda r: _cut(r.image, SHORT_LIMIT), None),
    ("CPU", "cpu", lambda r: _cpu(r.cpu_req_m), None),
    ("Memory", "memory", lambda r: _mem(r.mem_req_b), None),
)
_CONTEXT_COLUMNS: tuple[ColumnSpec[models.ContextRow], ...] = (
    ("Cluster", "cluster", lambda r: r.cluster, lambda r: r.cluster),
    ("User", "user", lambda r: r.user, None),
    ("Namespace", "namespace", lambda r: r.namespace, None),
    ("Current", "current", lambda r: "*" if r.current else "", None),
)
_NAMESPACE_COLUMNS: tuple[ColumnSpec[models.NamespaceRow], ...] = (
    ("Status", "status", lambda r: _ns(r, r.status), None),
    ("Age", "age", lambda r: _ns(r, _age(r.age_seconds)), lambda r: _secs(r.age_seconds)),
    ("Current", "current", lambda r: _ns(r, "*" if r.current else ""), None),
)
_DEPLOYMENT_COLUMNS: tuple[ColumnSpec[models.DeploymentRow], ...] = (
    ("Ready", "ready", _ready, lambda r: r.ready_count),
    ("Up-to-date", "up-to-date", lambda r: str(r.up_to_date), None),
    ("Available", "available", lambda r: str(r.available), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
    ("CPU", "cpu", lambda r: _cpu(r.cpu_req_m), None),
    ("Memory", "memory", lambda r: _mem(r.mem_req_b), None),
    ("Containers", "containers", lambda r: _cut(", ".join(r.containers)), None),
)
_STATEFULSET_COLUMNS: tuple[ColumnSpec[models.StatefulSetRow], ...] = (
    ("Ready", "ready", _ready, lambda r: r.ready_count),
    ("Updated", "updated", lambda r: str(r.updated), None),
    ("Current", "current", lambda r: str(r.current), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
    ("CPU", "cpu", lambda r: _cpu(r.cpu_req_m), None),
    ("Memory", "memory", lambda r: _mem(r.mem_req_b), None),
    ("Containers", "containers", lambda r: _cut(", ".join(r.containers)), None),
)
_SERVICE_COLUMNS: tuple[ColumnSpec[models.ServiceRow], ...] = (
    ("Type", "type", lambda r: r.service_type, lambda r: r.service_type),
    ("Cluster IP", "cluster_ip", lambda r: r.cluster_ip, None),
    ("Ports", "ports", lambda r: r.ports, None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
    ("Selector", "selector", lambda r: _cut(r.selector, SHORT_LIMIT), None),
)
_PVC_COLUMNS: tuple[ColumnSpec[models.PvcRow], ...] = (
    ("Status", "status", lambda r: r.status, None),
    ("Volume", "volume", lambda r: r.volume, None),
    ("Capacity", "capacity", lambda r: r.capacity, None),
    ("Access", "access", lambda r: r.access, None),
    ("StorageClass", "storage_class", lambda r: r.storage_class, None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_SECRET_COLUMNS: tuple[ColumnSpec[models.SecretRow], ...] = (
    ("Type", "type", lambda r: r.secret_type, lambda r: r.secret_type),
    ("Data", "data", lambda r: str(r.data_items), None),
    ("Immutable", "immutable", lambda r: "yes" if r.immutable else "no", None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_CONFIGMAP_COLUMNS: tuple[ColumnSpec[models.ConfigMapRow], ...] = (
    ("Data", "data", lambda r: str(r.data_items), None),
    ("Immutable", "immutable", lambda r: "yes" if r.immutable else "no", None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_CRD_COLUMNS: tuple[ColumnSpec[models.CrdRow], ...] = (
    ("Group", "group", lambda r: _cut(r.group, SHORT_LIMIT), lambda r: r.group),
    ("Version", "version", lambda r: r.version, None),
    ("Kind", "crd_kind", lambda r: r.crd_kind, None),
    ("Scope", "scope", lambda r: r.scope, None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)


_JOB_STATUS_RANK: Mapping[str, int] = {
    "Running": 0,
    "Pending": 1,
    "Suspended": 2,
    "Complete": 3,
    "Failed": 4,
}


def _job_style(status: str) -> str:
    if status == "Failed":
        return ERROR_STYLE
    if status == "Complete":
        return DONE_STYLE
    if status == "Suspended":
        return FADE_STYLE
    return ""


def _job_rank(status: str) -> int:
    return _JOB_STATUS_RANK.get(status, 99)


def _cronjob_cell(row: models.CronJobRow, text: str) -> CellSpec:
    return _tint(text, FADE_STYLE if row.suspended else "")


def _cronjob_name(row: models.CronJobRow) -> CellSpec:
    return _cronjob_cell(row, _cut(row.name))


def _node_status(row: models.NodeRow) -> CellSpec:
    if row.status == "Ready,SchedulingDisabled":
        text = "Ready,Disabled"
    elif row.status == "NotReady,SchedulingDisabled":
        text = "NotReady,Dis"
    else:
        text = row.status
    if row.status.startswith("NotReady"):
        return _tint(text, ERROR_STYLE)
    if row.unschedulable:
        return _tint(text, FADE_STYLE)
    return text


def _node_name(row: models.NodeRow) -> CellSpec:
    if row.status.startswith("NotReady"):
        style = ERROR_STYLE
    elif row.unschedulable:
        style = FADE_STYLE
    else:
        style = ""
    return _tint(_cut(row.name, 24), style)


def _ingress_name(row: models.IngressRow) -> CellSpec:
    return _cut(row.name, 32)


def _pv_name(row: models.PvRow) -> CellSpec:
    return _cut(row.name, 30)


def _storageclass_name(row: models.StorageClassRow) -> CellSpec:
    suffix = " (default)" if row.is_default else ""
    return f"{_cut(row.name, 32 - len(suffix))}{suffix}"


def _endpointslice_name(row: models.EndpointSliceRow) -> CellSpec:
    return _cut(row.name, 32)


_JOB_COLUMNS: tuple[ColumnSpec[models.JobRow], ...] = (
    (
        "Completions",
        "completions",
        lambda r: (
            f"{r.succeeded}/{r.completions}" if r.completions is not None else str(r.succeeded)
        ),
        None,
    ),
    (
        "Status",
        "status",
        lambda r: _tint(r.status, _job_style(r.status)),
        lambda r: _job_rank(r.status),
    ),
    ("Duration", "duration", lambda r: _age(r.duration_seconds), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_CRONJOB_COLUMNS: tuple[ColumnSpec[models.CronJobRow], ...] = (
    ("Schedule", "schedule", lambda r: _cronjob_cell(r, _cut(r.schedule, 16)), None),
    ("Suspend", "suspend", lambda r: _cronjob_cell(r, "yes" if r.suspended else "no"), None),
    ("Active", "active", lambda r: _cronjob_cell(r, str(r.active)), None),
    ("Last Run", "last_run", lambda r: _cronjob_cell(r, _age(r.last_schedule_seconds)), None),
    (
        "Age",
        "age",
        lambda r: _cronjob_cell(r, _age(r.age_seconds)),
        lambda r: _secs(r.age_seconds),
    ),
)
_DAEMONSET_COLUMNS: tuple[ColumnSpec[models.DaemonSetRow], ...] = (
    ("Desired", "desired", lambda r: str(r.desired), None),
    ("Current", "current", lambda r: str(r.current), None),
    ("Ready", "ready", lambda r: str(r.ready), lambda r: r.ready),
    ("Up-to-date", "up-to-date", lambda r: str(r.up_to_date), None),
    ("Avail", "avail", lambda r: str(r.available), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_REPLICASET_COLUMNS: tuple[ColumnSpec[models.ReplicaSetRow], ...] = (
    ("Desired", "desired", lambda r: str(r.desired), None),
    ("Current", "current", lambda r: str(r.current), None),
    ("Ready", "ready", lambda r: str(r.ready), lambda r: r.ready),
    ("Owner", "owner", lambda r: _cut(r.owner, 22), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_NODE_COLUMNS: tuple[ColumnSpec[models.NodeRow], ...] = (
    ("Status", "status", _node_status, lambda r: r.status),
    ("Roles", "roles", lambda r: _cut(r.roles, 10), None),
    ("Taints", "taints", lambda r: str(r.taints_count), None),
    (
        "CPU",
        "cpu",
        lambda r: _node_metric_cell(r.cpu_use_m, r.cpu_cap_m, _cpu),
        lambda r: _metric_sort(r.cpu_use_m, r.cpu_cap_m),
    ),
    (
        "Mem",
        "memory",
        lambda r: _node_metric_cell(r.mem_use_b, r.mem_cap_b, _mem),
        lambda r: _metric_sort(r.mem_use_b, r.mem_cap_b),
    ),
    ("Version", "version", lambda r: _cut(r.kubelet_version, 10), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_INGRESS_COLUMNS: tuple[ColumnSpec[models.IngressRow], ...] = (
    ("Class", "class", lambda r: _cut(r.ingress_class, 10), None),
    ("Hosts", "hosts", lambda r: _cut(r.hosts, 20), None),
    ("Address", "address", lambda r: _cut(r.address, 15), None),
    ("Ports", "ports", lambda r: r.ports, None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_HPA_COLUMNS: tuple[ColumnSpec[models.HpaRow], ...] = (
    ("Target", "target", lambda r: _cut(r.target, 22), None),
    (
        "Replicas",
        "replicas",
        lambda r: (
            f"{r.current_replicas}/"
            f"{r.min_replicas if r.min_replicas is not None else '-'}-{r.max_replicas}"
        ),
        None,
    ),
    ("Targets", "targets", lambda r: _cut(r.targets, 18), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_PV_COLUMNS: tuple[ColumnSpec[models.PvRow], ...] = (
    ("Cap", "cap", lambda r: r.capacity, None),
    ("Access", "access", lambda r: _cut(r.access, 8), None),
    ("Reclaim", "reclaim", lambda r: _cut(r.reclaim_policy, 7), None),
    ("Status", "status", lambda r: r.status, lambda r: r.status),
    ("Claim", "claim", lambda r: _cut(r.claim, 18), None),
    ("Class", "class", lambda r: _cut(r.storage_class, 10), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_STORAGECLASS_COLUMNS: tuple[ColumnSpec[models.StorageClassRow], ...] = (
    ("Provisioner", "provisioner", lambda r: _cut(r.provisioner, 24), None),
    ("Reclaim", "reclaim", lambda r: _cut(r.reclaim_policy, 7), None),
    (
        "Binding",
        "binding",
        lambda r: (
            "WaitFirst"
            if r.volume_binding_mode == "WaitForFirstConsumer"
            else _cut(r.volume_binding_mode, 10)
        ),
        None,
    ),
    ("Expand", "expand", lambda r: "yes" if r.allow_expansion else "no", None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_ENDPOINT_COLUMNS: tuple[ColumnSpec[models.EndpointSliceRow], ...] = (
    ("AddrType", "address_type", lambda r: r.address_type, None),
    ("Ready", "ready", lambda r: f"{r.ready_count}/{r.total_count}", None),
    ("Ports", "ports", lambda r: _cut(r.ports, 14), None),
    ("Endpoints", "endpoints", lambda r: _cut(r.endpoints, 22), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_PDB_COLUMNS: tuple[ColumnSpec[models.PdbRow], ...] = (
    ("Min Avail", "min_available", lambda r: r.min_available, None),
    ("Max Unav", "max_unavailable", lambda r: r.max_unavailable, None),
    ("Allowed", "allowed", lambda r: str(r.allowed_disruptions), None),
    ("Current", "current", lambda r: f"{r.current_healthy}/{r.desired_healthy}", None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_NETPOL_COLUMNS: tuple[ColumnSpec[models.NetPolRow], ...] = (
    ("Pod Selector", "pod_selector", lambda r: _cut(r.pod_selector, 22), None),
    ("Types", "types", lambda r: _cut(r.policy_types, 14), None),
    ("Rules", "rules", lambda r: f"{r.ingress_rules} in / {r.egress_rules} out", None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_SERVICEACCOUNT_COLUMNS: tuple[ColumnSpec[models.ServiceAccountRow], ...] = (
    ("Secrets", "secrets", lambda r: str(r.secrets_count), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_ROLE_COLUMNS: tuple[ColumnSpec[models.RoleRow], ...] = (
    ("Rules", "rules", lambda r: str(r.rules_count), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_CLUSTERROLE_COLUMNS: tuple[ColumnSpec[models.ClusterRoleRow], ...] = (
    ("Rules", "rules", lambda r: str(r.rules_count), None),
    ("Agg", "agg", lambda r: "yes" if r.aggregated else "no", None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)
_ROLEBINDING_COLUMNS: tuple[ColumnSpec[models.RoleBindingRow], ...] = (
    ("Role", "role", lambda r: _cut(r.role_ref, 26), None),
    ("Subjects", "subjects", lambda r: _cut(r.subjects, 22), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)


def _pf_name(row: models.PortForwardRow) -> CellSpec:
    return _cut(row.name, 22)


def _pf_key(row: models.ResourceRow) -> str:
    return _as(row, models.PortForwardRow).tunnel_id


_PF_STATUS_STYLES: Mapping[str, str] = {
    "Active": "green",
    "Starting": "yellow",
    "Error": ERROR_STYLE,
    "Stopped": FADE_STYLE,
}


def _pf_status(row: models.PortForwardRow) -> CellSpec:
    return _tint(row.status, _PF_STATUS_STYLES.get(row.status, ""))


def _pf_ports(row: models.PortForwardRow) -> CellSpec:
    local = str(row.local_port) if row.local_port else "auto"
    if row.address == "127.0.0.1":
        return f"{local} -> {row.remote_port}"
    return f"{row.address}:{local} -> {row.remote_port}"


_PORTFORWARD_COLUMNS: tuple[ColumnSpec[models.PortForwardRow], ...] = (
    (
        "Namespace",
        "namespace",
        lambda r: _cut(r.namespace or "-", 14),
        lambda r: (r.namespace or "").lower(),
    ),
    ("Ports", "ports", _pf_ports, None),
    ("Status", "status", _pf_status, lambda r: r.status),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)

_CLUSTERROLEBINDING_COLUMNS: tuple[ColumnSpec[models.ClusterRoleBindingRow], ...] = (
    ("Role", "role", lambda r: _cut(r.role_ref, 26), None),
    ("Subjects", "subjects", lambda r: _cut(r.subjects, 22), None),
    ("Age", "age", lambda r: _age(r.age_seconds), lambda r: _secs(r.age_seconds)),
)


def _build(
    view: models.ExplorerView,
    capabilities: Caps,
    kind: type[RowT],
    specs: tuple[ColumnSpec[RowT], ...],
    *,
    name_cell: Callable[[RowT], CellSpec] | None = None,
    key_fn: Callable[[RowT], str] | None = None,
    name_width: int = NAME_WIDTH,
    singular: str | None = None,
) -> ViewSpec:
    """Assemble one view's spec, narrowing its extractors to the row type once."""
    resolved_singular = (
        _SINGULARS.get(view, view.value.removesuffix("s")) if singular is None else singular
    )
    sorts: dict[str, SortKey] = {"name": lambda row: row.name.lower()}
    sorts.update({key: _narrow(kind, sort) for _, key, _, sort in specs if sort is not None})
    columns = tuple(ColumnDef(name, None, key, _narrow(kind, cell)) for name, key, cell, _ in specs)
    return ViewSpec(
        view=view,
        title=_TITLES.get(view, view.value.title()),
        info_title=_INFO_TITLES.get(view, f"{resolved_singular.title()} Info"),
        singular=resolved_singular,
        columns=columns,
        name_cell=_default_name if name_cell is None else _narrow(kind, name_cell),
        key_fn=_default_key if key_fn is None else _narrow(kind, key_fn),
        sort_keys=sorts,
        capabilities=capabilities,
        name_width=name_width,
    )


VIEW_SPECS: Mapping[models.ExplorerView, ViewSpec] = {
    View.PODS: _build(
        View.PODS, _PODS_CAP, models.PodRow, _POD_COLUMNS, name_cell=_pod_name, name_width=34
    ),
    View.CONTAINERS: _build(
        View.CONTAINERS,
        _CONTAINERS_CAP,
        models.ContainerRow,
        _CONTAINER_COLUMNS,
        name_cell=_container_name,
        key_fn=_container_key,
    ),
    View.CONTEXTS: _build(
        View.CONTEXTS, _CONTEXTS_CAP, models.ContextRow, _CONTEXT_COLUMNS, name_cell=_context_name
    ),
    View.CRDS: _build(View.CRDS, _CRDS_CAP, models.CrdRow, _CRD_COLUMNS),
    View.NAMESPACES: _build(
        View.NAMESPACES,
        _NAMESPACES_CAP,
        models.NamespaceRow,
        _NAMESPACE_COLUMNS,
        name_cell=_namespace_name,
    ),
    View.DEPLOYMENTS: _build(
        View.DEPLOYMENTS, _WORKLOAD_CAP, models.DeploymentRow, _DEPLOYMENT_COLUMNS
    ),
    View.STATEFULSETS: _build(
        View.STATEFULSETS, _WORKLOAD_CAP, models.StatefulSetRow, _STATEFULSET_COLUMNS
    ),
    View.SERVICES: _build(View.SERVICES, _SERVICES_CAP, models.ServiceRow, _SERVICE_COLUMNS),
    View.PVC: _build(View.PVC, _READ_CAPS, models.PvcRow, _PVC_COLUMNS),
    View.SECRETS: _build(View.SECRETS, _READ_CAPS, models.SecretRow, _SECRET_COLUMNS),
    View.CONFIGMAPS: _build(View.CONFIGMAPS, _READ_CAPS, models.ConfigMapRow, _CONFIGMAP_COLUMNS),
    View.JOBS: _build(View.JOBS, _JOB_CAP, models.JobRow, _JOB_COLUMNS),
    View.CRONJOBS: _build(
        View.CRONJOBS,
        _CRONJOBS_CAP,
        models.CronJobRow,
        _CRONJOB_COLUMNS,
        name_cell=_cronjob_name,
    ),
    View.DAEMONSETS: _build(
        View.DAEMONSETS, _WORKLOAD_CAP, models.DaemonSetRow, _DAEMONSET_COLUMNS
    ),
    View.REPLICASETS: _build(
        View.REPLICASETS, _READ_CAPS, models.ReplicaSetRow, _REPLICASET_COLUMNS
    ),
    View.NODES: _build(
        View.NODES,
        _CLUSTER_READ_CAPS,
        models.NodeRow,
        _NODE_COLUMNS,
        name_cell=_node_name,
        name_width=24,
    ),
    View.INGRESSES: _build(
        View.INGRESSES,
        _READ_CAPS,
        models.IngressRow,
        _INGRESS_COLUMNS,
        name_cell=_ingress_name,
        name_width=32,
    ),
    View.HPA: _build(View.HPA, _READ_CAPS, models.HpaRow, _HPA_COLUMNS),
    View.PV: _build(
        View.PV,
        _CLUSTER_READ_CAPS,
        models.PvRow,
        _PV_COLUMNS,
        name_cell=_pv_name,
        name_width=30,
    ),
    View.STORAGECLASSES: _build(
        View.STORAGECLASSES,
        _CLUSTER_READ_CAPS,
        models.StorageClassRow,
        _STORAGECLASS_COLUMNS,
        name_cell=_storageclass_name,
        name_width=32,
    ),
    View.ENDPOINTS: _build(
        View.ENDPOINTS,
        _AUDIT_CAPS,
        models.EndpointSliceRow,
        _ENDPOINT_COLUMNS,
        name_cell=_endpointslice_name,
        name_width=32,
    ),
    View.PDB: _build(View.PDB, _READ_CAPS, models.PdbRow, _PDB_COLUMNS),
    View.NETPOL: _build(View.NETPOL, _READ_CAPS, models.NetPolRow, _NETPOL_COLUMNS),
    View.SERVICEACCOUNTS: _build(
        View.SERVICEACCOUNTS, _AUDIT_CAPS, models.ServiceAccountRow, _SERVICEACCOUNT_COLUMNS
    ),
    View.ROLES: _build(View.ROLES, _AUDIT_CAPS, models.RoleRow, _ROLE_COLUMNS),
    View.CLUSTERROLES: _build(
        View.CLUSTERROLES, _CLUSTER_READ_CAPS, models.ClusterRoleRow, _CLUSTERROLE_COLUMNS
    ),
    View.ROLEBINDINGS: _build(
        View.ROLEBINDINGS, _AUDIT_CAPS, models.RoleBindingRow, _ROLEBINDING_COLUMNS
    ),
    View.CLUSTERROLEBINDINGS: _build(
        View.CLUSTERROLEBINDINGS,
        _CLUSTER_READ_CAPS,
        models.ClusterRoleBindingRow,
        _CLUSTERROLEBINDING_COLUMNS,
    ),
    View.PORTFORWARDS: _build(
        View.PORTFORWARDS,
        _PORTFORWARDS_CAP,
        models.PortForwardRow,
        _PORTFORWARD_COLUMNS,
        name_cell=_pf_name,
        key_fn=_pf_key,
        name_width=22,
    ),
}


def _custom_name(row: models.ResourceRow) -> CellSpec:
    custom = _as(row, models.CustomRow)
    return _tint(_cut(custom.name), custom.name_style)


def _custom_cell(key: str) -> CellOf:
    def render(row: models.ResourceRow) -> CellSpec:
        custom = _as(row, models.CustomRow)
        return custom.cells.get(key, "-")

    return render


def _custom_sort(key: str) -> SortKey:
    def sort_key(row: models.ResourceRow) -> int | str:
        custom = _as(row, models.CustomRow)
        return custom.sort_values.get(key, 0 if key == "age" else "")

    return sort_key


def _with_namespace_column(spec: ViewSpec) -> ViewSpec:
    ns_col: ColumnDef[models.ResourceRow] = ColumnDef("Namespace", None, "namespace", row_namespace)
    base_key = spec.key_fn

    def _ns_key(row: models.ResourceRow) -> str:
        ns = row_namespace(row)
        base = base_key(row)
        return f"{ns}/{base}" if ns else base

    return ViewSpec(
        view=spec.view,
        title=spec.title,
        info_title=spec.info_title,
        singular=spec.singular,
        columns=(ns_col, *spec.columns),
        name_cell=spec.name_cell,
        key_fn=_ns_key,
        sort_keys={"namespace": row_namespace, **spec.sort_keys},
        capabilities=spec.capabilities,
        name_width=spec.name_width,
    )


def view_spec(view: models.ViewId, *, all_namespaces: bool = False) -> ViewSpec:
    """Return the :class:`ViewSpec` for a built-in, extra, or dynamic CRD view."""
    if isinstance(view, models.ExplorerView):
        spec = VIEW_SPECS[view]
    else:
        extra = get_registry().get_view(view)
        if extra is None:
            raise KeyError(f"Unknown view: {view}")
        sorts: dict[str, SortKey] = {"name": lambda row: row.name.lower()}
        sorts.update({col.key: _custom_sort(col.key) for col in extra.columns if col.sortable})
        columns = tuple(
            ColumnDef(col.title, None, col.key, _custom_cell(col.key)) for col in extra.columns
        )
        spec = ViewSpec(
            view=extra.view_id,
            title=extra.title,
            info_title=f"{extra.singular.title()} Info",
            singular=extra.singular,
            columns=columns,
            name_cell=_custom_name,
            key_fn=_default_key,
            sort_keys=sorts,
            capabilities=extra.capabilities,
        )
    if all_namespaces and (api := maybe_resource_spec(view)) is not None and api.namespaced:
        return _with_namespace_column(spec)
    return spec
