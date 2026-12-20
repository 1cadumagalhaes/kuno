"""Traefik CRD views for kuno."""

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
    format_age,
    nested,
    short,
    text,
)
from kuno.models import ExplorerView

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

API_PREFIX = "/apis/traefik.io/v1alpha1"
_GROUP = "traefik"
_LIST_LIMIT = 40


def _join_names(items: list[object], limit: int = _LIST_LIMIT) -> str:
    values = [item for item in items if isinstance(item, str) and item]
    return short(", ".join(values), limit) if values else "-"


def _tls_summary(raw: Mapping[str, object]) -> str:
    tls = as_map(nested(raw, "spec", "tls"))
    if not tls:
        return "-"
    secret = text(tls.get("secretName"), "")
    if secret:
        return secret
    resolver = text(tls.get("certResolver"), "")
    if resolver:
        return resolver
    return "enabled"


def _middleware_names(routes: list[object]) -> str:
    names: list[str] = []
    seen: set[str] = set()
    for route_entry in routes:
        for mw_entry in as_seq(as_map(route_entry).get("middlewares")):
            mw_name = text(as_map(mw_entry).get("name"), "")
            if mw_name and mw_name not in seen:
                seen.add(mw_name)
                names.append(mw_name)
    return short(", ".join(names), _LIST_LIMIT) if names else "-"


def _route_matches(routes: list[object]) -> str:
    matches = [match for entry in routes if (match := text(as_map(entry).get("match"), ""))]
    return short(", ".join(matches), _LIST_LIMIT) if matches else "-"


def _parse_ingressroute(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    entrypoints = _join_names(as_seq(nested(raw, "spec", "entryPoints")))
    route_items = as_seq(nested(raw, "spec", "routes"))
    routes = _route_matches(route_items)
    tls = _tls_summary(raw)
    middlewares = _middleware_names(route_items)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="ingressroute",
        namespace=namespace,
        cells={
            "entrypoints": entrypoints,
            "routes": routes,
            "tls": tls,
            "middlewares": middlewares,
            "age": age_text,
        },
        sort_values={"age": 0 if age is None else age},
        details=(
            ("entrypoints", entrypoints),
            ("routes", routes),
            ("tls", tls),
            ("middlewares", middlewares),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _first_backend_service(raw: Mapping[str, object]) -> str | None:
    for route_entry in as_seq(nested(raw, "spec", "routes")):
        for svc_entry in as_seq(as_map(route_entry).get("services")):
            svc = as_map(svc_entry)
            svc_kind = svc.get("kind")
            if svc_kind is not None and svc_kind != "Service":
                continue
            svc_name = text(svc.get("name"), "")
            if svc_name:
                return svc_name
    return None


async def _open_backend_service(ctx: ActionContext) -> str | None:
    svc_name = _first_backend_service(ctx.raw)
    if svc_name is None:
        ctx.notify(f"No backend service found for ingressroute/{ctx.name}", "warning")
        return None
    ctx.navigate(ExplorerView.SERVICES, svc_name)
    return None


def _parse_ingressroutetcp(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    entrypoints = _join_names(as_seq(nested(raw, "spec", "entryPoints")))
    routes = _route_matches(as_seq(nested(raw, "spec", "routes")))
    tls = _tls_summary(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="ingressroutetcp",
        namespace=namespace,
        cells={"entrypoints": entrypoints, "routes": routes, "tls": tls, "age": age_text},
        sort_values={"age": 0 if age is None else age},
        details=(
            ("entrypoints", entrypoints),
            ("routes", routes),
            ("tls", tls),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _parse_middleware(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    spec = as_map(raw.get("spec"))
    mw_type = ", ".join(sorted(spec)) if spec else "-"
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="middleware",
        namespace=namespace,
        cells={"type": mw_type, "age": age_text},
        sort_values={"age": 0 if age is None else age},
        details=(("type", mw_type), ("age", age_text)),
        raw=dict(raw),
    )


def _parse_tlsstore(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    default_cert = text(nested(raw, "spec", "defaultCertificate", "secretName"))
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="tlsstore",
        namespace=namespace,
        cells={"default_cert": default_cert, "age": age_text},
        sort_values={"age": 0 if age is None else age},
        details=(("default cert", default_cert), ("age", age_text)),
        raw=dict(raw),
    )


_INGRESSROUTES_SPEC = ExtraResourceSpec(
    view_id="traefik:ingressroutes",
    title="IngressRoutes",
    singular="ingressroute",
    api_spec=ResourceApiSpec(API_PREFIX, "ingressroutes", "IngressRoute"),
    columns=(
        ExtraColumn("EntryPoints", "entrypoints"),
        ExtraColumn("Routes", "routes"),
        ExtraColumn("TLS", "tls"),
        ExtraColumn("Middlewares", "middlewares"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_ingressroute,
    command="ingressroutes",
    aliases=("ir", "ingressroute"),
    description="List Traefik IngressRoutes",
    on_select=_open_backend_service,
    group_name=_GROUP,
)

_INGRESSROUTETCPS_SPEC = ExtraResourceSpec(
    view_id="traefik:ingressroutetcps",
    title="IngressRouteTCPs",
    singular="ingressroutetcp",
    api_spec=ResourceApiSpec(API_PREFIX, "ingressroutetcps", "IngressRouteTCP"),
    columns=(
        ExtraColumn("EntryPoints", "entrypoints"),
        ExtraColumn("Routes", "routes"),
        ExtraColumn("TLS", "tls"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_ingressroutetcp,
    command="ingressroutetcps",
    aliases=("irtcp",),
    description="List Traefik IngressRouteTCPs",
    group_name=_GROUP,
)

_MIDDLEWARES_SPEC = ExtraResourceSpec(
    view_id="traefik:middlewares",
    title="Middlewares",
    singular="middleware",
    api_spec=ResourceApiSpec(API_PREFIX, "middlewares", "Middleware"),
    columns=(
        ExtraColumn("Type", "type"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_middleware,
    command="middlewares",
    aliases=("mw", "middleware"),
    description="List Traefik Middlewares",
    group_name=_GROUP,
)

_TLSSTORES_SPEC = ExtraResourceSpec(
    view_id="traefik:tlsstores",
    title="TLSStores",
    singular="tlsstore",
    api_spec=ResourceApiSpec(API_PREFIX, "tlsstores", "TLSStore"),
    columns=(
        ExtraColumn("Default Cert", "default_cert"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_tlsstore,
    command="tlsstores",
    aliases=("tlsstore",),
    description="List Traefik TLSStores",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register Traefik views into ``registry``."""
    registry.register(_INGRESSROUTES_SPEC)
    registry.register(_INGRESSROUTETCPS_SPEC)
    registry.register(_MIDDLEWARES_SPEC)
    registry.register(_TLSSTORES_SPEC)
