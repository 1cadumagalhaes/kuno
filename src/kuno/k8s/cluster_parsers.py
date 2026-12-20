"""Defensive parsers for cluster, networking, storage, and RBAC resources."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, TypeAlias, cast

from kuno.k8s.quantities import (
    format_age,
    format_cpu,
    format_memory,
    parse_cpu_millicores,
    parse_iso_age_seconds,
    parse_memory_bytes,
)
from kuno.models import (
    ClusterRoleBindingRow,
    ClusterRoleRow,
    EndpointSliceRow,
    HpaRow,
    IngressRow,
    NetPolRow,
    NodeRow,
    PdbRow,
    PvRow,
    RoleBindingRow,
    RoleRow,
    ServiceAccountRow,
    StorageClassRow,
)

if TYPE_CHECKING:
    from datetime import datetime

_MAX_RULES_SUMMARY = 10
_ACCESS_ABBREVIATIONS: dict[str, str] = {
    "ReadWriteOnce": "RWO",
    "ReadOnlyMany": "ROX",
    "ReadWriteMany": "RWX",
    "ReadWriteOncePod": "RWOP",
}
_HPA_METRIC_SECTIONS: dict[str, str] = {
    "Resource": "resource",
    "ContainerResource": "containerResource",
    "Pods": "pods",
    "Object": "object",
    "External": "external",
}
_CurrentMetric: TypeAlias = tuple[str, str | None, Mapping[str, object]]


def _map(value: object) -> Mapping[str, object]:
    if isinstance(value, dict):
        return cast("Mapping[str, object]", value)
    return {}


def _seq(value: object) -> list[object]:
    if isinstance(value, list):
        return cast("list[object]", value)
    return []


def _get(obj: object, *keys: str) -> object:
    current = obj
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _text(value: object, default: str = "-") -> str:
    text = _str(value)
    return default if text is None else text


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _int(value: object, default: int = 0) -> int:
    parsed = _optional_int(value)
    return default if parsed is None else parsed


def _name(raw: Mapping[str, object]) -> str | None:
    return _str(_get(raw, "metadata", "name"))


def _namespace(raw: Mapping[str, object]) -> str:
    return _text(_get(raw, "metadata", "namespace"), "")


def _age(raw: Mapping[str, object], now: datetime) -> int | None:
    return parse_iso_age_seconds(_get(raw, "metadata", "creationTimestamp"), now)


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _string_list(value: object) -> list[str]:
    return [item for item in _seq(value) if isinstance(item, str) and item]


def _selector_text(labels: Mapping[str, object]) -> str:
    pairs = sorted(f"{key}={value}" for key, value in labels.items() if isinstance(value, str))
    return ",".join(pairs) or "-"


def parse_node_metrics(payload: Mapping[str, object]) -> dict[str, Mapping[str, str]]:
    """Extract per-node CPU and memory usage strings from the node metrics API."""
    metrics: dict[str, Mapping[str, str]] = {}
    for entry in _seq(payload.get("items")):
        item = _map(entry)
        name = _str(_get(item, "metadata", "name"))
        usage = _map(item.get("usage"))
        cpu = _str(usage.get("cpu"))
        memory = _str(usage.get("memory"))
        if name is None or cpu is None or memory is None:
            continue
        metrics[name] = {"cpu": cpu, "memory": memory}
    return metrics


def _node_ready_status(raw: Mapping[str, object]) -> str:
    for entry in _seq(_get(raw, "status", "conditions")):
        condition = _map(entry)
        if condition.get("type") != "Ready":
            continue
        if condition.get("status") == "True":
            return "Ready"
        if condition.get("status") == "False":
            return "NotReady"
        return "Unknown"
    return "Unknown"


def _node_roles(raw: Mapping[str, object]) -> str:
    labels = _map(_get(raw, "metadata", "labels"))
    roles: set[str] = set()
    prefix = "node-role.kubernetes.io/"
    for key, value in labels.items():
        if key.startswith(prefix):
            suffix = key[len(prefix) :]
            if suffix:
                roles.add(suffix)
        elif key == "kubernetes.io/role":
            role = _str(value)
            if role is not None:
                roles.add(role)
    return ",".join(sorted(roles)) or "-"


def _node_taints(raw: Mapping[str, object]) -> tuple[str, ...]:
    taints: list[str] = []
    for entry in _seq(_get(raw, "spec", "taints")):
        taint = _map(entry)
        key = _str(taint.get("key"))
        if key is None:
            continue
        value = _str(taint.get("value"))
        effect = _text(taint.get("effect"), "")
        if value is None:
            taints.append(f"{key}:{effect}")
        else:
            taints.append(f"{key}={value}:{effect}")
    return tuple(taints)


def _node_cpu_cap(status: Mapping[str, object]) -> int | None:
    for section in ("allocatable", "capacity"):
        parsed = parse_cpu_millicores(_map(status.get(section)).get("cpu"))
        if parsed is not None:
            return parsed
    return None


def _node_mem_cap(status: Mapping[str, object]) -> int | None:
    for section in ("allocatable", "capacity"):
        parsed = parse_memory_bytes(_map(status.get(section)).get("memory"))
        if parsed is not None:
            return parsed
    return None


def _node_internal_ip(raw: Mapping[str, object]) -> str:
    for entry in _seq(_get(raw, "status", "addresses")):
        address = _map(entry)
        if address.get("type") == "InternalIP":
            return _text(address.get("address"))
    return "-"


def parse_node(
    raw: Mapping[str, object],
    now: datetime,
    *,
    metrics: Mapping[str, str] | None = None,
) -> NodeRow | None:
    """Parse a Node into a :class:`NodeRow`, applying optional node metrics."""
    name = _name(raw)
    if name is None:
        return None
    status = _map(raw.get("status"))
    unschedulable = _map(raw.get("spec")).get("unschedulable") is True
    node_status = _node_ready_status(raw)
    if unschedulable:
        node_status = f"{node_status},SchedulingDisabled"
    taints = _node_taints(raw)
    node_info = _map(status.get("nodeInfo"))
    return NodeRow(
        name=name,
        status=node_status,
        roles=_node_roles(raw),
        taints_count=len(taints),
        taints=taints,
        kubelet_version=_text(node_info.get("kubeletVersion")),
        age_seconds=_age(raw, now),
        cpu_use_m=parse_cpu_millicores(metrics.get("cpu")) if metrics is not None else None,
        cpu_cap_m=_node_cpu_cap(status),
        mem_use_b=parse_memory_bytes(metrics.get("memory")) if metrics is not None else None,
        mem_cap_b=_node_mem_cap(status),
        internal_ip=_node_internal_ip(raw),
        os_image=_text(node_info.get("osImage")),
        runtime=_text(node_info.get("containerRuntimeVersion")),
        unschedulable=unschedulable,
    )


def _ingress_hosts(spec: Mapping[str, object]) -> str:
    hosts = [_str(_map(entry).get("host")) or "*" for entry in _seq(spec.get("rules"))]
    return ",".join(_unique(hosts)) or "-"


def _ingress_address(raw: Mapping[str, object]) -> str:
    values: list[str] = []
    for entry in _seq(_get(raw, "status", "loadBalancer", "ingress")):
        item = _map(entry)
        value = _str(item.get("ip")) or _str(item.get("hostname"))
        if value is not None:
            values.append(value)
    return ",".join(_unique(values)) or "-"


def _backend_service_name(backend: object) -> str | None:
    entry = _map(backend)
    service_name = _str(_map(entry.get("service")).get("name"))
    return service_name if service_name is not None else _str(entry.get("serviceName"))


def _ingress_backends(spec: Mapping[str, object]) -> tuple[str, ...]:
    names: list[str] = []
    for rule_entry in _seq(spec.get("rules")):
        rule = _map(rule_entry)
        for path_entry in _seq(_get(rule, "http", "paths")):
            name = _backend_service_name(_map(path_entry).get("backend"))
            if name is not None:
                names.append(name)
    for default in (spec.get("defaultBackend"), spec.get("backend")):
        name = _backend_service_name(default)
        if name is not None:
            names.append(name)
            break
    return tuple(_unique(names))


def parse_ingress(raw: Mapping[str, object], now: datetime) -> IngressRow | None:
    """Parse a networking.k8s.io Ingress into an :class:`IngressRow`."""
    name = _name(raw)
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    annotations = _map(_get(raw, "metadata", "annotations"))
    ingress_class = (
        _str(spec.get("ingressClassName"))
        or _str(annotations.get("kubernetes.io/ingress.class"))
        or "-"
    )
    return IngressRow(
        name=name,
        ingress_class=ingress_class,
        hosts=_ingress_hosts(spec),
        address=_ingress_address(raw),
        ports="80, 443" if _seq(spec.get("tls")) else "80",
        age_seconds=_age(raw, now),
        backends=_ingress_backends(spec),
        namespace=_namespace(raw),
    )


def _metric_section(metric: Mapping[str, object]) -> tuple[str, Mapping[str, object]]:
    metric_type = _str(metric.get("type"))
    if metric_type is None:
        for candidate, section_key in _HPA_METRIC_SECTIONS.items():
            if isinstance(metric.get(section_key), Mapping):
                metric_type = candidate
                break
        else:
            metric_type = ""
    section_key = _HPA_METRIC_SECTIONS.get(metric_type)
    section = _map(metric.get(section_key)) if section_key is not None else {}
    return metric_type, section


def _metric_name(metric_type: str, section: Mapping[str, object]) -> str | None:
    if metric_type in ("Resource", "ContainerResource"):
        return _str(section.get("name"))
    return _str(_map(section.get("metric")).get("name"))


def _quantity_text(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, str)):
        return _str(value) if isinstance(value, str) else str(value)
    return None


def _metric_target(section: Mapping[str, object]) -> str | None:
    target = _map(section.get("target"))
    utilization = _optional_int(target.get("averageUtilization"))
    if utilization is not None:
        return f"{utilization}%"
    for key in ("averageValue", "value"):
        text = _quantity_text(target.get(key))
        if text is not None:
            return text
    return None


def _metric_current(section: Mapping[str, object] | None) -> str | None:
    if section is None:
        return None
    current = _map(section.get("current"))
    utilization = _optional_int(current.get("averageUtilization"))
    if utilization is not None:
        return f"{utilization}%"
    for key in ("averageValue", "value"):
        text = _quantity_text(current.get(key))
        if text is not None:
            return text
    return None


def _current_sections(status: Mapping[str, object]) -> list[_CurrentMetric]:
    sections: list[_CurrentMetric] = []
    for entry in _seq(status.get("currentMetrics")):
        metric_type, section = _metric_section(_map(entry))
        sections.append((metric_type, _metric_name(metric_type, section), section))
    return sections


def _find_current(
    metric_type: str,
    name: str,
    index: int,
    current: list[_CurrentMetric],
) -> Mapping[str, object] | None:
    for current_type, current_name, section in current:
        if current_type == metric_type and current_name == name:
            return section
    if index >= len(current):
        return None
    current_type, current_name, section = current[index]
    if current_type == metric_type and current_name in (None, name):
        return section
    return None


def _hpa_target_line(name: str, current: str | None, target: str | None) -> str:
    current_text = "<unknown>" if current is None else current
    target_text = "<unknown>" if target is None else target
    return f"{name} {current_text}/{target_text}"


def _hpa_targets(spec: Mapping[str, object], status: Mapping[str, object]) -> str:
    current_sections = _current_sections(status)
    lines: list[str] = []
    for index, entry in enumerate(_seq(spec.get("metrics"))):
        metric_type, section = _metric_section(_map(entry))
        name = _metric_name(metric_type, section)
        if name is None:
            continue
        target = _metric_target(section)
        current = _metric_current(_find_current(metric_type, name, index, current_sections))
        lines.append(_hpa_target_line(name, current, target))
    return ",".join(lines) or "-"


def parse_hpa(raw: Mapping[str, object], now: datetime) -> HpaRow | None:
    """Parse an autoscaling/v2 HorizontalPodAutoscaler into an :class:`HpaRow`."""
    name = _name(raw)
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    status = _map(raw.get("status"))
    ref = _map(spec.get("scaleTargetRef"))
    ref_kind, ref_name = _str(ref.get("kind")), _str(ref.get("name"))
    target = f"{ref_kind}/{ref_name}" if ref_kind is not None and ref_name is not None else "-"
    return HpaRow(
        name=name,
        target=target,
        min_replicas=_optional_int(spec.get("minReplicas")),
        max_replicas=_int(spec.get("maxReplicas")),
        current_replicas=_int(status.get("currentReplicas")),
        desired_replicas=_int(status.get("desiredReplicas")),
        targets=_hpa_targets(spec, status),
        age_seconds=_age(raw, now),
        namespace=_namespace(raw),
    )


def _pv_access(spec: Mapping[str, object]) -> str:
    modes = [
        _ACCESS_ABBREVIATIONS.get(mode, mode) for mode in _string_list(spec.get("accessModes"))
    ]
    return ",".join(modes) or "-"


def _pv_claim(spec: Mapping[str, object]) -> str:
    claim_ref = _map(spec.get("claimRef"))
    claim_name = _str(claim_ref.get("name"))
    if claim_name is None:
        return "-"
    namespace = _str(claim_ref.get("namespace"))
    return claim_name if namespace is None else f"{namespace}/{claim_name}"


def parse_pv(raw: Mapping[str, object], now: datetime) -> PvRow | None:
    """Parse a PersistentVolume into a :class:`PvRow`."""
    name = _name(raw)
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    status = _map(raw.get("status"))
    return PvRow(
        name=name,
        capacity=_text(_get(spec, "capacity", "storage")),
        access=_pv_access(spec),
        reclaim_policy=_text(spec.get("persistentVolumeReclaimPolicy")),
        status=_text(status.get("phase"), "Unknown"),
        claim=_pv_claim(spec),
        storage_class=_text(spec.get("storageClassName")),
        age_seconds=_age(raw, now),
        reason=_text(status.get("reason")),
    )


def parse_storageclass(raw: Mapping[str, object], now: datetime) -> StorageClassRow | None:
    """Parse a StorageClass into a :class:`StorageClassRow`."""
    name = _name(raw)
    if name is None:
        return None
    annotations = _map(_get(raw, "metadata", "annotations"))
    is_default = (
        annotations.get("storageclass.kubernetes.io/is-default-class") == "true"
        or annotations.get("storageclass.beta.kubernetes.io/is-default-class") == "true"
    )
    return StorageClassRow(
        name=name,
        provisioner=_text(raw.get("provisioner")),
        reclaim_policy=_text(raw.get("reclaimPolicy")),
        volume_binding_mode=_text(raw.get("volumeBindingMode")),
        allow_expansion=raw.get("allowVolumeExpansion") is True,
        is_default=is_default,
        age_seconds=_age(raw, now),
    )


def _endpointslice_ports(raw: Mapping[str, object]) -> str:
    parts: list[str] = []
    for entry in _seq(raw.get("ports")):
        port = _map(entry)
        number = _optional_int(port.get("port"))
        if number is None:
            continue
        parts.append(f"{number}/{_text(port.get('protocol'), 'TCP')}")
    return ",".join(parts) or "-"


def _endpointslice_addresses(endpoints: list[Mapping[str, object]]) -> str:
    addresses: list[str] = []
    for endpoint in endpoints:
        addresses.extend(_string_list(endpoint.get("addresses")))
    unique = _unique(addresses)
    if not unique:
        return "-"
    shown = ",".join(unique[:3])
    return shown if len(unique) <= 3 else f"{shown} (+{len(unique) - 3})"


def parse_endpointslice(raw: Mapping[str, object], now: datetime) -> EndpointSliceRow | None:
    """Parse a discovery.k8s.io EndpointSlice into an :class:`EndpointSliceRow`."""
    name = _name(raw)
    if name is None:
        return None
    endpoints = [_map(entry) for entry in _seq(raw.get("endpoints"))]
    ready_count = sum(
        1 for endpoint in endpoints if _map(endpoint.get("conditions")).get("ready") is not False
    )
    labels = _map(_get(raw, "metadata", "labels"))
    return EndpointSliceRow(
        name=name,
        address_type=_text(raw.get("addressType")),
        ready_count=ready_count,
        total_count=len(endpoints),
        ports=_endpointslice_ports(raw),
        endpoints=_endpointslice_addresses(endpoints),
        age_seconds=_age(raw, now),
        service_name=_text(labels.get("kubernetes.io/service-name")),
        namespace=_namespace(raw),
    )


def _pdb_value(value: object) -> str:
    if isinstance(value, bool):
        return "-"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value:
        return value
    return "-"


def parse_pdb(raw: Mapping[str, object], now: datetime) -> PdbRow | None:
    """Parse a PodDisruptionBudget into a :class:`PdbRow`."""
    name = _name(raw)
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    status = _map(raw.get("status"))
    selector = _map(_get(spec, "selector", "matchLabels"))
    return PdbRow(
        name=name,
        min_available=_pdb_value(spec.get("minAvailable")),
        max_unavailable=_pdb_value(spec.get("maxUnavailable")),
        allowed_disruptions=_int(status.get("disruptionsAllowed")),
        current_healthy=_int(status.get("currentHealthy")),
        desired_healthy=_int(status.get("desiredHealthy")),
        age_seconds=_age(raw, now),
        selector=_selector_text(selector),
        namespace=_namespace(raw),
    )


def _netpol_pod_selector(spec: Mapping[str, object]) -> str:
    pod_selector = spec.get("podSelector")
    if not isinstance(pod_selector, Mapping):
        return "-"
    labels = _map(pod_selector.get("matchLabels"))
    pairs = _selector_text(labels)
    return "<all>" if pairs == "-" else pairs


def _netpol_policy_types(spec: Mapping[str, object]) -> str:
    explicit = _string_list(spec.get("policyTypes"))
    if explicit:
        return ",".join(explicit)
    inferred: list[str] = []
    if _seq(spec.get("ingress")):
        inferred.append("Ingress")
    if _seq(spec.get("egress")):
        inferred.append("Egress")
    return ",".join(inferred) if inferred else "Ingress"


def parse_netpol(raw: Mapping[str, object], now: datetime) -> NetPolRow | None:
    """Parse a NetworkPolicy into a :class:`NetPolRow`."""
    name = _name(raw)
    if name is None:
        return None
    spec = _map(raw.get("spec"))
    return NetPolRow(
        name=name,
        pod_selector=_netpol_pod_selector(spec),
        policy_types=_netpol_policy_types(spec),
        ingress_rules=len(_seq(spec.get("ingress"))),
        egress_rules=len(_seq(spec.get("egress"))),
        age_seconds=_age(raw, now),
        namespace=_namespace(raw),
    )


def parse_serviceaccount(raw: Mapping[str, object], now: datetime) -> ServiceAccountRow | None:
    """Parse a ServiceAccount into a :class:`ServiceAccountRow`."""
    name = _name(raw)
    if name is None:
        return None
    automount = raw.get("automountServiceAccountToken")
    if automount is True:
        automount_text = "yes"
    elif automount is False:
        automount_text = "no"
    else:
        automount_text = "-"
    return ServiceAccountRow(
        name=name,
        secrets_count=len(_seq(raw.get("secrets"))),
        age_seconds=_age(raw, now),
        automount=automount_text,
        namespace=_namespace(raw),
    )


def _rule_text(rule: Mapping[str, object]) -> str:
    resources = _string_list(rule.get("resources")) or _string_list(rule.get("nonResourceURLs"))
    verbs = _string_list(rule.get("verbs"))
    return f"{','.join(resources) or '-'} [{','.join(verbs) or '-'}]"


def _rules_summary(rules: list[Mapping[str, object]]) -> tuple[str, ...]:
    return tuple(_rule_text(rule) for rule in rules[:_MAX_RULES_SUMMARY])


def _rules(raw: Mapping[str, object]) -> list[Mapping[str, object]]:
    return [_map(entry) for entry in _seq(raw.get("rules"))]


def parse_role(raw: Mapping[str, object], now: datetime) -> RoleRow | None:
    """Parse an rbac.authorization.k8s.io Role into a :class:`RoleRow`."""
    name = _name(raw)
    if name is None:
        return None
    rules = _rules(raw)
    return RoleRow(
        name=name,
        rules_count=len(rules),
        age_seconds=_age(raw, now),
        rules_summary=_rules_summary(rules),
        namespace=_namespace(raw),
    )


def parse_clusterrole(raw: Mapping[str, object], now: datetime) -> ClusterRoleRow | None:
    """Parse a ClusterRole into a :class:`ClusterRoleRow`."""
    name = _name(raw)
    if name is None:
        return None
    rules = _rules(raw)
    return ClusterRoleRow(
        name=name,
        rules_count=len(rules),
        aggregated=bool(raw.get("aggregationRule")),
        age_seconds=_age(raw, now),
        rules_summary=_rules_summary(rules),
    )


def _role_ref(raw: Mapping[str, object]) -> str:
    ref = _map(raw.get("roleRef"))
    kind, name = _str(ref.get("kind")), _str(ref.get("name"))
    return f"{kind}/{name}" if kind is not None and name is not None else "-"


def _subjects_detail(raw: Mapping[str, object]) -> tuple[str, ...]:
    detail: list[str] = []
    for entry in _seq(raw.get("subjects")):
        subject = _map(entry)
        kind, name = _str(subject.get("kind")), _str(subject.get("name"))
        if kind is None or name is None:
            continue
        namespace = _str(subject.get("namespace"))
        detail.append(f"{kind}/{name}" if namespace is None else f"{kind}/{namespace}/{name}")
    return tuple(detail)


def _subjects_text(detail: tuple[str, ...]) -> str:
    if not detail:
        return "-"
    suffix = f" (+{len(detail) - 1})" if len(detail) > 1 else ""
    return f"{detail[0]}{suffix}"


def parse_rolebinding(raw: Mapping[str, object], now: datetime) -> RoleBindingRow | None:
    """Parse an rbac.authorization.k8s.io RoleBinding into a :class:`RoleBindingRow`."""
    name = _name(raw)
    if name is None:
        return None
    detail = _subjects_detail(raw)
    return RoleBindingRow(
        name=name,
        role_ref=_role_ref(raw),
        subjects=_subjects_text(detail),
        subjects_detail=detail,
        age_seconds=_age(raw, now),
        namespace=_namespace(raw),
    )


def parse_clusterrolebinding(
    raw: Mapping[str, object], now: datetime
) -> ClusterRoleBindingRow | None:
    """Parse a ClusterRoleBinding into a :class:`ClusterRoleBindingRow`."""
    name = _name(raw)
    if name is None:
        return None
    detail = _subjects_detail(raw)
    return ClusterRoleBindingRow(
        name=name,
        role_ref=_role_ref(raw),
        subjects=_subjects_text(detail),
        subjects_detail=detail,
        age_seconds=_age(raw, now),
    )


ClusterRow: TypeAlias = (
    NodeRow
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
)


def _node_fields(row: NodeRow) -> list[tuple[str, str]]:
    return [
        ("status", row.status),
        ("roles", row.roles),
        ("taints", ", ".join(row.taints) or "-"),
        ("kubelet", row.kubelet_version),
        ("os", row.os_image),
        ("runtime", row.runtime),
        ("internal ip", row.internal_ip),
        (
            "cpu",
            f"use {format_cpu(row.cpu_use_m)} / cap {format_cpu(row.cpu_cap_m)}",
        ),
        (
            "memory",
            f"use {format_memory(row.mem_use_b)} / cap {format_memory(row.mem_cap_b)}",
        ),
        ("age", format_age(row.age_seconds)),
    ]


def _ingress_fields(row: IngressRow) -> list[tuple[str, str]]:
    return [
        ("class", row.ingress_class),
        ("hosts", row.hosts),
        ("address", row.address),
        ("ports", row.ports),
        ("backends", ", ".join(row.backends) or "-"),
        ("age", format_age(row.age_seconds)),
    ]


def _hpa_fields(row: HpaRow) -> list[tuple[str, str]]:
    return [
        ("target", row.target),
        ("min replicas", "-" if row.min_replicas is None else str(row.min_replicas)),
        ("max replicas", str(row.max_replicas)),
        ("current replicas", str(row.current_replicas)),
        ("desired replicas", str(row.desired_replicas)),
        ("targets", row.targets),
        ("age", format_age(row.age_seconds)),
    ]


def _pv_fields(row: PvRow) -> list[tuple[str, str]]:
    return [
        ("capacity", row.capacity),
        ("access", row.access),
        ("reclaim policy", row.reclaim_policy),
        ("status", row.status),
        ("claim", row.claim),
        ("storage class", row.storage_class),
        ("reason", row.reason),
        ("age", format_age(row.age_seconds)),
    ]


def _storageclass_fields(row: StorageClassRow) -> list[tuple[str, str]]:
    return [
        ("provisioner", row.provisioner),
        ("reclaim policy", row.reclaim_policy),
        ("volume binding mode", row.volume_binding_mode),
        ("allow expansion", "yes" if row.allow_expansion else "no"),
        ("default", "yes" if row.is_default else "no"),
        ("age", format_age(row.age_seconds)),
    ]


def _endpointslice_fields(row: EndpointSliceRow) -> list[tuple[str, str]]:
    return [
        ("address type", row.address_type),
        ("ready", f"{row.ready_count}/{row.total_count}"),
        ("ports", row.ports),
        ("endpoints", row.endpoints),
        ("service", row.service_name),
        ("age", format_age(row.age_seconds)),
    ]


def _pdb_fields(row: PdbRow) -> list[tuple[str, str]]:
    return [
        ("min available", row.min_available),
        ("max unavailable", row.max_unavailable),
        ("allowed disruptions", str(row.allowed_disruptions)),
        ("current healthy", str(row.current_healthy)),
        ("desired healthy", str(row.desired_healthy)),
        ("selector", row.selector),
        ("age", format_age(row.age_seconds)),
    ]


def _netpol_fields(row: NetPolRow) -> list[tuple[str, str]]:
    return [
        ("pod selector", row.pod_selector),
        ("policy types", row.policy_types),
        ("ingress rules", str(row.ingress_rules)),
        ("egress rules", str(row.egress_rules)),
        ("age", format_age(row.age_seconds)),
    ]


def _serviceaccount_fields(row: ServiceAccountRow) -> list[tuple[str, str]]:
    return [
        ("secrets", str(row.secrets_count)),
        ("automount", row.automount),
        ("age", format_age(row.age_seconds)),
    ]


def _role_fields(row: RoleRow | ClusterRoleRow) -> list[tuple[str, str]]:
    fields = [
        ("rules", str(row.rules_count)),
        ("rules summary", "; ".join(row.rules_summary) or "-"),
        ("age", format_age(row.age_seconds)),
    ]
    if isinstance(row, ClusterRoleRow):
        fields.insert(0, ("aggregated", "yes" if row.aggregated else "no"))
    return fields


def _binding_fields(row: RoleBindingRow | ClusterRoleBindingRow) -> list[tuple[str, str]]:
    return [
        ("role ref", row.role_ref),
        ("subjects", ", ".join(row.subjects_detail) or "-"),
        ("age", format_age(row.age_seconds)),
    ]


def cluster_detail_fields(row: ClusterRow) -> list[tuple[str, str]]:
    """The label/value pairs of the detail pane for one cluster row variant."""
    fields: list[tuple[str, str]] = []
    match row:
        case NodeRow():
            fields = _node_fields(row)
        case IngressRow():
            fields = _ingress_fields(row)
        case HpaRow():
            fields = _hpa_fields(row)
        case PvRow():
            fields = _pv_fields(row)
        case StorageClassRow():
            fields = _storageclass_fields(row)
        case EndpointSliceRow():
            fields = _endpointslice_fields(row)
        case PdbRow():
            fields = _pdb_fields(row)
        case NetPolRow():
            fields = _netpol_fields(row)
        case ServiceAccountRow():
            fields = _serviceaccount_fields(row)
        case RoleRow() | ClusterRoleRow():
            fields = _role_fields(row)
        case RoleBindingRow() | ClusterRoleBindingRow():
            fields = _binding_fields(row)
    return fields
