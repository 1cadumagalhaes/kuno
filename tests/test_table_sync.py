"""Tests for TableSync's cell-level diffing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich.text import Text
from textual.app import App, ComposeResult
from textual.coordinate import Coordinate
from textual.widgets import DataTable
from typing_extensions import override

from kuno.ui.table import CellSpec, ColumnDef, TableSync, cell_to_renderable

if TYPE_CHECKING:
    import pytest


@dataclass(frozen=True)
class Row:
    """One table row for the sync tests."""

    name: str
    ready: str
    status: str


class Table(DataTable[str | Text]):
    """A concrete DataTable, so queries need no type argument."""


class TableApp(App[None]):
    """Host app for a single table."""

    @override
    def compose(self) -> ComposeResult:
        yield Table(id="table")


def _name_cell(row: Row) -> CellSpec:
    return (row.name, "bold")


def _plain_name_cell(row: Row) -> CellSpec:
    return row.name


def _ready_cell(row: Row) -> CellSpec:
    return (row.ready, "green")


def _status_cell(row: Row) -> CellSpec:
    return row.status


def _columns() -> list[ColumnDef[Row]]:
    return [
        ColumnDef[Row]("Ready", 6, "ready", _ready_cell),
        ColumnDef[Row]("Status", 10, "status", _status_cell),
    ]


_ROWS = [
    Row("pod-a", "1/1", "Running"),
    Row("pod-b", "0/1", "Pending"),
    Row("pod-c", "1/1", "Running"),
]


def _key(row: Row) -> str:
    return row.name


def _spy_updates(monkeypatch: pytest.MonkeyPatch, table: Table) -> list[Coordinate]:
    coordinates: list[Coordinate] = []
    original = table.update_cell_at

    def spy(coordinate: Coordinate, value: str | Text, *, update_width: bool = False) -> None:
        coordinates.append(coordinate)
        original(coordinate, value, update_width=update_width)

    monkeypatch.setattr(table, "update_cell_at", spy)
    return coordinates


def test_cell_to_renderable_wraps_tuples_in_styled_text() -> None:
    assert cell_to_renderable("plain") == "plain"

    styled = cell_to_renderable(("ready", "green"))

    assert isinstance(styled, Text)
    assert styled.plain == "ready"
    assert styled.style == "green"


async def test_setup_columns_builds_the_name_column_first() -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)

        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_name_cell)
        await pilot.pause()

        assert list(table.columns) == ["name", "ready", "status"]
        columns = list(table.columns.values())
        assert [column.label.plain for column in columns] == ["Name", "Ready", "Status"]
        assert [column.width for column in columns] == [20, 6, 10]


async def test_sync_rewrites_no_cells_when_styled_tuples_are_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_name_cell)
        coordinates = _spy_updates(monkeypatch, table)

        assert sync.sync(_ROWS, key_fn=_key, pending=set()) is None
        await pilot.pause()
        coordinates.clear()

        assert sync.sync(_ROWS, key_fn=_key, pending=set()) is None
        await pilot.pause()

        assert coordinates == []
        assert table.row_count == 3


async def test_sync_redraws_only_the_cell_that_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_name_cell)
        sync.sync(_ROWS, key_fn=_key, pending=set())
        coordinates = _spy_updates(monkeypatch, table)
        changed = [
            Row("pod-a", "1/1", "Running"),
            Row("pod-b", "1/1", "Pending"),
            Row("pod-c", "1/1", "Running"),
        ]

        assert sync.sync(changed, key_fn=_key, pending=set()) is None
        await pilot.pause()

        assert coordinates == [Coordinate(1, 1)]
        ready_cell = table.get_row_at(1)[1]
        assert isinstance(ready_cell, Text)
        assert ready_cell.plain == "1/1"
        assert ready_cell.style == "green"


async def test_sync_reorders_rows_without_touching_cells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_name_cell)
        sync.sync(_ROWS, key_fn=_key, pending=set())
        coordinates = _spy_updates(monkeypatch, table)

        assert sync.sync(list(reversed(_ROWS)), key_fn=_key, pending=set()) is None
        await pilot.pause()

        assert coordinates == []
        assert table.row_count == 3
        assert list(table.columns) == ["name", "ready", "status"]
        assert [str(table.get_row_at(index)[0]) for index in range(3)] == [
            "pod-c",
            "pod-b",
            "pod-a",
        ]


async def test_sync_marks_pending_rows_as_deleting_and_keeps_their_style(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_name_cell)
        sync.sync(_ROWS, key_fn=_key, pending=set())
        coordinates = _spy_updates(monkeypatch, table)

        sync.sync(_ROWS, key_fn=_key, pending={"pod-a"})
        await pilot.pause()

        name_cell = table.get_row_at(0)[0]
        assert isinstance(name_cell, Text)
        assert name_cell.plain == "pod-a (deleting)"
        assert name_cell.style == "bold"
        assert coordinates == [Coordinate(0, 0)]

        coordinates.clear()
        sync.sync(_ROWS, key_fn=_key, pending={"pod-a"})
        await pilot.pause()
        assert coordinates == []

        sync.sync(_ROWS, key_fn=_key, pending=set())
        await pilot.pause()

        assert coordinates == [Coordinate(0, 0)]
        cleared = table.get_row_at(0)[0]
        assert isinstance(cleared, Text)
        assert cleared.plain == "pod-a"
        assert cleared.style == "bold"


async def test_sync_marks_pending_rows_without_style_as_plain_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_plain_name_cell)
        sync.sync(_ROWS, key_fn=_key, pending=set())
        coordinates = _spy_updates(monkeypatch, table)

        sync.sync(_ROWS, key_fn=_key, pending={"pod-b"})
        await pilot.pause()

        assert table.get_row_at(1)[0] == "pod-b (deleting)"
        assert coordinates == [Coordinate(1, 0)]


async def test_sync_reports_the_first_removed_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_name_cell)
        sync.sync(_ROWS, key_fn=_key, pending=set())
        coordinates = _spy_updates(monkeypatch, table)

        removed = sync.sync(_ROWS[1:], key_fn=_key, pending=set())
        await pilot.pause()

        assert removed == "pod-a"
        assert coordinates == []
        assert table.row_count == 2
        assert str(table.get_row_at(0)[0]) == "pod-b"


async def test_sync_drops_duplicate_keys() -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        sync.setup_columns(name_width=20, columns=_columns(), name_extractor=_name_cell)

        sync.sync([_ROWS[0], _ROWS[0]], key_fn=_key, pending=set())
        await pilot.pause()

        assert table.row_count == 1


async def test_sync_seeds_auto_width_columns_before_idle() -> None:
    app = TableApp()
    async with app.run_test():
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        auto_columns = [
            ColumnDef[Row]("Group", None, "group", _ready_cell),
            ColumnDef[Row]("Scope", None, "scope", _status_cell),
        ]
        sync.setup_columns(name_width=24, columns=auto_columns, name_extractor=_name_cell)

        sync.sync(
            [Row("applications.argoproj.io", "argoproj.io", "Namespaced")],
            key_fn=_key,
            pending=set(),
        )

        assert "argoproj.io" in table.render_line(1).text


async def test_sync_updates_auto_width_columns_on_cell_change() -> None:
    app = TableApp()
    async with app.run_test() as pilot:
        table = app.query_one("#table", Table)
        sync: TableSync[Row] = TableSync(table)
        auto_columns = [ColumnDef[Row]("Value", None, "value", _status_cell)]
        sync.setup_columns(name_width=16, columns=auto_columns, name_extractor=_name_cell)

        sync.sync([Row("token", "", "••••••••")], key_fn=_key, pending=set())
        await pilot.pause()

        sync.sync([Row("token", "", "super-secret-value-42")], key_fn=_key, pending=set())
        assert "super-secret-value-42" in table.render_line(1).text
        await pilot.pause()
        assert "super-secret-value-42" in table.render_line(1).text
