"""Tests for the official kuno-helm extra package."""

from __future__ import annotations

import base64
import gzip
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.fakes import FakeKubeClient

from kuno.commands import COMMAND_NAMES
from kuno.ext import ActionContext, CustomRow, ExtraRegistry

if TYPE_CHECKING:
    import pytest

    from kuno.models import LogSource, ViewId

_ROOT = Path(__file__).resolve().parents[1]
_ALL_EXTRA_DIRS = (
    "kuno-argocd",
    "kuno-argo-workflows",
    "kuno-argo-rollouts",
    "kuno-traefik",
    "kuno-cert-manager",
    "kuno-external-secrets",
    "kuno-gateway-api",
    "kuno-prometheus",
    "kuno-keda",
    "kuno-helm",
)
for _pkg in _ALL_EXTRA_DIRS:
    _src = str(_ROOT / "packages" / _pkg / "src")
    if _src not in sys.path:
        sys.path.insert(0, _src)

import kuno_argo_rollouts  # noqa: E402
import kuno_argo_workflows  # noqa: E402
import kuno_argocd  # noqa: E402
import kuno_cert_manager  # noqa: E402
import kuno_external_secrets  # noqa: E402
import kuno_gateway_api  # noqa: E402
import kuno_helm  # noqa: E402
import kuno_keda  # noqa: E402
import kuno_prometheus  # noqa: E402
import kuno_traefik  # noqa: E402

_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


def _encode_release(payload: object, *, double_b64: bool = True) -> str:
    gz = gzip.compress(json.dumps(payload).encode("utf-8"))
    inner = base64.b64encode(gz)
    if double_b64:
        return base64.b64encode(inner).decode("ascii")
    return inner.decode("ascii")


def _make_secret(
    name: str,
    version: int,
    *,
    namespace: str = "payments",
    status: str = "deployed",
    chart_name: str = "payments-api",
    chart_version: str = "1.2.3",
    app_version: str = "2026.12.01-rc1",
    last_deployed: str = "2026-12-20T10:00:00Z",
    creation_timestamp: str = "2026-12-19T12:00:00Z",
    config: dict[str, object] | None = None,
    manifest: str = "apiVersion: v1\nkind: Service\n",
    notes: str = "Release installed.\n",
    double_b64: bool = True,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": name,
        "version": version,
        "info": {
            "status": status,
            "last_deployed": last_deployed,
            "notes": notes,
        },
        "chart": {
            "metadata": {
                "name": chart_name,
                "version": chart_version,
                "appVersion": app_version,
            }
        },
        "config": {} if config is None else config,
        "manifest": manifest,
    }
    return {
        "metadata": {
            "name": f"sh.helm.release.v1.{name}.v{version}",
            "namespace": namespace,
            "creationTimestamp": creation_timestamp,
            "labels": {"owner": "helm", "name": name, "version": str(version)},
        },
        "type": "helm.sh/release.v1",
        "data": {"release": _encode_release(payload, double_b64=double_b64)},
    }


def _registry() -> ExtraRegistry:
    reg = ExtraRegistry()
    kuno_helm.register(reg)
    return reg


def _make_ctx(
    *,
    raw: dict[str, object],
    row: CustomRow,
    namespace: str = "payments",
    name: str = "payments-api",
    context: str = "",
) -> tuple[
    ActionContext,
    list[tuple[ViewId, str | None]],
    list[tuple[str, str]],
    list[tuple[str, str, str]],
]:
    navigated: list[tuple[ViewId, str | None]] = []
    notifications: list[tuple[str, str]] = []
    opened_texts: list[tuple[str, str, str]] = []
    opened_logs: list[LogSource] = []

    def navigate(view: ViewId, select_name: str | None = None) -> None:
        navigated.append((view, select_name))

    ctx = ActionContext(
        client=FakeKubeClient(),
        namespace=namespace,
        name=name,
        raw=raw,
        row=row,
        navigate=navigate,
        open_logs=opened_logs.append,
        notify=lambda message, severity: notifications.append((message, severity)),
        open_text=lambda title, body, syntax: opened_texts.append((title, body, syntax)),
        context=context,
    )
    return ctx, navigated, notifications, opened_texts


class _FakeProc:
    def __init__(self, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr


def test_register_helm_no_collisions_with_core_and_all_extras() -> None:
    reg = ExtraRegistry()
    for mod in (
        kuno_argocd,
        kuno_argo_workflows,
        kuno_argo_rollouts,
        kuno_traefik,
        kuno_cert_manager,
        kuno_external_secrets,
        kuno_gateway_api,
        kuno_prometheus,
        kuno_keda,
        kuno_helm,
    ):
        mod.register(reg)

    extras = reg.all_extras()
    core_commands = set(COMMAND_NAMES)
    seen_commands: set[str] = set()
    for spec in extras:
        for cmd in (spec.command, *spec.aliases):
            norm = cmd.strip().lower()
            assert norm not in core_commands, f"core command collision: {norm}"
            assert norm not in seen_commands, f"duplicate extra command: {norm}"
            seen_commands.add(norm)
        for action in spec.actions:
            if action.command is not None:
                norm = action.command.strip().lower()
                assert norm not in core_commands, f"core action collision: {norm}"
                assert norm not in seen_commands, f"duplicate extra action command: {norm}"
                seen_commands.add(norm)

    releases = reg.get_view("helm:releases")
    revisions = reg.get_view("helm:revisions")
    assert releases is not None
    assert revisions is not None
    assert releases.api_spec.api_prefix == "/api/v1"
    assert releases.api_spec.plural == "secrets"
    assert releases.api_spec.k8s_kind == "Secret"
    assert releases.api_spec.list_params == (("labelSelector", "owner=helm"),)
    assert releases.api_spec.deletable is False
    assert releases.capabilities == frozenset({"describe", "yaml"})
    assert releases.aliases == ("releases", "hr")
    assert revisions.aliases == ("hrev",)
    assert revisions.capabilities == frozenset({"describe", "yaml"})
    assert reg.action_for_command("helm-values") is not None
    assert reg.action_for_command("helm-manifest") is not None
    assert reg.action_for_command("helm-notes") is not None
    assert reg.action_for_command("helm-uninstall") is not None
    assert reg.action_for_command("helm-rollback") is not None


def test_action_mutating_flags() -> None:
    reg = _registry()
    releases = reg.get_view("helm:releases")
    revisions = reg.get_view("helm:revisions")
    assert releases is not None
    assert revisions is not None

    rel_flags = {a.key: a.mutating for a in releases.actions}
    assert rel_flags == {"v": False, "m": False, "n": False, "u": True}
    rev_flags = {a.key: a.mutating for a in revisions.actions}
    assert rev_flags == {"v": False, "m": False, "n": False, "R": True}


def test_decode_helm_release_variants() -> None:
    payload = {"name": "api", "version": 3, "info": {"status": "deployed"}}

    double_raw: dict[str, object] = {
        "type": "helm.sh/release.v1",
        "data": {"release": _encode_release(payload, double_b64=True)},
    }
    assert kuno_helm.decode_helm_release(double_raw) == payload

    single_raw: dict[str, object] = {
        "type": "helm.sh/release.v1",
        "data": {"release": _encode_release(payload, double_b64=False)},
    }
    assert kuno_helm.decode_helm_release(single_raw) == payload

    assert (
        kuno_helm.decode_helm_release(
            {"type": "Opaque", "data": {"release": _encode_release(payload)}}
        )
        is None
    )
    assert kuno_helm.decode_helm_release({"type": "helm.sh/release.v1", "data": {}}) is None
    assert (
        kuno_helm.decode_helm_release({"type": "helm.sh/release.v1", "data": {"release": ""}})
        is None
    )
    assert (
        kuno_helm.decode_helm_release(
            {"type": "helm.sh/release.v1", "data": {"release": "not-valid!!!"}}
        )
        is None
    )
    not_gzip = base64.b64encode(base64.b64encode(b"plain text")).decode("ascii")
    assert (
        kuno_helm.decode_helm_release({"type": "helm.sh/release.v1", "data": {"release": not_gzip}})
        is None
    )
    list_gz = _encode_release([1, 2, 3])
    assert (
        kuno_helm.decode_helm_release({"type": "helm.sh/release.v1", "data": {"release": list_gz}})
        is None
    )


def test_list_rows_groups_latest_revision_and_tints_statuses() -> None:
    reg = _registry()
    spec = reg.get_view("helm:releases")
    assert spec is not None
    assert spec.list_rows is not None

    items = [
        _make_secret(
            "api", 1, status="superseded", chart_name="very-long-chart-name", chart_version="1.0.0"
        ),
        _make_secret(
            "api",
            3,
            status="deployed",
            chart_name="very-long-chart-name",
            chart_version="2.0.0",
            app_version="2026.12.01-build.999",
            last_deployed="2026-12-20T10:00:00Z",
        ),
        _make_secret("api", 2, status="failed"),
        _make_secret("api", 4, namespace="billing", status="pending-upgrade"),
        _make_secret("worker", 1, status="failed", last_deployed=""),
        {"type": "Opaque", "metadata": {"name": "ignored"}, "data": {}},
    ]
    rows = spec.list_rows(items, _NOW)
    assert [(r.namespace, r.name, r.cells["rev"]) for r in rows] == [
        ("billing", "api", "4"),
        ("payments", "api", "3"),
        ("payments", "worker", "1"),
    ]

    billing_api, payments_api, worker = rows
    assert billing_api.cells["status"] == ("pending-upgrade", "yellow")
    assert payments_api.cells["status"] == ("deployed", "green")
    assert payments_api.sort_values == {"rev": 3, "status": "deployed", "updated": 7200}
    assert isinstance(payments_api.cells["chart"], str)
    assert len(payments_api.cells["chart"]) <= 20
    assert payments_api.cells["chart"].endswith("...")
    assert isinstance(payments_api.cells["app_ver"], str)
    assert len(payments_api.cells["app_ver"]) <= 12
    assert payments_api.cells["app_ver"].endswith("...")
    details = dict(payments_api.details)
    assert details["chart"] == "very-long-chart-name-2.0.0"
    assert details["app version"] == "2026.12.01-build.999"
    assert payments_api.cells["updated"] == "2h"
    assert payments_api.raw == items[1]

    assert worker.cells["status"] == ("failed", "bold red")
    assert worker.cells["updated"] == "1d"

    superseded_row = spec.parse_row(items[0], _NOW)
    assert superseded_row is not None
    assert superseded_row.cells["status"] == ("superseded", "dim")
    assert spec.parse_row({"type": "Opaque"}, _NOW) is None


def test_revisions_sort_order_and_compact_columns() -> None:
    spec = _registry().get_view("helm:revisions")
    assert spec is not None
    assert spec.list_rows is not None

    long_name = "ultra-long-release-service-name"
    items = [
        _make_secret("zeta", 1),
        _make_secret(long_name, 1, chart_name="super-long-chart-name", chart_version="0.1.0"),
        _make_secret(long_name, 3, chart_name="super-long-chart-name", chart_version="0.3.0"),
        _make_secret(long_name, 2, chart_name="super-long-chart-name", chart_version="0.2.0"),
    ]
    rows = spec.list_rows(items, _NOW)
    assert [r.name for r in rows] == [
        f"{long_name}.v3",
        f"{long_name}.v2",
        f"{long_name}.v1",
        "zeta.v1",
    ]
    top = rows[0]
    assert top.kind == "helm-revision"
    assert isinstance(top.cells["release"], str)
    assert len(top.cells["release"]) <= 16
    assert top.cells["release"].endswith("...")
    assert isinstance(top.cells["chart"], str)
    assert len(top.cells["chart"]) <= 18
    assert top.cells["chart"].endswith("...")
    details = dict(top.details)
    assert details["release"] == long_name
    assert details["chart"] == "super-long-chart-name-0.3.0"


async def test_values_manifest_notes_and_select_actions() -> None:
    spec = _registry().get_view("helm:releases")
    assert spec is not None
    assert spec.on_select is not None
    actions = {a.key: a for a in spec.actions}

    raw = _make_secret(
        "payments-api",
        5,
        config={"replicaCount": 3, "image": {"tag": "v2"}},
        manifest="kind: Deployment\nmetadata:\n  name: payments-api\n",
        notes="Visit https://payments.local\n",
    )
    row = spec.parse_row(raw, _NOW)
    assert row is not None
    ctx, navigated, notifications, opened_texts = _make_ctx(raw=raw, row=row)

    await actions["v"].handler(ctx)
    await actions["m"].handler(ctx)
    await actions["n"].handler(ctx)
    await spec.on_select(ctx)

    assert notifications == []
    assert opened_texts == [
        ("Values — payments-api", "replicaCount: 3\nimage:\n  tag: v2\n", "yaml"),
        (
            "Manifest — payments-api",
            "kind: Deployment\nmetadata:\n  name: payments-api\n",
            "yaml",
        ),
        ("Notes — payments-api", "Visit https://payments.local\n", "text"),
    ]
    assert navigated == [("helm:revisions", "payments-api.v5")]

    empty_raw = _make_secret("empty-rel", 1, config={})
    empty_row = spec.parse_row(empty_raw, _NOW)
    assert empty_row is not None
    ctx_empty, _, _, empty_texts = _make_ctx(raw=empty_raw, row=empty_row, name="empty-rel")
    await actions["v"].handler(ctx_empty)
    assert empty_texts == [("Values — empty-rel", "# (no user-supplied values)\n", "yaml")]


async def test_uninstall_and_rollback_subprocess_handling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = _registry()
    releases = reg.get_view("helm:releases")
    revisions = reg.get_view("helm:revisions")
    assert releases is not None
    assert revisions is not None
    uninstall = next(a for a in releases.actions if a.command == "helm-uninstall")
    rollback = next(a for a in revisions.actions if a.command == "helm-rollback")

    calls: list[tuple[Any, ...]] = []

    async def fake_exec(*cmd: Any, **kwargs: Any) -> _FakeProc:
        calls.append(cmd)
        return _FakeProc(returncode=0)

    monkeypatch.setattr("kuno_helm.shutil.which", lambda name: "/usr/bin/helm")
    monkeypatch.setattr("kuno_helm.asyncio.create_subprocess_exec", fake_exec)

    raw = _make_secret("payments-api", 4, namespace="payments")
    rel_row = releases.parse_row(raw, _NOW)
    rev_row = revisions.parse_row(raw, _NOW)
    assert rel_row is not None
    assert rev_row is not None

    ctx_u, _, warns_u, _ = _make_ctx(
        raw=raw, row=rel_row, namespace="payments", name="payments-api", context="prod"
    )
    assert await uninstall.handler(ctx_u) == "Uninstalled helm/payments-api"
    assert warns_u == []

    ctx_r, _, warns_r, _ = _make_ctx(
        raw=raw, row=rev_row, namespace="payments", name="payments-api.v4"
    )
    assert await rollback.handler(ctx_r) == "Rolled back helm/payments-api to v4"
    assert warns_r == []

    assert calls == [
        ("/usr/bin/helm", "uninstall", "payments-api", "-n", "payments", "--kube-context", "prod"),
        ("/usr/bin/helm", "rollback", "payments-api", "4", "-n", "payments"),
    ]

    # Non-zero exit notifies error and returns None.
    async def fail_exec(*cmd: Any, **kwargs: Any) -> _FakeProc:
        return _FakeProc(returncode=1, stderr=b"release not found\n")

    monkeypatch.setattr("kuno_helm.asyncio.create_subprocess_exec", fail_exec)
    ctx_fail, _, err_notes, _ = _make_ctx(raw=raw, row=rel_row, namespace="payments")
    assert await uninstall.handler(ctx_fail) is None
    assert err_notes == [("release not found", "error")]

    # Missing helm binary warns and returns None.
    monkeypatch.setattr("kuno_helm.shutil.which", lambda name: None)
    ctx_missing, _, missing_notes, _ = _make_ctx(raw=raw, row=rev_row, namespace="payments")
    assert await rollback.handler(ctx_missing) is None
    assert missing_notes == [("helm CLI not found in PATH", "warning")]
