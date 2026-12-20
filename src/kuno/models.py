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
    JOBS = "jobs"
    CRONJOBS = "cronjobs"
    DAEMONSETS = "daemonsets"
    REPLICASETS = "replicasets"
    NODES = "nodes"
    INGRESSES = "ingresses"
    HPA = "hpa"
    PV = "pv"
    STORAGECLASSES = "storageclasses"
    ENDPOINTS = "endpoints"
    PDB = "pdb"
    NETPOL = "netpol"
    SERVICEACCOUNTS = "serviceaccounts"
    ROLES = "roles"
    CLUSTERROLES = "clusterroles"
    ROLEBINDINGS = "rolebindings"
    CLUSTERROLEBINDINGS = "clusterrolebindings"
    PORTFORWARDS = "portforwards"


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
    kubeconfig: str | None = None
    initial_view: str | None = None


@dataclass(frozen=True, slots=True)
class PortSpec:
    port: int
    protocol: str = "TCP"
    name: str = ""
    container: str = ""


@dataclass(frozen=True, slots=True)
class PortForwardRequest:
    local_port: int
    remote_port: int
    address: str = "127.0.0.1"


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
    favorite: bool = False
    kind: Literal["context"] = "context"


@dataclass(frozen=True, slots=True)
class NamespaceRow:
    name: str
    status: str
    age_seconds: int | None
    current: bool
    hidden: bool = False
    favorite: bool = False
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
class JobRow:
    name: str
    succeeded: int
    completions: int | None
    active: int
    failed: int
    status: str
    duration_seconds: int | None
    age_seconds: int | None
    containers: tuple[str, ...]
    selector: str = "-"
    owner: str = "-"
    namespace: str = ""
    kind: Literal["job"] = "job"


@dataclass(frozen=True, slots=True)
class CronJobRow:
    name: str
    schedule: str
    suspended: bool
    active: int
    last_schedule_seconds: int | None
    age_seconds: int | None
    concurrency_policy: str = "-"
    containers: tuple[str, ...] = ()
    namespace: str = ""
    kind: Literal["cronjob"] = "cronjob"


@dataclass(frozen=True, slots=True)
class DaemonSetRow:
    name: str
    desired: int
    current: int
    ready: int
    up_to_date: int
    available: int
    age_seconds: int | None
    containers: tuple[str, ...]
    node_selector: str = "-"
    cpu_req_m: int | None = None
    mem_req_b: int | None = None
    namespace: str = ""
    kind: Literal["daemonset"] = "daemonset"


@dataclass(frozen=True, slots=True)
class ReplicaSetRow:
    name: str
    desired: int
    current: int
    ready: int
    owner: str
    age_seconds: int | None
    containers: tuple[str, ...]
    namespace: str = ""
    kind: Literal["replicaset"] = "replicaset"


@dataclass(frozen=True, slots=True)
class NodeRow:
    name: str
    status: str
    roles: str
    taints_count: int
    taints: tuple[str, ...]
    kubelet_version: str
    age_seconds: int | None
    cpu_use_m: int | None = None
    cpu_cap_m: int | None = None
    mem_use_b: int | None = None
    mem_cap_b: int | None = None
    internal_ip: str = "-"
    os_image: str = "-"
    runtime: str = "-"
    unschedulable: bool = False
    kind: Literal["node"] = "node"


@dataclass(frozen=True, slots=True)
class IngressRow:
    name: str
    ingress_class: str
    hosts: str
    address: str
    ports: str
    age_seconds: int | None
    backends: tuple[str, ...] = ()
    namespace: str = ""
    kind: Literal["ingress"] = "ingress"


@dataclass(frozen=True, slots=True)
class HpaRow:
    name: str
    target: str
    min_replicas: int | None
    max_replicas: int
    current_replicas: int
    desired_replicas: int
    targets: str
    age_seconds: int | None
    namespace: str = ""
    kind: Literal["hpa"] = "hpa"


@dataclass(frozen=True, slots=True)
class PvRow:
    name: str
    capacity: str
    access: str
    reclaim_policy: str
    status: str
    claim: str
    storage_class: str
    age_seconds: int | None
    reason: str = "-"
    kind: Literal["pv"] = "pv"


@dataclass(frozen=True, slots=True)
class StorageClassRow:
    name: str
    provisioner: str
    reclaim_policy: str
    volume_binding_mode: str
    allow_expansion: bool
    is_default: bool
    age_seconds: int | None
    kind: Literal["storageclass"] = "storageclass"


@dataclass(frozen=True, slots=True)
class EndpointSliceRow:
    name: str
    address_type: str
    ready_count: int
    total_count: int
    ports: str
    endpoints: str
    age_seconds: int | None
    service_name: str = "-"
    namespace: str = ""
    kind: Literal["endpointslice"] = "endpointslice"


@dataclass(frozen=True, slots=True)
class PdbRow:
    name: str
    min_available: str
    max_unavailable: str
    allowed_disruptions: int
    current_healthy: int
    desired_healthy: int
    age_seconds: int | None
    selector: str = "-"
    namespace: str = ""
    kind: Literal["pdb"] = "pdb"


@dataclass(frozen=True, slots=True)
class NetPolRow:
    name: str
    pod_selector: str
    policy_types: str
    ingress_rules: int
    egress_rules: int
    age_seconds: int | None
    namespace: str = ""
    kind: Literal["netpol"] = "netpol"


@dataclass(frozen=True, slots=True)
class ServiceAccountRow:
    name: str
    secrets_count: int
    age_seconds: int | None
    automount: str = "-"
    namespace: str = ""
    kind: Literal["serviceaccount"] = "serviceaccount"


@dataclass(frozen=True, slots=True)
class RoleRow:
    name: str
    rules_count: int
    age_seconds: int | None
    rules_summary: tuple[str, ...] = ()
    namespace: str = ""
    kind: Literal["role"] = "role"


@dataclass(frozen=True, slots=True)
class ClusterRoleRow:
    name: str
    rules_count: int
    aggregated: bool
    age_seconds: int | None
    rules_summary: tuple[str, ...] = ()
    kind: Literal["clusterrole"] = "clusterrole"


@dataclass(frozen=True, slots=True)
class RoleBindingRow:
    name: str
    role_ref: str
    subjects: str
    subjects_detail: tuple[str, ...]
    age_seconds: int | None
    namespace: str = ""
    kind: Literal["rolebinding"] = "rolebinding"


@dataclass(frozen=True, slots=True)
class ClusterRoleBindingRow:
    name: str
    role_ref: str
    subjects: str
    subjects_detail: tuple[str, ...]
    age_seconds: int | None
    kind: Literal["clusterrolebinding"] = "clusterrolebinding"


@dataclass(frozen=True, slots=True)
class PortForwardRow:
    tunnel_id: str
    name: str
    context: str
    address: str
    local_port: int
    remote_port: int
    status: str
    age_seconds: int | None
    error: str = ""
    namespace: str = ""
    kind: Literal["portforward"] = "portforward"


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
    | JobRow
    | CronJobRow
    | DaemonSetRow
    | ReplicaSetRow
    | NodeRow
    | IngressRow
    | HpaRow
    | PvRow
    | StorageClassRow
    | EndpointSliceRow
    | PdbRow
    | NetPolRow
    | ServiceAccountRow
    | RoleRow
    | ClusterRoleRow
    | RoleBindingRow
    | ClusterRoleBindingRow
    | PortForwardRow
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
class ClusterOverview:
    context: str
    namespace: str
    all_namespaces: bool
    nodes_total: int | None
    nodes_ready: int
    nodes_not_ready: int
    cpu_use_m: int | None
    cpu_cap_m: int | None
    mem_use_b: int | None
    mem_cap_b: int | None
    pods_total: int
    pods_running: int
    pods_pending: int
    pods_failed: int
    pods_succeeded: int
    pods_other: int
    warnings_total: int
    recent_warnings: tuple[EventSummary, ...]
    notes: tuple[str, ...] = ()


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
    workload_kind: Literal["deployment", "statefulset", "daemonset", "job", "workflow"]
    name: str
    pod_names: tuple[str, ...]
    namespace: str
    kind: Literal["workload"] = "workload"


LogSource: TypeAlias = PodSource | WorkloadSource
