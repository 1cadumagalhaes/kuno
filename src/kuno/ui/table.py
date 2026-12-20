"""Cell-level diffing for Textual data tables."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, TypeAlias, TypeVar

from rich.cells import cell_len
from rich.text import Text
from textual.coordinate import Coordinate

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence, Set

    from textual.widgets import DataTable

CellSpec: TypeAlias = str | tuple[str, str]
"""A cell as plain text, or as ``(plain_text, style)``."""

RowT = TypeVar("RowT")


def _plain_text(spec: CellSpec) -> str:
    """Return the plain text portion of a cell spec."""
    return spec[0] if isinstance(spec, tuple) else spec


def cell_to_renderable(spec: CellSpec) -> str | Text:
    """Convert a cell spec into something a DataTable can hold."""
    if isinstance(spec, tuple):
        plain, style = spec
        return Text(plain, style=style)
    return spec


@dataclass(frozen=True, slots=True)
class ColumnDef(Generic[RowT]):
    """A table column and the cell it extracts from a row."""

    name: str
    width: int | None
    key: str
    extractor: Callable[[RowT], CellSpec]


class TableSync(Generic[RowT]):
    """Keep a DataTable in step with a row list, touching only changed cells."""

    def __init__(self, table: DataTable[str | Text]) -> None:
        self.table = table
        self._columns: list[ColumnDef[RowT]] = []
        self._name_extractor: Callable[[RowT], CellSpec] | None = None
        self._rendered_cells: dict[str, list[CellSpec]] = {}
        self._ordered_keys: list[str] = []

    def setup_columns(
        self,
        name_width: int,
        columns: Sequence[ColumnDef[RowT]],
        name_extractor: Callable[[RowT], CellSpec],
    ) -> None:
        """Build the column layout used by every later sync."""
        self._columns = list(columns)
        self._name_extractor = name_extractor
        self._rendered_cells.clear()
        self._ordered_keys.clear()
        self.table.clear(columns=True)
        self.table.add_column("Name", width=name_width, key="name")
        for column in self._columns:
            self.table.add_column(column.name, width=column.width, key=column.key)

    def sync(
        self,
        items: Sequence[RowT],
        key_fn: Callable[[RowT], str],
        pending: Set[str],
    ) -> str | None:
        """Apply a row list, returning the key of a removed row if one went away."""
        rows: dict[str, RowT] = {}
        order: list[str] = []
        for item in items:
            key = key_fn(item)
            if key in rows:
                continue
            rows[key] = item
            order.append(key)

        removed = next((key for key in self._ordered_keys if key not in rows), None)
        if order == self._ordered_keys:
            self._update_changed(rows, pending)
        else:
            self._replace_all(rows, order, pending)
        return removed

    def _row_specs(self, item: RowT, key: str, pending: Set[str]) -> list[CellSpec]:
        name_extractor = self._name_extractor
        name_spec: CellSpec = key if name_extractor is None else name_extractor(item)
        if key in pending:
            name_spec = _deleting_spec(name_spec)
        specs: list[CellSpec] = [name_spec]
        specs.extend(column.extractor(item) for column in self._columns)
        return specs

    def _sync_auto_widths(self, rendered: dict[str, list[CellSpec]]) -> None:
        for column_index, column in enumerate(self.table.ordered_columns):
            if not column.auto_width:
                continue
            max_width = max(
                (cell_len(_plain_text(specs[column_index])) for specs in rendered.values()),
                default=0,
            )
            column.content_width = max(cell_len(column.label.plain), max_width)

    def _replace_all(self, rows: dict[str, RowT], order: list[str], pending: Set[str]) -> None:
        rendered: dict[str, list[CellSpec]] = {}
        with self._batch():
            self.table.clear(columns=False)
            for key in order:
                specs = self._row_specs(rows[key], key, pending)
                self.table.add_row(*(cell_to_renderable(spec) for spec in specs), key=key)
                rendered[key] = specs
            self._sync_auto_widths(rendered)
        self._rendered_cells = rendered
        self._ordered_keys = order

    def _update_changed(self, rows: dict[str, RowT], pending: Set[str]) -> None:
        ordered_columns = self.table.ordered_columns
        auto_changed = False
        with self._batch():
            for row_index, key in enumerate(self._ordered_keys):
                specs = self._row_specs(rows[key], key, pending)
                previous = self._rendered_cells.get(key, [])
                for column_index, spec in enumerate(specs):
                    if column_index < len(previous) and previous[column_index] == spec:
                        continue
                    auto = (
                        column_index < len(ordered_columns)
                        and ordered_columns[column_index].auto_width
                    )
                    self.table.update_cell_at(
                        Coordinate(row_index, column_index),
                        cell_to_renderable(spec),
                        update_width=auto,
                    )
                    if auto:
                        auto_changed = True
                self._rendered_cells[key] = specs
            if auto_changed:
                self._sync_auto_widths(self._rendered_cells)

    @contextmanager
    def _batch(self) -> Generator[None, None, None]:
        if not self.table.is_mounted:
            yield
            return
        with self.table.app.batch_update():
            yield


def _deleting_spec(spec: CellSpec) -> CellSpec:
    """Mark a name cell as being deleted, keeping any style."""
    plain, style = spec if isinstance(spec, tuple) else (spec, "")
    if "(deleting)" in plain:
        return spec
    if style:
        return (f"{plain} (deleting)", style)
    return f"{plain} (deleting)"
