"""Typed rows, sources and startup configuration shared across kuno."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, TypeAlias

if TYPE_CHECKING:
    from collections.abc import Mapping


class ExplorerView(StrEnum):
    CONFIGMAPS = "configmaps"
    CONTAINERS = "containers"
    CONTEXTS = "contexts"
    CRDS = "crds"
    NAMESPACES = "namespaces"
    PODS = "pods"
    DEPLOYMENTS = "deployments"
    STATEFULSETS = "statefulsets"
    SERVICES = "services"
    PVC = "pvc"
    SECRETS = "secrets"


ViewId: TypeAlias = ExplorerView | str


class LogMode(StrEnum):
    RAW = "raw"
    STRUCTURED = "structured"


ClearPodStatus: TypeAlias = Literal["Failed", "Succeeded", "Evicted"]


@dataclass(frozen=True, slots=True)
class StartupConfig:
    context: str | None = None
    namespace: str | None = None
    all_namespaces: bool = False
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class PodRow:
    name: str
    ready_count: int
    total_count: int
    status: str
    restarts: int
    age_seconds: int | None
    containers: tuple[str, ...]
    cpu_use_m: int | None = None
    cpu_req_m: int | None = None
    cpu_lim_m: int | None = None
    mem_use_b: int | None = None
    mem_req_b: int | None = None
    mem_lim_b: int | None = None
    node: str = "-"
    pod_ip: str = "-"
    host_ip: str = "-"
    qos_class: str = "-"
    priority: str = "-"
    created: str = "-"
    started: str = "-"
    conditions: tuple[str, ...] = ()
    owners: tuple[str, ...] = ()
    init_containers: tuple[str, ...] = ()
    ephemeral_containers: tuple[str, ...] = ()
    namespace: str = ""
    kind: Literal["pod"] = "pod"


@dataclass(frozen=True, slots=True)
class ContainerRow:
    name: str
    pod: str
    ready: bool
    state: str
    restarts: int
    image: str
    cpu_req_m: int | None = None
    mem_req_b: int | None = None
    container_kind: Literal["container", "init", "ephemeral"] = "container"
    namespace: str = ""
    kind: Literal["container"] = "container"


@dataclass(frozen=True, slots=True)
class ContextRow:
    name: str
    cluster: str
    user: str
    namespace: str
    current: bool
    kind: Literal["context"] = "context"


@dataclass(frozen=True, slots=True)
class NamespaceRow:
    name: str
    status: str
    age_seconds: int | None
    current: bool
    hidden: bool = False
    kind: Literal["namespace"] = "namespace"


@dataclass(frozen=True, slots=True)
class DeploymentRow:
    name: str
    ready_count: int
    desired_count: int
    up_to_date: int
    available: int
    age_seconds: int | None
    containers: tuple[str, ...]
    cpu_req_m: int | None = None
    mem_req_b: int | None = None
    namespace: str = ""
    kind: Literal["deployment"] = "deployment"


@dataclass(frozen=True, slots=True)
class StatefulSetRow:
    name: str
    ready_count: int
    desired_count: int
    updated: int
    current: int
    age_seconds: int | None
    containers: tuple[str, ...]
    cpu_req_m: int | None = None
    mem_req_b: int | None = None
    namespace: str = ""
    kind: Literal["statefulset"] = "statefulset"


@dataclass(frozen=True, slots=True)
class ServiceRow:
    name: str
    service_type: str
    cluster_ip: str
    ports: str
    age_seconds: int | None
    selector: str
    namespace: str = ""
    kind: Literal["service"] = "service"


@dataclass(frozen=True, slots=True)
class PvcRow:
    name: str
    status: str
    volume: str
    capacity: str
    access: str
    storage_class: str
    age_seconds: int | None
    namespace: str = ""
    kind: Literal["pvc"] = "pvc"


@dataclass(frozen=True, slots=True)
class SecretRow:
    name: str
    secret_type: str
    data_items: int
    immutable: bool
    age_seconds: int | None
    namespace: str = ""
    kind: Literal["secret"] = "secret"


@dataclass(frozen=True, slots=True)
class ConfigMapRow:
    name: str
    data_items: int
    immutable: bool
    age_seconds: int | None
    namespace: str = ""
    kind: Literal["configmap"] = "configmap"


@dataclass(frozen=True, slots=True)
class CrdRow:
    name: str
    group: str
    version: str
    crd_kind: str
    plural: str
    scope: str
    age_seconds: int | None
    kind: Literal["crd"] = "crd"


@dataclass(frozen=True, slots=True)
class CustomRow:
    name: str
    kind: str
    namespace: str = ""
    cells: Mapping[str, str | tuple[str, str]] = field(default_factory=dict)
    sort_values: Mapping[str, int | str] = field(default_factory=dict)
    details: tuple[tuple[str, str], ...] = ()
    name_style: str = ""
    raw: Mapping[str, object] = field(default_factory=dict)


ResourceRow: TypeAlias = (
    PodRow
    | ContainerRow
    | ContextRow
    | CrdRow
    | CustomRow
    | NamespaceRow
    | DeploymentRow
    | StatefulSetRow
    | ServiceRow
    | PvcRow
    | SecretRow
    | ConfigMapRow
)


@dataclass(frozen=True, slots=True)
class EventSummary:
    name: str
    event_type: str
    reason: str
    message: str
    age_seconds: int | None
    object_kind: str
    object_name: str
    count: int


@dataclass(frozen=True, slots=True)
class PodSource:
    pod_name: str
    container_name: str | None = None
    all_containers: tuple[str, ...] = ()
    init_containers: tuple[str, ...] = ()
    ephemeral_containers: tuple[str, ...] = ()
    kind: Literal["pod"] = "pod"


@dataclass(frozen=True, slots=True)
class WorkloadSource:
    workload_kind: Literal["deployment", "statefulset", "workflow"]
    name: str
    pod_names: tuple[str, ...]
    namespace: str
    kind: Literal["workload"] = "workload"


LogSource: TypeAlias = PodSource | WorkloadSource
