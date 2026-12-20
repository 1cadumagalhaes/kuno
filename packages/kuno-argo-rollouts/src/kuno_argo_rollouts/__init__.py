"""Argo Rollouts CRD views for kuno."""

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

API_PREFIX = "/apis/argoproj.io/v1alpha1"
_GROUP = "argo-rollouts"
_MESSAGE_LIMIT = 48


def _int_or_zero(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _rollout_strategy(raw: Mapping[str, object]) -> str:
    strategy = as_map(nested(raw, "spec", "strategy"))
    if "canary" in strategy:
        return "Canary"
    if "blueGreen" in strategy:
        return "BlueGreen"
    return "-"


def _rollout_weight(raw: Mapping[str, object]) -> str:
    weight = nested(raw, "status", "canary", "weights", "canary", "weight")
    if isinstance(weight, int) and not isinstance(weight, bool):
        return f"{weight}%"
    return "-"


def _parse_rollout(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    ready_count = _int_or_zero(nested(raw, "status", "readyReplicas"))
    desired_count = _int_or_zero(nested(raw, "spec", "replicas"))
    ready = f"{ready_count}/{desired_count}"
    strategy = _rollout_strategy(raw)
    phase = text(nested(raw, "status", "phase"))
    weight = _rollout_weight(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    name_style = "bold red" if phase == "Degraded" else ""
    phase_cell: str | tuple[str, str] = (phase, "green") if phase == "Healthy" else phase
    return CustomRow(
        name=name,
        kind="rollout",
        namespace=namespace,
        cells={
            "ready": ready,
            "strategy": strategy,
            "phase": phase_cell,
            "weight": weight,
            "age": age_text,
        },
        sort_values={"phase": phase, "age": 0 if age is None else age},
        details=(
            ("ready", ready),
            ("strategy", strategy),
            ("phase", phase),
            ("weight", weight),
            ("age", age_text),
        ),
        name_style=name_style,
        raw=dict(raw),
    )


def _metric_summary(raw: Mapping[str, object]) -> tuple[str, str]:
    results = as_seq(nested(raw, "status", "metricResults"))
    if not results:
        return "-", "-"
    succeeded = 0
    labels: list[str] = []
    for entry in results:
        item = as_map(entry)
        metric_name = text(item.get("name"), "metric")
        metric_phase = text(item.get("phase"))
        if metric_phase == "Successful":
            succeeded += 1
        labels.append(f"{metric_name}={metric_phase}")
    return f"{succeeded}/{len(results)}", ", ".join(labels)


def _parse_analysisrun(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    phase = text(nested(raw, "status", "phase"))
    metrics, metrics_detail = _metric_summary(raw)
    message_full = text(nested(raw, "status", "message"))
    message = short(message_full, _MESSAGE_LIMIT) if message_full != "-" else "-"
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="analysisrun",
        namespace=namespace,
        cells={"phase": phase, "metrics": metrics, "message": message, "age": age_text},
        sort_values={"phase": phase, "age": 0 if age is None else age},
        details=(
            ("phase", phase),
            ("metrics", metrics_detail),
            ("message", message_full),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


_ROLLOUTS_SPEC = ExtraResourceSpec(
    view_id="argo-rollouts:rollouts",
    title="Rollouts",
    singular="rollout",
    api_spec=ResourceApiSpec(API_PREFIX, "rollouts", "Rollout"),
    columns=(
        ExtraColumn("Ready", "ready"),
        ExtraColumn("Strategy", "strategy"),
        ExtraColumn("Phase", "phase", sortable=True),
        ExtraColumn("Weight", "weight"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_rollout,
    command="rollouts",
    aliases=("ro",),
    description="List Argo Rollouts",
    group_name=_GROUP,
)

_ANALYSISRUNS_SPEC = ExtraResourceSpec(
    view_id="argo-rollouts:analysisruns",
    title="AnalysisRuns",
    singular="analysisrun",
    api_spec=ResourceApiSpec(API_PREFIX, "analysisruns", "AnalysisRun"),
    columns=(
        ExtraColumn("Phase", "phase", sortable=True),
        ExtraColumn("Metrics", "metrics"),
        ExtraColumn("Message", "message"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_analysisrun,
    command="analysisruns",
    aliases=("ar",),
    description="List Argo Rollouts AnalysisRuns",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register Argo Rollouts views into ``registry``."""
    registry.register(_ROLLOUTS_SPEC)
    registry.register(_ANALYSISRUNS_SPEC)
