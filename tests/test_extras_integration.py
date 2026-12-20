"""Integration tests for official kuno CRD extra packages via entry-point discovery."""

from __future__ import annotations

import logging
import os
from importlib.metadata import entry_points
from typing import TYPE_CHECKING

import pytest
from rich.text import Text
from tests.fakes import FakeKubeClient, raw_pod
from textual.coordinate import Coordinate

from kuno.app import KunoApp
from kuno.commands import COMMAND_NAMES
from kuno.config import KunoConfig
from kuno.ext import ENTRY_POINT_GROUP, get_registry, load_extras, reset_registry
from kuno.models import CrdRow, ExplorerView, StartupConfig
from kuno.ui.explorer import ExplorerScreen, ExplorerTable

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

EXPECTED_ENTRY_POINTS: frozenset[str] = frozenset(
    {
        "argocd",
        "argo-workflows",
        "argo-rollouts",
        "traefik",
        "cert-manager",
        "external-secrets",
        "gateway-api",
        "prometheus",
        "keda",
    }
)

EXPECTED_VIEW_IDS: frozenset[str] = frozenset(
    {
        "argocd:applications",
        "argocd:applicationsets",
        "argocd:appprojects",
        "argo-workflows:workflows",
        "argo-workflows:cronworkflows",
        "argo-workflows:workflowtemplates",
        "argo-rollouts:rollouts",
        "argo-rollouts:analysisruns",
        "traefik:ingressroutes",
        "traefik:ingressroutetcps",
        "traefik:middlewares",
        "traefik:tlsstores",
        "cert-manager:certificates",
        "cert-manager:certificaterequests",
        "cert-manager:issuers",
        "cert-manager:clusterissuers",
        "cert-manager:challenges",
        "external-secrets:externalsecrets",
        "external-secrets:secretstores",
        "external-secrets:clustersecretstores",
        "gateway-api:gateways",
        "gateway-api:httproutes",
        "gateway-api:grpcroutes",
        "gateway-api:referencegrants",
        "prometheus:servicemonitors",
        "prometheus:podmonitors",
        "prometheus:prometheusrules",
        "prometheus:alertmanagers",
        "keda:scaledobjects",
        "keda:scaledjobs",
        "keda:triggerauthentications",
    }
)

_PRIMARY_VIEWS: tuple[tuple[str, str, str, str], ...] = (
    (
        ":applications",
        "argocd:applications",
        "/apis/argoproj.io/v1alpha1/namespaces/payments/applications",
        "payments-app",
    ),
    (
        ":workflows",
        "argo-workflows:workflows",
        "/apis/argoproj.io/v1alpha1/namespaces/payments/workflows",
        "billing-wf",
    ),
    (
        ":rollouts",
        "argo-rollouts:rollouts",
        "/apis/argoproj.io/v1alpha1/namespaces/payments/rollouts",
        "checkout-rollout",
    ),
    (
        ":ingressroutes",
        "traefik:ingressroutes",
        "/apis/traefik.io/v1alpha1/namespaces/payments/ingressroutes",
        "api-route",
    ),
    (
        ":certificates",
        "cert-manager:certificates",
        "/apis/cert-manager.io/v1/namespaces/payments/certificates",
        "payments-tls",
    ),
    (
        ":externalsecrets",
        "external-secrets:externalsecrets",
        "/apis/external-secrets.io/v1/namespaces/payments/externalsecrets",
        "db-creds",
    ),
    (
        ":httproutes",
        "gateway-api:httproutes",
        "/apis/gateway.networking.k8s.io/v1/namespaces/payments/httproutes",
        "public-http",
    ),
    (
        ":servicemonitors",
        "prometheus:servicemonitors",
        "/apis/monitoring.coreos.com/v1/namespaces/payments/servicemonitors",
        "api-metrics",
    ),
    (
        ":scaledobjects",
        "keda:scaledobjects",
        "/apis/keda.sh/v1alpha1/namespaces/payments/scaledobjects",
        "worker-scaler",
    ),
)

_CRDS_PATH = "/apis/apiextensions.k8s.io/v1/customresourcedefinitions"


def _require_official_extras() -> None:
    installed = {ep.name for ep in entry_points(group=ENTRY_POINT_GROUP)}
    missing = sorted(EXPECTED_ENTRY_POINTS - installed)
    if missing:
        msg = f"official kuno extras not installed: {', '.join(missing)}"
        if os.environ.get("KUNO_REQUIRE_EXTRAS") == "1":
            pytest.fail(msg)
        pytest.skip("official kuno extras not installed")


def _cell_text(value: str | Text) -> str:
    return value.plain if isinstance(value, Text) else value


def _application_crd() -> dict[str, object]:
    return {
        "metadata": {
            "name": "applications.argoproj.io",
            "creationTimestamp": "2026-12-20T09:00:00Z",
        },
        "spec": {
            "group": "argoproj.io",
            "scope": "Namespaced",
            "names": {
                "kind": "Application",
                "plural": "applications",
                "singular": "application",
            },
            "versions": [
                {
                    "name": "v1alpha1",
                    "served": True,
                    "storage": True,
                    "additionalPrinterColumns": [
                        {"name": "Sync", "type": "string", "jsonPath": ".status.sync.status"},
                    ],
                }
            ],
        },
    }


def _fake_resource_routes() -> dict[
    str, dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]]
]:
    routes: dict[
        str,
        dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]],
    ] = {
        "/api/v1/namespaces/payments/pods": {"items": [raw_pod("api-0")]},
        "/api/v1/namespaces": {"items": []},
        _CRDS_PATH: {"items": [_application_crd()]},
    }
    for _cmd, _view_id, path, name in _PRIMARY_VIEWS:
        routes[path] = {
            "items": [
                {
                    "metadata": {
                        "name": name,
                        "namespace": "payments",
                        "creationTimestamp": "2026-12-20T11:00:00Z",
                    },
                    "spec": {},
                    "status": {},
                }
            ]
        }
    return routes


def test_entry_point_discovery_loads_all_official_extras_without_collisions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _require_official_extras()
    reset_registry(disable_discovery=False)
    with caplog.at_level(logging.WARNING, logger="kuno.ext"):
        load_extras(force=True)

    assert not caplog.records
    extras = get_registry().all_extras()
    assert len(extras) == 31
    assert {spec.view_id for spec in extras} == EXPECTED_VIEW_IDS
    assert {spec.group_name for spec in extras} == EXPECTED_ENTRY_POINTS

    core_commands = set(COMMAND_NAMES)
    extra_commands: set[str] = set()
    for spec in extras:
        for cmd in (spec.command, *spec.aliases):
            normalized = cmd.strip().lower()
            assert normalized not in core_commands, f"collision with core command: {normalized}"
            assert normalized not in extra_commands, f"duplicate extra command: {normalized}"
            extra_commands.add(normalized)
        for action in spec.actions:
            if action.command is not None:
                normalized = action.command.strip().lower()
                assert normalized not in core_commands, (
                    f"action collision with core command: {normalized}"
                )
                assert normalized not in extra_commands, (
                    f"duplicate extra action command: {normalized}"
                )
                extra_commands.add(normalized)


async def test_app_end_to_end_official_extras_and_crds_navigation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _require_official_extras()
    reset_registry(disable_discovery=False)
    routes = _fake_resource_routes()

    def _build_client(
        context: str, config_file: str | None = None, *, reusable: bool = False
    ) -> FakeKubeClient:
        return FakeKubeClient(
            context=context, config_file=config_file, reusable=reusable, json_routes=routes
        )

    monkeypatch.setattr("kuno.app.KubeClient", _build_client)
    config = KunoConfig(path=tmp_path / "config.toml")
    app = KunoApp(StartupConfig(context="prod", namespace="payments"), config, show_splash=False)

    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)
        explorer = app.screen
        table = explorer.query_one("#pod-table", ExplorerTable)

        for command, expected_view_id, _path, expected_name in _PRIMARY_VIEWS:
            explorer.execute_command(command)
            await pilot.pause()
            await pilot.pause()
            assert explorer.current_view == expected_view_id
            assert table.row_count >= 1
            rendered_names = [
                _cell_text(table.get_cell_at(Coordinate(row, 0))) for row in range(table.row_count)
            ]
            assert expected_name in rendered_names, (
                f"{command} did not render {expected_name!r}; got {rendered_names!r}"
            )

        explorer.execute_command(":crds")
        await pilot.pause()
        await pilot.pause()
        assert explorer.current_view is ExplorerView.CRDS
        assert isinstance(explorer._highlighted_row(), CrdRow)

        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert explorer.current_view == "argocd:applications"
        assert not str(explorer.current_view).startswith("crd:")
        assert _cell_text(table.get_cell_at(Coordinate(0, 0))) == "payments-app"
