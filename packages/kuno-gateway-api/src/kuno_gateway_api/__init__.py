"""Gateway API CRD views for kuno."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kuno.ext import (
    ActionContext,
    CustomRow,
    ExtraColumn,
    ExtraRegistry,
    ExtraResourceSpec,
    ResourceApiSpec,
    age_seconds,
    as_map,
    as_seq,
    condition_field,
    format_age,
    nested,
    short,
    text,
)
from kuno.models import ExplorerView

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

API_PREFIX = "/apis/gateway.networking.k8s.io/v1"
BETA_API_PREFIX = "/apis/gateway.networking.k8s.io/v1beta1"
_GROUP = "gateway-api"
_CELL_LIMIT = 48


def _format_addresses(raw: Mapping[str, object]) -> str:
    values: list[str] = []
    for entry in as_seq(nested(raw, "status", "addresses")):
        value = text(as_map(entry).get("value"), "")
        if value:
            values.append(value)
    return ", ".join(values) if values else "-"


def _parse_gateway(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    gateway_class = text(nested(raw, "spec", "gatewayClassName"))
    addresses_full = _format_addresses(raw)
    addresses_cell = short(addresses_full, _CELL_LIMIT) if addresses_full != "-" else "-"
    programmed = text(condition_field(raw, "Programmed"))
    listener_count = len(as_seq(nested(raw, "spec", "listeners")))
    listeners = str(listener_count)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="gateway",
        namespace=namespace,
        cells={
            "class": gateway_class,
            "addresses": addresses_cell,
            "programmed": programmed,
            "listeners": listeners,
            "age": age_text,
        },
        sort_values={
            "programmed": programmed,
            "listeners": listener_count,
            "age": 0 if age is None else age,
        },
        details=(
            ("class", gateway_class),
            ("addresses", addresses_full),
            ("programmed", programmed),
            ("listeners", listeners),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _format_hostnames(raw: Mapping[str, object]) -> str:
    hosts = [
        entry
        for entry in as_seq(nested(raw, "spec", "hostnames"))
        if isinstance(entry, str) and entry
    ]
    return ", ".join(hosts) if hosts else "-"


def _format_parents(raw: Mapping[str, object]) -> str:
    items: list[str] = []
    for entry in as_seq(nested(raw, "spec", "parentRefs")):
        ref = as_map(entry)
        parent_name = text(ref.get("name"), "")
        if not parent_name:
            continue
        parent_ns = text(ref.get("namespace"), "")
        label = f"{parent_ns}/{parent_name}" if parent_ns else parent_name
        if label not in items:
            items.append(label)
    return ", ".join(items) if items else "-"


def _format_backend_ref(ref: Mapping[str, object]) -> str:
    backend_name = text(ref.get("name"), "")
    if not backend_name:
        return ""
    backend_kind = text(ref.get("kind"), "")
    label = (
        f"{backend_kind}/{backend_name}"
        if backend_kind and backend_kind != "Service"
        else backend_name
    )
    port = ref.get("port")
    if isinstance(port, int) and not isinstance(port, bool):
        return f"{label}:{port}"
    return label


def _format_backends(raw: Mapping[str, object]) -> str:
    items: list[str] = []
    for rule in as_seq(nested(raw, "spec", "rules")):
        for entry in as_seq(as_map(rule).get("backendRefs")):
            label = _format_backend_ref(as_map(entry))
            if label and label not in items:
                items.append(label)
    return ", ".join(items) if items else "-"


def _first_service_backend(raw: Mapping[str, object]) -> str:
    for rule in as_seq(nested(raw, "spec", "rules")):
        for entry in as_seq(as_map(rule).get("backendRefs")):
            ref = as_map(entry)
            backend_group = text(ref.get("group"), "")
            backend_kind = text(ref.get("kind"), "Service")
            backend_name = text(ref.get("name"), "")
            if backend_group == "" and backend_kind == "Service" and backend_name:
                return backend_name
    return ""


def _parse_route_row(raw: Mapping[str, object], now: datetime, kind: str) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    hostnames_full = _format_hostnames(raw)
    parents_full = _format_parents(raw)
    backends_full = _format_backends(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind=kind,
        namespace=namespace,
        cells={
            "hostnames": short(hostnames_full, _CELL_LIMIT) if hostnames_full != "-" else "-",
            "parents": short(parents_full, _CELL_LIMIT) if parents_full != "-" else "-",
            "backends": short(backends_full, _CELL_LIMIT) if backends_full != "-" else "-",
            "age": age_text,
        },
        sort_values={"age": 0 if age is None else age},
        details=(
            ("hostnames", hostnames_full),
            ("parents", parents_full),
            ("backends", backends_full),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _parse_httproute(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_route_row(raw, now, "httproute")


def _parse_grpcroute(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_route_row(raw, now, "grpcroute")


async def _open_httproute_service(ctx: ActionContext) -> str | None:
    svc_name = _first_service_backend(ctx.raw)
    if not svc_name:
        ctx.notify(f"No Service backend found for httproute/{ctx.name}", "warning")
        return None
    ctx.navigate(ExplorerView.SERVICES, svc_name)
    return None


def _format_refgrant_from(raw: Mapping[str, object]) -> str:
    items: list[str] = []
    for entry in as_seq(nested(raw, "spec", "from")):
        item = as_map(entry)
        ns = text(item.get("namespace"), "")
        kind = text(item.get("kind"), "")
        if ns and kind:
            items.append(f"{ns}/{kind}")
        elif kind or ns:
            items.append(kind or ns)
    return ", ".join(items) if items else "-"


def _format_refgrant_to(raw: Mapping[str, object]) -> str:
    items: list[str] = []
    for entry in as_seq(nested(raw, "spec", "to")):
        item = as_map(entry)
        kind = text(item.get("kind"), "")
        target_name = text(item.get("name"), "")
        if kind and target_name:
            items.append(f"{kind}/{target_name}")
        elif kind:
            items.append(kind)
    return ", ".join(items) if items else "-"


def _parse_referencegrant(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    from_full = _format_refgrant_from(raw)
    to_full = _format_refgrant_to(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="referencegrant",
        namespace=namespace,
        cells={
            "from": short(from_full, _CELL_LIMIT) if from_full != "-" else "-",
            "to": short(to_full, _CELL_LIMIT) if to_full != "-" else "-",
            "age": age_text,
        },
        sort_values={"age": 0 if age is None else age},
        details=(
            ("from", from_full),
            ("to", to_full),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


_GATEWAYS_SPEC = ExtraResourceSpec(
    view_id="gateway-api:gateways",
    title="Gateways",
    singular="gateway",
    api_spec=ResourceApiSpec(API_PREFIX, "gateways", "Gateway"),
    columns=(
        ExtraColumn("Class", "class"),
        ExtraColumn("Addresses", "addresses"),
        ExtraColumn("Programmed", "programmed", sortable=True),
        ExtraColumn("Listeners", "listeners", sortable=True),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_gateway,
    command="gateways",
    aliases=("gtw", "gw"),
    description="List Gateway API Gateways",
    group_name=_GROUP,
)

_HTTPROUTES_SPEC = ExtraResourceSpec(
    view_id="gateway-api:httproutes",
    title="HTTPRoutes",
    singular="httproute",
    api_spec=ResourceApiSpec(API_PREFIX, "httproutes", "HTTPRoute"),
    columns=(
        ExtraColumn("Hostnames", "hostnames"),
        ExtraColumn("Parents", "parents"),
        ExtraColumn("Backends", "backends"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_httproute,
    command="httproutes",
    aliases=("httproute",),
    description="List Gateway API HTTPRoutes",
    on_select=_open_httproute_service,
    group_name=_GROUP,
)

_GRPCROUTES_SPEC = ExtraResourceSpec(
    view_id="gateway-api:grpcroutes",
    title="GRPCRoutes",
    singular="grpcroute",
    api_spec=ResourceApiSpec(API_PREFIX, "grpcroutes", "GRPCRoute"),
    columns=(
        ExtraColumn("Hostnames", "hostnames"),
        ExtraColumn("Parents", "parents"),
        ExtraColumn("Backends", "backends"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_grpcroute,
    command="grpcroutes",
    aliases=("grpcroute",),
    description="List Gateway API GRPCRoutes",
    group_name=_GROUP,
)

_REFERENCEGRANTS_SPEC = ExtraResourceSpec(
    view_id="gateway-api:referencegrants",
    title="ReferenceGrants",
    singular="referencegrant",
    api_spec=ResourceApiSpec(BETA_API_PREFIX, "referencegrants", "ReferenceGrant"),
    columns=(
        ExtraColumn("From", "from"),
        ExtraColumn("To", "to"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_referencegrant,
    command="referencegrants",
    aliases=("refgrant",),
    description="List Gateway API ReferenceGrants",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register Gateway API views into ``registry``."""
    registry.register(_GATEWAYS_SPEC)
    registry.register(_HTTPROUTES_SPEC)
    registry.register(_GRPCROUTES_SPEC)
    registry.register(_REFERENCEGRANTS_SPEC)
