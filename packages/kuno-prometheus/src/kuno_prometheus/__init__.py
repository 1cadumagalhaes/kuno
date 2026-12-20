"""Prometheus Operator CRD views for kuno."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kuno.ext import (
    CustomRow,
    ExtraColumn,
    ExtraRegistry,
    ExtraResourceSpec,
    ResourceApiSpec,
    age_seconds,
    as_map,
    as_seq,
    format_age,
    nested,
    short,
    text,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

API_PREFIX = "/apis/monitoring.coreos.com/v1"
_GROUP = "prometheus"
_CELL_LIMIT = 48


def _format_selector(raw: Mapping[str, object]) -> str:
    selector = as_map(nested(raw, "spec", "selector"))
    labels = as_map(selector.get("matchLabels"))
    if labels:
        parts = [f"{key}={val}" for key, val in sorted(labels.items()) if isinstance(val, str)]
        if parts:
            return ", ".join(parts)
    expressions = as_seq(selector.get("matchExpressions"))
    if expressions:
        return f"{len(expressions)} expr"
    return "-"


def _format_namespaces(raw: Mapping[str, object]) -> str:
    ns_selector = as_map(nested(raw, "spec", "namespaceSelector"))
    if ns_selector.get("any") is True:
        return "*"
    names = [
        entry for entry in as_seq(ns_selector.get("matchNames")) if isinstance(entry, str) and entry
    ]
    return ", ".join(names) if names else "-"


def _parse_monitor_row(
    raw: Mapping[str, object],
    now: datetime,
    *,
    kind: str,
    endpoints_field: str,
) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    endpoint_count = len(as_seq(nested(raw, "spec", endpoints_field)))
    endpoints = str(endpoint_count)
    selector_full = _format_selector(raw)
    namespaces_full = _format_namespaces(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind=kind,
        namespace=namespace,
        cells={
            "endpoints": endpoints,
            "selector": short(selector_full, _CELL_LIMIT) if selector_full != "-" else "-",
            "namespaces": short(namespaces_full, _CELL_LIMIT) if namespaces_full != "-" else "-",
            "age": age_text,
        },
        sort_values={
            "endpoints": endpoint_count,
            "age": 0 if age is None else age,
        },
        details=(
            ("endpoints", endpoints),
            ("selector", selector_full),
            ("namespaces", namespaces_full),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _parse_servicemonitor(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_monitor_row(raw, now, kind="servicemonitor", endpoints_field="endpoints")


def _parse_podmonitor(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_monitor_row(raw, now, kind="podmonitor", endpoints_field="podMetricsEndpoints")


def _parse_prometheusrule(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    groups = as_seq(nested(raw, "spec", "groups"))
    group_count = len(groups)
    rule_count = sum(len(as_seq(as_map(group).get("rules"))) for group in groups)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="prometheusrule",
        namespace=namespace,
        cells={
            "groups": str(group_count),
            "rules": str(rule_count),
            "age": age_text,
        },
        sort_values={
            "groups": group_count,
            "rules": rule_count,
            "age": 0 if age is None else age,
        },
        details=(
            ("groups", str(group_count)),
            ("rules", str(rule_count)),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _optional_int(value: object) -> tuple[str, int]:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value), value
    return "-", 0


def _parse_alertmanager(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    version = text(nested(raw, "spec", "version"))
    replicas_text, replicas_sort = _optional_int(nested(raw, "spec", "replicas"))
    available_text, available_sort = _optional_int(nested(raw, "status", "availableReplicas"))
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="alertmanager",
        namespace=namespace,
        cells={
            "version": version,
            "replicas": replicas_text,
            "available": available_text,
            "age": age_text,
        },
        sort_values={
            "replicas": replicas_sort,
            "available": available_sort,
            "age": 0 if age is None else age,
        },
        details=(
            ("version", version),
            ("replicas", replicas_text),
            ("available", available_text),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


_SERVICEMONITORS_SPEC = ExtraResourceSpec(
    view_id="prometheus:servicemonitors",
    title="ServiceMonitors",
    singular="servicemonitor",
    api_spec=ResourceApiSpec(API_PREFIX, "servicemonitors", "ServiceMonitor"),
    columns=(
        ExtraColumn("Endpoints", "endpoints", sortable=True),
        ExtraColumn("Selector", "selector"),
        ExtraColumn("Namespaces", "namespaces"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_servicemonitor,
    command="servicemonitors",
    aliases=("sm", "smon"),
    description="List Prometheus Operator ServiceMonitors",
    group_name=_GROUP,
)

_PODMONITORS_SPEC = ExtraResourceSpec(
    view_id="prometheus:podmonitors",
    title="PodMonitors",
    singular="podmonitor",
    api_spec=ResourceApiSpec(API_PREFIX, "podmonitors", "PodMonitor"),
    columns=(
        ExtraColumn("Endpoints", "endpoints", sortable=True),
        ExtraColumn("Selector", "selector"),
        ExtraColumn("Namespaces", "namespaces"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_podmonitor,
    command="podmonitors",
    aliases=("pm", "pmon"),
    description="List Prometheus Operator PodMonitors",
    group_name=_GROUP,
)

_PROMETHEUSRULES_SPEC = ExtraResourceSpec(
    view_id="prometheus:prometheusrules",
    title="PrometheusRules",
    singular="prometheusrule",
    api_spec=ResourceApiSpec(API_PREFIX, "prometheusrules", "PrometheusRule"),
    columns=(
        ExtraColumn("Groups", "groups", sortable=True),
        ExtraColumn("Rules", "rules", sortable=True),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_prometheusrule,
    command="prometheusrules",
    aliases=("promrule", "prules"),
    description="List Prometheus Operator PrometheusRules",
    group_name=_GROUP,
)

_ALERTMANAGERS_SPEC = ExtraResourceSpec(
    view_id="prometheus:alertmanagers",
    title="Alertmanagers",
    singular="alertmanager",
    api_spec=ResourceApiSpec(API_PREFIX, "alertmanagers", "Alertmanager"),
    columns=(
        ExtraColumn("Version", "version"),
        ExtraColumn("Replicas", "replicas", sortable=True),
        ExtraColumn("Available", "available", sortable=True),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_alertmanager,
    command="alertmanagers",
    aliases=("am",),
    description="List Prometheus Operator Alertmanagers",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register Prometheus Operator views into ``registry``."""
    registry.register(_SERVICEMONITORS_SPEC)
    registry.register(_PODMONITORS_SPEC)
    registry.register(_PROMETHEUSRULES_SPEC)
    registry.register(_ALERTMANAGERS_SPEC)
