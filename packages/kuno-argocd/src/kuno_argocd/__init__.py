"""Argo CD CRD views and actions for kuno."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kuno.ext import (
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

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

API_PREFIX = "/apis/argoproj.io/v1alpha1"
_GROUP = "argocd"
_MERGE_PATCH = "application/merge-patch+json"
_REPO_LIMIT = 20
_PROJECT_LIMIT = 14
_REVISION_LIMIT = 14
_DEST_LIMIT = 48


def _compact_repo(repo: str) -> str:
    if repo == "-":
        return "-"
    cleaned = repo
    for prefix in ("https://", "http://", "ssh://"):
        if cleaned.startswith(prefix):
            cleaned = cleaned.removeprefix(prefix)
            break
    cleaned = cleaned.removesuffix(".git")
    return short(cleaned, _REPO_LIMIT)


def _primary_source(raw: Mapping[str, object]) -> Mapping[str, object]:
    source = as_map(nested(raw, "spec", "source"))
    if source:
        return source
    sources = as_seq(nested(raw, "spec", "sources"))
    return as_map(sources[0]) if sources else {}


def _application_styles(sync_status: str, health_status: str) -> tuple[str, str, str]:
    name_style = ""
    sync_style = ""
    health_style = ""
    if health_status in {"Degraded", "Missing"}:
        name_style = "bold red"
        health_style = "bold red"
    if sync_status == "OutOfSync":
        sync_style = "yellow"
    elif sync_status == "Synced" and health_status == "Healthy":
        sync_style = "green"
        health_style = "green"
    return name_style, sync_style, health_style


def _parse_application(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    sync_status = text(nested(raw, "status", "sync", "status"))
    health_status = text(nested(raw, "status", "health", "status"))
    project = text(nested(raw, "spec", "project"))
    source = _primary_source(raw)
    repo = text(source.get("repoURL"))
    revision = text(source.get("targetRevision"))
    age = age_seconds(raw, now)
    age_text = format_age(age)
    name_style, sync_style, health_style = _application_styles(sync_status, health_status)
    sync_cell: str | tuple[str, str] = (sync_status, sync_style) if sync_style else sync_status
    health_cell: str | tuple[str, str] = (
        (health_status, health_style) if health_style else health_status
    )
    cells: dict[str, str | tuple[str, str]] = {
        "sync": sync_cell,
        "health": health_cell,
        "project": short(project, _PROJECT_LIMIT) if project != "-" else "-",
        "repo": _compact_repo(repo),
        "revision": short(revision, _REVISION_LIMIT) if revision != "-" else "-",
        "age": age_text,
    }
    sort_values: dict[str, int | str] = {
        "sync": sync_status,
        "health": health_status,
        "age": 0 if age is None else age,
    }
    details = (
        ("sync", sync_status),
        ("health", health_status),
        ("project", project),
        ("repo", repo),
        ("revision", revision),
        ("age", age_text),
    )
    return CustomRow(
        name=name,
        kind="application",
        namespace=namespace,
        cells=cells,
        sort_values=sort_values,
        details=details,
        name_style=name_style,
        raw=dict(raw),
    )


async def _sync_application(ctx: ActionContext) -> str | None:
    path = f"{API_PREFIX}/namespaces/{ctx.namespace}/applications/{ctx.name}"
    body: dict[str, object] = {
        "operation": {
            "initiatedBy": {"username": "kuno"},
            "sync": {"prune": False},
        }
    }
    await ctx.client.patch_json(path, body, content_type=_MERGE_PATCH)
    return f"Synced application/{ctx.name}"


async def _refresh_application(ctx: ActionContext) -> str | None:
    path = f"{API_PREFIX}/namespaces/{ctx.namespace}/applications/{ctx.name}"
    body: dict[str, object] = {
        "metadata": {
            "annotations": {"argocd.argoproj.io/refresh": "hard"},
        }
    }
    await ctx.client.patch_json(path, body, content_type=_MERGE_PATCH)
    return f"Refreshed application/{ctx.name}"


def _format_generators(raw: Mapping[str, object]) -> str:
    kinds: list[str] = []
    seen: set[str] = set()
    for entry in as_seq(nested(raw, "spec", "generators")):
        for key in as_map(entry):
            if key not in seen:
                seen.add(key)
                kinds.append(key)
    return ", ".join(kinds) if kinds else "-"


def _format_conditions(raw: Mapping[str, object]) -> str:
    parts: list[str] = []
    for entry in as_seq(nested(raw, "status", "conditions")):
        cond = as_map(entry)
        cond_type = text(cond.get("type"), "")
        cond_status = text(cond.get("status"), "")
        if cond_type:
            parts.append(f"{cond_type}={cond_status}" if cond_status else cond_type)
    return short(", ".join(parts), _DEST_LIMIT) if parts else "-"


def _parse_applicationset(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    generators = _format_generators(raw)
    conditions = _format_conditions(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    generator_count = str(len(as_seq(nested(raw, "spec", "generators"))))
    return CustomRow(
        name=name,
        kind="applicationset",
        namespace=namespace,
        cells={"generators": generators, "conditions": conditions, "age": age_text},
        sort_values={"age": 0 if age is None else age},
        details=(
            ("generators", generators),
            ("generator count", generator_count),
            ("conditions", conditions),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _format_destinations(raw: Mapping[str, object]) -> tuple[str, str]:
    items: list[str] = []
    for entry in as_seq(nested(raw, "spec", "destinations")):
        dest = as_map(entry)
        dest_ns = text(dest.get("namespace"), "*")
        server = text(dest.get("server"), text(dest.get("name"), "*"))
        items.append(f"{dest_ns}@{server}")
    full = ", ".join(items) if items else "-"
    return (short(full, _DEST_LIMIT) if full != "-" else "-"), full


def _parse_appproject(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    repos = [r for r in as_seq(nested(raw, "spec", "sourceRepos")) if isinstance(r, str) and r]
    repos_full = ", ".join(repos) if repos else "-"
    repos_cell = short(repos_full, _REPO_LIMIT) if repos_full != "-" else "-"
    dests_cell, dests_full = _format_destinations(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="appproject",
        namespace=namespace,
        cells={"source_repos": repos_cell, "destinations": dests_cell, "age": age_text},
        sort_values={"age": 0 if age is None else age},
        details=(
            ("source repos", repos_full),
            ("destinations", dests_full),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


_APPLICATIONS_SPEC = ExtraResourceSpec(
    view_id="argocd:applications",
    title="Applications",
    singular="application",
    api_spec=ResourceApiSpec(API_PREFIX, "applications", "Application"),
    columns=(
        ExtraColumn("Sync", "sync", sortable=True),
        ExtraColumn("Health", "health", sortable=True),
        ExtraColumn("Project", "project"),
        ExtraColumn("Repo", "repo"),
        ExtraColumn("Revision", "revision"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_application,
    command="applications",
    aliases=("apps", "app"),
    description="List Argo CD Applications",
    actions=(
        ResourceAction(
            key="s",
            label="Sync",
            command="argocd-sync",
            confirm_title="Sync Application",
            confirm_message="Trigger Argo CD sync (prune=false)?",
            handler=_sync_application,
        ),
        ResourceAction(
            key="R",
            label="Hard refresh",
            command="argocd-refresh",
            handler=_refresh_application,
        ),
    ),
    group_name=_GROUP,
)

_APPLICATIONSETS_SPEC = ExtraResourceSpec(
    view_id="argocd:applicationsets",
    title="ApplicationSets",
    singular="applicationset",
    api_spec=ResourceApiSpec(API_PREFIX, "applicationsets", "ApplicationSet"),
    columns=(
        ExtraColumn("Generators", "generators"),
        ExtraColumn("Conditions", "conditions"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_applicationset,
    command="applicationsets",
    aliases=("appsets", "appset"),
    description="List Argo CD ApplicationSets",
    group_name=_GROUP,
)

_APPPROJECTS_SPEC = ExtraResourceSpec(
    view_id="argocd:appprojects",
    title="AppProjects",
    singular="appproject",
    api_spec=ResourceApiSpec(API_PREFIX, "appprojects", "AppProject"),
    columns=(
        ExtraColumn("Source Repos", "source_repos"),
        ExtraColumn("Destinations", "destinations"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_appproject,
    command="appprojects",
    aliases=("appproj",),
    description="List Argo CD AppProjects",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register Argo CD views and actions into ``registry``."""
    registry.register(_APPLICATIONS_SPEC)
    registry.register(_APPLICATIONSETS_SPEC)
    registry.register(_APPPROJECTS_SPEC)
