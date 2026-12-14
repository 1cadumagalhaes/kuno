"""Typed rows, sources and startup configuration shared across kuno."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, TypeAlias


class ExplorerView(StrEnum):
    CONTAINERS = "containers"
    CONTEXTS = "contexts"
    NAMESPACES = "namespaces"
    PODS = "pods"
    DEPLOYMENTS = "deployments"
    STATEFULSETS = "statefulsets"
    SERVICES = "services"
    PVC = "pvc"
    SECRETS = "secrets"


class LogMode(StrEnum):
    RAW = "raw"
    STRUCTURED = "structured"


ClearPodStatus: TypeAlias = Literal["Failed", "Succeeded", "Evicted"]


@dataclass(frozen=True, slots=True)
class StartupConfig:
    context: str | None = None
    namespace: str | None = None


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
    kind: Literal["statefulset"] = "statefulset"


@dataclass(frozen=True, slots=True)
class ServiceRow:
    name: str
    service_type: str
    cluster_ip: str
    ports: str
    age_seconds: int | None
    selector: str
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
    kind: Literal["pvc"] = "pvc"


@dataclass(frozen=True, slots=True)
class SecretRow:
    name: str
    secret_type: str
    data_items: int
    immutable: bool
    age_seconds: int | None
    kind: Literal["secret"] = "secret"


ResourceRow: TypeAlias = (
    PodRow
    | ContainerRow
    | ContextRow
    | NamespaceRow
    | DeploymentRow
    | StatefulSetRow
    | ServiceRow
    | PvcRow
    | SecretRow
)


@dataclass(slots=True)
class PodSummary:
    name: str
    ready: str
    status: str
    restarts: int
    age: str
    containers: str
    cpu: str
    memory: str
    cpu_usage: str = "-"
    cpu_requests: str = "-"
    cpu_limits: str = "-"
    memory_usage: str = "-"
    memory_requests: str = "-"
    memory_limits: str = "-"
    node: str = "-"
    pod_ip: str = "-"
    host_ip: str = "-"
    qos_class: str = "-"
    priority: str = "-"
    created: str = "-"
    started: str = "-"
    conditions: tuple[str, ...] = field(default_factory=tuple)
    owners: tuple[str, ...] = field(default_factory=tuple)
    container_details: tuple[str, ...] = field(default_factory=tuple)


@dataclass(slots=True)
class ContainerSummary:
    name: str
    pod: str
    ready: str
    state: str
    restarts: int
    image: str
    cpu: str
    memory: str


@dataclass(slots=True)
class PodSource:
    pod_name: str
    container_name: str | None = None
    all_containers: list[str] | None = None


@dataclass(slots=True)
class WorkloadSource:
    kind: str
    name: str
    pod_names: list[str]
    namespace: str


@dataclass(slots=True)
class ContextSummary:
    name: str
    cluster: str
    user: str
    namespace: str
    current: str


@dataclass(slots=True)
class NamespaceSummary:
    name: str
    status: str
    age: str
    current: str


@dataclass(slots=True)
class DeploymentSummary:
    name: str
    ready: str
    up_to_date: int
    available: int
    age: str
    containers: str
    cpu: str
    memory: str


@dataclass(slots=True)
class StatefulSetSummary:
    name: str
    ready: str
    updated: int
    current: int
    age: str
    containers: str
    cpu: str
    memory: str


@dataclass(slots=True)
class ServiceSummary:
    name: str
    type: str
    cluster_ip: str
    ports: str
    age: str
    selector: str


@dataclass(slots=True)
class PvcSummary:
    name: str
    status: str
    volume: str
    capacity: str
    access: str
    storage_class: str
    age: str


@dataclass(slots=True)
class SecretSummary:
    name: str
    type: str
    data_items: int
    immutable: str
    age: str


@dataclass(slots=True)
class EventSummary:
    name: str
    type: str
    reason: str
    message: str
    age: str
    object_kind: str
    object_name: str
    count: int
