"""External Secrets Operator CRD views and actions for kuno."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from kuno.ext import (
    DEFAULT_EXTRA_CAPS,
    ActionContext,
    CustomRow,
    ExtraColumn,
    ExtraRegistry,
    ExtraResourceSpec,
    ResourceAction,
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

API_PREFIX = "/apis/external-secrets.io/v1"
_GROUP = "external-secrets"
_MERGE_PATCH = "application/merge-patch+json"
_STATUS_LIMIT = 48
_STORE_LIMIT = 24
_TARGET_LIMIT = 18
_ES_STATUS_LIMIT = 24


def _store_ref(raw: Mapping[str, object]) -> str:
    ref = as_map(nested(raw, "spec", "secretStoreRef"))
    store_name = text(ref.get("name"), "")
    if not store_name:
        return "-"
    store_kind = text(ref.get("kind"), "")
    return f"{store_kind}/{store_name}" if store_kind else store_name


def _target_name(raw: Mapping[str, object], fallback: str) -> str:
    return text(nested(raw, "spec", "target", "name"), fallback)


def _external_secret_status(raw: Mapping[str, object]) -> tuple[str, str, str, str]:
    """Return ``(ready, status_full, name_style, status_style)``."""
    conditions_present = bool(as_seq(nested(raw, "status", "conditions")))
    ready = condition_field(raw, "Ready")
    reason = condition_field(raw, "Ready", "reason")
    message = condition_field(raw, "Ready", "message")
    has_error = reason is not None and "error" in reason.lower()
    if (conditions_present and ready != "True") or has_error:
        name_style = "bold red"
        status_style = ""
    elif ready == "True":
        name_style = ""
        status_style = "green"
    else:
        name_style = ""
        status_style = ""
    status_full = reason or ready or message or "-"
    return ready or "-", status_full, name_style, status_style


def _parse_externalsecret(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    store = _store_ref(raw)
    target = _target_name(raw, name)
    refresh = text(nested(raw, "spec", "refreshInterval"))
    ready, status_full, name_style, status_style = _external_secret_status(raw)
    status_short = short(status_full, _ES_STATUS_LIMIT) if status_full != "-" else "-"
    status_cell: str | tuple[str, str] = (
        (status_short, status_style) if status_style else status_short
    )
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="externalsecret",
        namespace=namespace,
        cells={
            "store": short(store, _STORE_LIMIT) if store != "-" else "-",
            "target": short(target, _TARGET_LIMIT) if target != "-" else "-",
            "status": status_cell,
            "refresh": refresh,
            "age": age_text,
        },
        sort_values={"status": status_full, "age": 0 if age is None else age},
        details=(
            ("store", store),
            ("target", target),
            ("ready", ready),
            ("status", status_full),
            ("refresh", refresh),
            ("age", age_text),
        ),
        name_style=name_style,
        raw=dict(raw),
    )


async def _force_sync(ctx: ActionContext) -> str | None:
    path = f"{API_PREFIX}/namespaces/{ctx.namespace}/externalsecrets/{ctx.name}"
    body: dict[str, object] = {
        "metadata": {"annotations": {"force-sync": str(int(time.time()))}},
    }
    await ctx.client.patch_json(path, body, content_type=_MERGE_PATCH)
    return f"Force-synced externalsecret/{ctx.name}"


async def _open_target_secret(ctx: ActionContext) -> str | None:
    fallback = text(nested(ctx.raw, "metadata", "name"), ctx.name)
    target = _target_name(ctx.raw, fallback)
    if not target:
        ctx.notify(f"No target secret found for externalsecret/{ctx.name}", "warning")
        return None
    ctx.navigate(ExplorerView.SECRETS, target)
    return None


def _store_provider(raw: Mapping[str, object]) -> str:
    provider = as_map(nested(raw, "spec", "provider"))
    return ", ".join(sorted(provider)) if provider else "-"


def _parse_store_row(raw: Mapping[str, object], now: datetime, kind: str) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    provider = _store_provider(raw)
    conditions_present = bool(as_seq(nested(raw, "status", "conditions")))
    ready = text(condition_field(raw, "Ready"))
    reason = condition_field(raw, "Ready", "reason")
    message = condition_field(raw, "Ready", "message")
    status_full = reason or message or "-"
    status_short = short(status_full, _STATUS_LIMIT) if status_full != "-" else "-"
    name_style = "bold red" if conditions_present and ready != "True" else ""
    status_cell: str | tuple[str, str] = (
        (status_short, "green") if ready == "True" else status_short
    )
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind=kind,
        namespace=namespace,
        cells={
            "provider": provider,
            "ready": ready,
            "status": status_cell,
            "age": age_text,
        },
        sort_values={"ready": ready, "age": 0 if age is None else age},
        details=(
            ("provider", provider),
            ("ready", ready),
            ("status", status_full),
            ("age", age_text),
        ),
        name_style=name_style,
        raw=dict(raw),
    )


def _parse_secretstore(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_store_row(raw, now, "secretstore")


def _parse_clustersecretstore(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_store_row(raw, now, "clustersecretstore")


_FORCE_SYNC_ACTION = ResourceAction(
    key="R",
    label="Force sync",
    command="force-sync",
    handler=_force_sync,
)

_EXTERNALSECRETS_SPEC = ExtraResourceSpec(
    view_id="external-secrets:externalsecrets",
    title="ExternalSecrets",
    singular="externalsecret",
    api_spec=ResourceApiSpec(API_PREFIX, "externalsecrets", "ExternalSecret"),
    columns=(
        ExtraColumn("Store", "store"),
        ExtraColumn("Target", "target"),
        ExtraColumn("Status", "status", sortable=True),
        ExtraColumn("Refresh", "refresh"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_externalsecret,
    command="externalsecrets",
    aliases=("es", "extsecret"),
    description="List External Secrets Operator ExternalSecrets",
    actions=(_FORCE_SYNC_ACTION,),
    on_select=_open_target_secret,
    group_name=_GROUP,
)

_SECRETSTORES_SPEC = ExtraResourceSpec(
    view_id="external-secrets:secretstores",
    title="SecretStores",
    singular="secretstore",
    api_spec=ResourceApiSpec(API_PREFIX, "secretstores", "SecretStore"),
    columns=(
        ExtraColumn("Provider", "provider"),
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Status", "status"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_secretstore,
    command="secretstores",
    aliases=("ss",),
    description="List External Secrets Operator SecretStores",
    group_name=_GROUP,
)

_CLUSTERSECRETSTORES_SPEC = ExtraResourceSpec(
    view_id="external-secrets:clustersecretstores",
    title="ClusterSecretStores",
    singular="clustersecretstore",
    api_spec=ResourceApiSpec(
        API_PREFIX, "clustersecretstores", "ClusterSecretStore", namespaced=False
    ),
    columns=(
        ExtraColumn("Provider", "provider"),
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Status", "status"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_clustersecretstore,
    command="clustersecretstores",
    aliases=("css",),
    description="List External Secrets Operator ClusterSecretStores",
    capabilities=DEFAULT_EXTRA_CAPS - {"events"},
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register External Secrets Operator views into ``registry``."""
    registry.register(_EXTERNALSECRETS_SPEC)
    registry.register(_SECRETSTORES_SPEC)
    registry.register(_CLUSTERSECRETSTORES_SPEC)
