"""Headless Textual tests for Wave 3B EventsScreen watch/warnings and OverviewScreen."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual.app import App
from textual.coordinate import Coordinate
from textual.screen import Screen
from textual.widgets import DataTable, Static
from typing_extensions import override

from kuno.k8s.client import KubeApiError, WatchEvent
from kuno.k8s.kubectl import PortForwardManager
from kuno.models import ClusterOverview, EventSummary, StartupConfig
from kuno.ui.overview_screen import OverviewScreen
from kuno.ui.viewer import EventsScreen

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

_APP_CSS = Path(__file__).resolve().parents[1] / "src" / "kuno" / "app.tcss"


class _HostApp(App[None]):
    CSS_PATH = _APP_CSS

    def __init__(self, initial_screen: Screen[None]) -> None:
        super().__init__()
        self._initial_screen = initial_screen
        self.startup_config = StartupConfig(context="dev", namespace="default")
        self.resolved_startup_config: StartupConfig | None = self.startup_config
        self.port_forwards = PortForwardManager()
        self.notifications: list[tuple[str, str]] = []

    def on_mount(self) -> None:
        self.push_screen(self._initial_screen)

    def is_read_only(self, _context: str | None = None) -> bool:
        return False

    @override
    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: str = "information",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        del title, timeout, markup
        self.notifications.append((message, severity))


class _BaseScreen(Screen[None]):
    pass


async def _settle(pilot: Any, turns: int = 4) -> None:
    for _ in range(turns):
        await pilot.pause()


def _cell_text(value: object) -> str:
    return value.plain if isinstance(value, Text) else str(value)


def _static_text(widget: Static) -> str:
    rendered = widget.render()
    return rendered.plain if isinstance(rendered, Text) else str(rendered)


def _event(
    name: str,
    event_type: str = "Normal",
    reason: str = "Scheduled",
    message: str = "ok",
    age_seconds: int = 10,
    count: int = 1,
) -> EventSummary:
    return EventSummary(
        name=name,
        event_type=event_type,
        reason=reason,
        message=message,
        age_seconds=age_seconds,
        object_kind="Pod",
        object_name=f"pod-{name}",
        count=count,
    )


def _sample_overview(
    *,
    nodes_total: int | None = 3,
    notes: tuple[str, ...] = (),
    warnings: tuple[EventSummary, ...] = (),
) -> ClusterOverview:
    return ClusterOverview(
        context="dev",
        namespace="default",
        all_namespaces=False,
        nodes_total=nodes_total,
        nodes_ready=2 if nodes_total is not None else 0,
        nodes_not_ready=1 if nodes_total is not None else 0,
        cpu_use_m=1500,
        cpu_cap_m=4000,
        mem_use_b=2 * 1024**3,
        mem_cap_b=4 * 1024**3,
        pods_total=10,
        pods_running=7,
        pods_pending=1,
        pods_failed=1,
        pods_succeeded=1,
        pods_other=0,
        warnings_total=len(warnings),
        recent_warnings=warnings,
        notes=notes,
    )


async def test_events_screen_warning_toggle_search_and_tint() -> None:
    events = [
        _event("ev-normal", event_type="Normal", reason="Pulled", message="image pulled"),
        _event("ev-warn-1", event_type="Warning", reason="BackOff", message="crash loop"),
        _event("ev-warn-2", event_type="Warning", reason="Failed", message="oom killed"),
    ]
    screen = EventsScreen(events=events, title="default")
    app = _HostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        table = screen.query_one("#events-table", DataTable)
        assert screen._panel.border_title == "Events — default"
        assert table.row_count == 3

        # Warning cell is tinted bold yellow.
        warn_cell = table.get_cell_at(Coordinate(1, 1))
        assert isinstance(warn_cell, Text)
        assert warn_cell.plain == "Warning"
        assert warn_cell.style == "bold yellow"

        normal_cell = table.get_cell_at(Coordinate(0, 1))
        assert _cell_text(normal_cell) == "Normal"

        # Toggle warnings-only with w.
        await pilot.press("w")
        await _settle(pilot)
        assert screen.warnings_only is True
        assert screen._panel.border_title == "Events — default [Warnings]"
        assert table.row_count == 2
        assert _static_text(screen._match_status) == "2/3"

        # Combined search + warnings filter.
        await pilot.press("slash")
        screen._search.value = "oom"
        await _settle(pilot)
        assert table.row_count == 1
        assert _static_text(screen._match_status) == "1/3"
        assert _cell_text(table.get_cell_at(Coordinate(0, 0))) == "ev-warn-2"

        # Toggle warnings off while search remains active.
        await pilot.press("escape")
        screen._search.value = "pulled"
        await _settle(pilot)
        assert table.row_count == 0
        await pilot.press("w")
        await _settle(pilot)
        assert screen._panel.border_title == "Events — default"
        assert table.row_count == 1
        assert _cell_text(table.get_cell_at(Coordinate(0, 0))) == "ev-normal"


async def test_events_screen_set_events_before_mount_filters_warnings() -> None:
    screen = EventsScreen(events=[], title="default", warnings_only=True)
    screen.set_events([_event("ev-a", "Normal"), _event("ev-b", "Warning")])
    assert [event.name for event in screen._events] == ["ev-b"]


async def test_events_screen_start_watch_lifecycle_and_api_error() -> None:
    screen = EventsScreen(events=[], title="default")
    app = _HostApp(screen)
    gate = asyncio.Event()

    def parse_event(obj: Mapping[str, object]) -> EventSummary | None:
        name = obj.get("name")
        if not isinstance(name, str):
            return None
        age = obj.get("age_seconds")
        count = obj.get("count")
        return _event(
            name=name,
            event_type=str(obj.get("event_type", "Normal")),
            reason=str(obj.get("reason", "Reason")),
            message=str(obj.get("message", "msg")),
            age_seconds=age if isinstance(age, int) else 1,
            count=count if isinstance(count, int) else 1,
        )

    async def stream_ok() -> AsyncIterator[WatchEvent]:
        yield WatchEvent(
            "ADDED",
            {"name": "ev-1", "event_type": "Warning", "reason": "BackOff", "message": "first"},
        )
        await gate.wait()
        yield WatchEvent(
            "MODIFIED",
            {"name": "ev-1", "event_type": "Warning", "reason": "BackOff", "message": "second"},
        )
        yield WatchEvent(
            "ADDED",
            {"name": "ev-2", "event_type": "Normal", "reason": "Started", "message": "started"},
        )
        yield WatchEvent("DELETED", {"name": "ev-1"})

    async def stream_404() -> AsyncIterator[WatchEvent]:
        await gate.wait()
        raise KubeApiError("not found", status=404, reason="NotFound")
        yield WatchEvent("ADDED", {})  # pragma: no cover

    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        table = screen.query_one("#events-table", DataTable)

        screen.start_watch(stream_ok, parse_event)
        await _settle(pilot)
        assert screen._watch_live is True
        assert screen._panel.border_title == "Events — default · live"
        assert table.row_count == 1
        assert _cell_text(table.get_cell_at(Coordinate(0, 5))) == "first"

        gate.set()
        await _settle(pilot, 6)
        assert screen._watch_live is False
        assert screen._panel.border_title == "Events — default"
        assert table.row_count == 1
        assert _cell_text(table.get_cell_at(Coordinate(0, 0))) == "ev-2"

        # 404 from watch stream silently stops watch and clears live marker.
        gate = asyncio.Event()
        screen.start_watch(stream_404, parse_event)
        await _settle(pilot)
        assert screen._watch_live is True
        assert screen._panel.border_title == "Events — default · live"

        gate.set()
        await _settle(pilot, 6)
        assert screen._watch_live is False
        assert screen._panel.border_title == "Events — default"


async def test_overview_screen_renders_cards_no_overflow_and_refresh() -> None:
    long_msg = "Back-off restarting failed container " * 4
    calls = 0

    async def fetch() -> ClusterOverview:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _sample_overview(
                warnings=(_event("w-1", "Warning", "BackOff", long_msg, age_seconds=120, count=7),)
            )
        return _sample_overview(
            nodes_total=None,
            notes=("nodes forbidden (403)",),
            warnings=(),
        )

    screen = OverviewScreen(fetch_fn=fetch, title="Overview")
    app = _HostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot, 5)
        assert calls == 1

        nodes_text = _static_text(screen.query_one("#overview-nodes", Static))
        pods_text = _static_text(screen.query_one("#overview-pods", Static))
        warnings_text = _static_text(screen.query_one("#overview-warnings", Static))

        assert "Ready: 2/3" in nodes_text
        assert "CPU:" in nodes_text
        assert "38%" in nodes_text
        assert "Mem:" in nodes_text
        assert "50%" in nodes_text
        assert "Total:" in pods_text
        assert "10" in pods_text
        assert "Running:" in pods_text
        assert "7" in pods_text
        assert "Warnings: 1" in warnings_text

        table = screen.query_one("#overview-warnings-table", DataTable)
        assert table.row_count == 1
        assert table.virtual_size.width <= table.size.width

        # Refresh transitions cleanly to RBAC-degraded view.
        await pilot.press("r")
        await _settle(pilot, 5)
        assert calls == 2
        nodes_text = _static_text(screen.query_one("#overview-nodes", Static))
        warnings_text = _static_text(screen.query_one("#overview-warnings", Static))
        assert "Unavailable" in nodes_text
        assert "nodes forbidden (403)" in warnings_text
        assert table.row_count == 0


async def test_overview_screen_jumps_close_and_api_error() -> None:
    jumped: list[str] = []

    async def fetch_ok() -> ClusterOverview:
        return _sample_overview()

    for key, expected in (("p", "pods"), ("n", "nodes"), ("e", "warnings")):
        base = _BaseScreen()
        app = _HostApp(base)
        async with app.run_test(size=(118, 36)) as pilot:
            await _settle(pilot)

            def _record(target: str, *, _app: _HostApp = app, _base: _BaseScreen = base) -> None:
                assert _app.screen is _base
                jumped.append(target)

            overview = OverviewScreen(fetch_fn=fetch_ok, on_jump=_record)
            app.push_screen(overview)
            await _settle(pilot, 5)
            await pilot.press(key)
            await _settle(pilot)
            assert app.screen is base
            assert jumped[-1] == expected

    # Escape pops OverviewScreen cleanly.
    base = _BaseScreen()
    app = _HostApp(base)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        app.push_screen(OverviewScreen(fetch_fn=fetch_ok))
        await _settle(pilot, 5)
        await pilot.press("escape")
        await _settle(pilot)
        assert app.screen is base

    # KubeApiError notifies error without crashing.
    async def fetch_fail() -> ClusterOverview:
        raise KubeApiError("forbidden", status=403, reason="Forbidden")

    fail_screen = OverviewScreen(fetch_fn=fetch_fail)
    app = _HostApp(fail_screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot, 5)
        assert any(sev == "error" and "forbidden" in msg for msg, sev in app.notifications)
        assert "forbidden" in _static_text(fail_screen.query_one("#overview-nodes", Static))
