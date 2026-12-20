"""Headless Textual tests for Wave 3A modal screens and view shortcut keys."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from rich.text import Text
from textual.app import App
from textual.widgets import Input, Static

from kuno.models import ExplorerView, PortForwardRequest, PortSpec
from kuno.ui.modals import _VIEW_KEYS, ContainerPickerScreen, PortForwardScreen

if TYPE_CHECKING:
    from textual.screen import ModalScreen

_APP_CSS = Path(__file__).resolve().parents[1] / "src" / "kuno" / "app.tcss"


class _ModalHostApp(App[None]):
    CSS_PATH = _APP_CSS

    def __init__(self, modal: ModalScreen[Any]) -> None:
        super().__init__()
        self._modal = modal
        self.results: list[Any] = []

    def on_mount(self) -> None:
        self.push_screen(self._modal, callback=self.results.append)


async def _settle(pilot: Any, turns: int = 3) -> None:
    for _ in range(turns):
        await pilot.pause()


def _static_text(widget: Static) -> str:
    rendered = widget.render()
    return rendered.plain if isinstance(rendered, Text) else str(rendered)


def test_view_keys_cover_all_views_and_wave3a_shortcuts() -> None:
    assert set(_VIEW_KEYS) == set(ExplorerView)
    assert "s  Shell" in _VIEW_KEYS[ExplorerView.PODS]
    assert "F  Port-forward" in _VIEW_KEYS[ExplorerView.PODS]
    assert "s  Shell" in _VIEW_KEYS[ExplorerView.CONTAINERS]
    assert "F  Port-forward" in _VIEW_KEYS[ExplorerView.SERVICES]
    assert _VIEW_KEYS[ExplorerView.PORTFORWARDS] == "ctrl+d  Stop tunnel"


async def test_container_picker_enter_selects_first() -> None:
    screen = ContainerPickerScreen("api-0", ["app", "sidecar", "init"])
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        dialog = screen.query_one("#container-picker-dialog")
        assert dialog.region.y >= 0
        assert dialog.region.bottom <= 36
        await pilot.press("enter")
        await _settle(pilot)
    assert app.results == ["app"]


async def test_container_picker_j_k_navigation_and_select() -> None:
    screen = ContainerPickerScreen("api-0", ["app", "sidecar", "metrics"])
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        await pilot.press("j")
        await _settle(pilot)
        assert screen._list.highlighted == 1
        await pilot.press("enter")
        await _settle(pilot)
    assert app.results == ["sidecar"]

    screen_back = ContainerPickerScreen("api-0", ["app", "sidecar", "metrics"])
    app_back = _ModalHostApp(screen_back)
    async with app_back.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        await pilot.press("j")
        await pilot.press("j")
        await pilot.press("k")
        await _settle(pilot)
        assert screen_back._list.highlighted == 1
        await pilot.press("k")
        await _settle(pilot)
        assert screen_back._list.highlighted == 0
        await pilot.press("enter")
        await _settle(pilot)
    assert app_back.results == ["app"]


async def test_container_picker_escape_returns_none() -> None:
    screen = ContainerPickerScreen("api-0", ["app", "sidecar"])
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        await pilot.press("escape")
        await _settle(pilot)
    assert app.results == [None]


async def test_port_forward_prefill_hint_and_enter_submit() -> None:
    ports = [
        PortSpec(port=8080, protocol="TCP", name="http"),
        PortSpec(port=9090, protocol="TCP", name=""),
    ]
    screen = PortForwardScreen("svc/web", "prod", ports=ports)
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        dialog = screen.query_one("#pf-dialog")
        assert dialog.region.y >= 0
        assert dialog.region.bottom <= 36
        assert dialog.region.right <= 118

        hint = _static_text(screen.query_one("#pf-hint", Static))
        assert hint == "Detected: 8080/TCP (http), 9090/TCP"
        assert screen.query_one("#pf-remote-port", Input).value == "8080"
        assert screen.query_one("#pf-local-port", Input).value == "8080"
        assert screen.focused is screen._local

        await pilot.press("enter")
        await _settle(pilot)

    assert app.results == [
        PortForwardRequest(local_port=8080, remote_port=8080, address="127.0.0.1")
    ]


async def test_port_forward_blank_local_port_submits_zero() -> None:
    screen = PortForwardScreen("pod/api", "default")
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        assert not screen.query("#pf-hint")
        assert screen.focused is screen._remote
        screen.query_one("#pf-remote-port", Input).value = "8443"
        screen.query_one("#pf-local-port", Input).value = "   "
        await pilot.press("enter")
        await _settle(pilot)

    assert app.results == [PortForwardRequest(local_port=0, remote_port=8443, address="127.0.0.1")]


@pytest.mark.parametrize("bad_remote", ["0", "70000", "abc"])
async def test_port_forward_invalid_remote_port_keeps_open(bad_remote: str) -> None:
    screen = PortForwardScreen("pod/api", "default", ports=[PortSpec(port=8080)])
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        screen.query_one("#pf-remote-port", Input).value = bad_remote
        await pilot.press("enter")
        await _settle(pilot)
        assert app.screen is screen
        assert app.results == []
        assert _static_text(screen.query_one("#pf-error", Static)) != ""


@pytest.mark.parametrize("bad_local", ["-1", "70000", "xyz"])
async def test_port_forward_invalid_local_port_keeps_open(bad_local: str) -> None:
    screen = PortForwardScreen("pod/api", "default", ports=[PortSpec(port=8080)])
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        screen.query_one("#pf-local-port", Input).value = bad_local
        await pilot.press("enter")
        await _settle(pilot)
        assert app.screen is screen
        assert app.results == []
        assert _static_text(screen.query_one("#pf-error", Static)) != ""


@pytest.mark.parametrize("bad_address", ["", "127.0.0.1 extra"])
async def test_port_forward_invalid_address_keeps_open(bad_address: str) -> None:
    screen = PortForwardScreen("pod/api", "default", ports=[PortSpec(port=8080)])
    app = _ModalHostApp(screen)
    async with app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        screen.query_one("#pf-address", Input).value = bad_address
        await pilot.press("enter")
        await _settle(pilot)
        assert app.screen is screen
        assert app.results == []
        assert _static_text(screen.query_one("#pf-error", Static)) != ""


async def test_port_forward_escape_and_buttons() -> None:
    esc_screen = PortForwardScreen("pod/api", "default", ports=[PortSpec(port=8080)])
    esc_app = _ModalHostApp(esc_screen)
    async with esc_app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        await pilot.press("escape")
        await _settle(pilot)
    assert esc_app.results == [None]

    cancel_screen = PortForwardScreen("pod/api", "default", ports=[PortSpec(port=8080)])
    cancel_app = _ModalHostApp(cancel_screen)
    async with cancel_app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        await pilot.click("#pf-cancel")
        await _settle(pilot)
    assert cancel_app.results == [None]

    confirm_screen = PortForwardScreen("pod/api", "default", ports=[PortSpec(port=8080)])
    confirm_app = _ModalHostApp(confirm_screen)
    async with confirm_app.run_test(size=(118, 36)) as pilot:
        await _settle(pilot)
        confirm_screen.query_one("#pf-local-port", Input).value = "18080"
        confirm_screen.query_one("#pf-address", Input).value = "127.0.0.2"
        await pilot.click("#pf-confirm")
        await _settle(pilot)
    assert confirm_app.results == [
        PortForwardRequest(local_port=18080, remote_port=8080, address="127.0.0.2")
    ]
