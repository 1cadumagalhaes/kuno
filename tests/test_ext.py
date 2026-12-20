"""Tests for the plugin SDK (``kuno.ext``), generic CRD views, and app integration."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest
from tests.fakes import FakeKubeClient, raw_pod
from textual.widgets import Static

from kuno.app import KunoApp
from kuno.commands import (
    ExtraActionCmd,
    SwitchViewCmd,
    active_command_descriptions,
    parse_command,
    suggest_commands,
)
from kuno.config import KunoConfig
from kuno.ext import (
    DEFAULT_EXTRA_CAPS,
    ENTRY_POINT_GROUP,
    ActionContext,
    CustomRow,
    ExtraColumn,
    ExtraRegistry,
    ExtraResourceSpec,
    ResourceAction,
    ResourceApiSpec,
    build_generic_crd_spec,
    condition_field,
    get_registry,
    load_extras,
    reset_registry,
)
from kuno.k8s.client import KubeApiError
from kuno.models import CrdRow, ExplorerView, StartupConfig, WorkloadSource
from kuno.ui.explorer import ExplorerScreen, ExplorerTable
from kuno.ui.logs_screen import LogsScreen
from kuno.ui.modals import ConfirmActionScreen, ShortcutScreen

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
_CRDS_PATH = "/apis/apiextensions.k8s.io/v1/customresourcedefinitions"


def _sample_crd(
    *,
    name: str = "widgets.example.io",
    group: str = "example.io",
    kind: str = "Widget",
    plural: str = "widgets",
    scope: str = "Namespaced",
    columns: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    printer_cols: list[dict[str, object]] = (
        [
            {"name": "Phase", "type": "string", "jsonPath": ".status.phase"},
            {"name": "Replicas", "type": "integer", "jsonPath": ".spec.replicas"},
            {"name": "Debug", "type": "string", "jsonPath": ".status.debug", "priority": 1},
            {"name": "Age", "type": "date", "jsonPath": ".metadata.creationTimestamp"},
        ]
        if columns is None
        else columns
    )
    return {
        "metadata": {"name": name, "creationTimestamp": "2026-12-20T09:00:00Z"},
        "spec": {
            "group": group,
            "scope": scope,
            "names": {"kind": kind, "plural": plural, "singular": kind.lower()},
            "versions": [
                {"name": "v1alpha1", "served": True, "storage": False},
                {
                    "name": "v1",
                    "served": True,
                    "storage": True,
                    "additionalPrinterColumns": printer_cols,
                },
            ],
        },
    }


def _make_extra(
    view_id: str = "extra:widgets",
    *,
    api_prefix: str = "/apis/example.io/v1",
    plural: str = "widgets",
    k8s_kind: str = "Widget",
    command: str = "widgets",
    aliases: tuple[str, ...] = ("wg",),
    actions: tuple[ResourceAction, ...] = (),
    on_select=None,
    capabilities=DEFAULT_EXTRA_CAPS,
) -> ExtraResourceSpec:
    def _parse(raw: Mapping[str, object], _now: datetime) -> CustomRow | None:
        meta = cast("Mapping[str, object]", raw.get("metadata") or {})
        name = meta.get("name")
        if not isinstance(name, str):
            return None
        status = cast("Mapping[str, object]", raw.get("status") or {})
        phase = str(status.get("phase") or "-")
        style = "bold green" if phase == "Ready" else "bold red"
        return CustomRow(
            name=name,
            kind=k8s_kind.lower(),
            namespace=str(meta.get("namespace") or ""),
            cells={"phase": (phase, style)},
            sort_values={"phase": phase},
            details=(("phase", phase), ("source", "extra")),
            name_style=style,
            raw=dict(raw),
        )

    return ExtraResourceSpec(
        view_id=view_id,
        title=f"{k8s_kind}s",
        singular=k8s_kind.lower(),
        api_spec=ResourceApiSpec(api_prefix, plural, k8s_kind),
        columns=(ExtraColumn("Phase", "phase", sortable=True),),
        parse_row=_parse,
        command=command,
        aliases=aliases,
        description=f"List {k8s_kind.lower()}s",
        capabilities=capabilities,
        actions=actions,
        on_select=on_select,
    )


def _install_fake_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, client: FakeKubeClient
) -> KunoApp:
    config = KunoConfig(path=tmp_path / "config.toml")
    app = KunoApp(StartupConfig(context="prod", namespace="payments"), config, show_splash=False)
    monkeypatch.setattr(app, "client", lambda _context: client)
    return app


def test_registry_register_conflicts_and_dynamic_isolation() -> None:
    registry = ExtraRegistry()
    spec = _make_extra()
    registry.register(spec)

    assert registry.all_extras() == (spec,)
    assert registry.get_view(spec.view_id) is spec
    assert registry.find_by_api("/apis/example.io/v1", "widgets") is spec

    with pytest.raises(ValueError, match="Duplicate extra view_id"):
        registry.register(_make_extra(command="other", aliases=()))

    with pytest.raises(ValueError, match="Conflicting command"):
        registry.register(_make_extra(view_id="extra:two", command="wg", aliases=()))

    async def _noop(_ctx: ActionContext) -> str | None:
        return None

    with pytest.raises(ValueError, match="Conflicting action command"):
        registry.register(
            _make_extra(
                view_id="extra:three",
                command="three",
                aliases=(),
                actions=(ResourceAction(key="x", label="Dup", handler=_noop, command="widgets"),),
            )
        )

    dynamic = build_generic_crd_spec(_sample_crd(name="items.io", plural="items", kind="Item"))
    assert dynamic is not None
    registry.register_dynamic(dynamic)
    registry.register_dynamic(dynamic)  # idempotent upsert
    assert registry.all_extras() == (spec,)
    assert registry.get_view(dynamic.view_id) is dynamic

    registry.clear()
    assert registry.all_extras() == ()
    assert registry.get_view(spec.view_id) is None


def test_load_extras_isolates_failing_plugins(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    loaded_spec = _make_extra(view_id="extra:ok", command="okres", aliases=())

    class _FakeEP:
        def __init__(self, name: str, fn) -> None:
            self.name = name
            self._fn = fn

        def load(self):
            return self._fn

    def _broken(_reg: ExtraRegistry) -> None:
        raise RuntimeError("boom")

    def _good(reg: ExtraRegistry) -> None:
        reg.register(loaded_spec)

    def _fake_entry_points(*, group: str):
        assert group == ENTRY_POINT_GROUP
        return [_FakeEP("broken", _broken), _FakeEP("good", _good)]

    reset_registry(disable_discovery=False)
    monkeypatch.setattr("kuno.ext.entry_points", _fake_entry_points)
    with caplog.at_level(logging.WARNING):
        load_extras(force=True)

    assert "broken" in caplog.text
    assert get_registry().get_view("extra:ok") is loaded_spec


def test_load_extras_rolls_back_partial_registration_on_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def _noop(_ctx: ActionContext) -> str | None:
        return None

    partial_spec = _make_extra(
        view_id="extra:partial",
        command="partial",
        aliases=("prt",),
        actions=(ResourceAction(key="X", label="Partial", handler=_noop, command="partial-act"),),
    )
    healthy_spec = _make_extra(view_id="extra:healthy", command="healthy", aliases=())

    class _FakeEP:
        def __init__(self, name: str, fn) -> None:
            self.name = name
            self._fn = fn

        def load(self):
            return self._fn

    def _half_broken(reg: ExtraRegistry) -> None:
        reg.register(partial_spec)
        raise RuntimeError("boom after register")

    def _healthy(reg: ExtraRegistry) -> None:
        reg.register(healthy_spec)

    def _fake_entry_points(*, group: str):
        assert group == ENTRY_POINT_GROUP
        return [_FakeEP("half-broken", _half_broken), _FakeEP("healthy", _healthy)]

    reset_registry(disable_discovery=False)
    monkeypatch.setattr("kuno.ext.entry_points", _fake_entry_points)
    with caplog.at_level(logging.WARNING):
        load_extras(force=True)

    registry = get_registry()
    assert "half-broken" in caplog.text
    assert registry.get_view("extra:partial") is None
    assert registry.action_for_command("partial-act") is None
    assert registry.all_extras() == (healthy_spec,)
    # Confirm view commands and aliases from the failed plugin were rolled back.
    registry.register(partial_spec)
    assert registry.get_view("extra:partial") is partial_spec


def test_build_generic_crd_spec_filters_columns_caps_and_handles_cluster_scope() -> None:
    many_cols: list[dict[str, object]] = [
        {"name": f"Col{i}", "type": "string", "jsonPath": f".status.c{i}"} for i in range(10)
    ]
    many_cols.append({"name": "Hidden", "type": "string", "jsonPath": ".status.h", "priority": 1})
    many_cols.append({"name": "Age", "type": "date", "jsonPath": ".metadata.creationTimestamp"})

    spec = build_generic_crd_spec(_sample_crd(scope="Cluster", columns=many_cols))
    assert spec is not None
    assert spec.api_spec.namespaced is False
    assert "events" not in spec.capabilities
    assert [col.title for col in spec.columns] == [f"Col{i}" for i in range(6)] + ["Age"]

    raw_obj: dict[str, object] = {
        "metadata": {"name": "w-1", "creationTimestamp": "2026-12-20T11:00:00Z"},
        "status": {"c0": "ok", "conditions": [{"type": "Ready", "status": "True"}]},
    }
    row = spec.parse_row(raw_obj, _NOW)
    assert isinstance(row, CustomRow)
    assert row.cells["col0"] == "ok"
    assert row.cells["col1"] == "-"
    assert row.cells["age"] == "1h"
    assert row.sort_values["age"] == 3600
    assert condition_field(raw_obj, "Ready") == "True"
    assert condition_field(raw_obj, "Missing") is None


async def test_app_crds_opens_generic_or_registered_extra(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = FakeKubeClient(
        json_routes={
            "/api/v1/namespaces/payments/pods": {"items": [raw_pod("api-0")]},
            "/api/v1/namespaces": {"items": []},
            _CRDS_PATH: {
                "items": [
                    _sample_crd(name="widgets.example.io", plural="widgets", kind="Widget"),
                    _sample_crd(name="gadgets.example.io", plural="gadgets", kind="Gadget"),
                ]
            },
            "/apis/example.io/v1/namespaces/payments/widgets": {
                "items": [
                    {
                        "metadata": {"name": "w-one", "namespace": "payments"},
                        "status": {"phase": "Ready"},
                    }
                ]
            },
            "/apis/example.io/v1/namespaces/payments/gadgets": {
                "items": [
                    {
                        "metadata": {
                            "name": "g-one",
                            "namespace": "payments",
                            "creationTimestamp": "2026-12-20T11:00:00Z",
                        },
                        "spec": {"replicas": 2},
                        "status": {"phase": "Pending"},
                    }
                ]
            },
        }
    )
    extra = _make_extra()
    get_registry().register(extra)
    app = _install_fake_app(monkeypatch, tmp_path, client)

    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)
        explorer = app.screen
        explorer.execute_command(":crds")
        await pilot.pause()
        assert explorer.current_view is ExplorerView.CRDS
        assert isinstance(explorer._highlighted_row(), CrdRow)

        # First row is widgets -> prefers registered extra view.
        table = explorer.query_one("#pod-table", ExplorerTable)
        table.action_select_cursor()
        await pilot.pause()
        assert explorer.current_view == extra.view_id
        assert explorer._rows[0].name == "w-one"

        # Go back and open gadgets -> builds and registers dynamic generic CRD view.
        explorer.action_go_back()
        await pilot.pause()
        table.move_cursor(row=1, animate=False)
        table.action_select_cursor()
        await pilot.pause()
        assert explorer.current_view == "crd:example.io/gadgets"
        assert explorer._rows[0].name == "g-one"
        assert get_registry().all_extras() == (extra,)


async def test_app_extra_commands_actions_confirm_drilldown_logs_and_404(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []

    async def _run_now(ctx: ActionContext) -> str:
        events.append(f"run:{ctx.name}")
        return f"Ran on {ctx.name}"

    async def _run_confirm(ctx: ActionContext) -> str:
        events.append(f"confirm:{ctx.name}")
        return f"Confirmed {ctx.name}"

    async def _on_select(ctx: ActionContext) -> str | None:
        if ctx.name == "wf-1":
            ctx.open_logs(
                WorkloadSource(
                    workload_kind="workflow",
                    name=ctx.name,
                    pod_names=("api-0",),
                    namespace=ctx.namespace,
                )
            )
            return None
        ctx.navigate(ExplorerView.PODS, select_name="solo-0")
        return None

    extra = _make_extra(
        actions=(
            ResourceAction(key="R", label="Run now", handler=_run_now, command="run-widget"),
            ResourceAction(
                key="D",
                label="Danger",
                handler=_run_confirm,
                command="danger-widget",
                confirm_title="Confirm danger",
                confirm_message="Proceed?",
            ),
        ),
        on_select=_on_select,
    )
    missing = _make_extra(
        view_id="extra:missing",
        api_prefix="/apis/missing.io/v1",
        plural="missings",
        k8s_kind="Missing",
        command="missings",
        aliases=(),
    )
    get_registry().register(extra)
    get_registry().register(missing)

    assert parse_command(":wg") == SwitchViewCmd(extra.view_id)
    assert parse_command(":run-widget") == ExtraActionCmd("run-widget")
    assert ":widgets" in suggest_commands(":wid", contexts=[], namespaces=[], themes=[])
    assert any(name == ":widgets" for name, _ in active_command_descriptions())

    client = FakeKubeClient(
        json_routes={
            "/api/v1/namespaces/payments/pods": {"items": [raw_pod("api-0"), raw_pod("solo-0")]},
            "/api/v1/namespaces": {"items": []},
            "/apis/example.io/v1/namespaces/payments/widgets": {
                "items": [
                    {
                        "metadata": {"name": "wf-1", "namespace": "payments"},
                        "status": {"phase": "Ready"},
                    },
                    {
                        "metadata": {"name": "wf-2", "namespace": "payments"},
                        "status": {"phase": "Failed"},
                    },
                ]
            },
            "/apis/missing.io/v1/namespaces/payments/missings": KubeApiError(
                "not found", status=404, reason="NotFound"
            ),
        },
        text_routes={"/api/v1/namespaces/payments/pods/api-0/log": "workflow log line\n"},
    )
    app = _install_fake_app(monkeypatch, tmp_path, client)
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app,
        "notify",
        lambda message, *, severity="information", **_kw: notices.append((str(message), severity)),
    )

    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)
        explorer = app.screen
        explorer.execute_command(":widgets")
        await pilot.pause()
        assert explorer.current_view == extra.view_id

        # Direct action via key 'R'.
        await pilot.press("R")
        await pilot.pause()
        assert events == ["run:wf-1"]

        # Confirmed action via :command.
        explorer.execute_command(":danger-widget")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmActionScreen)
        await pilot.press("y")
        await pilot.pause()
        assert events == ["run:wf-1", "confirm:wf-1"]

        # :help modal renders custom action hints and extra command.
        explorer.execute_command(":help")
        await pilot.pause()
        assert isinstance(app.screen, ShortcutScreen)
        view_text = str(app.screen.query_one("#shortcuts-view", Static).render())
        assert "Run now" in view_text
        await pilot.press("escape")
        await pilot.pause()

        # on_select opens LogsScreen with workload_kind='workflow'.
        table = explorer.query_one("#pod-table", ExplorerTable)
        table.action_select_cursor()
        await pilot.pause()
        assert isinstance(app.screen, LogsScreen)
        assert app.screen._target() == "workflow/wf-1"
        await pilot.press("escape")
        await pilot.pause()

        # on_select navigates to Pods and focuses select_name='solo-0'.
        table.move_cursor(row=1, animate=False)
        table.action_select_cursor()
        await pilot.pause()
        assert explorer.current_view is ExplorerView.PODS
        highlighted = explorer._highlighted_row()
        assert highlighted is not None
        assert highlighted.name == "solo-0"

        # 404 on extra view reports CRD not installed.
        explorer.execute_command(":missings")
        await pilot.pause()
        assert any("CRD not installed in this cluster" in msg for msg, _ in notices)


async def test_app_failed_reload_clears_pending_focus_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    missing = _make_extra(
        view_id="extra:missing",
        api_prefix="/apis/missing.io/v1",
        plural="missings",
        k8s_kind="Missing",
        command="missings",
        aliases=(),
    )
    get_registry().register(missing)
    client = FakeKubeClient(
        json_routes={
            "/api/v1/namespaces/payments/pods": {"items": [raw_pod("api-0"), raw_pod("solo-0")]},
            "/api/v1/namespaces": {"items": []},
            "/apis/missing.io/v1/namespaces/payments/missings": KubeApiError(
                "not found", status=404, reason="NotFound"
            ),
        }
    )
    app = _install_fake_app(monkeypatch, tmp_path, client)

    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ExplorerScreen)
        explorer = app.screen
        explorer._pending_focus_name = "solo-0"
        explorer._navigate(missing.view_id)
        await pilot.pause()
        assert explorer.current_view == missing.view_id
        assert explorer._pending_focus_name is None
