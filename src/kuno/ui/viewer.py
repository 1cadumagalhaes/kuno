"""Read-only YAML, describe and events screens sharing one search bar."""

from __future__ import annotations

import re
from itertools import accumulate
from typing import TYPE_CHECKING, ClassVar

from rich.syntax import Syntax
from rich.text import Text
from textual import work
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.widgets import DataTable, Footer, Input, Static
from typing_extensions import override

from kuno.k8s.client import KubeApiError
from kuno.k8s.quantities import format_age
from kuno.k8s.resources import render_event_details
from kuno.models import EventSummary
from kuno.ui.chrome import KunoScreen
from kuno.ui.table import ColumnDef, TableSync

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.events import Key
    from textual.theme import Theme
    from textual.widget import Widget

_KEY_RE = re.compile(r"^\s*(?:-\s+)?[\w\"'][^:]*:")
_SCROLL_BINDINGS: tuple[BindingType, ...] = (
    ("j", "scroll('down')", ""),
    ("k", "scroll('up')", ""),
    ("h", "scroll('left')", ""),
    ("l", "scroll('right')", ""),
    ("g", "edge('top')", "Top"),
    ("G", "edge('bottom')", "Bottom"),
)
_EVENT_COLUMNS: tuple[ColumnDef[EventSummary], ...] = (
    ColumnDef("Type", 7, "type", lambda event: event.event_type),
    ColumnDef("Reason", 16, "reason", lambda event: event.reason),
    ColumnDef("Age", 10, "age", lambda event: format_age(event.age_seconds)),
    ColumnDef("Count", 6, "count", lambda event: str(event.count)),
    ColumnDef("Message", None, "message", lambda event: event.message),
)


def _ansi_theme(widget: Widget) -> str:
    theme = widget.app.get_theme(widget.app.theme)
    return "ansi_dark" if theme is None or theme.dark else "ansi_light"


def _haystack(event: EventSummary) -> str:
    return f"{event.event_type} {event.reason} {event.object_name} {event.message}".lower()


def _event_line(event: EventSummary) -> str:
    age = f"{format_age(event.age_seconds):>10}"
    return f"{age} {event.event_type:>7} {event.reason:<16} {event.count:>4} {event.message}"


class SearchableScreen(KunoScreen[None]):
    """Search bar, match cycling, scroll keys and crumb shared by the viewers."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("slash", "toggle_search", "Search"),
        ("n", "next_match(1)", "Next"),
        ("N", "next_match(-1)", "Previous"),
    ]

    _kind: str
    _resource: str
    _panel: Widget

    def __init__(self) -> None:
        super().__init__()
        self._search = Input(placeholder="search  (escape to close)", classes="search-input")
        self._match_status = Static("", classes="match-status")
        self._controls = Horizontal(self._search, self._match_status, classes="controls-bar")
        self._lines: list[str] = []
        self._matches: list[int] = []
        self._cursor = 0

    def on_mount(self) -> None:
        self._controls.display = False
        self.update_status()
        self.update_breadcrumb(
            [(self._kind.lower(), "breadcrumb"), (self._resource, "breadcrumb-active")]
        )
        self._panel.border_title = f"{self._kind} — {self._resource}"
        self.reveal(None)
        self._panel.focus()

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            event.stop()
            self.action_close_search()

    def action_close_search(self) -> None:
        if not self._search.has_focus:
            self.app.pop_screen()
            return
        self._controls.display = False
        self._panel.focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input is self._search:
            self.apply_search(event.value.strip().lower())

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input is self._search:
            self._panel.focus()

    def action_toggle_search(self) -> None:
        self._controls.display = not self._controls.display
        (self._search if self._controls.display else self._panel).focus()

    def action_scroll(self, axis: str) -> None:
        step = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[axis]
        self._panel.scroll_relative(x=step[0], y=step[1], animate=False)

    def action_edge(self, edge: str) -> None:
        if edge == "top":
            self._panel.scroll_home(animate=False)
        else:
            self._panel.scroll_end(animate=False)

    def apply_search(self, term: str) -> None:
        self._matches = [i for i, line in enumerate(self._lines) if term and term in line.lower()]
        self._cursor = 0
        self.reveal(self._matches[0] if self._matches else None)
        self.update_match_status()

    def reveal(self, line: int | None) -> None:
        """Highlight and scroll to one line; subclasses implement it."""

    def update_match_status(self) -> None:
        count = len(self._matches)
        self._match_status.update(f"{self._cursor + 1}/{count}" if count else "")

    def action_next_match(self, step: int) -> None:
        if self._matches:
            self._cursor = (self._cursor + step) % len(self._matches)
            self.reveal(self._matches[self._cursor])
            self.update_match_status()


class ManifestScreen(SearchableScreen):
    """Scrollable, searchable YAML manifest with key jumping."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("y", "copy", "Copy"),
        ("r", "reload", "Reload"),
        ("bracketleft", "jump_key(-1)", ""),
        Binding("bracketright", "jump_key(1)", "Next key", key_display="]"),
        *_SCROLL_BINDINGS,
    ]

    def __init__(
        self,
        *,
        yaml_content: str,
        resource_name: str,
        reload_fn: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        super().__init__()
        self._kind = "YAML"
        self._resource = resource_name
        self._yaml = yaml_content
        self._reload_fn = reload_fn
        self._lines = yaml_content.splitlines()
        self._keys = [i for i, line in enumerate(self._lines) if _KEY_RE.match(line)]
        self._key_cursor = -1
        self._highlight: int | None = None
        self._syntax: Syntax | None = None
        self._theme = ""
        self._output = Static(id="manifest-output")
        self._panel = ScrollableContainer(self._output, id="manifest-panel")

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        yield self._controls
        yield self._panel
        yield Footer()

    @override
    def on_mount(self) -> None:
        super().on_mount()
        self.app.theme_changed_signal.subscribe(self, self._on_theme)

    @override
    def reveal(self, line: int | None) -> None:
        theme = _ansi_theme(self)
        if self._syntax is None or line != self._highlight or theme != self._theme:
            self._highlight, self._theme = line, theme
            marks = set() if line is None else {line + 1}
            self._syntax = Syntax(
                self._yaml, "yaml", theme=theme, line_numbers=True, highlight_lines=marks
            )
            self._output.update(self._syntax)
        if line is not None:
            self._panel.scroll_to(y=max(line - 2, 0), animate=False)

    def _on_theme(self, _theme: Theme) -> None:
        """Re-render the syntax block so it picks up the new theme colours."""
        self.reveal(self._highlight)

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return self._reload_fn is not None if action == "reload" else True

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self._yaml)
        self.notify("Copied YAML")

    @work(exclusive=True, group="manifest-reload")
    async def action_reload(self) -> None:
        if self._reload_fn is None:
            return
        try:
            content = await self._reload_fn()
        except KubeApiError as error:
            self.notify(str(error), severity="error")
            return
        self._yaml = content
        self._lines = content.splitlines()
        self._keys = [i for i, line in enumerate(self._lines) if _KEY_RE.match(line)]
        self._key_cursor = -1
        self._syntax = None
        self.apply_search(self._search.value.strip().lower())
        self.notify("Reloaded YAML")

    def action_jump_key(self, step: int) -> None:
        if self._keys:
            self._key_cursor = (self._key_cursor + step) % len(self._keys)
            self.reveal(self._keys[self._key_cursor])


class DescribeScreen(SearchableScreen):
    """Highlighted describe output, plus an events sidebar when events exist."""

    BINDINGS: ClassVar[list[BindingType]] = [("y", "copy", "Copy"), *_SCROLL_BINDINGS]

    def __init__(
        self,
        *,
        describe_text: str,
        resource_name: str,
        events: list[EventSummary] | None = None,
    ) -> None:
        super().__init__()
        self._kind = "Describe"
        self._resource = resource_name
        self._describe = describe_text
        self._events = list(events) if events is not None else []
        self._lines = describe_text.splitlines()
        self._offsets = [0, *accumulate(len(line) + 1 for line in self._lines)]
        self._base = self._build_text()
        self._output = Static(id="describe-content", markup=False)
        self._events_output = Static(self._events_text(), id="describe-events", markup=False)
        self._events_panel = Vertical(self._events_output, id="describe-events-panel")
        self._panel = ScrollableContainer(self._output, id="describe-panel")

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        yield self._controls
        with Horizontal(id="describe-body"):
            yield self._panel
            yield self._events_panel
        yield Footer()

    @override
    def on_mount(self) -> None:
        super().on_mount()
        self._events_panel.border_title = "Events"
        self._events_panel.display = bool(self._events)

    def set_events(self, events: list[EventSummary]) -> None:
        """Populate or refresh the describe events sidebar once loaded."""
        self._events = list(events)
        self._events_output.update(self._events_text())
        self._events_panel.display = bool(self._events)

    @override
    def reveal(self, line: int | None) -> None:
        text = self._base.copy()
        if line is not None and line < len(self._lines):
            start = self._offsets[line]
            text.stylize("bold reverse", start, start + len(self._lines[line]))
            self._panel.scroll_to(y=max(line - 2, 0), animate=False)
        self._output.update(text)

    def _build_text(self) -> Text:
        text = Text()
        for line in self._lines:
            key, colon, value = line.partition(":")
            if not line.strip():
                text.append("\n")
            elif colon == "":
                text.append(f"{line}\n", style="bold bright_magenta")
            else:
                text.append(" " * (len(line) - len(line.lstrip())))
                text.append(f"{key.lstrip()}:", style="bold bright_blue")
                text.append(f"{value}\n")
        return text

    def _events_text(self) -> str:
        return "\n".join(_event_line(event) for event in self._events)

    def action_copy(self) -> None:
        extra = f"\n\nEvents:\n{self._events_text()}" if self._events else ""
        self.app.copy_to_clipboard(f"{self._describe}{extra}")
        self.notify("Copied describe")


class EventsScreen(SearchableScreen):
    """Filterable events table with a detail panel for the highlighted event."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("d", "toggle_detail", "Detail"),
        ("j", "move(1)", ""),
        ("k", "move(-1)", ""),
        ("g", "edge('top')", "Top"),
        ("G", "edge('bottom')", "Bottom"),
    ]

    def __init__(self, *, events: list[EventSummary], title: str, loading: bool = False) -> None:
        super().__init__()
        self._kind = "Events"
        self._resource = title
        self._loading = loading
        self._all = list(events)
        self._events = list(events)
        self._table = DataTable[str | Text](id="events-table")
        self._sync = TableSync[EventSummary](self._table)
        self._panel = self._table
        self._detail = Static(self._empty_detail(), id="events-detail-content", markup=False)
        self._detail_panel = Vertical(self._detail, id="events-detail-panel")

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        yield self._controls
        with Horizontal(id="events-body"):
            yield self._table
            yield self._detail_panel
        yield Footer()

    @override
    def on_mount(self) -> None:
        super().on_mount()
        self._table.cursor_type = "row"
        self._table.zebra_stripes = True
        self._detail_panel.border_title = "Detail"
        self._detail_panel.display = False
        self._sync.setup_columns(26, _EVENT_COLUMNS, lambda event: event.name)
        self.sync_rows()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.show_row(event.cursor_row)

    @override
    def apply_search(self, term: str) -> None:
        self._events = [event for event in self._all if not term or term in _haystack(event)]
        self.sync_rows()
        self._match_status.update(f"{len(self._events)}/{len(self._all)}" if term else "")

    def sync_rows(self) -> None:
        self._sync.sync(self._events, lambda event: event.name, set())
        self.show_row(self._table.cursor_row)

    def _empty_detail(self) -> str:
        return "Loading events..." if self._loading else "(no event selected)"

    def set_events(self, events: list[EventSummary]) -> None:
        """Replace the event list once an async fetch finishes."""
        self._loading = False
        self._all = list(events)
        term = self._search.value.strip().lower()
        if not self.is_mounted:
            self._events = [event for event in self._all if not term or term in _haystack(event)]
            return
        self.apply_search(term)

    def show_row(self, row: int) -> None:
        if 0 <= row < len(self._events):
            self._detail.update(render_event_details(self._events[row]))
        else:
            self._detail.update(self._empty_detail())

    def action_toggle_detail(self) -> None:
        self._detail_panel.display = not self._detail_panel.display
        self.show_row(self._table.cursor_row)

    def action_move(self, step: int) -> None:
        if self._events:
            row = max(0, min(self._table.cursor_row + step, len(self._events) - 1))
            self._table.move_cursor(row=row, animate=False)

    @override
    def action_edge(self, edge: str) -> None:
        last = max(len(self._events) - 1, 0)
        self._table.move_cursor(row=0 if edge == "top" else last, animate=False)
