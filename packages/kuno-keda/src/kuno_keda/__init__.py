"""KEDA CRD views for kuno."""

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

API_PREFIX = "/apis/keda.sh/v1alpha1"
_GROUP = "keda"
_CELL_LIMIT = 48


def _cell_text(value: str) -> str:
    return short(value, _CELL_LIMIT) if value != "-" else "-"


def _format_int(value: object) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return "-"


def _scale_target(raw: Mapping[str, object]) -> str:
    ref = as_map(nested(raw, "spec", "scaleTargetRef"))
    target_name = text(ref.get("name"), "")
    if not target_name:
        return "-"
    target_kind = text(ref.get("kind"), "")
    return f"{target_kind}/{target_name}" if target_kind else target_name


def _format_triggers(raw: Mapping[str, object]) -> str:
    kinds: list[str] = []
    for entry in as_seq(nested(raw, "spec", "triggers")):
        trigger_type = text(as_map(entry).get("type"), "")
        if trigger_type and trigger_type not in kinds:
            kinds.append(trigger_type)
    return ", ".join(kinds) if kinds else "-"


def _parse_scaledobject(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    target = _scale_target(raw)
    min_replicas = _format_int(nested(raw, "spec", "minReplicaCount"))
    max_replicas = _format_int(nested(raw, "spec", "maxReplicaCount"))
    min_max = f"{min_replicas}/{max_replicas}"
    triggers_full = _format_triggers(raw)
    ready_cond = condition_field(raw, "Ready")
    ready = ready_cond or "-"
    active = text(condition_field(raw, "Active"))
    name_style = "bold red" if ready_cond is not None and ready_cond != "True" else ""
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="scaledobject",
        namespace=namespace,
        cells={
            "target": target,
            "min_max": min_max,
            "triggers": _cell_text(triggers_full),
            "ready": ready,
            "active": active,
            "age": age_text,
        },
        sort_values={"ready": ready, "active": active, "age": 0 if age is None else age},
        details=(
            ("target", target),
            ("min/max", min_max),
            ("triggers", triggers_full),
            ("ready", ready),
            ("active", active),
            ("age", age_text),
        ),
        name_style=name_style,
        raw=dict(raw),
    )


async def _open_scale_target(ctx: ActionContext) -> str | None:
    ref = as_map(nested(ctx.raw, "spec", "scaleTargetRef"))
    target_name = text(ref.get("name"), "")
    if not target_name:
        ctx.notify(f"No scale target configured for scaledobject/{ctx.name}", "warning")
        return None
    target_kind = text(ref.get("kind"), "")
    view = ExplorerView.STATEFULSETS if target_kind == "StatefulSet" else ExplorerView.DEPLOYMENTS
    ctx.navigate(view, target_name)
    return None


def _parse_scaledjob(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    raw_max = nested(raw, "spec", "maxReplicaCount")
    max_text = _format_int(raw_max)
    max_sort = raw_max if isinstance(raw_max, int) and not isinstance(raw_max, bool) else 0
    triggers_full = _format_triggers(raw)
    ready = text(condition_field(raw, "Ready"))
    paused_annotation = as_map(nested(raw, "metadata", "annotations")).get(
        "autoscaling.keda.sh/paused"
    )
    paused = condition_field(raw, "Paused") or text(paused_annotation)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="scaledjob",
        namespace=namespace,
        cells={
            "max": max_text,
            "triggers": _cell_text(triggers_full),
            "ready": ready,
            "paused": paused,
            "age": age_text,
        },
        sort_values={"max": max_sort, "ready": ready, "age": 0 if age is None else age},
        details=(
            ("max", max_text),
            ("triggers", triggers_full),
            ("ready", ready),
            ("paused", paused),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _format_secret_refs(raw: Mapping[str, object]) -> str:
    items: list[str] = []
    for entry in as_seq(nested(raw, "spec", "secretTargetRef")):
        ref = as_map(entry)
        secret_name = text(ref.get("name"), "")
        secret_key = text(ref.get("key"), "")
        if not secret_name:
            continue
        label = f"{secret_name}/{secret_key}" if secret_key else secret_name
        if label not in items:
            items.append(label)
    return ", ".join(items) if items else "-"


def _parse_triggerauthentication(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    secret_refs_full = _format_secret_refs(raw)
    pod_identity = text(nested(raw, "spec", "podIdentity", "provider"))
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="triggerauthentication",
        namespace=namespace,
        cells={
            "secret_refs": _cell_text(secret_refs_full),
            "pod_identity": pod_identity,
            "age": age_text,
        },
        sort_values={"age": 0 if age is None else age},
        details=(
            ("secret refs", secret_refs_full),
            ("pod identity", pod_identity),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


_SCALEDOBJECTS_SPEC = ExtraResourceSpec(
    view_id="keda:scaledobjects",
    title="ScaledObjects",
    singular="scaledobject",
    api_spec=ResourceApiSpec(API_PREFIX, "scaledobjects", "ScaledObject"),
    columns=(
        ExtraColumn("Target", "target"),
        ExtraColumn("Min/Max", "min_max"),
        ExtraColumn("Triggers", "triggers"),
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Active", "active", sortable=True),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_scaledobject,
    command="scaledobjects",
    aliases=("so", "keda"),
    description="List KEDA ScaledObjects",
    on_select=_open_scale_target,
    group_name=_GROUP,
)

_SCALEDJOBS_SPEC = ExtraResourceSpec(
    view_id="keda:scaledjobs",
    title="ScaledJobs",
    singular="scaledjob",
    api_spec=ResourceApiSpec(API_PREFIX, "scaledjobs", "ScaledJob"),
    columns=(
        ExtraColumn("Max", "max", sortable=True),
        ExtraColumn("Triggers", "triggers"),
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Paused", "paused"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_scaledjob,
    command="scaledjobs",
    aliases=("sj",),
    description="List KEDA ScaledJobs",
    group_name=_GROUP,
)

_TRIGGERAUTHENTICATIONS_SPEC = ExtraResourceSpec(
    view_id="keda:triggerauthentications",
    title="TriggerAuthentications",
    singular="triggerauthentication",
    api_spec=ResourceApiSpec(API_PREFIX, "triggerauthentications", "TriggerAuthentication"),
    columns=(
        ExtraColumn("Secret Refs", "secret_refs"),
        ExtraColumn("Pod Identity", "pod_identity"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_triggerauthentication,
    command="triggerauthentications",
    aliases=("ta",),
    description="List KEDA TriggerAuthentications",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register KEDA views into ``registry``."""
    registry.register(_SCALEDOBJECTS_SPEC)
    registry.register(_SCALEDJOBS_SPEC)
    registry.register(_TRIGGERAUTHENTICATIONS_SPEC)
