"""Pilot tests for Wave 1 viewer screens."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.syntax import Syntax
from rich.text import Text
from textual.app import App
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static
from typing_extensions import override

from kuno.k8s.kubectl import PortForwardManager
from kuno.models import StartupConfig
from kuno.ui.viewer import (
    _MASK,
    ConfigMapDataScreen,
    ManifestScreen,
    SecretDecodeScreen,
)

if TYPE_CHECKING:
    from textual.screen import Screen

_APP_CSS = Path(__file__).resolve().parents[1] / "src" / "kuno" / "app.tcss"


class _ViewerTestApp(App[None]):
    CSS_PATH = _APP_CSS

    def __init__(self, initial_screen: Screen[None]) -> None:
        super().__init__()
        self._initial_screen = initial_screen
        self.startup_config = StartupConfig(context="dev", namespace="default")
        self.resolved_startup_config: StartupConfig | None = self.startup_config
        self.port_forwards = PortForwardManager()
        self.copied: list[str] = []
        self.notifications: list[tuple[str, str]] = []

    def on_mount(self) -> None:
        self.push_screen(self._initial_screen)

    def is_read_only(self, _context: str | None = None) -> bool:
        return False

    @override
    def copy_to_clipboard(self, text: str) -> None:
        self.copied.append(text)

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


async def _settle(pilot: Any, turns: int = 3) -> None:
    for _ in range(turns):
        await pilot.pause()


def _cell_text(value: object) -> str:
    return value.plain if isinstance(value, Text) else str(value)


def _static_text(widget: Static) -> str:
    rendered = widget.render()
    return rendered.plain if isinstance(rendered, Text) else str(rendered)


def _table_rows(table: DataTable[str | Text]) -> list[tuple[str, str]]:
    return [
        (
            _cell_text(table.get_cell_at(Coordinate(row, 0))),
            _cell_text(table.get_cell_at(Coordinate(row, 1))),
        )
        for row in range(table.row_count)
    ]


def _column_labels(table: DataTable[str | Text]) -> list[str]:
    return [col.label.plain for col in table.ordered_columns]


async def test_manifest_screen_toggle_managed_fields_and_search() -> None:
    clean = "apiVersion: v1\nkind: Pod\nmetadata:\n  name: demo-pod\n"
    raw = (
        "apiVersion: v1\nkind: Pod\nmetadata:\n  name: demo-pod\n"
        "  managedFields:\n    - manager: kubectl\n"
    )
    screen = ManifestScreen(
        yaml_content=clean,
        raw_yaml_content=raw,
        resource_name="demo-pod",
    )
    app = _ViewerTestApp(screen)
    async with app.run_test() as pilot:
        await _settle(pilot)
        assert screen.check_action("toggle_managed_fields", ()) is True
        assert screen._panel.border_title == "YAML — demo-pod"
        assert "managedFields" not in screen._yaml

        await pilot.press("slash")
        await pilot.press(*"managedfields")
        await pilot.press("enter")
        await _settle(pilot)
        assert screen._matches == []

        await pilot.press("m")
        await _settle(pilot)
        assert screen._panel.border_title == "YAML (full) — demo-pod"
        assert "managedFields" in screen._yaml
        assert len(screen._matches) == 1

        await pilot.press("m")
        await _settle(pilot)
        assert screen._panel.border_title == "YAML — demo-pod"
        assert "managedFields" not in screen._yaml
        assert screen._matches == []


async def test_manifest_screen_disables_toggle_without_distinct_raw_yaml() -> None:
    yaml_text = "apiVersion: v1\nkind: Pod\n"
    for raw in (None, yaml_text):
        screen = ManifestScreen(
            yaml_content=yaml_text,
            raw_yaml_content=raw,
            resource_name="demo-pod",
        )
        app = _ViewerTestApp(screen)
        async with app.run_test() as pilot:
            await _settle(pilot)
            assert screen.check_action("toggle_managed_fields", ()) is False
            await pilot.press("m")
            await _settle(pilot)
            assert screen._show_managed_fields is False
            assert screen._panel.border_title == "YAML — demo-pod"


async def test_manifest_screen_custom_syntax_and_kind_label() -> None:
    screen = ManifestScreen(
        yaml_content="release notes line 1\n",
        resource_name="my-release",
        syntax_name="text",
        kind_label="Notes",
    )
    app = _ViewerTestApp(screen)
    async with app.run_test() as pilot:
        await _settle(pilot)
        assert screen._panel.border_title == "Notes — my-release"
        assert isinstance(screen._syntax, Syntax)
        assert screen._syntax.lexer is not None
        assert screen._syntax.lexer.name is not None
        assert screen._syntax.lexer.name.lower() == "text only"
        breadcrumb = _static_text(screen.query_one("#breadcrumb", Static))
        assert "notes" in breadcrumb.lower()
        assert "my-release" in breadcrumb


async def test_manifest_screen_reload_pair_fn() -> None:
    calls = 0
    states = [
        (
            "apiVersion: v1\nname: v2\n",
            "apiVersion: v1\nname: v2\nmanagedFields: [a]\n",
        ),
        (
            "apiVersion: v1\nname: v3\n",
            "apiVersion: v1\nname: v3\n",
        ),
    ]

    async def reload_pair() -> tuple[str, str]:
        nonlocal calls
        pair = states[calls]
        calls += 1
        return pair

    screen = ManifestScreen(
        yaml_content="apiVersion: v1\nname: v1\n",
        raw_yaml_content="apiVersion: v1\nname: v1\nmanagedFields: [old]\n",
        resource_name="demo",
        reload_pair_fn=reload_pair,
    )
    app = _ViewerTestApp(screen)
    async with app.run_test() as pilot:
        await _settle(pilot)
        assert screen.check_action("reload", ()) is True

        await pilot.press("m")
        await _settle(pilot)
        assert screen._panel.border_title == "YAML (full) — demo"

        await pilot.press("r")
        await _settle(pilot, 5)
        assert calls == 1
        assert "name: v2" in screen._yaml
        assert "managedFields: [a]" in screen._yaml
        assert screen._panel.border_title == "YAML (full) — demo"

        await pilot.press("r")
        await _settle(pilot, 5)
        assert calls == 2
        assert screen._show_managed_fields is False
        assert screen.check_action("toggle_managed_fields", ()) is False
        assert screen._panel.border_title == "YAML — demo"
        assert "name: v3" in screen._yaml


async def test_secret_decode_screen_masking_search_reveal_detail_and_copy() -> None:
    raw_secret: dict[str, object] = {
        "data": {
            "api_token": base64.b64encode(b"ultra-secret-value").decode("ascii"),
            "blob": base64.b64encode(b"\xff\xfe\x00\x01").decode("ascii"),
        },
        "stringData": {
            "db_pass": "hunter2-pass",
        },
    }
    screen = SecretDecodeScreen(raw_secret=raw_secret, resource_name="app-creds")
    app = _ViewerTestApp(screen)
    async with app.run_test() as pilot:
        await _settle(pilot)
        table = screen.query_one("#secret-table", DataTable)
        assert _column_labels(table) == ["Key", "Value"]
        assert screen._panel.border_title == "Secret — app-creds"
        assert screen._detail_panel.display is False

        assert _table_rows(table) == [
            ("api_token", _MASK),
            ("blob", "<binary: 4 bytes>"),
            ("db_pass", _MASK),
        ]

        # Detail pane respects mask by default.
        await pilot.press("d")
        await _settle(pilot)
        assert screen._detail_panel.display is True
        detail_widget = screen.query_one("#secret-detail-content", Static)
        assert _MASK in _static_text(detail_widget)
        assert "ultra-secret-value" not in _static_text(detail_widget)

        # Copy on masked entry copies real decoded value without leaking mask literal.
        await pilot.press("y")
        await _settle(pilot)
        assert app.copied == ["ultra-secret-value"]

        # Search must NOT match hidden secret values (no oracle leak).
        await pilot.press("slash")
        screen._search.value = "ultra-secret"
        await pilot.press("enter")
        await _settle(pilot)
        assert _table_rows(table) == []

        # Search MUST match key names even while masked (search bar stays open after Enter).
        screen._search.value = "db_pass"
        await _settle(pilot)
        assert _table_rows(table) == [("db_pass", _MASK)]

        # Clear search.
        screen._search.value = ""
        await _settle(pilot)
        assert len(_table_rows(table)) == 3

        # Space reveals only the highlighted key (api_token).
        await pilot.press("g", "space")
        await _settle(pilot)
        assert _table_rows(table) == [
            ("api_token", "ultra-secret-value"),
            ("blob", "<binary: 4 bytes>"),
            ("db_pass", _MASK),
        ]
        assert "ultra-secret-value" in _static_text(detail_widget)

        # Space again re-masks api_token.
        await pilot.press("space")
        await _settle(pilot)
        assert _table_rows(table)[0] == ("api_token", _MASK)
        assert "ultra-secret-value" not in _static_text(detail_widget)

        # Enter reveals highlighted key via DataTable.RowSelected.
        await pilot.press("enter")
        await _settle(pilot)
        assert _table_rows(table)[0] == ("api_token", "ultra-secret-value")

        # Navigate to binary entry and copy warns without copying.
        await pilot.press("j", "y")
        await _settle(pilot)
        assert app.copied == ["ultra-secret-value"]
        assert app.notifications[-1][1] == "warning"
        assert "binary" in app.notifications[-1][0].lower()

        # Reveal all with v allows searching hidden values; masking again removes matches.
        await pilot.press("v")
        await _settle(pilot)
        assert _table_rows(table) == [
            ("api_token", "ultra-secret-value"),
            ("blob", "<binary: 4 bytes>"),
            ("db_pass", "hunter2-pass"),
        ]
        screen._search.value = "hunter2"
        await _settle(pilot)
        assert _table_rows(table) == [("db_pass", "hunter2-pass")]

        await pilot.press("v")
        await _settle(pilot)
        assert _table_rows(table) == []

        # Re-reveal all and use space to mask just one key while others stay revealed.
        screen._search.value = ""
        await _settle(pilot)
        await pilot.press("v", "G", "space")
        await _settle(pilot)
        assert _table_rows(table) == [
            ("api_token", "ultra-secret-value"),
            ("blob", "<binary: 4 bytes>"),
            ("db_pass", _MASK),
        ]


async def test_configmap_data_screen_lists_filters_previews_and_copies() -> None:
    multiline = "server:\n  port: 8080\n  host: 0.0.0.0"
    raw_configmap: dict[str, object] = {
        "data": {
            "app.yaml": multiline,
            "mode": "production",
        },
        "binaryData": {
            "icon.bin": base64.b64encode(b"\x89PNG\r\n").decode("ascii"),
        },
    }
    screen = ConfigMapDataScreen(raw_configmap=raw_configmap, resource_name="app-cfg")
    app = _ViewerTestApp(screen)
    async with app.run_test() as pilot:
        await _settle(pilot)
        table = screen.query_one("#configmap-table", DataTable)
        assert _column_labels(table) == ["Key", "Preview"]
        assert screen._panel.border_title == "ConfigMap — app-cfg"
        assert screen._detail_panel.display is True

        rows = _table_rows(table)
        assert [key for key, _ in rows] == ["app.yaml", "icon.bin", "mode"]
        assert "\n" not in rows[0][1]
        assert "server:" in rows[0][1]
        assert rows[1][1] == "<binary: 6 bytes>"

        detail_widget = screen.query_one("#configmap-detail-content", Static)
        assert multiline in _static_text(detail_widget)

        # Copy full multiline value.
        await pilot.press("y")
        await _settle(pilot)
        assert app.copied == [multiline]

        # Navigate to binary entry and copy warns without copying.
        await pilot.press("j", "y")
        await _settle(pilot)
        assert app.copied == [multiline]
        assert app.notifications[-1][1] == "warning"

        # Filter by value.
        await pilot.press("slash")
        await pilot.press(*"production")
        await pilot.press("enter")
        await _settle(pilot)
        assert _table_rows(table) == [("mode", "production")]

        # Filter by key.
        screen._search.value = "icon.bin"
        await _settle(pilot)
        assert _table_rows(table) == [("icon.bin", "<binary: 6 bytes>")]
