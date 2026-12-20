"""Sort cycling for the explorer table, driven through the Textual app."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, NamedTuple, TypeAlias

from rich.text import Text
from tests.fakes import (
    FakeKubeClient,
    raw_deployment,
    raw_namespace,
    raw_pod,
    raw_pvc,
    raw_secret,
    raw_service,
    raw_statefulset,
)
from textual.coordinate import Coordinate

from kuno.app import KunoApp
from kuno.config import KunoConfig
from kuno.models import ExplorerView, StartupConfig
from kuno.ui.explorer import ExplorerScreen, ExplorerTable
from kuno.ui.registry import VIEW_SPECS

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
    from pathlib import Path

    import pytest
    from textual.pilot import Pilot

_JsonRoute: TypeAlias = (
    "dict[str, object] | Exception | Callable[[Mapping[str, str] | None], dict[str, object]]"
)
_TextRoute: TypeAlias = "str | Exception | Callable[[Mapping[str, str] | None], str]"
_StreamRoute: TypeAlias = "list[str] | Exception"
_SortState: TypeAlias = "tuple[str | None, bool]"

_PAYMENTS = "/api/v1/namespaces/payments"
_APPS = "/apis/apps/v1/namespaces/payments"

PODS = f"{_PAYMENTS}/pods"
DEPLOYMENTS = f"{_APPS}/deployments"
STATEFULSETS = f"{_APPS}/statefulsets"
SERVICES = f"{_PAYMENTS}/services"
PVCS = f"{_PAYMENTS}/persistentvolumeclaims"
SECRETS = f"{_PAYMENTS}/secrets"
NAMESPACES = "/api/v1/namespaces"

#: The sortable columns of every view, in cycle order, as the UI documents them.
SORT_KEYS: Mapping[ExplorerView, tuple[str, ...]] = {
    ExplorerView.PODS: ("name", "status", "restarts", "age", "cpu", "memory"),
    ExplorerView.CONTAINERS: ("name", "restarts"),
    ExplorerView.CONTEXTS: ("name", "cluster"),
    ExplorerView.NAMESPACES: ("name", "age"),
    ExplorerView.DEPLOYMENTS: ("name", "ready", "age"),
    ExplorerView.STATEFULSETS: ("name", "ready", "age"),
    ExplorerView.SERVICES: ("name", "type", "age"),
    ExplorerView.PVC: ("name", "age"),
    ExplorerView.SECRETS: ("name", "type", "age"),
}

_INIT_STATUSES: tuple[dict[str, object], ...] = (
    {"name": "init-db", "ready": False, "state": {"waiting": {"reason": "PodInitializing"}}},
)

_POD_LISTING: tuple[dict[str, object], ...] = (
    raw_pod(
        "echo-0",
        ready=False,
        restarts=9,
        waiting_reason="CrashLoopBackOff",
        created="2026-11-01T00:00:00Z",
    ),
    raw_pod("charlie-0", phase="Succeeded", ready=False, created="2026-06-01T00:00:00Z"),
    raw_pod(
        "alpha-0",
        phase="Pending",
        ready=False,
        containers=("app", "sidecar"),
        created="2026-12-01T00:00:00Z",
    ),
    raw_pod("delta-0", restarts=2, created="2026-01-01T00:00:00Z"),
    raw_pod(
        "bravo-0",
        ready=False,
        created="2026-10-01T00:00:00Z",
        init_statuses=_INIT_STATUSES,
    ),
)

#: The table order every sort state of the pods view must produce.
POD_ORDERS: Mapping[_SortState, tuple[str, ...]] = {
    (None, False): ("echo-0", "charlie-0", "alpha-0", "delta-0", "bravo-0"),
    ("name", False): ("alpha-0", "bravo-0", "charlie-0", "delta-0", "echo-0"),
    ("name", True): ("echo-0", "delta-0", "charlie-0", "bravo-0", "alpha-0"),
    # Rank: Running < Pending < CrashLoopBackOff == Init:x < Succeeded, stable within a rank.
    ("status", False): ("delta-0", "alpha-0", "echo-0", "bravo-0", "charlie-0"),
    ("status", True): ("charlie-0", "echo-0", "bravo-0", "alpha-0", "delta-0"),
    ("restarts", False): ("charlie-0", "alpha-0", "bravo-0", "delta-0", "echo-0"),
    ("restarts", True): ("echo-0", "delta-0", "charlie-0", "alpha-0", "bravo-0"),
    ("age", False): ("alpha-0", "echo-0", "bravo-0", "charlie-0", "delta-0"),
    ("age", True): ("delta-0", "charlie-0", "bravo-0", "echo-0", "alpha-0"),
    # No pod here has a CPU/memory limit, so both metric sorts keep the listing order.
    ("cpu", False): ("echo-0", "charlie-0", "alpha-0", "delta-0", "bravo-0"),
    ("cpu", True): ("echo-0", "charlie-0", "alpha-0", "delta-0", "bravo-0"),
    ("memory", False): ("echo-0", "charlie-0", "alpha-0", "delta-0", "bravo-0"),
    ("memory", True): ("echo-0", "charlie-0", "alpha-0", "delta-0", "bravo-0"),
}

_POD_CYCLE: tuple[_SortState, ...] = (
    ("name", False),
    ("name", True),
    ("status", False),
    ("status", True),
    ("restarts", False),
    ("restarts", True),
    ("age", False),
    ("age", True),
    ("cpu", False),
    ("cpu", True),
    ("memory", False),
    ("memory", True),
    (None, False),
)


def _items(items: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """A Kubernetes list payload."""
    return {"items": [dict(item) for item in items]}


class _Mounted(NamedTuple):
    """A running app plus the explorer it shows."""

    app: KunoApp
    pilot: Pilot[None]

    @property
    def explorer(self) -> ExplorerScreen:
        """The explorer screen below any pushed screen."""
        for screen in reversed(self.app.screen_stack):
            if isinstance(screen, ExplorerScreen):
                return screen
        raise AssertionError("the explorer screen is not mounted")

    @property
    def table(self) -> ExplorerTable:
        """The explorer's table."""
        return self.explorer.query_one("#pod-table", ExplorerTable)

    def names(self) -> list[str]:
        """The name cell of every row, in display order."""
        table = self.table
        return [_cell_text(table.get_cell_at(Coordinate(row, 0))) for row in range(table.row_count)]

    def select_row(self, row: int) -> None:
        """Put the table cursor on ``row`` without spending a key press."""
        self.table.move_cursor(row=row, animate=False)

    def title(self) -> str:
        """The panel title, which carries the sort marker."""
        return self.explorer.query_one("#pod-panel").border_title or ""

    def sort_state(self) -> _SortState:
        """The sort column and direction the explorer reports."""
        return self.explorer._sort_column, self.explorer._sort_reverse


def _cell_text(value: str | Text) -> str:
    """The plain text of a table cell."""
    return value.plain if isinstance(value, Text) else value


def _fake_client(
    context: str, config_file: str | None = None, *, reusable: bool = False
) -> FakeKubeClient:
    """Serve one listing per view, so every view can be sorted."""
    routes: dict[str, _JsonRoute] = {
        PODS: _items(_POD_LISTING),
        DEPLOYMENTS: _items(
            (
                raw_deployment("web", ready=3, replicas=3, created="2026-01-01T00:00:00Z"),
                raw_deployment("api", ready=1, replicas=4, created="2026-06-01T00:00:00Z"),
                raw_deployment("worker", ready=0, replicas=2, created="2026-12-01T00:00:00Z"),
            )
        ),
        STATEFULSETS: _items(
            (
                raw_statefulset("zookeeper", ready=1),
                raw_statefulset("postgres", ready=3),
            )
        ),
        SERVICES: _items((raw_service("frontend", svc_type="NodePort"), raw_service("backend"))),
        PVCS: _items((raw_pvc("data-a"), raw_pvc("data-z"))),
        SECRETS: _items((raw_secret("tls"), raw_secret("token"))),
        NAMESPACES: _items((raw_namespace("payments"), raw_namespace("default"))),
        "/apis/metrics.k8s.io/v1beta1/namespaces/payments/pods": _items(()),
    }
    return FakeKubeClient(context, config_file, reusable=reusable, json_routes=routes)


@asynccontextmanager
async def _mount(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncGenerator[_Mounted]:
    """Mount the app on the fake API."""
    monkeypatch.setattr("kuno.app.KubeClient", _fake_client)
    app = KunoApp(
        StartupConfig(context="prod", namespace="payments"),
        KunoConfig(path=tmp_path / "config.toml"),
        show_splash=False,
    )
    async with app.run_test() as pilot:
        await pilot.pause(0)
        yield _Mounted(app, pilot)


async def _settle(m: _Mounted, turns: int = 4) -> None:
    """Let the queued workers and messages run."""
    for _ in range(turns):
        await m.pilot.pause(0)


async def test_ctrl_o_sorts_the_pods_view_through_every_column(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path) as m:
        assert m.sort_state() == (None, False)
        assert m.names() == list(POD_ORDERS[(None, False)])
        await m.pilot.press("ctrl+o")
        assert m.sort_state() == ("name", False)
        assert m.title() == "Pods | sort: name asc"
        assert m.names() == list(POD_ORDERS[("name", False)])
        for column, reverse in _POD_CYCLE[1:]:
            m.explorer.action_cycle_sort()
            assert m.sort_state() == (column, reverse)
            assert m.names() == list(POD_ORDERS[(column, reverse)])
            direction = "desc" if reverse else "asc"
            expected = "Pods" if column is None else f"Pods | sort: {column} {direction}"
            assert m.title() == expected


async def test_every_view_cycles_all_of_its_sortable_columns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path) as m:
        ordered = (
            ExplorerView.CONTAINERS,
            *(view for view in SORT_KEYS if view is not ExplorerView.CONTAINERS),
        )
        for view in ordered:
            keys = SORT_KEYS[view]
            if view is ExplorerView.CONTAINERS:
                assert m.table.row_count == 5
                m.select_row(2)  # alpha-0, the only pod with more than one container
                await m.pilot.press("enter")
            else:
                m.explorer.execute_command(f":{view.value}")
            await _settle(m)
            assert m.explorer.current_view is view
            assert tuple(VIEW_SPECS[view].sort_keys) == keys
            assert m.sort_state() == (None, False)
            cycle = [(key, reverse) for key in keys for reverse in (False, True)]
            for key, reverse in [*cycle, (None, False)]:
                m.explorer.action_cycle_sort()
                assert m.sort_state() == (key, reverse)


async def test_ready_count_sorts_workloads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with _mount(monkeypatch, tmp_path) as m:
        m.explorer.execute_command(":deployments")
        await _settle(m)
        steps: tuple[tuple[_SortState, tuple[str, ...]], ...] = (
            ((None, False), ("web", "api", "worker")),
            (("name", False), ("api", "web", "worker")),
            (("name", True), ("worker", "web", "api")),
            (("ready", False), ("worker", "api", "web")),
            (("ready", True), ("web", "api", "worker")),
            (("age", False), ("worker", "api", "web")),
            (("age", True), ("web", "api", "worker")),
            ((None, False), ("web", "api", "worker")),
        )
        first_state, first_order = steps[0]
        assert m.sort_state() == first_state
        assert m.names() == list(first_order)
        for state, order in steps[1:]:
            m.explorer.action_cycle_sort()
            assert m.sort_state() == state
            assert m.names() == list(order)
        assert m.explorer.current_view is ExplorerView.DEPLOYMENTS
        assert m.explorer.query_one("#pod-panel").border_title == "Deployments"


async def test_sort_resets_when_the_view_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _mount(monkeypatch, tmp_path) as m:
        m.explorer.action_cycle_sort()
        m.explorer.action_cycle_sort()
        m.explorer.action_cycle_sort()
        assert m.sort_state() == ("status", False)
        m.explorer.execute_command(":namespaces")
        await _settle(m)
        assert m.explorer.current_view is ExplorerView.NAMESPACES
        assert m.sort_state() == (None, False)
        assert m.title() == "Namespaces"
        assert m.names() == ["payments", "default"]
        m.explorer.execute_command(":pods")
        await _settle(m)
        assert m.explorer.current_view is ExplorerView.PODS
        assert m.sort_state() == (None, False)
        assert m.names() == list(POD_ORDERS[(None, False)])
