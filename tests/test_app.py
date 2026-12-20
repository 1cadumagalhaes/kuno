"""End-to-end tests for the Textual app: explorer, viewers, modals and logs."""

from __future__ import annotations

import asyncio
import gc
import warnings
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, NamedTuple, TypeAlias, cast

import pytest
from rich.text import Text
from tests.fakes import (
    FakeKubeClient,
    raw_deployment,
    raw_event,
    raw_namespace,
    raw_pod,
    raw_pvc,
    raw_statefulset,
)
from textual.content import Content
from textual.coordinate import Coordinate
from textual.events import MouseScrollUp
from textual.geometry import Offset
from textual.selection import Selection
from textual.style import Style as TextualStyle
from textual.widgets import DataTable, Input, Static

from kuno.app import KunoApp
from kuno.config import KunoConfig
from kuno.k8s.client import KubeApiError, WatchEvent
from kuno.logs import LogMode
from kuno.models import (
    ExplorerView,
    NamespaceRow,
    PodRow,
    PodSource,
    StartupConfig,
    WorkloadSource,
)
from kuno.system_theme import contrast_ratio
from kuno.ui.explorer import ExplorerScreen, ExplorerTable
from kuno.ui.log_view import LogView
from kuno.ui.logs_screen import LogsScreen
from kuno.ui.modals import ConfigScreen, ConfirmActionScreen, ShortcutScreen, SplashScreen
from kuno.ui.viewer import DescribeScreen, EventsScreen, ManifestScreen

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
    from pathlib import Path

    from textual.containers import VerticalScroll
    from textual.pilot import Pilot
    from textual.widgets import Select

_JsonRoute: TypeAlias = (
    "dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]]"
)
_TextRoute: TypeAlias = "str | Exception | Callable[[Mapping[str, str] | None], str]"
_StreamRoute: TypeAlias = "list[str] | Exception"

_PAYMENTS = "/api/v1/namespaces/payments"
_APPS = "/apis/apps/v1/namespaces/payments"
_SERVED_NAMESPACES = ("payments", "default")
_KNOWN_CONTEXTS = frozenset({"prod", "staging"})
_STRATEGIC_MERGE = "application/strategic-merge-patch+json"

PODS = f"{_PAYMENTS}/pods"
EVENTS = f"{_PAYMENTS}/events"
DEPLOYMENTS = f"{_APPS}/deployments"
NAMESPACES = "/api/v1/namespaces"
DESCRIBE_POD = f"{PODS}/api-0"


def _pod_path(name: str) -> str:
    """The path of one pod in the payments namespace."""
    return f"{PODS}/{name}"


def _log_path(name: str, namespace: str = "payments") -> str:
    """The log path of one pod."""
    return f"/api/v1/namespaces/{namespace}/pods/{name}/log"


def _name_of(raw: Mapping[str, object]) -> str:
    """The ``metadata.name`` of a raw fixture."""
    metadata = cast("Mapping[str, object]", raw["metadata"])
    return cast("str", metadata["name"])


def _items(items: Sequence[Mapping[str, object]], resource_version: str = "") -> dict[str, object]:
    """A Kubernetes list payload; it is watchable only with a resource version."""
    payload: dict[str, object] = {"items": [dict(item) for item in items]}
    if resource_version:
        payload["metadata"] = {"resourceVersion": resource_version}
    return payload


class _Notify(NamedTuple):
    """One captured notification."""

    message: str
    severity: str


class _Cluster:
    """Raw fixtures served by the fake API, plus every client the app opened."""

    def __init__(self) -> None:
        self.pods: list[dict[str, object]] = [
            raw_pod("api-0", containers=("app", "sidecar"), owners=(("ReplicaSet", "api-rs"),)),
            raw_pod("solo-0", containers=("solo",)),
            raw_pod("db-0", containers=("pg",), owners=(("StatefulSet", "db"),)),
            raw_pod("crash-0", ready=False, restarts=4, waiting_reason="CrashLoopBackOff"),
            raw_pod("failed-0", phase="Failed", ready=False),
        ]
        self.deployments: list[dict[str, object]] = [raw_deployment("api")]
        self.statefulsets: list[dict[str, object]] = [raw_statefulset("db")]
        self.pvcs: list[dict[str, object]] = [raw_pvc("data-0")]
        self.namespaces: list[dict[str, object]] = [
            raw_namespace("kube-system"),
            raw_namespace("payments"),
            raw_namespace("default"),
        ]
        self.events: list[dict[str, object]] = [
            raw_event("api-0.1"),
            raw_event("api-0.2", reason="Pulled", message="pulled image"),
        ]
        self.replicasets: dict[str, dict[str, object]] = {
            "api-rs": {
                "metadata": {
                    "name": "api-rs",
                    "ownerReferences": [{"kind": "Deployment", "name": "api", "controller": True}],
                }
            }
        }
        self.usage_pods: tuple[str, ...] = ("api-0",)
        self.log_pods: tuple[str, ...] = ("api-0", "solo-0")
        self.resource_version = ""
        self.watch: list[WatchEvent] = []
        self.log_lines: list[str] = []
        self.stream_lines: list[str] = []
        self.pods_error: Exception | None = None
        self.clients: list[FakeKubeClient] = []

    @property
    def client(self) -> FakeKubeClient:
        """The client the app opened last."""
        return self.clients[-1]

    def build(
        self, context: str, config_file: str | None = None, *, reusable: bool = False
    ) -> FakeKubeClient:
        """Stand in for ``KubeClient`` so no socket is ever opened."""
        routes: dict[str, _JsonRoute] = {NAMESPACES: _items(self.namespaces)}
        text_routes: dict[str, _TextRoute] = {}
        streams: dict[str, _StreamRoute] = {}
        for namespace in _SERVED_NAMESPACES:
            routes.update(self._namespace_routes(namespace))
            for name in self.log_pods:
                text_routes[_log_path(name, namespace)] = "\n".join(self.log_lines)
                streams[_log_path(name, namespace)] = list(self.stream_lines)
        if context not in _KNOWN_CONTEXTS:
            error = KubeApiError(f"Unknown context: {context}", status=400)
            routes = dict.fromkeys(routes, error)
        client = FakeKubeClient(
            context,
            config_file,
            reusable=reusable,
            json_routes=routes,
            text_routes=text_routes,
            log_streams=streams,
            watch_events={PODS: self.watch},
        )
        self.clients.append(client)
        return client

    def _namespace_routes(self, namespace: str) -> dict[str, _JsonRoute]:
        core = f"/api/v1/namespaces/{namespace}"
        apps = f"/apis/apps/v1/namespaces/{namespace}"
        pods, deployments = f"{core}/pods", f"{apps}/deployments"
        statefulsets = f"{apps}/statefulsets"
        routes: dict[str, _JsonRoute] = {
            pods: self.pods_error
            if self.pods_error is not None
            else _items(self.pods, self.resource_version),
            f"/apis/metrics.k8s.io/v1beta1/namespaces/{namespace}/pods": self._metrics(),
            f"{core}/events": _items(self.events),
            deployments: _items(self.deployments),
            statefulsets: _items(self.statefulsets),
            f"{core}/persistentvolumeclaims": _items(self.pvcs),
        }
        routes.update({f"{pods}/{_name_of(raw)}": raw for raw in self.pods})
        routes.update({f"{deployments}/{_name_of(raw)}": raw for raw in self.deployments})
        routes.update({f"{statefulsets}/{_name_of(raw)}": raw for raw in self.statefulsets})
        routes.update({f"{apps}/replicasets/{name}": raw for name, raw in self.replicasets.items()})
        return routes

    def _metrics(self) -> dict[str, object]:
        return _items(
            [
                {
                    "metadata": {"name": name},
                    "containers": [{"name": "app", "usage": {"cpu": "50m", "memory": "64Mi"}}],
                }
                for name in self.usage_pods
            ]
        )


class _Mounted(NamedTuple):
    """A running app plus everything a test needs to drive it."""

    app: KunoApp
    pilot: Pilot[None]
    cluster: _Cluster
    notifications: list[_Notify]

    @property
    def explorer(self) -> ExplorerScreen:
        """The explorer screen, which stays mounted under every viewer."""
        for screen in reversed(self.app.screen_stack):
            if isinstance(screen, ExplorerScreen):
                return screen
        raise AssertionError("the explorer screen is not mounted")

    @property
    def table(self) -> ExplorerTable:
        """The explorer's table."""
        return self.explorer.query_one("#pod-table", ExplorerTable)

    def names(self) -> list[str]:
        """The name cell of every table row, in display order."""
        table = self.table
        return [_cell_text(table.get_cell_at(Coordinate(row, 0))) for row in range(table.row_count)]

    def cell(self, row: int, column: int = 0) -> str | Text:
        """One raw cell of the explorer table."""
        return self.table.get_cell_at(Coordinate(row, column))

    def select_row(self, row: int) -> None:
        """Put the table cursor on ``row`` without spending a key press."""
        self.table.move_cursor(row=row, animate=False)


def _cell_text(value: str | Text) -> str:
    """The plain text of a table cell."""
    return value.plain if isinstance(value, Text) else value


def _content(widget: Static) -> str:
    """The text a ``Static`` currently shows."""
    return str(widget.render())


def _gets(cluster: _Cluster, path: str) -> int:
    """How many JSON GETs hit ``path`` on the last opened client."""
    return sum(
        1 for method, called, _ in cluster.client.calls if method == "GET_JSON" and called == path
    )


def _params(cluster: _Cluster, path: str) -> list[Mapping[str, str] | None]:
    """The query parameters of every JSON GET on ``path``."""
    return [params for _, called, params in cluster.client.calls if called == path]


@asynccontextmanager
async def _mount_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cluster: _Cluster | None = None,
    *,
    config: KunoConfig | None = None,
    show_splash: bool = False,
) -> AsyncGenerator[_Mounted]:
    """Mount the app against a fake API, capturing every notification it shows."""
    fake = _Cluster() if cluster is None else cluster
    monkeypatch.setattr("kuno.app.KubeClient", fake.build)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments"),
        KunoConfig(path=tmp_path / "config.toml") if config is None else config,
        show_splash=show_splash,
    )
    notifications: list[_Notify] = []

    def record(
        message: object,
        *,
        severity: str = "information",
        title: str = "",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        notifications.append(_Notify(str(message), severity))

    monkeypatch.setattr(app, "notify", record)
    async with app.run_test() as pilot:
        await pilot.pause(0)
        yield _Mounted(app, pilot, fake, notifications)


async def _settle(turns: int = 8) -> None:
    """Let the queued workers and messages run; a turn is a loop iteration."""
    for _ in range(turns):
        await asyncio.sleep(0)


async def test_command_bar_opens_and_escape_closes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("colon")
        assert m.explorer.command_bar_visible
        assert m.explorer.query_one("#command-area").display is True
        assert m.explorer.query_one("#command-input", Input).has_focus
        await m.pilot.press("escape")
        assert not m.explorer.command_bar_visible
        assert m.explorer.query_one("#command-area").display is False
        assert m.table.has_focus


async def test_command_tab_completes_and_keeps_focus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        field = m.explorer.query_one("#command-input", Input)
        await m.pilot.press("colon", *"th", "tab")
        assert field.value == "theme"
        assert field.cursor_position == len("theme")
        assert field.has_focus
        # A colon the user typed survives completion ...
        await m.pilot.press("escape", "colon")
        field.value = ":ctx pr"
        await m.pilot.pause(0)
        await m.pilot.press("tab")
        assert field.value == ":ctx prod"
        assert field.has_focus
        # ... and an unmatched prefix never moves focus away.
        await m.pilot.press("escape", "colon")
        field.value = "zzz"
        await m.pilot.pause(0)
        assert m.explorer.command_suggestions == []
        await m.pilot.press("tab")
        assert field.value == "zzz"
        assert field.has_focus


async def test_unknown_command_reports_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("colon", "c", "enter")
        assert m.notifications[-1] == _Notify("Unknown command: c", "error")
        assert m.explorer.current_view is ExplorerView.PODS
        assert m.explorer.command_bar_visible


async def test_down_then_enter_runs_the_suggestion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("colon")
        m.explorer.query_one("#command-input", Input).value = "deploy"
        await m.pilot.pause(0)
        assert m.explorer.command_suggestions == ["deploy", "deployments"]
        await m.pilot.press("down", "enter")
        await _settle()
        assert m.explorer.current_view is ExplorerView.DEPLOYMENTS
        assert not m.explorer.command_bar_visible
        assert m.explorer.query_one("#command-input", Input).value == ""


@pytest.mark.parametrize("raw", [":q", ":quit"])
async def test_quit_command_exits_through_action_quit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str
) -> None:
    calls: list[str] = []
    original = KunoApp.action_quit

    async def spy(self: KunoApp) -> None:
        calls.append("action_quit")
        await original(self)

    monkeypatch.setattr(KunoApp, "action_quit", spy)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with _mount_app(monkeypatch, tmp_path) as m:
            await m.pilot.press("colon", *raw.lstrip(":"), "enter")
            await _settle()
            assert calls == ["action_quit"]
            assert not m.app.is_running
        gc.collect()
    assert [str(w.message) for w in caught if "never awaited" in str(w.message)] == []


async def test_help_command_lists_the_quit_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("colon", *"help", "enter")
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, ShortcutScreen)
        listed = _content(screen.query_one("#shortcuts-commands", Static))
        assert ":quit Quit kuno" in listed


async def test_tab_never_focuses_the_info_panel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        m.explorer.action_toggle_info()
        await _settle()
        panel = cast("VerticalScroll", m.explorer.query_one("#info-panel"))
        assert panel.display is True
        assert panel.can_focus is False
        assert panel not in m.explorer.focus_chain
        await m.pilot.press("tab", "tab", "tab", "tab")
        assert m.app.focused is not panel
        assert m.table.has_focus


async def test_viewers_own_their_bindings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("y")
        await _settle()
        assert isinstance(m.app.screen, ManifestScreen)
        listed = _gets(m.cluster, PODS)
        await m.pilot.press("r", "N", "ctrl+d")
        await _settle()
        assert _gets(m.cluster, PODS) == listed
        assert m.explorer.current_view is ExplorerView.PODS
        m.app.pop_screen()
        await _settle()
        await m.pilot.press("l")
        await _settle()
        assert isinstance(m.app.screen, LogsScreen)
        log_gets = sum(1 for method, *_ in m.cluster.client.calls if method == "GET_TEXT")
        await m.pilot.press("r", "N", "ctrl+d")
        await _settle()
        assert (
            sum(1 for method, *_ in m.cluster.client.calls if method == "GET_TEXT") == log_gets + 1
        )
        assert _gets(m.cluster, PODS) == listed
        assert m.cluster.client.deletes == []
        assert m.explorer.current_view is ExplorerView.PODS


async def test_hidden_namespaces_stay_out_of_the_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = KunoConfig(path=tmp_path / "config.toml", hidden_namespaces=("kube-*", "pay*"))
    async with _mount_app(monkeypatch, tmp_path, config=config) as m:
        m.explorer.execute_command(":namespaces")
        await _settle()
        assert m.explorer.current_view is ExplorerView.NAMESPACES
        # The glob matches the current namespace, which is never dropped from the list.
        assert [name.removesuffix(" (hidden)") for name in m.names()] == ["payments", "default"]
        current = m.explorer._rows_by_key["payments"]
        assert isinstance(current, NamespaceRow)
        assert current.current is True
        await m.pilot.press("h")
        await _settle()
        assert m.explorer.show_hidden_namespaces is True
        assert m.names() == ["kube-system (hidden)", "payments (hidden)", "default"]
        assert m.notifications[-1] == _Notify("Hidden namespaces shown", "information")
        cell = m.cell(0)
        assert isinstance(cell, Text)
        assert cell.style == "dim"


async def test_per_context_override_unhides_namespaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = KunoConfig(
        path=tmp_path / "config.toml",
        hidden_namespaces=("kube-*",),
        hidden_namespaces_by_context={"prod": ()},
    )
    async with _mount_app(monkeypatch, tmp_path, config=config) as m:
        m.explorer.execute_command(":namespaces")
        await _settle()
        assert m.names() == ["kube-system", "payments", "default"]


async def test_navigation_flow_through_containers_and_logs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("enter")
        await _settle()
        assert m.explorer.current_view is ExplorerView.CONTAINERS
        assert m.explorer.container_pod_name == "api-0"
        assert m.names() == ["app", "sidecar"]
        assert m.explorer.query_one("#pod-panel").border_title == "Containers (api-0)"
        await m.pilot.press("enter")
        await _settle()
        container_logs = m.app.screen
        assert isinstance(container_logs, LogsScreen)
        assert container_logs.logs_source == PodSource(
            pod_name="api-0", container_name="app", all_containers=("app", "sidecar")
        )
        await m.pilot.press("backspace")
        await _settle()
        assert isinstance(m.app.screen, ExplorerScreen)
        assert m.explorer.current_view is ExplorerView.CONTAINERS
        await m.pilot.press("backspace")
        await _settle()
        assert m.explorer.current_view is ExplorerView.PODS
        assert m.explorer._history == []
        assert m.names()[0] == "api-0"
        m.select_row(1)
        await m.pilot.press("enter")
        await _settle()
        single_logs = m.app.screen
        assert isinstance(single_logs, LogsScreen)
        assert single_logs.logs_source == PodSource(
            pod_name="solo-0", container_name="solo", all_containers=("solo",)
        )
        m.app.pop_screen()
        await _settle()
        m.explorer.execute_command(":back")
        assert m.notifications[-1] == _Notify("Already at the first view", "warning")


async def test_ctrl_l_resolves_the_pod_workload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        for row, name, target in ((0, "api", "deployment/api"), (2, "db", "statefulset/db")):
            m.select_row(row)
            await m.pilot.press("ctrl+l")
            await _settle()
            screen = m.app.screen
            assert isinstance(screen, LogsScreen)
            assert isinstance(screen.logs_source, WorkloadSource)
            assert screen.logs_source.name == name
            view = screen.query_one("#logs-output", LogView)
            assert view.border_title == f"Logs — {target}"
            m.app.pop_screen()
            await _settle()
        assert any(params and "labelSelector" in params for params in _params(m.cluster, PODS))


async def test_ns_command_and_context_switching(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        m.explorer.execute_command(":ns")
        await _settle()
        assert m.explorer.current_view is ExplorerView.NAMESPACES
        assert m.explorer.query_one("#pod-panel").border_title == "Namespaces"
        m.app.available_namespaces = ["stale"]
        await m.pilot.press("C")
        await _settle()
        assert m.explorer.current_view is ExplorerView.CONTEXTS
        assert m.names() == ["prod", "staging"]
        m.select_row(1)
        await m.pilot.press("enter")
        await _settle()
        assert m.explorer.current_view is ExplorerView.PODS
        assert m.app.resolved_startup_config == StartupConfig(
            context="staging", namespace="default"
        )
        assert m.app.state.namespace_for("staging") is None
        assert "stale" not in m.app.available_namespaces
        m.explorer.execute_command(":ctx nonexistent")
        await _settle()
        assert m.notifications[-1] == _Notify("pods: Unknown context: nonexistent", "error")
        assert m.explorer.current_view is ExplorerView.PODS


async def test_confirm_dialogs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        for key in ("escape", "n"):
            await m.pilot.press("ctrl+d", key)
            await _settle()
            assert not isinstance(m.app.screen, ConfirmActionScreen)
            assert m.cluster.client.deletes == []
            assert _gets(m.cluster, PODS) == 1
        await m.pilot.press("ctrl+d")
        await _settle()
        assert isinstance(m.app.screen, ConfirmActionScreen)
        await m.pilot.press("y")
        await _settle()
        assert m.cluster.client.deletes == [_pod_path("api-0")]
        assert m.notifications[-1] == _Notify("Deleted pod/api-0", "information")
        assert _gets(m.cluster, PODS) == 2


async def test_confirm_yes_restarts_the_deployment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        m.explorer.execute_command(":deployments")
        await _settle()
        await m.pilot.press("ctrl+r")
        await _settle()
        assert isinstance(m.app.screen, ConfirmActionScreen)
        await m.pilot.press("y")
        await _settle()
        assert len(m.cluster.client.patches) == 1
        path, body, content_type = m.cluster.client.patches[0]
        assert path == f"{DEPLOYMENTS}/api"
        assert content_type == _STRATEGIC_MERGE
        assert "spec" in body
        assert m.notifications[-1] == _Notify("Restarted deployment/api", "information")


async def test_clear_failed_deletes_the_failed_pods(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("ctrl+x")
        await _settle()
        assert isinstance(m.app.screen, ConfirmActionScreen)
        await m.pilot.press("y")
        await _settle()
        assert m.cluster.client.deletes == [_pod_path("failed-0")]
        assert m.notifications[-1] == _Notify("Deleted 1 failed pods", "information")


async def test_theme_commands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        m.explorer.execute_command(":theme nord")
        await _settle()
        assert m.app.theme == "nord"
        assert m.app.kuno_config.theme == "nord"
        assert 'theme = "nord"' in m.app.kuno_config.path.read_text(encoding="utf-8")
        m.explorer.execute_command(":theme nonexistent")
        await _settle()
        assert m.app.theme == "nord"
        assert m.notifications[-1] == _Notify("Unknown theme: nonexistent", "error")
        m.explorer.execute_command(":theme")
        await _settle()
        assert m.app.theme == "system"
        assert m.app.kuno_config.theme == "system"


async def test_config_screen_previews_saves_and_restores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    writes: list[KunoConfig] = []
    monkeypatch.setattr("kuno.app.save_config", writes.append)
    async with _mount_app(monkeypatch, tmp_path) as m:
        for key in ("escape", "s", "ctrl+s"):
            m.explorer.execute_command(":config")
            await _settle()
            screen = m.app.screen
            assert isinstance(screen, ConfigScreen)
            cast("Select[str]", screen.query_one("#config-theme")).value = "nord"
            await m.pilot.pause(0)
            await _settle()
            assert m.app.theme == "nord"
            await m.pilot.press(key)
            await _settle()
            assert not isinstance(m.app.screen, ConfigScreen)
            if key == "escape":
                assert m.app.theme == "system"
                assert writes == []
                continue
            assert writes
            assert writes[-1].theme == "nord"
        assert len(writes) == 2


async def test_splash_dismisses_when_ready_before_mount(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        splash = SplashScreen("LOGO")
        splash.mark_ready()
        m.app.push_screen(splash)
        await _settle()
        assert splash not in m.app.screen_stack


async def test_splash_dismisses_when_the_first_listing_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    cluster.pods_error = KubeApiError("cluster unreachable", status=500)
    async with _mount_app(monkeypatch, tmp_path, cluster, show_splash=True) as m:
        await _settle()
        assert not any(isinstance(screen, SplashScreen) for screen in m.app.screen_stack)
        assert m.notifications[-1] == _Notify("pods: cluster unreachable", "error")


async def test_describe_output_is_searchable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("d")
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, DescribeScreen)
        assert _gets(m.cluster, DESCRIBE_POD) == 0
        assert _params(m.cluster, EVENTS) == [
            {"fieldSelector": "involvedObject.name=api-0,involvedObject.kind=Pod"}
        ]
        assert screen.query_one("#describe-events-panel").display is True
        assert "Scheduled" in _content(screen.query_one("#describe-events", Static))
        screen.query_one(".search-input", Input).value = "containers"
        await _settle()
        assert _content(screen.query_one(".match-status", Static)) == "1/1"


async def test_manifest_jump_key_and_theme_palette(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("y")
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, ManifestScreen)
        assert screen._theme == "ansi_dark"
        original = screen._syntax
        await m.pilot.press("bracketright")
        assert screen._key_cursor == 0
        assert screen._highlight == 0
        m.app.theme = "textual-light"
        await _settle()
        assert screen._theme == "ansi_light"
        assert screen._syntax is not original


async def test_events_follow_the_selected_object(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        await m.pilot.press("ctrl+e")
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, EventsScreen)
        table = cast("DataTable[str | Text]", screen.query_one("#events-table"))
        assert table.row_count == 2
        assert _params(m.cluster, EVENTS) == [
            {"fieldSelector": "involvedObject.name=api-0,involvedObject.kind=Pod"}
        ]
        detail = screen.query_one("#events-detail-content", Static)
        assert "Scheduled" in _content(detail)
        search = screen.query_one(".search-input", Input)
        search.value = "zzzz"
        await _settle()
        assert _content(detail) == "(no event selected)"
        search.value = ""
        await _settle()
        assert "Scheduled" in _content(detail)


async def test_events_for_a_pvc_use_the_real_kind(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        m.explorer.execute_command(":pvc")
        await _settle()
        assert m.explorer.current_view is ExplorerView.PVC
        await m.pilot.press("ctrl+e")
        await _settle()
        assert isinstance(m.app.screen, EventsScreen)
        assert _params(m.cluster, EVENTS) == [
            {
                "fieldSelector": (
                    "involvedObject.name=data-0,involvedObject.kind=PersistentVolumeClaim"
                )
            }
        ]


async def test_events_fall_back_to_the_namespace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        for command in (":contexts", ":namespaces"):
            m.explorer.execute_command(command)
            await _settle()
            await m.pilot.press("ctrl+e")
            await _settle()
            screen = m.app.screen
            assert isinstance(screen, EventsScreen)
            table = cast("DataTable[str | Text]", screen.query_one("#events-table"))
            assert table.border_title == "Events — namespace/payments"
            m.app.pop_screen()
            await _settle()
        assert _params(m.cluster, EVENTS) == [None, None]


async def test_logs_rendering_copy_selection_and_since(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    raw_line = '{"level":"info","msg":"hello"}'
    cluster.log_lines = ["alpha", "beta", raw_line]
    async with _mount_app(monkeypatch, tmp_path, cluster) as m:
        copied: list[str] = []
        monkeypatch.setattr(m.app, "copy_to_clipboard", copied.append)
        await m.pilot.press("l")
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, LogsScreen)
        view = screen.query_one("#logs-output", LogView)
        streamed = [params for _, params in m.cluster.client.stream_calls]
        assert streamed
        assert all(params is not None and params["tailLines"] == "0" for params in streamed)
        await m.pilot.press("m", "y", "ctrl+c")
        await _settle()
        assert screen.mode is LogMode.STRUCTURED
        assert m.app.kuno_config.log_mode is LogMode.STRUCTURED
        assert "STRUCTURED" in _content(screen.query_one("#status-line", Static))
        assert copied == ["INFO hello", raw_line]
        # Click the first visible line straight on its screen cell.
        top = view.scroll_offset.y
        await m.pilot.click(offset=(view.content_region.x + 1, view.content_region.y))
        await _settle()
        assert screen.selected_visible_index == top
        assert view.scroll_offset.y == top
        assert screen.follow_enabled is False
        await m.pilot.press("s")
        assert screen.query_one("#logs-since", Input).has_focus
        await m.pilot.press(*"bad", "enter")
        await _settle()
        store = view.store
        assert store.total_count == 1
        assert store.visible_item(0)[1].raw.startswith("error: Invalid since duration")
        # The client that served the screen is pooled, not closed on navigation.
        assert m.cluster.client.closed is False
    assert m.cluster.client.closed is True


async def test_watch_updates_rows_and_stops_on_view_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    cluster.resource_version = "9"
    cluster.watch = [
        WatchEvent("ADDED", raw_pod("new-0")),
        WatchEvent(
            "MODIFIED",
            raw_pod(
                "api-0",
                containers=("app", "sidecar"),
                owners=(("ReplicaSet", "api-rs"),),
                restarts=7,
            ),
        ),
        WatchEvent("DELETED", raw_pod("solo-0")),
    ]
    async with _mount_app(monkeypatch, tmp_path, cluster) as m:
        await _settle()
        updated = m.explorer._rows_by_key["api-0"]
        assert isinstance(updated, PodRow)
        assert updated.restarts == 7
        assert updated.cpu_use_m == 50
        assert updated.mem_use_b == 64 * 1024 * 1024
        assert "new-0" in m.explorer._rows_by_key
        assert "solo-0" not in m.explorer._rows_by_key
        m.explorer._flush_rows()
        assert "new-0" in m.names()
        assert "solo-0" not in m.names()
        assert m.explorer._poll_timer is not None
        watches = len(m.cluster.client.watch_calls)
        await m.pilot.press("C")
        await _settle()
        assert m.explorer.current_view is ExplorerView.CONTEXTS
        assert m.explorer._poll_timer is None
        assert len(m.cluster.client.watch_calls) == watches


async def test_watch_error_relists(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cluster = _Cluster()
    cluster.resource_version = "9"
    cluster.watch = [WatchEvent("ERROR", {})]
    async with _mount_app(monkeypatch, tmp_path, cluster) as m:
        await _settle(turns=16)
        # The first listing is re-run as soon as the watch reports the error.
        assert _gets(m.cluster, PODS) >= 2
        m.cluster.client.watch_events[PODS] = []
        await _settle()


async def test_failed_delete_and_clear_errors_preserve_clean_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    async with _mount_app(monkeypatch, tmp_path, cluster) as m:
        m.cluster.client.delete_errors[_pod_path("api-0")] = KubeApiError("Forbidden", status=403)
        await m.pilot.press("ctrl+d", "y")
        await _settle()
        assert "api-0" not in m.explorer._pending
        assert "api-0" in m.names()
        assert m.notifications[-1] == _Notify("Forbidden", "error")

        m.explorer.execute_command(":deployments")
        await _settle()
        m.cluster.client.json_routes[PODS] = KubeApiError("pods list denied", status=403)
        m.explorer.execute_command(":clear-failed")
        await _settle()
        assert m.notifications[-1] == _Notify("pods list denied", "error")


async def test_watch_flush_preserves_pod_container_details_in_info_panel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    async with _mount_app(monkeypatch, tmp_path, cluster) as m:
        m.explorer.action_toggle_info()
        await _settle()
        before = _content(m.explorer.query_one("#pod-info", Static))
        assert "containers" in before
        assert "sidecar" in before

        m.explorer._apply_watch(
            WatchEvent(
                "MODIFIED",
                raw_pod(
                    "api-0",
                    containers=("app", "sidecar"),
                    owners=(("ReplicaSet", "api-rs"),),
                    restarts=9,
                ),
            )
        )
        m.explorer._flush_rows()
        after = _content(m.explorer.query_one("#pod-info", Static))
        assert "containers" in after
        assert "sidecar" in after
        assert "restarts" in after
        assert "9" in after


async def test_logs_keyboard_navigation_and_wheel_pause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    cluster.log_lines = [f"line-{i:02d}-" + ("x" * 100) for i in range(40)]
    async with _mount_app(monkeypatch, tmp_path, cluster) as m:
        await m.pilot.press("l")
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, LogsScreen)
        view = screen.query_one("#logs-output", LogView)
        assert screen.follow_enabled is True
        assert view.selected_seq is None
        assert screen.selected_visible_index == 39
        await m.pilot.pause()
        assert view.max_scroll_y > 0
        assert view.scroll_offset.y == view.max_scroll_y

        await m.pilot.press("up")
        await _settle()
        assert screen.follow_enabled is False
        assert screen.selected_visible_index == 38
        assert view.selected_seq is not None
        assert "[RAW]" in _content(screen.query_one("#status-line", Static))
        row_38 = view.row_for_seq(view.selected_seq)
        assert row_38 is not None
        selected_strip = view.render_line(row_38 - view.scroll_offset.y)
        assert any(seg.style is not None and seg.style.reverse for seg in selected_strip)

        await m.pilot.press("down")
        assert screen.selected_visible_index == 39
        await m.pilot.press("home")
        assert screen.selected_visible_index == 0
        assert view.scroll_offset.y == 0

        await m.pilot.press("t")
        await m.pilot.pause()
        await _settle()
        assert screen.follow_enabled is False
        assert screen.selected_visible_index == 0
        assert view.selected_seq is not None
        assert view.scroll_offset.y == 0
        assert "TS|" in _content(screen.query_one("#status-line", Static))
        await m.pilot.press("t")
        await m.pilot.pause()
        await _settle()

        await m.pilot.press("pagedown")
        assert screen.selected_visible_index > 0
        await m.pilot.press("pageup")
        assert screen.selected_visible_index == 0

        await m.pilot.press("right", "l")
        await m.pilot.pause()
        assert view.scroll_offset.x > 0
        await m.pilot.press("left", "h")
        await m.pilot.pause()
        assert view.scroll_offset.x == 0

        await m.pilot.press("end")
        assert screen.selected_visible_index == 39

        await m.pilot.press("f")
        await m.pilot.pause()
        assert screen.follow_enabled is True
        assert view.selected_seq is None

        view.post_message(MouseScrollUp(view, 1, 1, 0, -1, 0, False, False, False))
        await m.pilot.pause()
        await _settle()
        assert screen.follow_enabled is False


async def test_log_view_selection_preserves_foreground_color(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    cluster.log_lines = ['{"level":"info","msg":"hello world"}']
    async with _mount_app(monkeypatch, tmp_path, cluster) as m:
        await m.pilot.press("l")
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, LogsScreen)
        view = screen.query_one("#logs-output", LogView)
        screen.selections = {view: Selection(Offset(0, 0), Offset(5, 0))}
        strip = view.render_line(0)
        selected_segs = [
            seg for seg in strip if seg.style is not None and seg.style.bgcolor is not None
        ]
        assert selected_segs
        for seg in selected_segs:
            assert seg.style is not None
            assert seg.style.color != seg.style.bgcolor

        screen._select(0)
        screen.selections = {view: Selection(Offset(0, 0), Offset(5, 0))}
        selected_strip = view.render_line(0)
        selected_segs_on_cursor = [
            seg for seg in selected_strip if seg.style is not None and seg.style.bgcolor is not None
        ]
        assert selected_segs_on_cursor
        for seg in selected_segs_on_cursor:
            assert seg.style is not None
            assert not seg.style.reverse
            assert seg.style.color != seg.style.bgcolor


def _breadcrumb_spans(widget: Static) -> list[tuple[tuple[int, int, int], tuple[int, int, int]]]:
    rendered = widget.render()
    assert isinstance(rendered, Content)
    return [
        (span.style.foreground.rgb, span.style.background.rgb)
        for span in rendered.spans
        if (
            isinstance(span.style, TextualStyle)
            and span.style.foreground is not None
            and span.style.background is not None
        )
    ]


async def test_breadcrumbs_contrast_and_theme_vars_across_screens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        bgs_by_theme: dict[str, list[tuple[int, int, int]]] = {}
        for theme_name in ("system", "nord", "catppuccin-latte", "textual-light"):
            m.app.theme = theme_name
            await m.pilot.pause()
            await _settle()
            spans = _breadcrumb_spans(m.explorer.query_one("#breadcrumb", Static))
            assert len(spans) == 3
            bgs_by_theme[theme_name] = [bg for _, bg in spans]
            for fg, bg in spans:
                assert bg not in {(128, 0, 0), (128, 0, 128)}
                assert contrast_ratio(fg, bg) >= 4.0
        assert bgs_by_theme["nord"] != bgs_by_theme["system"]

        m.app.theme = "nord"
        await m.pilot.pause()
        await _settle()
        for opener, expected_pills in (("d", 2), ("y", 2), ("ctrl+e", 2), ("l", 2)):
            await m.pilot.press(opener)
            await m.pilot.pause()
            await _settle()
            spans = _breadcrumb_spans(m.app.screen.query_one("#breadcrumb", Static))
            assert len(spans) == expected_pills
            for fg, bg in spans:
                assert bg not in {(128, 0, 0), (128, 0, 128)}
                assert contrast_ratio(fg, bg) >= 4.0
            m.app.pop_screen()
            await _settle()

        m.explorer.execute_command(":config")
        await m.pilot.pause()
        await _settle()
        assert isinstance(m.app.screen, ConfigScreen)
        cfg_spans = _breadcrumb_spans(m.app.screen.query_one("#breadcrumb", Static))
        assert len(cfg_spans) == 1
        assert cfg_spans[0][1] not in {(128, 0, 0), (128, 0, 128)}
        assert contrast_ratio(*cfg_spans[0]) >= 4.0
        await m.pilot.press("escape")
        await _settle()


async def test_explorer_caches_raw_yaml_describe_containers_and_swr_tabs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount_app(monkeypatch, tmp_path) as m:
        assert _gets(m.cluster, PODS) == 1
        m.explorer.action_toggle_info()
        await m.pilot.press("j")
        await m.pilot.pause()
        await _settle()
        assert "solo" in _content(m.explorer.query_one("#pod-info", Static))
        assert _gets(m.cluster, _pod_path("solo-0")) == 0

        await m.pilot.press("y")
        await _settle()
        assert isinstance(m.app.screen, ManifestScreen)
        assert _gets(m.cluster, _pod_path("solo-0")) == 0
        await m.pilot.press("r")
        await _settle()
        assert _gets(m.cluster, _pod_path("solo-0")) == 1
        await m.pilot.press("escape")
        await _settle()

        m.select_row(0)
        await m.pilot.press("enter")
        await _settle()
        assert m.explorer.current_view is ExplorerView.CONTAINERS
        assert m.names() == ["app", "sidecar"]
        await m.pilot.press("backspace")
        assert m.explorer.current_view is ExplorerView.PODS
        assert m.names()[:2] == ["api-0", "solo-0"]
        await _settle()

        m.explorer.execute_command(":deployments")
        await _settle()
        assert m.names() == ["api"]
        m.explorer.execute_command(":pods")
        assert m.explorer.current_view is ExplorerView.PODS
        assert m.names()[:2] == ["api-0", "solo-0"]
        await _settle()


async def test_system_theme_renders_dim_colored_structured_logs_and_completed_pods(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cluster = _Cluster()
    cluster.pods.append(raw_pod("done-0", phase="Succeeded", ready=False))
    cluster.log_lines = [
        (
            '{"timestamp":"2026-12-14T06:43:30.963000+00:00","level":"INFO",'
            '"logger":"app.services.campaigns.orchestrator","message":"campaign_selected"}'
        ),
        (
            '{"timestamp":"2026-12-14T06:43:31.245736+00:00","level":"ERROR",'
            '"logger":"app.dependencies","message":"Failed to decode token"}'
        ),
    ]
    config = KunoConfig(path=tmp_path / "config.toml", log_mode=LogMode.STRUCTURED)
    async with _mount_app(monkeypatch, tmp_path, cluster, config=config) as m:
        await m.pilot.pause()
        await _settle()
        assert "done-0" in m.names()
        assert "done-0" in m.app.export_screenshot()

        await m.pilot.press("j", "l")
        await m.pilot.pause()
        await _settle()
        screen = m.app.screen
        assert isinstance(screen, LogsScreen)
        view = screen.query_one("#logs-output", LogView)

        await m.pilot.press("slash")
        await m.pilot.pause()
        await _settle()
        assert screen.query_one("#logs-filter", Input).has_focus

        screen._select(0)
        screen.selections = {view: Selection(Offset(0, 1), Offset(20, 1))}
        await m.pilot.pause()
        screenshot = m.app.export_screenshot()
        assert "orchestrator" in screenshot
        assert "campaign_select" in view.render_line(0).text
        assert "Pods" not in screenshot

        await m.pilot.press("escape", "escape")
        await m.pilot.pause()
        await _settle()
        await m.pilot.press("ctrl+d")
        await m.pilot.pause()
        await _settle()
        modal_shot = m.app.export_screenshot()
        assert "Delete" in modal_shot
        assert "Pods" in modal_shot
        await m.pilot.press("escape")
