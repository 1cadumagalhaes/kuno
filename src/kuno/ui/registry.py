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
from kuno.k8s.quantities import format_use_req as _use
from kuno.k8s.resources import maybe_resource_spec
from kuno.ui.table import CellSpec, ColumnDef

if TYPE_CHECKING:
    from collections.abc import Mapping

View = models.ExplorerView

Capability: TypeAlias = Literal[
    "delete", "restart", "logs", "describe", "yaml", "events", "toggle_hidden"
]
SortKey: TypeAlias = Callable[[models.ResourceRow], int | str]
RowT = TypeVar("RowT")
T = TypeVar("T")
CellOf: TypeAlias = Callable[[models.ResourceRow], CellSpec]
Caps: TypeAlias = frozenset[Capability]
ColumnSpec: TypeAlias = tuple[
    str, str, Callable[[RowT], CellSpec], Callable[[RowT], int | str] | None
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


def _ns(row: models.ResourceRow, text: str) -> CellSpec:
    return _tint(text, FADE_STYLE if _as(row, models.NamespaceRow).hidden else "")


def _ready(row: models.DeploymentRow | models.StatefulSetRow) -> CellSpec:
    return f"{row.ready_count}/{row.desired_count}"


def _pod_name(row: models.ResourceRow) -> CellSpec:
    pod = _as(row, models.PodRow)
    return _tint(_cut(pod.name), _style(pod))


def _namespace_name(row: models.ResourceRow) -> CellSpec:
    namespace = _as(row, models.NamespaceRow)
    if namespace.hidden:
        return (f"{_cut(namespace.name)} (hidden)", FADE_STYLE)
    return _cut(namespace.name)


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
        ),
    ):
        return row.namespace
    return ""


def _default_name(row: models.ResourceRow) -> CellSpec:
    return _cut(row.name)


def _default_key(row: models.ResourceRow) -> str:
    return row.name


_NO_CAPS: Caps = frozenset()
_PODS_CAP: Caps = frozenset({"delete", "logs", "describe", "yaml", "events"})
_CONTAINERS_CAP: Caps = frozenset({"logs", "describe"})
_CRDS_CAP: Caps = frozenset({"describe", "yaml"})
_NAMESPACES_CAP: Caps = frozenset({"toggle_hidden"})
_READ_CAPS: Caps = frozenset({"delete", "describe", "yaml", "events"})
_WORKLOAD_CAP: Caps = frozenset({"delete", "restart", "logs", "describe", "yaml", "events"})
_TITLES: Mapping[models.ExplorerView, str] = {
    models.ExplorerView.CONFIGMAPS: "ConfigMaps",
    models.ExplorerView.CRDS: "CRDs",
    models.ExplorerView.STATEFULSETS: "StatefulSets",
    models.ExplorerView.PVC: "PVC",
}
_INFO_TITLES: Mapping[models.ExplorerView, str] = {
    models.ExplorerView.CONFIGMAPS: "ConfigMap Info",
    models.ExplorerView.CRDS: "CRD Info",
    models.ExplorerView.PVC: "PVC Info",
    models.ExplorerView.STATEFULSETS: "StatefulSet Info",
}

_POD_COLUMNS: tuple[ColumnSpec[models.PodRow], ...] = (
    ("Ready", "ready", lambda r: _dim(r, f"{r.ready_count}/{r.total_count}"), None),
    ("Status", "status", lambda r: _tint(r.status, _style(r)), lambda r: _rank(r.status)),
    ("Restarts", "restarts", lambda r: _dim(r, str(r.restarts)), lambda r: r.restarts),
    ("Age", "age", lambda r: _dim(r, _age(r.age_seconds)), lambda r: _secs(r.age_seconds)),
    ("CPU Use/Req", "cpu", lambda r: _dim(r, _use(r.cpu_use_m, r.cpu_req_m, _cpu)), None),
    ("Mem Use/Req", "memory", lambda r: _dim(r, _use(r.mem_use_b, r.mem_req_b, _mem)), None),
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


def _build(
    view: models.ExplorerView,
    capabilities: Caps,
    kind: type[RowT],
    specs: tuple[ColumnSpec[RowT], ...],
    *,
    name_cell: Callable[[RowT], CellSpec] | None = None,
    key_fn: Callable[[RowT], str] | None = None,
) -> ViewSpec:
    """Assemble one view's spec, narrowing its extractors to the row type once."""
    singular = view.value.removesuffix("s")
    sorts: dict[str, SortKey] = {"name": lambda row: row.name.lower()}
    sorts.update({key: _narrow(kind, sort) for _, key, _, sort in specs if sort is not None})
    columns = tuple(ColumnDef(name, None, key, _narrow(kind, cell)) for name, key, cell, _ in specs)
    return ViewSpec(
        view=view,
        title=_TITLES.get(view, view.value.title()),
        info_title=_INFO_TITLES.get(view, f"{singular.title()} Info"),
        singular=singular,
        columns=columns,
        name_cell=_default_name if name_cell is None else _narrow(kind, name_cell),
        key_fn=_default_key if key_fn is None else _narrow(kind, key_fn),
        sort_keys=sorts,
        capabilities=capabilities,
    )


VIEW_SPECS: Mapping[models.ExplorerView, ViewSpec] = {
    View.PODS: _build(View.PODS, _PODS_CAP, models.PodRow, _POD_COLUMNS, name_cell=_pod_name),
    View.CONTAINERS: _build(
        View.CONTAINERS,
        _CONTAINERS_CAP,
        models.ContainerRow,
        _CONTAINER_COLUMNS,
        name_cell=_container_name,
        key_fn=_container_key,
    ),
    View.CONTEXTS: _build(View.CONTEXTS, _NO_CAPS, models.ContextRow, _CONTEXT_COLUMNS),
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
    View.SERVICES: _build(View.SERVICES, _READ_CAPS, models.ServiceRow, _SERVICE_COLUMNS),
    View.PVC: _build(View.PVC, _READ_CAPS, models.PvcRow, _PVC_COLUMNS),
    View.SECRETS: _build(View.SECRETS, _READ_CAPS, models.SecretRow, _SECRET_COLUMNS),
    View.CONFIGMAPS: _build(View.CONFIGMAPS, _READ_CAPS, models.ConfigMapRow, _CONFIGMAP_COLUMNS),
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
