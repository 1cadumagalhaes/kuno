"""Headless integration tests for Wave 3B wiring: --view, aliases, favorites, metrics."""

from __future__ import annotations

import asyncio
import tomllib
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, cast

import pytest
from tests.fakes import FakeKubeClient, raw_namespace, raw_pod
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static

from kuno.app import KunoApp
from kuno.config import KunoConfig
from kuno.k8s.client import WatchEvent
from kuno.models import ClusterOverview, ExplorerView, NodeRow, PodRow, StartupConfig
from kuno.ui import explorer as explorer_module
from kuno.ui.explorer import ExplorerScreen, ExplorerTable
from kuno.ui.modals import ShortcutScreen
from kuno.ui.overview_screen import OverviewScreen
from kuno.ui.registry import VIEW_SPECS, view_spec
from kuno.ui.viewer import EventsScreen

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Mapping
    from pathlib import Path
    from typing import TypeAlias

    from textual.pilot import Pilot

    from kuno.k8s.resources import KubeTransport
    from kuno.models import ResourceRow

_JsonRoute: TypeAlias = (
    "dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]]"
)

_CREATED = "2026-01-01T00:00:00Z"
_PODS = "/api/v1/namespaces/payments/pods"
_POD_METRICS = "/apis/metrics.k8s.io/v1beta1/namespaces/payments/pods"
_NODES = "/api/v1/nodes"
_NODE_METRICS = "/apis/metrics.k8s.io/v1beta1/nodes"
_NAMESPACES = "/api/v1/namespaces"
_EVENTS = "/api/v1/namespaces/payments/events"

_KUBECONFIG = """apiVersion: v1
kind: Config
current-context: alpha-ctx
clusters:
  - name: alpha-cluster
    cluster:
      server: https://alpha.example:6443
  - name: zeta-cluster
    cluster:
      server: https://zeta.example:6443
contexts:
  - name: alpha-ctx
    context:
      cluster: alpha-cluster
      user: alpha-user
      namespace: payments
  - name: zeta-ctx
    context:
      cluster: zeta-cluster
      user: zeta-user
      namespace: default
users:
  - name: alpha-user
    user:
      token: tok-alpha
  - name: zeta-user
    user:
      token: tok-zeta
"""


def _cell_text(value: object) -> str:
    plain = getattr(value, "plain", None)
    return plain if isinstance(plain, str) else str(value)


def _cell_style(value: object) -> str:
    style = getattr(value, "style", None)
    return style if isinstance(style, str) else ""


def _static_text(widget: Static) -> str:
    return str(widget.render())


def _list(*items: dict[str, object]) -> dict[str, object]:
    return {"items": list(items)}


def _event(
    name: str,
    *,
    event_type: str = "Normal",
    reason: str = "Scheduled",
    message: str = "ok",
    created: str = _CREATED,
    kind: str = "Pod",
    obj_name: str = "api-0",
) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": {"name": name, "namespace": "payments", "creationTimestamp": created},
        "type": event_type,
        "reason": reason,
        "message": message,
        "count": 1,
        "involvedObject": {"kind": kind, "name": obj_name},
    }


def _pod(
    name: str,
    *,
    namespace: str = "payments",
    cpu_req: str | None = "100m",
    mem_req: str | None = "128Mi",
    cpu_lim: str | None = None,
    mem_lim: str | None = None,
) -> dict[str, object]:
    pod = raw_pod(name, cpu_req=cpu_req, mem_req=mem_req, cpu_lim=cpu_lim, mem_lim=mem_lim)
    metadata = cast("dict[str, object]", pod["metadata"])
    metadata["namespace"] = namespace
    return pod


def _node(name: str) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name, "creationTimestamp": _CREATED},
        "spec": {"unschedulable": False},
        "status": {
            "conditions": [{"type": "Ready", "status": "True"}],
            "capacity": {"cpu": "8", "memory": "16Gi"},
            "allocatable": {"cpu": "4", "memory": "8Gi"},
            "nodeInfo": {
                "kubeletVersion": "v1.30.1",
                "osImage": "Ubuntu 24.04",
                "containerRuntimeVersion": "containerd://1.7.20",
            },
        },
    }


def _pod_metric(name: str, cpu: str, memory: str) -> dict[str, object]:
    return {
        "metadata": {"name": name, "namespace": "payments"},
        "containers": [{"name": "app", "usage": {"cpu": cpu, "memory": memory}}],
    }


def _node_metric(name: str, cpu: str, memory: str) -> dict[str, object]:
    return {"metadata": {"name": name}, "usage": {"cpu": cpu, "memory": memory}}


def _base_routes() -> dict[str, _JsonRoute]:
    return {
        _PODS: _list(_pod("api-0", cpu_lim="1", mem_lim="1Gi")),
        _POD_METRICS: _list(_pod_metric("api-0", "900m", "950Mi")),
        _NODES: _list(_node("node-1"), _node("node-2")),
        _NODE_METRICS: _list(
            _node_metric("node-1", "500m", "2Gi"), _node_metric("node-2", "3800m", "7Gi")
        ),
        _NAMESPACES: _list(raw_namespace("alpha"), raw_namespace("beta")),
        _EVENTS: {
            **_list(_event("api-0.1", created=_CREATED)),
            "metadata": {"resourceVersion": "77"},
        },
    }


def _write_kubeconfig(tmp_path: Path) -> Path:
    path = tmp_path / "kubeconfig.yaml"
    path.write_text(_KUBECONFIG, encoding="utf-8")
    return path


def _sort_value(
    fn: Callable[[ResourceRow], int | str | tuple[int, int, int]], row: ResourceRow
) -> tuple[int, int, int]:
    """A tuple metric sort key, which every ``_metric_sort`` column produces."""
    value = fn(row)
    assert isinstance(value, tuple)
    return value


def _delay_gets(monkeypatch: pytest.MonkeyPatch, seconds: float = 0.01) -> None:
    """Emulate network latency so a pushed screen mounts before its data arrives."""
    original = FakeKubeClient.get_json

    async def delayed(
        self: FakeKubeClient, path: str, *, params: Mapping[str, str] | None = None
    ) -> dict[str, object]:
        await asyncio.sleep(seconds)
        return await original(self, path, params=params)

    monkeypatch.setattr(FakeKubeClient, "get_json", delayed)


class _Mounted:
    def __init__(
        self,
        app: KunoApp,
        pilot: Pilot[None],
        clients: list[FakeKubeClient],
        notifications: list[tuple[str, str]],
    ) -> None:
        self.app = app
        self.pilot = pilot
        self._clients = clients
        self.notifications = notifications

    @property
    def client(self) -> FakeKubeClient:
        assert self._clients
        return self._clients[0]

    @property
    def explorer(self) -> ExplorerScreen:
        for screen in reversed(self.app.screen_stack):
            if isinstance(screen, ExplorerScreen):
                return screen
        raise AssertionError("the explorer screen is not mounted")

    @property
    def table(self) -> ExplorerTable:
        return self.explorer.query_one("#pod-table", ExplorerTable)

    def names(self) -> list[str]:
        return [
            _cell_text(self.table.get_cell_at(Coordinate(row, 0)))
            for row in range(self.table.row_count)
        ]

    def select_name(self, name: str) -> None:
        for index, row in enumerate(self.explorer._ordered_rows()):
            if row.name == name:
                self.table.move_cursor(row=index, animate=False)
                return
        raise AssertionError(f"row {name!r} not visible in {self.names()}")

    def column(self, label: str) -> int:
        headers = [str(column.label) for column in self.table.ordered_columns]
        return headers.index(label)


async def _settle(turns: int = 8) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


@asynccontextmanager
async def _mount(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    routes: dict[str, _JsonRoute],
    *,
    startup_config: StartupConfig | None = None,
    kuno_config: KunoConfig | None = None,
    kubeconfig: Path | None = None,
) -> AsyncGenerator[_Mounted]:
    clients: list[FakeKubeClient] = []

    def _build_client(
        context: str, config_file: str | None = None, *, reusable: bool = False
    ) -> FakeKubeClient:
        client = FakeKubeClient(
            context=context, config_file=config_file, reusable=reusable, json_routes=routes
        )
        clients.append(client)
        return client

    monkeypatch.setattr("kuno.app.KubeClient", _build_client)
    cfg = (
        StartupConfig(
            context="alpha-ctx" if kubeconfig is not None else "prod",
            namespace="payments",
            kubeconfig=None if kubeconfig is None else str(kubeconfig),
        )
        if startup_config is None
        else startup_config
    )
    config = KunoConfig(path=tmp_path / "config.toml") if kuno_config is None else kuno_config
    app = KunoApp(cfg, config, show_splash=False)
    notifications: list[tuple[str, str]] = []

    def record(
        message: object,
        *,
        severity: str = "information",
        title: str = "",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        del title, timeout, markup
        notifications.append((str(message), severity))

    monkeypatch.setattr(app, "notify", record)
    async with app.run_test(size=(118, 36)) as pilot:
        await pilot.pause()
        await _settle()
        yield _Mounted(app, pilot, clients, notifications)


# --- 1. --view at startup ---------------------------------------------------------


@pytest.mark.parametrize("initial_view", ["nodes", "NODES"])
async def test_initial_view_opens_the_named_view(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, initial_view: str
) -> None:
    routes = _base_routes()
    startup = StartupConfig(context="prod", namespace="payments", initial_view=initial_view)
    async with _mount(monkeypatch, tmp_path, routes, startup_config=startup) as mounted:
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.NODES
        assert mounted.table.row_count == 2
        assert mounted.names() == ["node-1", "node-2"]


async def test_initial_view_accepts_a_custom_alias(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    config = KunoConfig(path=tmp_path / "config.toml", aliases={"cap": "nodes"})
    startup = StartupConfig(context="prod", namespace="payments", initial_view="cap")
    async with _mount(
        monkeypatch, tmp_path, routes, startup_config=startup, kuno_config=config
    ) as mounted:
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.NODES


async def test_initial_view_overview_pushes_the_overview_screen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    startup = StartupConfig(context="prod", namespace="payments", initial_view="overview")
    async with _mount(monkeypatch, tmp_path, routes, startup_config=startup) as mounted:
        await mounted.pilot.pause()
        await _settle()
        screen = mounted.app.screen
        assert isinstance(screen, OverviewScreen)
        # The explorer keeps Pods as its base view underneath the dashboard.
        assert mounted.explorer.current_view is ExplorerView.PODS
        assert "Ready: 2/2" in _static_text(screen.query_one("#overview-nodes", Static))


async def test_initial_view_unknown_warns_and_stays_on_pods(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    startup = StartupConfig(context="prod", namespace="payments", initial_view="nope")
    async with _mount(monkeypatch, tmp_path, routes, startup_config=startup) as mounted:
        await mounted.pilot.pause()
        await _settle()
        assert mounted.explorer.current_view is ExplorerView.PODS
        assert ("Unknown view: nope", "warning") in mounted.notifications
        assert mounted.app.screen is mounted.explorer


# --- 2. custom [aliases] ----------------------------------------------------------


async def test_custom_alias_runs_from_the_command_bar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    config = KunoConfig(path=tmp_path / "config.toml", aliases={"cap": "nodes"})
    async with _mount(monkeypatch, tmp_path, routes, kuno_config=config) as mounted:
        await mounted.pilot.press("colon", *"cap")
        await _settle()
        assert "cap" in mounted.explorer.command_suggestions
        await mounted.pilot.press("enter")
        await _settle()
        assert mounted.explorer.current_view is ExplorerView.NODES
        assert not mounted.explorer.command_bar_visible


async def test_custom_alias_is_listed_by_help(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    config = KunoConfig(path=tmp_path / "config.toml", aliases={"cap": "nodes"})
    async with _mount(monkeypatch, tmp_path, routes, kuno_config=config) as mounted:
        await mounted.pilot.press("colon", *"help", "enter")
        await _settle()
        screen = mounted.app.screen
        assert isinstance(screen, ShortcutScreen)
        listed = _static_text(screen.query_one("#shortcuts-commands", Static))
        assert ":cap Alias for :nodes" in listed
        assert ":nodes List cluster nodes" in listed


# --- 3. favorites -----------------------------------------------------------------


async def test_favorite_context_persists_renders_and_sorts_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kubeconfig = _write_kubeconfig(tmp_path)
    routes = _base_routes()
    async with _mount(monkeypatch, tmp_path, routes, kubeconfig=kubeconfig) as mounted:
        mounted.explorer.execute_command(":contexts")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.names() == ["alpha-ctx", "zeta-ctx"]

        mounted.select_name("zeta-ctx")
        await mounted.pilot.press("f")
        await _settle()
        await mounted.pilot.pause()

        assert mounted.app.kuno_config.favorite_contexts == ("zeta-ctx",)
        assert mounted.names() == ["\u2605 zeta-ctx", "alpha-ctx"]
        assert _cell_style(mounted.table.get_cell_at(Coordinate(0, 0))) == "bold yellow"
        assert _cell_style(mounted.table.get_cell_at(Coordinate(1, 0))) == ""
        assert ("Pinned zeta-ctx", "information") in mounted.notifications

        written = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
        assert written["favorites"]["contexts"] == ["zeta-ctx"]

        # Unpinning the same row restores the alphabetical order and the file.
        mounted.select_name("zeta-ctx")
        await mounted.pilot.press("f")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.app.kuno_config.favorite_contexts == ()
        assert mounted.names() == ["alpha-ctx", "zeta-ctx"]
        assert ("Unpinned zeta-ctx", "information") in mounted.notifications


async def test_favorite_namespace_persists_renders_and_sorts_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        mounted.explorer.execute_command(":namespaces")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.names() == ["alpha", "beta"]

        mounted.select_name("beta")
        await mounted.pilot.press("f")
        await _settle()
        await mounted.pilot.pause()

        assert mounted.app.kuno_config.favorite_namespaces == ("beta",)
        assert mounted.names() == ["\u2605 beta", "alpha"]
        assert _cell_style(mounted.table.get_cell_at(Coordinate(0, 0))) == "bold yellow"

        written = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
        assert written["favorites"]["namespaces"] == ["beta"]


async def test_favorite_toggle_works_in_read_only_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kubeconfig = _write_kubeconfig(tmp_path)
    routes = _base_routes()
    startup = StartupConfig(
        context="alpha-ctx", namespace="payments", kubeconfig=str(kubeconfig), read_only=True
    )
    async with _mount(monkeypatch, tmp_path, routes, startup_config=startup) as mounted:
        assert mounted.app.is_read_only() is True
        mounted.explorer.execute_command(":contexts")
        await _settle()
        await mounted.pilot.pause()

        mounted.select_name("zeta-ctx")
        await mounted.pilot.press("f")
        await _settle()
        await mounted.pilot.pause()

        assert mounted.app.kuno_config.favorite_contexts == ("zeta-ctx",)
        assert mounted.names()[0] == "\u2605 zeta-ctx"
        assert all("Read-only" not in message for message, _ in mounted.notifications)


async def test_favorite_is_unavailable_outside_contexts_and_namespaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        assert mounted.explorer.current_view is ExplorerView.PODS
        await mounted.pilot.press("f")
        await _settle()
        # The binding is gated by the view's capabilities, so nothing happens.
        assert mounted.notifications == []
        assert not (tmp_path / "config.toml").exists()
        # The action itself explains why instead of writing anything.
        mounted.explorer.action_toggle_favorite()
        assert ("Not available in pods", "warning") in mounted.notifications
        assert not (tmp_path / "config.toml").exists()


# --- 4. limits, percentages and thresholds ----------------------------------------


async def test_pod_metric_cells_render_limits_pct_and_tints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    routes[_PODS] = _list(
        _pod("api-0", cpu_lim="1", mem_lim="1Gi"),
        _pod("web-0", cpu_lim="1", mem_lim="1Gi"),
    )
    routes[_POD_METRICS] = _list(
        _pod_metric("api-0", "900m", "950Mi"), _pod_metric("web-0", "750m", "512Mi")
    )
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        await mounted.pilot.pause()
        cpu, mem = mounted.column("CPU"), mounted.column("Mem")

        api_cpu = mounted.table.get_cell_at(Coordinate(0, cpu))
        api_mem = mounted.table.get_cell_at(Coordinate(0, mem))
        assert _cell_text(api_cpu) == "900m/1 90%"
        assert _cell_style(api_cpu) == "bold red"
        assert _cell_text(api_mem) == "950Mi/1Gi 93%"
        assert _cell_style(api_mem) == "bold red"

        web_cpu = mounted.table.get_cell_at(Coordinate(1, cpu))
        web_mem = mounted.table.get_cell_at(Coordinate(1, mem))
        assert _cell_text(web_cpu) == "750m/1 75%"
        assert _cell_style(web_cpu) == "yellow"
        assert _cell_text(web_mem) == "512Mi/1Gi 50%"
        assert _cell_style(web_mem) == ""

        assert mounted.table.virtual_size.width <= mounted.table.size.width


async def test_finished_pods_fade_instead_of_tinting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    done = raw_pod("job-0", phase="Succeeded", ready=False, cpu_lim="1", mem_lim="1Gi")
    routes[_PODS] = _list(done)
    routes[_POD_METRICS] = _list(_pod_metric("job-0", "900m", "950Mi"))
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        await mounted.pilot.pause()
        cell = mounted.table.get_cell_at(Coordinate(0, mounted.column("CPU")))
        assert _cell_text(cell) == "900m/1 90%"
        assert _cell_style(cell) == "dim"


async def test_node_metric_cells_render_pct_and_tints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        mounted.explorer.execute_command(":nodes")
        await _settle()
        await mounted.pilot.pause()
        cpu, mem = mounted.column("CPU"), mounted.column("Mem")

        node_cpu = mounted.table.get_cell_at(Coordinate(0, cpu))
        node_mem = mounted.table.get_cell_at(Coordinate(0, mem))
        assert _cell_text(node_cpu) == "500m/4 12%"
        assert _cell_style(node_cpu) == ""
        assert _cell_text(node_mem) == "2Gi/8Gi 25%"
        assert _cell_style(node_mem) == ""

        hot_cpu = mounted.table.get_cell_at(Coordinate(1, cpu))
        hot_mem = mounted.table.get_cell_at(Coordinate(1, mem))
        assert _cell_text(hot_cpu) == "3800m/4 95%"
        assert _cell_style(hot_cpu) == "bold red"
        assert _cell_text(hot_mem) == "7Gi/8Gi 88%"
        assert _cell_style(hot_mem) == "bold red"

        assert mounted.table.virtual_size.width <= mounted.table.size.width


def test_metric_sort_keys_rank_utilization_then_usage() -> None:
    pod_spec = VIEW_SPECS[ExplorerView.PODS]
    node_spec = VIEW_SPECS[ExplorerView.NODES]
    assert {"cpu", "memory"} <= set(pod_spec.sort_keys)
    assert {"cpu", "memory"} <= set(node_spec.sort_keys)

    quiet = PodRow("a", 1, 1, "Running", 0, 10, ("app",), cpu_use_m=250, cpu_lim_m=4000)
    busy = PodRow("b", 1, 1, "Running", 0, 10, ("app",), cpu_use_m=900, cpu_lim_m=1000)
    unknown = PodRow("c", 1, 1, "Running", 0, 10, ("app",), cpu_use_m=2000, cpu_lim_m=None)
    cpu_sort = pod_spec.sort_keys["cpu"]
    assert _sort_value(cpu_sort, quiet) == (2, 6, 250)
    assert _sort_value(cpu_sort, busy) == (2, 90, 900)
    assert _sort_value(cpu_sort, unknown) == (1, 0, 2000)
    assert (
        _sort_value(cpu_sort, busy) > _sort_value(cpu_sort, quiet) > _sort_value(cpu_sort, unknown)
    )

    node_cpu = node_spec.sort_keys["cpu"]
    assert _sort_value(node_cpu, NodeRow("n", "Ready", "", 0, (), "v1.30.1", 10)) == (0, 0, 0)

    full = 20 * 1024**2
    used = 2 * 1024**3
    cap = 10 * 1024**3
    small_cap = 100 * 1024**2
    pods = [
        PodRow("full", 1, 1, "Running", 0, 10, ("app",), mem_use_b=full, mem_lim_b=full),
        PodRow("used", 1, 1, "Running", 0, 10, ("app",), mem_use_b=used, mem_lim_b=cap),
        PodRow("zero", 1, 1, "Running", 0, 10, ("app",), mem_use_b=0, mem_lim_b=small_cap),
        PodRow("no-limit", 1, 1, "Running", 0, 10, ("app",), mem_use_b=used),
        PodRow("nothing", 1, 1, "Running", 0, 10, ("app",)),
    ]
    expected_pods = ["full", "used", "zero", "no-limit", "nothing"]
    shuffled = [pods[3], pods[0], pods[4], pods[2], pods[1]]
    pod_mem = pod_spec.sort_keys["memory"]
    ranked_pods = sorted(shuffled, key=pod_mem, reverse=True)
    assert [row.name for row in ranked_pods] == expected_pods
    assert _sort_value(pod_mem, pods[0]) == (2, 100, full)
    assert _sort_value(pod_mem, pods[1]) == (2, 20, used)
    assert _sort_value(pod_mem, pods[2]) == (2, 0, 0)
    assert _sort_value(pod_mem, pods[3]) == (1, 0, used)
    assert _sort_value(pod_mem, pods[4]) == (0, 0, 0)

    nodes = [
        NodeRow("full", "Ready", "", 0, (), "v1.30.1", 10, mem_use_b=full, mem_cap_b=full),
        NodeRow("used", "Ready", "", 0, (), "v1.30.1", 10, mem_use_b=used, mem_cap_b=cap),
        NodeRow("zero", "Ready", "", 0, (), "v1.30.1", 10, mem_use_b=0, mem_cap_b=small_cap),
        NodeRow("no-limit", "Ready", "", 0, (), "v1.30.1", 10, mem_use_b=used),
        NodeRow("nothing", "Ready", "", 0, (), "v1.30.1", 10),
    ]
    shuffled_nodes = [nodes[2], nodes[4], nodes[1], nodes[3], nodes[0]]
    node_mem = node_spec.sort_keys["memory"]
    ranked_nodes = sorted(shuffled_nodes, key=node_mem, reverse=True)
    assert [row.name for row in ranked_nodes] == expected_pods

    assert view_spec(ExplorerView.PODS).name_width == 34
    assert view_spec(ExplorerView.NODES).name_width == 24


# --- 5. live-watched events -------------------------------------------------------


async def test_ctrl_e_watches_the_selected_resource_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _delay_gets(monkeypatch)
    routes = _base_routes()
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        await mounted.pilot.pause()
        mounted.client.watch_events[_EVENTS] = [
            WatchEvent(
                "ADDED",
                _event("api-0.2", event_type="Warning", reason="BackOff", message="crash loop"),
            )
        ]
        mounted.select_name("api-0")
        await mounted.pilot.press("ctrl+e")
        await _settle()
        await mounted.pilot.pause()

        screen = mounted.app.screen
        assert isinstance(screen, EventsScreen)
        assert mounted.client.watch_calls[-1] == (
            _EVENTS,
            "77",
            {"fieldSelector": "involvedObject.name=api-0,involvedObject.kind=Pod"},
        )
        assert screen._panel.border_title == "Events \u2014 pod/api-0"

        table = screen.query_one("#events-table", DataTable)
        assert table.row_count == 2
        assert screen._all[0].name == "api-0.1"

        # `w` keeps only warnings, live data included.
        await mounted.pilot.press("w")
        await _settle()
        assert table.row_count == 1
        assert _cell_text(table.get_cell_at(Coordinate(0, 0))) == "api-0.2"
        assert screen._panel.border_title == "Events \u2014 pod/api-0 [Warnings]"


async def test_events_command_falls_back_to_namespace_and_watches_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _delay_gets(monkeypatch)
    kubeconfig = _write_kubeconfig(tmp_path)
    routes = _base_routes()
    async with _mount(monkeypatch, tmp_path, routes, kubeconfig=kubeconfig) as mounted:
        mounted.explorer.execute_command(":contexts")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.CONTEXTS

        mounted.explorer.execute_command(":events")
        await _settle()
        await mounted.pilot.pause()

        screen = mounted.app.screen
        assert isinstance(screen, EventsScreen)
        assert screen._panel.border_title == "Events \u2014 namespace/payments"
        assert mounted.client.watch_calls[-1] == (_EVENTS, "77", None)


# --- 6. overview / pulse ----------------------------------------------------------


async def test_overview_command_renders_cards_warnings_and_jumps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    routes = _base_routes()
    routes[_EVENTS] = {
        **_list(
            _event("api-0.1", event_type="Warning", reason="BackOff", message="crash loop"),
            _event("api-0.2", event_type="Normal", reason="Pulled", message="image pulled"),
        ),
        "metadata": {"resourceVersion": "77"},
    }
    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        await mounted.pilot.pause()

        mounted.explorer.execute_command(":overview")
        await _settle()
        await mounted.pilot.pause()

        screen = mounted.app.screen
        assert isinstance(screen, OverviewScreen)
        assert "Ready: 2/2" in _static_text(screen.query_one("#overview-nodes", Static))
        assert "CPU: 4300m/8 54%" in _static_text(screen.query_one("#overview-nodes", Static))
        assert "Warnings: 1" in _static_text(screen.query_one("#overview-warnings", Static))
        warnings = screen.query_one("#overview-warnings-table", DataTable)
        assert warnings.row_count == 1

        await mounted.pilot.press("p")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.app.screen is mounted.explorer
        assert mounted.explorer.current_view is ExplorerView.PODS

        mounted.explorer.execute_command(":pulse")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, OverviewScreen)
        await mounted.pilot.press("n")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.NODES

        mounted.explorer.execute_command(":overview")
        await _settle()
        await mounted.pilot.pause()
        assert isinstance(mounted.app.screen, OverviewScreen)
        await mounted.pilot.press("e")
        await _settle()
        await mounted.pilot.pause()
        events = mounted.app.screen
        assert isinstance(events, EventsScreen)
        assert events.warnings_only is True
        assert [event.name for event in events._all] == ["api-0.1", "api-0.2"]
        assert [event.name for event in events._events] == ["api-0.1"]


async def test_overview_uses_the_effective_all_namespaces_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_fetch_overview = explorer_module.fetch_overview
    forwarded: list[bool] = []

    async def recording_fetch_overview(
        client: KubeTransport,
        *,
        context: str,
        namespace: str,
        all_namespaces: bool = False,
    ) -> ClusterOverview:
        forwarded.append(all_namespaces)
        return await real_fetch_overview(
            client, context=context, namespace=namespace, all_namespaces=all_namespaces
        )

    monkeypatch.setattr("kuno.ui.explorer.fetch_overview", recording_fetch_overview)

    routes = _base_routes()
    routes["/api/v1/pods"] = _list(
        _pod("api-0", namespace="payments", cpu_lim="1", mem_lim="1Gi"),
        _pod("beta-0", namespace="beta", cpu_lim="1", mem_lim="1Gi"),
    )
    routes["/apis/metrics.k8s.io/v1beta1/pods"] = _list()
    routes["/api/v1/events"] = _list()

    async with _mount(monkeypatch, tmp_path, routes) as mounted:
        await mounted.pilot.pause()
        assert mounted.explorer.all_namespaces is False

        # Drill into a node: the derived scope is cluster-wide while the flag stays off.
        mounted.explorer.execute_command(":nodes")
        await _settle()
        await mounted.pilot.pause()
        mounted.select_name("node-1")
        await mounted.pilot.press("enter")
        await _settle()
        await mounted.pilot.pause()
        assert mounted.explorer.current_view is ExplorerView.PODS
        scope = mounted.explorer._scope
        assert scope is not None
        assert scope.all_namespaces is True
        assert mounted.explorer.all_namespaces is False

        mounted.explorer.execute_command(":overview")
        await _settle()
        await mounted.pilot.pause()

        screen = mounted.app.screen
        assert isinstance(screen, OverviewScreen)
        assert forwarded == [True]
        # Cluster-wide pods: one in payments plus one in beta.
        assert "Total:     2" in _static_text(screen.query_one("#overview-pods", Static))
