"""Tests for previous logs toggle and init/ephemeral container cycling in LogsScreen."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast

from tests.fakes import FakeKubeClient
from textual.app import App
from textual.widgets import Static

from kuno.config import KunoConfig
from kuno.k8s.kubectl import PortForwardManager
from kuno.k8s.resources import CORE_API
from kuno.models import PodSource, StartupConfig
from kuno.state import KunoState
from kuno.ui.log_view import LogView
from kuno.ui.logs_screen import LogsScreen

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from textual.pilot import Pilot

    from kuno.k8s.client import KubeClient


def _content(widget: Static) -> str:
    return str(widget.render())


class _LogsHostApp(App[None]):
    """Minimal app satisfying KunoAppProtocol to host LogsScreen."""

    def __init__(
        self,
        *,
        tmp_path: Path,
        fake_client: FakeKubeClient,
        source: PodSource,
    ) -> None:
        super().__init__()
        self.startup_config = StartupConfig(context="prod", namespace="payments")
        self.resolved_startup_config: StartupConfig | None = self.startup_config
        self.kuno_config = KunoConfig(path=tmp_path / "config.toml")
        self.state = KunoState(path=tmp_path / "state.json")
        self.available_contexts = ["prod"]
        self.available_namespaces = ["payments"]
        self.port_forwards = PortForwardManager()
        self._fake_client = fake_client
        self._source = source

    def client(self, _context: str) -> KubeClient:
        return cast("KubeClient", self._fake_client)

    async def invalidate_client(self, _context: str) -> None:
        pass

    def set_theme(self, theme_name: str) -> None:
        self.theme = theme_name

    def dismiss_splash(self) -> None:
        pass

    def is_read_only(self, _context: str | None = None) -> bool:
        return False

    def on_mount(self) -> None:
        self.push_screen(
            LogsScreen(
                context="prod",
                namespace="payments",
                logs_source=self._source,
                kuno_config=self.kuno_config,
            )
        )


def _log_path(pod_name: str = "api-0") -> str:
    return f"{CORE_API}/namespaces/payments/pods/{pod_name}/log"


def _make_fake_client() -> FakeKubeClient:
    path = _log_path()

    def _text(params: Mapping[str, str] | None) -> str:
        resolved = {} if params is None else params
        container = resolved.get("container", "-")
        tag = "prev" if resolved.get("previous") == "true" else "curr"
        return f"{container}:{tag}"

    return FakeKubeClient(
        reusable=True,
        text_routes={path: _text},
        log_streams={path: ["stream-line"]},
    )


def _get_text_params(fake: FakeKubeClient) -> list[dict[str, str]]:
    return [
        {} if params is None else dict(params)
        for method, path, params in fake.calls
        if method == "GET_TEXT" and path == _log_path()
    ]


async def _settle(pilot: Pilot[None]) -> None:
    await pilot.pause()
    await asyncio.sleep(0.05)
    await pilot.pause()


async def test_previous_toggle_disables_follow_and_requests_previous_logs(tmp_path: Path) -> None:
    fake = _make_fake_client()
    source = PodSource(pod_name="api-0", container_name="app", all_containers=("app",))
    app = _LogsHostApp(tmp_path=tmp_path, fake_client=fake, source=source)

    async with app.run_test(size=(100, 30)) as pilot:
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, LogsScreen)
        log_view = screen.query_one("#logs-output", LogView)

        assert screen.previous_enabled is False
        assert screen.follow_enabled is True
        assert log_view.border_title == "Logs — api-0/app"
        assert "FOLLOW|" in _content(screen.query_one("#status-line", Static))
        assert "PREV|" not in _content(screen.query_one("#status-line", Static))
        streams_before = len(fake.stream_calls)

        await pilot.press("p")
        await _settle(pilot)

        assert screen.previous_enabled is True
        assert screen.follow_enabled is False
        assert log_view.follow_mode is False
        assert screen._stream_workers == []
        assert len(fake.stream_calls) == streams_before
        assert log_view.border_title == "Logs — api-0/app (previous)"
        status = _content(screen.query_one("#status-line", Static))
        assert "PREV|" in status
        assert "FOLLOW|" not in status

        calls = _get_text_params(fake)
        assert calls[-1].get("previous") == "true"
        assert calls[-1].get("follow") == "false"
        assert calls[-1].get("container") == "app"

        # Toggle off clears PREV| and title suffix and reloads current logs.
        await pilot.press("p")
        await _settle(pilot)

        assert screen.previous_enabled is False
        assert screen.follow_enabled is False
        assert log_view.border_title == "Logs — api-0/app"
        assert "PREV|" not in _content(screen.query_one("#status-line", Static))
        assert _get_text_params(fake)[-1].get("previous") is None


async def test_follow_while_previous_enabled_disables_previous_and_reloads(tmp_path: Path) -> None:
    fake = _make_fake_client()
    source = PodSource(pod_name="api-0", container_name="app", all_containers=("app",))
    app = _LogsHostApp(tmp_path=tmp_path, fake_client=fake, source=source)

    async with app.run_test(size=(100, 30)) as pilot:
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, LogsScreen)
        log_view = screen.query_one("#logs-output", LogView)

        await pilot.press("p")
        await _settle(pilot)
        assert screen.previous_enabled is True
        assert screen.follow_enabled is False
        calls_before = len(_get_text_params(fake))

        await pilot.press("f")
        await _settle(pilot)

        assert screen.previous_enabled is False
        assert screen.follow_enabled is True
        assert log_view.follow_mode is True
        assert log_view.border_title == "Logs — api-0/app"
        status = _content(screen.query_one("#status-line", Static))
        assert "FOLLOW|" in status
        assert "PREV|" not in status

        new_calls = _get_text_params(fake)[calls_before:]
        assert len(new_calls) == 1
        assert "previous" not in new_calls[0]
        for _path, params in fake.stream_calls:
            assert params is None or "previous" not in params


async def test_reload_does_not_stream_when_previous_enabled(tmp_path: Path) -> None:
    fake = _make_fake_client()
    source = PodSource(pod_name="api-0", container_name="app", all_containers=("app",))
    app = _LogsHostApp(tmp_path=tmp_path, fake_client=fake, source=source)

    async with app.run_test(size=(100, 30)) as pilot:
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, LogsScreen)

        screen.previous_enabled = True
        screen.follow_enabled = True
        streams_before = len(fake.stream_calls)

        screen.reload()
        await _settle(pilot)

        assert screen._stream_workers == []
        assert len(fake.stream_calls) == streams_before
        assert _get_text_params(fake)[-1].get("previous") == "true"


async def test_container_cycling_includes_init_ephemeral_and_deduplicates(tmp_path: Path) -> None:
    fake = _make_fake_client()
    source = PodSource(
        pod_name="api-0",
        container_name="app",
        all_containers=("app", "sidecar", "app"),
        init_containers=("init-db", "init-db"),
        ephemeral_containers=("debug", "init-db"),
    )
    app = _LogsHostApp(tmp_path=tmp_path, fake_client=fake, source=source)

    async with app.run_test(size=(100, 30)) as pilot:
        await _settle(pilot)
        screen = app.screen
        assert isinstance(screen, LogsScreen)
        log_view = screen.query_one("#logs-output", LogView)
        breadcrumb = screen.query_one("#breadcrumb", Static)

        assert screen.container_name == "app"
        assert log_view.border_title == "Logs — api-0/app"
        assert "api-0/app" in _content(breadcrumb)

        # Turn previous ON to confirm the (previous) suffix stays in sync across container switches.
        await pilot.press("p")
        await _settle(pilot)
        assert log_view.border_title == "Logs — api-0/app (previous)"

        visited: list[tuple[str | None, str, str]] = []
        for _ in range(4):
            await pilot.press("ctrl+l")
            await _settle(pilot)
            visited.append(
                (screen.container_name, str(log_view.border_title), _content(breadcrumb))
            )

        assert [name for name, _, _ in visited] == ["sidecar", "init-db", "debug", "app"]
        assert visited[0][1] == "Logs — api-0/sidecar (previous)"
        assert visited[1][1] == "Logs — api-0/init-db (init) (previous)"
        assert "api-0/init-db (init)" in visited[1][2]
        assert visited[2][1] == "Logs — api-0/debug (ephemeral) (previous)"
        assert "api-0/debug (ephemeral)" in visited[2][2]
        assert visited[3][1] == "Logs — api-0/app (previous)"

        # Stepping backwards from regular wraps around to ephemeral.
        await pilot.press("ctrl+h")
        await _settle(pilot)
        assert screen.container_name == "debug"
        assert log_view.border_title == "Logs — api-0/debug (ephemeral) (previous)"
        assert "api-0/debug (ephemeral)" in _content(breadcrumb)
        assert _get_text_params(fake)[-1].get("container") == "debug"
        assert _get_text_params(fake)[-1].get("previous") == "true"
