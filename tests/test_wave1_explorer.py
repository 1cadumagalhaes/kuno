"""Integration tests for Wave 1 explorer features (#18-#23)."""

from __future__ import annotations

import base64
import gzip
import json
import os
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, cast

import pytest
from rich.text import Text
from tests.fakes import FakeKubeClient, raw_deployment, raw_namespace, raw_pod
from textual.coordinate import Coordinate
from textual.widgets import Input, Static

from kuno.app import KunoApp
from kuno.config import KunoConfig, load_config
from kuno.ext import reset_registry
from kuno.models import (
    ContainerRow,
    ExplorerView,
    PodRow,
    PodSource,
    StartupConfig,
)
from kuno.ui.explorer import ExplorerScreen, ExplorerTable, matches_table_filter
from kuno.ui.logs_screen import LogsScreen
from kuno.ui.modals import ConfirmActionScreen
from kuno.ui.registry import view_spec
from kuno.ui.viewer import ConfigMapDataScreen, ManifestScreen, SecretDecodeScreen

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path
    from typing import TypeAlias

_JsonRoute: TypeAlias = (
    "dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]]"
)


def _pod_in_ns(name: str, namespace: str) -> dict[str, object]:
    pod = raw_pod(name)
    cast("dict[str, object]", pod["metadata"])["namespace"] = namespace
    return pod


def _cell_text(value: str | Text) -> str:
    return value.plain if isinstance(value, Text) else value


def _helm_release_secret(
    name: str,
    version: int,
    *,
    namespace: str = "payments",
    status: str = "deployed",
) -> dict[str, object]:
    payload = {
        "name": name,
        "version": version,
        "namespace": namespace,
        "info": {
            "status": status,
            "last_deployed": "2026-12-20T11:00:00Z",
            "notes": f"Notes for {name} v{version}\n",
        },
        "chart": {"metadata": {"name": "demo", "version": "1.0.0", "appVersion": "1.0.0"}},
        "config": {"replicaCount": version},
        "manifest": f"kind: ConfigMap\nmetadata:\n  name: {name}\n",
    }
    compressed = gzip.compress(json.dumps(payload).encode("utf-8"))
    encoded = base64.b64encode(base64.b64encode(compressed)).decode("ascii")
    return {
        "metadata": {
            "name": f"sh.helm.release.v1.{name}.v{version}",
            "namespace": namespace,
            "creationTimestamp": "2026-12-20T11:00:00Z",
            "labels": {"owner": "helm", "name": name, "version": str(version)},
        },
        "type": "helm.sh/release.v1",
        "data": {"release": encoded},
    }


def _secret_item(name: str, *, namespace: str = "payments") -> dict[str, object]:
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "creationTimestamp": "2026-12-20T11:00:00Z",
        },
        "type": "Opaque",
        "data": {"token": base64.b64encode(b"s3cr3t").decode("ascii")},
    }


def _configmap_item(name: str, *, namespace: str = "payments") -> dict[str, object]:
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "creationTimestamp": "2026-12-20T11:00:00Z",
        },
        "data": {"app.env": "ENV=prod\n"},
    }


def _patch_client(
    monkeypatch: pytest.MonkeyPatch,
    routes: dict[str, _JsonRoute],
    clients: list[FakeKubeClient] | None = None,
) -> None:
    def _build_client(
        context: str, config_file: str | None = None, *, reusable: bool = False
    ) -> FakeKubeClient:
        client = FakeKubeClient(
            context=context, config_file=config_file, reusable=reusable, json_routes=routes
        )
        if clients is not None:
            clients.append(client)
        return client

    monkeypatch.setattr("kuno.app.KubeClient", _build_client)


def test_matches_table_filter_tokens_and_selectors() -> None:
    row = PodRow(
        name="api-0",
        ready_count=1,
        total_count=1,
        status="Running",
        restarts=0,
        age_seconds=60,
        containers=("app",),
        namespace="payments",
    )
    raw: dict[str, object] = {
        "metadata": {
            "name": "api-0",
            "namespace": "payments",
            "labels": {"app": "api", "tier": "backend", "canary": "true"},
        }
    }

    assert matches_table_filter(row, raw, "")
    assert matches_table_filter(row, raw, "api")
    assert matches_table_filter(row, raw, "running", cells_text=("Running",))
    assert not matches_table_filter(row, raw, "payments")
    assert matches_table_filter(row, raw, "payments", include_namespace=True)
    assert not matches_table_filter(row, raw, "worker")
    assert not matches_table_filter(row, raw, "!api")
    assert matches_table_filter(row, raw, "api !worker")
    assert matches_table_filter(row, raw, "-l app=api")
    assert matches_table_filter(row, raw, "-lapp=api,tier=backend")
    assert not matches_table_filter(row, raw, "-l app=web")
    assert matches_table_filter(row, raw, "-l app!=web")
    assert not matches_table_filter(row, raw, "-l app!=api")
    assert matches_table_filter(row, raw, "-l canary")
    assert not matches_table_filter(row, raw, "-l missing")
    assert not matches_table_filter(row, None, "-l app=api")
    assert matches_table_filter(row, None, "-l app!=api")


async def test_filter_bar_live_submit_and_escape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api_pod = raw_pod("api-0")
    cast("dict[str, object]", api_pod["metadata"])["labels"] = {"app": "api", "env": "prod"}
    worker_pod = raw_pod("worker-0")
    cast("dict[str, object]", worker_pod["metadata"])["labels"] = {"app": "worker", "env": "prod"}
    routes: dict[str, _JsonRoute] = {
        "/api/v1/namespaces/payments/pods": {"items": [api_pod, worker_pod]},
        "/api/v1/namespaces": {"items": [raw_namespace("payments")]},
    }
    _patch_client(monkeypatch, routes)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments"),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        explorer = app.screen
        assert isinstance(explorer, ExplorerScreen)
        table = explorer.query_one("#pod-table", ExplorerTable)
        filter_input = explorer.query_one("#filter-input", Input)
        assert table.row_count == 2

        await pilot.press("slash")
        await pilot.pause()
        assert explorer.filter_bar_visible is True

        filter_input.value = "-l app=api"
        await pilot.pause()
        assert table.row_count == 1
        assert _cell_text(table.get_cell_at(Coordinate(0, 0))) == "api-0"
        status = str(explorer.query_one("#status-line", Static).render())
        assert "1/2 pods" in status

        await pilot.press("enter")
        await pilot.pause()
        assert explorer.filter_bar_visible is False
        assert explorer.filter_query == "-l app=api"
        assert table.row_count == 1

        await pilot.press("escape")
        await pilot.pause()
        assert explorer.filter_query == ""
        assert table.row_count == 2


async def test_all_namespaces_column_status_delete_and_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ns_a_pod = _pod_in_ns("web-0", "alpha")
    ns_b_pod = _pod_in_ns("web-0", "beta")
    routes: dict[str, _JsonRoute] = {
        "/api/v1/pods": {"items": [ns_a_pod, ns_b_pod]},
        "/api/v1/namespaces/payments/pods": {"items": [_pod_in_ns("pay-0", "payments")]},
        "/api/v1/namespaces/alpha/pods": {"items": [ns_a_pod]},
        "/api/v1/namespaces": {
            "items": [raw_namespace("alpha"), raw_namespace("beta"), raw_namespace("payments")]
        },
    }
    clients: list[FakeKubeClient] = []
    _patch_client(monkeypatch, routes, clients)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments", all_namespaces=True),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        explorer = app.screen
        assert isinstance(explorer, ExplorerScreen)
        table = explorer.query_one("#pod-table", ExplorerTable)
        status = str(explorer.query_one("#status-line", Static).render())
        assert "ns: all" in status

        headers = [col.label.plain for col in table.ordered_columns]
        assert "Namespace" in headers
        assert table.row_count == 2
        spec = view_spec(ExplorerView.PODS, all_namespaces=True)
        assert [spec.key_fn(r) for r in explorer._rows] == ["alpha/web-0", "beta/web-0"]

        table.move_cursor(row=1, animate=False)
        await pilot.pause()
        await pilot.press("ctrl+d")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmActionScreen)
        await pilot.press("y")
        await pilot.pause()
        assert "/api/v1/namespaces/beta/pods/web-0" in clients[0].deletes

        explorer.execute_command(":ns alpha")
        await pilot.pause()
        await pilot.pause()
        assert explorer.all_namespaces is False
        assert "ns: alpha" in str(explorer.query_one("#status-line", Static).render())
        assert "Namespace" not in [col.label.plain for col in table.ordered_columns]

        await pilot.press("0")
        await pilot.pause()
        await pilot.pause()
        assert explorer.all_namespaces is True

        explorer.execute_command(":ns payments")
        await pilot.pause()
        assert explorer.all_namespaces is False

        explorer.execute_command(":ns all")
        await pilot.pause()
        await pilot.pause()
        assert explorer.all_namespaces is True


async def test_clean_yaml_toggle_and_configmap_secret_decode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pod = raw_pod("api-0")
    cast("dict[str, object]", pod["metadata"])["managedFields"] = [{"manager": "kubectl"}]
    routes: dict[str, _JsonRoute] = {
        "/api/v1/namespaces/payments/pods": {"items": [pod]},
        "/api/v1/namespaces/payments/configmaps": {"items": [_configmap_item("app-cfg")]},
        "/api/v1/namespaces/payments/secrets": {"items": [_secret_item("app-sec")]},
        "/api/v1/namespaces": {"items": [raw_namespace("payments")]},
    }
    _patch_client(monkeypatch, routes)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments"),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        explorer = app.screen
        assert isinstance(explorer, ExplorerScreen)

        await pilot.press("y")
        await pilot.pause()
        assert isinstance(app.screen, ManifestScreen)
        manifest = app.screen
        assert "managedFields" not in manifest._yaml
        await pilot.press("m")
        await pilot.pause()
        assert "managedFields" in manifest._yaml
        await pilot.press("escape")
        await pilot.pause()

        explorer.execute_command(":cm")
        await pilot.pause()
        await pilot.pause()
        assert explorer.current_view is ExplorerView.CONFIGMAPS
        await pilot.press("x")
        await pilot.pause()
        assert isinstance(app.screen, ConfigMapDataScreen)
        await pilot.press("escape")
        await pilot.pause()

        explorer.execute_command(":secrets")
        await pilot.pause()
        await pilot.pause()
        assert explorer.current_view is ExplorerView.SECRETS
        await pilot.press("x")
        await pilot.pause()
        assert isinstance(app.screen, SecretDecodeScreen)


async def test_read_only_cli_config_and_per_context_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[safety]\nread_only = true\n\n[contexts."staging"]\nread_only = false\n',
        encoding="utf-8",
    )
    loaded = load_config(cfg_path)
    routes: dict[str, _JsonRoute] = {
        "/api/v1/namespaces/payments/pods": {"items": [raw_pod("api-0", phase="Failed")]},
        "/api/v1/namespaces/payments/deployments": {"items": [raw_deployment("api")]},
        "/api/v1/namespaces": {"items": [raw_namespace("payments")]},
    }
    _patch_client(monkeypatch, routes)

    # Config safety.read_only=true applies to prod.
    app = KunoApp(StartupConfig(context="prod", namespace="payments"), loaded, show_splash=False)
    async with app.run_test() as pilot:
        await pilot.pause()
        explorer = app.screen
        assert isinstance(explorer, ExplorerScreen)
        assert "[RO]" in str(explorer.query_one("#status-line", Static).render())
        assert app.is_read_only("prod") is True
        assert app.is_read_only("staging") is False

        await pilot.press("ctrl+d")
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)

        await pilot.press("ctrl+x")
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)

        explorer.execute_command(":deploy")
        await pilot.pause()
        await pilot.pause()
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)

    # CLI --readonly overrides per-context read_only=false.
    cli_app = KunoApp(
        StartupConfig(context="staging", namespace="payments", read_only=True),
        loaded,
        show_splash=False,
    )
    async with cli_app.run_test() as pilot:
        await pilot.pause()
        assert cli_app.is_read_only("staging") is True
        status = str(cli_app.screen.query_one("#status-line", Static).render())
        assert "[RO]" in status


async def test_pod_source_carries_init_and_ephemeral_containers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pod_raw = raw_pod("multi-0", containers=("app", "sidecar"))
    spec = cast("dict[str, object]", pod_raw["spec"])
    spec["initContainers"] = [{"name": "migrate", "image": "busybox"}]
    spec["ephemeralContainers"] = [{"name": "debug", "image": "nicolaka/netshoot"}]
    routes: dict[str, _JsonRoute] = {
        "/api/v1/namespaces/payments/pods": {"items": [pod_raw]},
        "/api/v1/namespaces": {"items": [raw_namespace("payments")]},
    }
    _patch_client(monkeypatch, routes)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments"),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        explorer = app.screen
        assert isinstance(explorer, ExplorerScreen)
        row = explorer._highlighted_row()
        assert isinstance(row, PodRow)
        assert row.init_containers == ("migrate",)
        assert row.ephemeral_containers == ("debug",)

        await pilot.press("l")
        await pilot.pause()
        assert isinstance(app.screen, LogsScreen)
        source = app.screen.logs_source
        assert isinstance(source, PodSource)
        assert source.init_containers == ("migrate",)
        assert source.ephemeral_containers == ("debug",)
        await pilot.press("escape")
        await pilot.pause()

        # Drill into containers view and check (init)/(ephemeral) labels and PodSource.
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert explorer.current_view is ExplorerView.CONTAINERS
        table = explorer.query_one("#pod-table", ExplorerTable)
        names = [_cell_text(table.get_cell_at(Coordinate(i, 0))) for i in range(table.row_count)]
        assert "migrate (init)" in names
        assert "debug (ephemeral)" in names
        init_idx = next(
            i
            for i, item in enumerate(explorer._rows)
            if isinstance(item, ContainerRow) and item.name == "migrate"
        )
        table.move_cursor(row=init_idx, animate=False)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, LogsScreen)
        c_source = app.screen.logs_source
        assert isinstance(c_source, PodSource)
        assert c_source.init_containers == ("migrate",)
        assert c_source.ephemeral_containers == ("debug",)


async def test_helm_actions_open_text_drilldown_and_read_only_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if not any(ep.name == "helm" for ep in entry_points(group="kuno.extras")):
        if os.environ.get("KUNO_REQUIRE_EXTRAS") == "1":
            pytest.fail("kuno-helm extra is not installed")
        pytest.skip("kuno-helm extra is not installed")
    reset_registry(disable_discovery=False)
    routes: dict[str, _JsonRoute] = {
        "/api/v1/namespaces/payments/pods": {"items": [raw_pod("api-0")]},
        "/api/v1/namespaces": {"items": [raw_namespace("payments")]},
        "/api/v1/namespaces/payments/secrets": {
            "items": [
                _helm_release_secret("myrel", 2, status="superseded"),
                _helm_release_secret("myrel", 3, status="deployed"),
            ]
        },
    }
    _patch_client(monkeypatch, routes)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments", read_only=True),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        explorer = app.screen
        assert isinstance(explorer, ExplorerScreen)

        explorer.execute_command(":helm")
        await pilot.pause()
        await pilot.pause()
        assert explorer.current_view == "helm:releases"

        # Non-mutating action `v` opens Values in ManifestScreen via open_text.
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ManifestScreen)
        assert "replicaCount: 3" in app.screen._yaml
        await pilot.press("escape")
        await pilot.pause()

        # Mutating action `u` is blocked under read-only mode (no confirmation modal).
        await pilot.press("u")
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)

        # Enter drills into helm:revisions focusing myrel.v3.
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert explorer.current_view == "helm:revisions"
        highlighted = explorer._highlighted_row()
        assert highlighted is not None
        assert highlighted.name == "myrel.v3"
