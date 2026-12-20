"""Argo Workflows CRD views and actions for kuno."""

from __future__ import annotations

from datetime import UTC, datetime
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
    format_age,
    nested,
    short,
    text,
)
from kuno.models import WorkloadSource

if TYPE_CHECKING:
    from collections.abc import Mapping

API_PREFIX = "/apis/argoproj.io/v1alpha1"
_GROUP = "argo-workflows"
_MESSAGE_LIMIT = 48


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _duration_text(started_raw: object, finished_raw: object, now: datetime) -> str:
    started = _parse_iso(started_raw)
    if started is None:
        return "-"
    finished = _parse_iso(finished_raw)
    end = finished if finished is not None else now
    end_aware = end if end.tzinfo is not None else end.replace(tzinfo=UTC)
    return format_age(max(int((end_aware - started).total_seconds()), 0))


def _workflow_name_style(phase: str) -> str:
    if phase in {"Failed", "Error"}:
        return "bold red"
    if phase == "Succeeded":
        return "dim green"
    return ""


def _parse_workflow(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    phase = text(nested(raw, "status", "phase"))
    progress = text(nested(raw, "status", "progress"))
    duration = _duration_text(
        nested(raw, "status", "startedAt"),
        nested(raw, "status", "finishedAt"),
        now,
    )
    message_full = text(nested(raw, "status", "message"))
    message = short(message_full, _MESSAGE_LIMIT) if message_full != "-" else "-"
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="workflow",
        namespace=namespace,
        cells={
            "phase": phase,
            "progress": progress,
            "duration": duration,
            "message": message,
            "age": age_text,
        },
        sort_values={"phase": phase, "age": 0 if age is None else age},
        details=(
            ("phase", phase),
            ("progress", progress),
            ("duration", duration),
            ("message", message_full),
            ("age", age_text),
        ),
        name_style=_workflow_name_style(phase),
        raw=dict(raw),
    )


async def _open_workflow_logs(ctx: ActionContext) -> str | None:
    path = f"/api/v1/namespaces/{ctx.namespace}/pods"
    payload = await ctx.client.get_json(
        path,
        params={"labelSelector": f"workflows.argoproj.io/workflow={ctx.name}"},
    )
    names = sorted(
        pod_name
        for entry in as_seq(payload.get("items"))
        if (pod_name := text(nested(as_map(entry), "metadata", "name"), ""))
    )
    if not names:
        ctx.notify(f"No pods found for workflow/{ctx.name}", "warning")
        return None
    ctx.open_logs(
        WorkloadSource(
            workload_kind="workflow",
            name=ctx.name,
            pod_names=tuple(names),
            namespace=ctx.namespace,
        )
    )
    return None


def _parse_cronworkflow(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    schedule = text(nested(raw, "spec", "schedule"))
    suspended = "True" if nested(raw, "spec", "suspend") is True else "False"
    active = str(len(as_seq(nested(raw, "status", "active"))))
    last_run = text(nested(raw, "status", "lastScheduledTime"))
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="cronworkflow",
        namespace=namespace,
        cells={
            "schedule": schedule,
            "suspended": suspended,
            "active": active,
            "last_run": last_run,
            "age": age_text,
        },
        sort_values={"age": 0 if age is None else age},
        details=(
            ("schedule", schedule),
            ("suspended", suspended),
            ("active", active),
            ("last run", last_run),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _parse_workflowtemplate(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    entrypoint = text(nested(raw, "spec", "entrypoint"))
    templates = str(len(as_seq(nested(raw, "spec", "templates"))))
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="workflowtemplate",
        namespace=namespace,
        cells={"entrypoint": entrypoint, "templates": templates, "age": age_text},
        sort_values={"age": 0 if age is None else age},
        details=(
            ("entrypoint", entrypoint),
            ("templates", templates),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


_WORKFLOWS_SPEC = ExtraResourceSpec(
    view_id="argo-workflows:workflows",
    title="Workflows",
    singular="workflow",
    api_spec=ResourceApiSpec(API_PREFIX, "workflows", "Workflow"),
    columns=(
        ExtraColumn("Phase", "phase", sortable=True),
        ExtraColumn("Progress", "progress"),
        ExtraColumn("Duration", "duration"),
        ExtraColumn("Message", "message"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_workflow,
    command="workflows",
    aliases=("wf",),
    description="List Argo Workflows",
    capabilities=DEFAULT_EXTRA_CAPS,
    actions=(
        ResourceAction(
            key="l",
            label="Logs",
            refresh_after=False,
            mutating=False,
            handler=_open_workflow_logs,
        ),
    ),
    on_select=_open_workflow_logs,
    group_name=_GROUP,
)

_CRONWORKFLOWS_SPEC = ExtraResourceSpec(
    view_id="argo-workflows:cronworkflows",
    title="CronWorkflows",
    singular="cronworkflow",
    api_spec=ResourceApiSpec(API_PREFIX, "cronworkflows", "CronWorkflow"),
    columns=(
        ExtraColumn("Schedule", "schedule"),
        ExtraColumn("Suspended", "suspended"),
        ExtraColumn("Active", "active"),
        ExtraColumn("Last Run", "last_run"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_cronworkflow,
    command="cronworkflows",
    aliases=("cwf",),
    description="List Argo CronWorkflows",
    group_name=_GROUP,
)

_WORKFLOWTEMPLATES_SPEC = ExtraResourceSpec(
    view_id="argo-workflows:workflowtemplates",
    title="WorkflowTemplates",
    singular="workflowtemplate",
    api_spec=ResourceApiSpec(API_PREFIX, "workflowtemplates", "WorkflowTemplate"),
    columns=(
        ExtraColumn("Entrypoint", "entrypoint"),
        ExtraColumn("Templates", "templates"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_workflowtemplate,
    command="workflowtemplates",
    aliases=("wftmpl",),
    description="List Argo WorkflowTemplates",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register Argo Workflows views and actions into ``registry``."""
    registry.register(_WORKFLOWS_SPEC)
    registry.register(_CRONWORKFLOWS_SPEC)
    registry.register(_WORKFLOWTEMPLATES_SPEC)
