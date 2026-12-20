"""Helm v3 release views and actions for kuno."""

from __future__ import annotations

import asyncio
import base64
import binascii
import gzip
import json
import shutil
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import yaml

from kuno.ext import (
    ActionContext,
    CustomRow,
    ExtraColumn,
    ExtraRegistry,
    ExtraResourceSpec,
    ResourceAction,
    ResourceApiSpec,
    age_seconds,
    format_age,
    nested,
    short,
    text,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kuno.ui.registry import Capability

API_PREFIX = "/api/v1"
_GROUP = "helm"
_CAPS: frozenset[Capability] = frozenset({"describe", "yaml"})
_LIST_PARAMS = (("labelSelector", "owner=helm"),)
_RELEASE_SECRET_TYPE = "helm.sh/release.v1"  # noqa: S105
_CHART_LIMIT = 20
_APP_VER_LIMIT = 12
_RELEASE_LIMIT = 16
_REV_CHART_LIMIT = 18
_EMPTY_VALUES = "# (no user-supplied values)\n"


def _decompress_json_dict(blob: bytes) -> dict[str, object] | None:
    try:
        decompressed = gzip.decompress(blob)
        parsed = json.loads(decompressed)
    except (OSError, ValueError, zlib.error):
        return None
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else None


def decode_helm_release(raw: Mapping[str, object]) -> dict[str, object] | None:
    """Decode a Helm v3 release Secret into its JSON payload, or ``None`` if invalid."""
    if raw.get("type") != _RELEASE_SECRET_TYPE:
        return None
    encoded = nested(raw, "data", "release")
    if not isinstance(encoded, str) or not encoded:
        return None
    try:
        once = base64.b64decode(encoded)
    except (binascii.Error, ValueError):
        return None
    try:
        twice = base64.b64decode(once)
    except (binascii.Error, ValueError):
        twice = None
    if twice is not None:
        decoded = _decompress_json_dict(twice)
        if decoded is not None:
            return decoded
    return _decompress_json_dict(once)


def _status_style(status: str) -> str:
    if status == "deployed":
        return "green"
    if status == "failed":
        return "bold red"
    if status.startswith("pending"):
        return "yellow"
    if status == "superseded":
        return "dim"
    return ""


def _chart_label(release: Mapping[str, object]) -> tuple[str, str]:
    chart_name = text(nested(release, "chart", "metadata", "name"), "")
    chart_version = text(nested(release, "chart", "metadata", "version"), "")
    if chart_name and chart_version:
        label = f"{chart_name}-{chart_version}"
    elif chart_name:
        label = chart_name
    else:
        label = "-"
    app_ver = text(nested(release, "chart", "metadata", "appVersion"))
    return label, app_ver


def _parse_iso_age(ts: object, now: datetime) -> int | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        moment = datetime.fromisoformat(ts.strip())
    except ValueError:
        return None
    reference = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return max(int((reference - aware).total_seconds()), 0)


def _updated_age(
    release: Mapping[str, object], raw: Mapping[str, object], now: datetime
) -> int | None:
    parsed = _parse_iso_age(nested(release, "info", "last_deployed"), now)
    return parsed if parsed is not None else age_seconds(raw, now)


def _release_name(raw: Mapping[str, object], release: Mapping[str, object]) -> str:
    name = text(release.get("name"), "")
    return name or text(nested(raw, "metadata", "labels", "name"), "")


def _release_version(raw: Mapping[str, object], release: Mapping[str, object]) -> int:
    value = release.get("version")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    candidate = value if isinstance(value, str) else nested(raw, "metadata", "labels", "version")
    if isinstance(candidate, str):
        try:
            return int(candidate)
        except ValueError:
            return 0
    return 0


@dataclass(frozen=True, slots=True)
class _DecodedRelease:
    namespace: str
    release_name: str
    version: int
    raw: Mapping[str, object]
    release: dict[str, object]


def _decode_entry(raw: Mapping[str, object]) -> _DecodedRelease | None:
    release = decode_helm_release(raw)
    if release is None:
        return None
    release_name = _release_name(raw, release)
    if not release_name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    version = _release_version(raw, release)
    return _DecodedRelease(namespace, release_name, version, raw, release)


def _build_release_row(entry: _DecodedRelease, now: datetime) -> CustomRow:
    status = text(nested(entry.release, "info", "status"))
    style = _status_style(status)
    status_cell: str | tuple[str, str] = (status, style) if style else status
    chart_full, app_ver = _chart_label(entry.release)
    chart_cell = short(chart_full, _CHART_LIMIT) if chart_full != "-" else "-"
    app_ver_cell = short(app_ver, _APP_VER_LIMIT) if app_ver != "-" else "-"
    updated = _updated_age(entry.release, entry.raw, now)
    updated_text = format_age(updated)
    return CustomRow(
        name=entry.release_name,
        kind="helm-release",
        namespace=entry.namespace,
        cells={
            "rev": str(entry.version),
            "status": status_cell,
            "chart": chart_cell,
            "app_ver": app_ver_cell,
            "updated": updated_text,
        },
        sort_values={
            "rev": entry.version,
            "status": status,
            "updated": 0 if updated is None else updated,
        },
        details=(
            ("release", entry.release_name),
            ("revision", str(entry.version)),
            ("status", status),
            ("chart", chart_full),
            ("app version", app_ver),
            ("updated", updated_text),
        ),
        raw=dict(entry.raw),
    )


def _build_revision_row(entry: _DecodedRelease, now: datetime) -> CustomRow:
    status = text(nested(entry.release, "info", "status"))
    style = _status_style(status)
    status_cell: str | tuple[str, str] = (status, style) if style else status
    chart_full, app_ver = _chart_label(entry.release)
    chart_cell = short(chart_full, _REV_CHART_LIMIT) if chart_full != "-" else "-"
    updated = _updated_age(entry.release, entry.raw, now)
    updated_text = format_age(updated)
    return CustomRow(
        name=f"{entry.release_name}.v{entry.version}",
        kind="helm-revision",
        namespace=entry.namespace,
        cells={
            "release": short(entry.release_name, _RELEASE_LIMIT),
            "rev": str(entry.version),
            "status": status_cell,
            "chart": chart_cell,
            "updated": updated_text,
        },
        sort_values={
            "rev": entry.version,
            "status": status,
            "updated": 0 if updated is None else updated,
        },
        details=(
            ("release", entry.release_name),
            ("revision", str(entry.version)),
            ("status", status),
            ("chart", chart_full),
            ("app version", app_ver),
            ("updated", updated_text),
        ),
        raw=dict(entry.raw),
    )


def _list_releases(items: Sequence[Mapping[str, object]], now: datetime) -> list[CustomRow]:
    latest: dict[tuple[str, str], _DecodedRelease] = {}
    for raw in items:
        entry = _decode_entry(raw)
        if entry is None:
            continue
        key = (entry.namespace, entry.release_name)
        current = latest.get(key)
        if current is None or entry.version > current.version:
            latest[key] = entry
    return [_build_release_row(latest[key], now) for key in sorted(latest)]


def _list_revisions(items: Sequence[Mapping[str, object]], now: datetime) -> list[CustomRow]:
    entries: list[_DecodedRelease] = []
    for raw in items:
        entry = _decode_entry(raw)
        if entry is not None:
            entries.append(entry)
    entries.sort(key=lambda item: (item.release_name, -item.version, item.namespace))
    return [_build_revision_row(entry, now) for entry in entries]


def _parse_release_row(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    rows = _list_releases([raw], now)
    return rows[0] if rows else None


def _parse_revision_row(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    rows = _list_revisions([raw], now)
    return rows[0] if rows else None


async def _open_values(ctx: ActionContext) -> str | None:
    release = decode_helm_release(ctx.raw)
    if release is None:
        ctx.notify("Failed to decode Helm release secret", "error")
        return None
    release_name = _release_name(ctx.raw, release) or ctx.name
    config = release.get("config")
    content = (
        yaml.safe_dump(dict(config), sort_keys=False)
        if isinstance(config, Mapping) and config
        else _EMPTY_VALUES
    )
    if ctx.open_text is not None:
        ctx.open_text(f"Values — {release_name}", content, "yaml")
    return None


async def _open_manifest(ctx: ActionContext) -> str | None:
    release = decode_helm_release(ctx.raw)
    if release is None:
        ctx.notify("Failed to decode Helm release secret", "error")
        return None
    release_name = _release_name(ctx.raw, release) or ctx.name
    manifest = release.get("manifest")
    manifest_text = manifest if isinstance(manifest, str) else ""
    if ctx.open_text is not None:
        ctx.open_text(f"Manifest — {release_name}", manifest_text, "yaml")
    return None


async def _open_notes(ctx: ActionContext) -> str | None:
    release = decode_helm_release(ctx.raw)
    if release is None:
        ctx.notify("Failed to decode Helm release secret", "error")
        return None
    release_name = _release_name(ctx.raw, release) or ctx.name
    notes = nested(release, "info", "notes")
    notes_text = notes if isinstance(notes, str) else ""
    if ctx.open_text is not None:
        ctx.open_text(f"Notes — {release_name}", notes_text, "text")
    return None


async def _run_helm_cli(ctx: ActionContext, args: list[str]) -> bool:
    helm_bin = shutil.which("helm")
    if helm_bin is None:
        ctx.notify("helm CLI not found in PATH", "warning")
        return False
    cmd = [helm_bin, *args]
    if ctx.context:
        cmd.extend(["--kube-context", ctx.context])
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        err = stderr.decode("utf-8", errors="replace").strip()
        out = stdout.decode("utf-8", errors="replace").strip()
        ctx.notify(err or out or f"helm exited with code {proc.returncode}", "error")
        return False
    return True


async def _uninstall_release(ctx: ActionContext) -> str | None:
    release = decode_helm_release(ctx.raw)
    release_name = _release_name(ctx.raw, release) if release is not None else ctx.name
    namespace = ctx.namespace or text(nested(ctx.raw, "metadata", "namespace"), "")
    if not await _run_helm_cli(ctx, ["uninstall", release_name, "-n", namespace]):
        return None
    return f"Uninstalled helm/{release_name}"


async def _rollback_release(ctx: ActionContext) -> str | None:
    release = decode_helm_release(ctx.raw)
    if release is None:
        ctx.notify("Failed to decode Helm release secret", "error")
        return None
    release_name = _release_name(ctx.raw, release)
    if not release_name:
        ctx.notify("Missing Helm release name", "error")
        return None
    version = _release_version(ctx.raw, release)
    namespace = ctx.namespace or text(nested(ctx.raw, "metadata", "namespace"), "")
    if not await _run_helm_cli(ctx, ["rollback", release_name, str(version), "-n", namespace]):
        return None
    return f"Rolled back helm/{release_name} to v{version}"


async def _select_release(ctx: ActionContext) -> str | None:
    release = decode_helm_release(ctx.raw)
    if release is None:
        ctx.notify("Failed to decode Helm release secret", "error")
        return None
    release_name = _release_name(ctx.raw, release) or ctx.name
    version = _release_version(ctx.raw, release)
    ctx.navigate("helm:revisions", select_name=f"{release_name}.v{version}")
    return None


_API_SPEC = ResourceApiSpec(
    API_PREFIX,
    "secrets",
    "Secret",
    list_params=_LIST_PARAMS,
    deletable=False,
)

_RELEASES_SPEC = ExtraResourceSpec(
    view_id="helm:releases",
    title="Helm Releases",
    singular="release",
    api_spec=_API_SPEC,
    columns=(
        ExtraColumn("Rev", "rev", sortable=True),
        ExtraColumn("Status", "status", sortable=True),
        ExtraColumn("Chart", "chart"),
        ExtraColumn("App Ver", "app_ver"),
        ExtraColumn("Updated", "updated", sortable=True),
    ),
    parse_row=_parse_release_row,
    list_rows=_list_releases,
    command="helm",
    aliases=("releases", "hr"),
    description="List Helm releases",
    capabilities=_CAPS,
    actions=(
        ResourceAction(
            key="v",
            label="Values",
            command="helm-values",
            refresh_after=False,
            mutating=False,
            handler=_open_values,
        ),
        ResourceAction(
            key="m",
            label="Manifest",
            command="helm-manifest",
            refresh_after=False,
            mutating=False,
            handler=_open_manifest,
        ),
        ResourceAction(
            key="n",
            label="Notes",
            command="helm-notes",
            refresh_after=False,
            mutating=False,
            handler=_open_notes,
        ),
        ResourceAction(
            key="u",
            label="Uninstall",
            command="helm-uninstall",
            confirm_title="Uninstall Helm Release",
            confirm_message="Run helm uninstall on this release?",
            mutating=True,
            handler=_uninstall_release,
        ),
    ),
    on_select=_select_release,
    group_name=_GROUP,
)

_REVISIONS_SPEC = ExtraResourceSpec(
    view_id="helm:revisions",
    title="Helm Revisions",
    singular="revision",
    api_spec=_API_SPEC,
    columns=(
        ExtraColumn("Release", "release"),
        ExtraColumn("Rev", "rev", sortable=True),
        ExtraColumn("Status", "status", sortable=True),
        ExtraColumn("Chart", "chart"),
        ExtraColumn("Updated", "updated", sortable=True),
    ),
    parse_row=_parse_revision_row,
    list_rows=_list_revisions,
    command="helm-revisions",
    aliases=("hrev",),
    description="List Helm release revisions",
    capabilities=_CAPS,
    actions=(
        ResourceAction(
            key="v",
            label="Values",
            refresh_after=False,
            mutating=False,
            handler=_open_values,
        ),
        ResourceAction(
            key="m",
            label="Manifest",
            refresh_after=False,
            mutating=False,
            handler=_open_manifest,
        ),
        ResourceAction(
            key="n",
            label="Notes",
            refresh_after=False,
            mutating=False,
            handler=_open_notes,
        ),
        ResourceAction(
            key="R",
            label="Rollback",
            command="helm-rollback",
            confirm_title="Rollback Helm Release",
            confirm_message="Run helm rollback to this revision?",
            mutating=True,
            handler=_rollback_release,
        ),
    ),
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register Helm release views and actions into ``registry``."""
    registry.register(_RELEASES_SPEC)
    registry.register(_REVISIONS_SPEC)
