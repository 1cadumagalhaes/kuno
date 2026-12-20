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
from kuno.k8s.resources import (
    decode_secret_entries,
    format_configmap_entries,
    render_event_details,
)
from kuno.models import EventSummary
from kuno.ui.chrome import KunoScreen
from kuno.ui.table import ColumnDef, TableSync

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Mapping

    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.events import Key
    from textual.theme import Theme
    from textual.widget import Widget

    from kuno.k8s.client import WatchEvent

_KEY_RE = re.compile(r"^\s*(?:-\s+)?[\w\"'][^:]*:")
_MASK = "••••••••"
_PREVIEW_LIMIT = 80
_SCROLL_BINDINGS: tuple[BindingType, ...] = (
    ("j", "scroll('down')", ""),
    ("k", "scroll('up')", ""),
    ("h", "scroll('left')", ""),
    ("l", "scroll('right')", ""),
    ("g", "edge('top')", "Top"),
    ("G", "edge('bottom')", "Bottom"),
)
_EVENT_COLUMNS: tuple[ColumnDef[EventSummary], ...] = (
    ColumnDef(
        "Type",
        7,
        "type",
        lambda event: (
            ("Warning", "bold yellow") if event.event_type == "Warning" else event.event_type
        ),
    ),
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


def _single_line_preview(value: str, limit: int = _PREVIEW_LIMIT) -> str:
    collapsed = " ".join(value.splitlines()) if "\n" in value or "\r" in value else value
    return collapsed if len(collapsed) <= limit else f"{collapsed[: limit - 3]}..."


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
        ("m", "toggle_managed_fields", "Managed"),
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
        raw_yaml_content: str | None = None,
        syntax_name: str = "yaml",
        kind_label: str = "YAML",
        reload_pair_fn: Callable[[], Awaitable[tuple[str, str]]] | None = None,
    ) -> None:
        super().__init__()
        self._kind = kind_label
        self._base_kind = kind_label
        self._syntax_name = syntax_name
        self._resource = resource_name
        self._clean_yaml = yaml_content
        self._raw_yaml = raw_yaml_content
        self._show_managed_fields = False
        self._yaml = yaml_content
        self._reload_fn = reload_fn
        self._reload_pair_fn = reload_pair_fn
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
                self._yaml,
                self._syntax_name,
                theme=theme,
                line_numbers=True,
                highlight_lines=marks,
            )
            self._output.update(self._syntax)
        if line is not None:
            self._panel.scroll_to(y=max(line - 2, 0), animate=False)

    def _on_theme(self, _theme: Theme) -> None:
        """Re-render the syntax block so it picks up the new theme colours."""
        self.reveal(self._highlight)

    def _has_managed_fields_toggle(self) -> bool:
        return self._raw_yaml is not None and self._raw_yaml != self._clean_yaml

    def _apply_yaml_content(self) -> None:
        self._yaml = (
            self._raw_yaml
            if self._show_managed_fields and self._raw_yaml is not None
            else self._clean_yaml
        )
        self._lines = self._yaml.splitlines()
        self._keys = [i for i, line in enumerate(self._lines) if _KEY_RE.match(line)]
        self._key_cursor = -1
        self._syntax = None
        title_kind = f"{self._base_kind} (full)" if self._show_managed_fields else self._base_kind
        self._panel.border_title = f"{title_kind} — {self._resource}"
        self.apply_search(self._search.value.strip().lower())

    @override
    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "toggle_managed_fields":
            return self._has_managed_fields_toggle()
        if action == "reload":
            return self._reload_fn is not None or self._reload_pair_fn is not None
        return True

    def action_toggle_managed_fields(self) -> None:
        if not self._has_managed_fields_toggle():
            return
        self._show_managed_fields = not self._show_managed_fields
        self._apply_yaml_content()

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self._yaml)
        self.notify("Copied YAML")

    @work(exclusive=True, group="manifest-reload")
    async def action_reload(self) -> None:
        if self._reload_pair_fn is not None:
            try:
                clean, raw = await self._reload_pair_fn()
            except KubeApiError as error:
                self.notify(str(error), severity="error")
                return
            self._clean_yaml = clean
            self._raw_yaml = raw
            if not self._has_managed_fields_toggle():
                self._show_managed_fields = False
            self._apply_yaml_content()
            self.refresh_bindings()
            self.notify("Reloaded YAML")
            return
        if self._reload_fn is None:
            return
        try:
            content = await self._reload_fn()
        except KubeApiError as error:
            self.notify(str(error), severity="error")
            return
        self._clean_yaml = content
        self._show_managed_fields = False
        self._apply_yaml_content()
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
        ("w", "toggle_warnings", "Warnings"),
        ("d", "toggle_detail", "Detail"),
        ("j", "move(1)", ""),
        ("k", "move(-1)", ""),
        ("g", "edge('top')", "Top"),
        ("G", "edge('bottom')", "Bottom"),
    ]

    def __init__(
        self,
        *,
        events: list[EventSummary],
        title: str,
        loading: bool = False,
        warnings_only: bool = False,
    ) -> None:
        super().__init__()
        self._kind = "Events"
        self._resource = title
        self._loading = loading
        self.warnings_only = warnings_only
        self._watch_live = False
        self._all = list(events)
        self._events = self._filter_events("")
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
        self._update_border_title()
        self._table.cursor_type = "row"
        self._table.zebra_stripes = True
        self._detail_panel.border_title = "Detail"
        self._detail_panel.display = False
        self._sync.setup_columns(26, _EVENT_COLUMNS, lambda event: event.name)
        self.sync_rows()

    def _update_border_title(self) -> None:
        title = f"{self._kind} — {self._resource}"
        if self.warnings_only:
            title = f"{title} \\[Warnings]"
        if self._watch_live:
            title = f"{title} · live"
        self._panel.border_title = title

    def _filter_events(self, term: str) -> list[EventSummary]:
        return [
            event
            for event in self._all
            if (not self.warnings_only or event.event_type == "Warning")
            and (not term or term in _haystack(event))
        ]

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.show_row(event.cursor_row)

    @override
    def apply_search(self, term: str) -> None:
        self._events = self._filter_events(term)
        self.sync_rows()
        self._match_status.update(
            f"{len(self._events)}/{len(self._all)}" if term or self.warnings_only else ""
        )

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
            self._events = self._filter_events(term)
            return
        self.apply_search(term)

    def start_watch(
        self,
        stream_factory: Callable[[], AsyncIterator[WatchEvent]],
        parse_event: Callable[[Mapping[str, object]], EventSummary | None],
    ) -> None:
        """Stream live watch events into the table until stopped or errored."""
        self._watch_events(stream_factory, parse_event)

    def _apply_watch_event(self, event_type: str, summary: EventSummary) -> None:
        if event_type == "DELETED":
            self._all = [event for event in self._all if event.name != summary.name]
        else:
            updated = [event for event in self._all if event.name != summary.name]
            updated.append(summary)
            updated.sort(key=lambda event: (-(event.age_seconds or 0), event.name))
            self._all = updated
        term = self._search.value.strip().lower()
        if self.is_mounted:
            self.apply_search(term)
        else:
            self._events = self._filter_events(term)

    @work(exclusive=True, group="events-watch")
    async def _watch_events(
        self,
        stream_factory: Callable[[], AsyncIterator[WatchEvent]],
        parse_event: Callable[[Mapping[str, object]], EventSummary | None],
    ) -> None:
        self._watch_live = True
        if self.is_mounted:
            self._update_border_title()
        try:
            async for watch_event in stream_factory():
                if watch_event.event_type == "ERROR":
                    break
                summary = parse_event(watch_event.obj)
                if summary is None:
                    continue
                self._apply_watch_event(watch_event.event_type, summary)
        except KubeApiError:
            self._watch_live = False
        finally:
            self._watch_live = False
            if self.is_attached:
                self._update_border_title()

    def show_row(self, row: int) -> None:
        if 0 <= row < len(self._events):
            self._detail.update(render_event_details(self._events[row]))
        else:
            self._detail.update(self._empty_detail())

    def action_toggle_warnings(self) -> None:
        self.warnings_only = not self.warnings_only
        self._update_border_title()
        self.apply_search(self._search.value.strip().lower())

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


_KeyValueEntry = tuple[str, str, bool]


class _KeyValueScreen(SearchableScreen):
    """Shared table + detail pane scaffold for Secret and ConfigMap entry viewers."""

    def __init__(
        self,
        *,
        kind: str,
        resource_name: str,
        entries: list[_KeyValueEntry],
        value_column_name: str,
        table_id: str,
        detail_id: str,
        detail_panel_id: str,
        show_detail_by_default: bool,
    ) -> None:
        super().__init__()
        self._kind = kind
        self._resource = resource_name
        self._value_column_name = value_column_name
        self._show_detail_by_default = show_detail_by_default
        self._all: list[_KeyValueEntry] = list(entries)
        self._entries: list[_KeyValueEntry] = list(entries)
        self._table = DataTable[str | Text](id=table_id, classes="main-panel")
        self._sync = TableSync[_KeyValueEntry](self._table)
        self._panel = self._table
        self._detail = Static("(no entry selected)", id=detail_id, markup=False)
        self._detail_panel = Vertical(
            ScrollableContainer(self._detail), id=detail_panel_id, classes="side-panel"
        )

    def _format_table_value(self, entry: _KeyValueEntry) -> str:
        return _single_line_preview(entry[1])

    def _format_detail_value(self, entry: _KeyValueEntry) -> str:
        return entry[1]

    @override
    def compose(self) -> ComposeResult:
        yield from self.compose_header()
        yield self._controls
        with Horizontal(classes="viewer-body"):
            yield self._table
            yield self._detail_panel
        yield Footer()

    @override
    def on_mount(self) -> None:
        super().on_mount()
        self._table.cursor_type = "row"
        self._table.zebra_stripes = True
        self._detail_panel.border_title = "Detail"
        self._detail_panel.display = self._show_detail_by_default
        columns: tuple[ColumnDef[_KeyValueEntry], ...] = (
            ColumnDef(self._value_column_name, None, "value", self._format_table_value),
        )
        self._sync.setup_columns(28, columns, lambda entry: entry[0])
        first_column = next(iter(self._table.ordered_columns), None)
        if first_column is not None:
            first_column.label = Text("Key")
        self.sync_rows()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.show_row(event.cursor_row)

    def sync_rows(self) -> None:
        self._sync.sync(self._entries, lambda entry: entry[0], set())
        self.show_row(self._table.cursor_row)

    def _selected_entry(self) -> _KeyValueEntry | None:
        row = self._table.cursor_row
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def show_row(self, row: int) -> None:
        if 0 <= row < len(self._entries):
            entry = self._entries[row]
            self._detail.update(f"{entry[0]}\n\n{self._format_detail_value(entry)}")
        else:
            self._detail.update("(no entry selected)")

    def action_copy(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        key, value, is_binary = entry
        if is_binary:
            self.notify(f"Cannot copy binary value for {key}", severity="warning")
            return
        self.app.copy_to_clipboard(value)
        self.notify(f"Copied {key}")

    def action_move(self, step: int) -> None:
        if self._entries:
            row = max(0, min(self._table.cursor_row + step, len(self._entries) - 1))
            self._table.move_cursor(row=row, animate=False)

    @override
    def action_edge(self, edge: str) -> None:
        last = max(len(self._entries) - 1, 0)
        self._table.move_cursor(row=0 if edge == "top" else last, animate=False)


class SecretDecodeScreen(_KeyValueScreen):
    """Secret key/value viewer with masking by default and safe search."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("v", "toggle_reveal_all", "Reveal all"),
        ("space", "toggle_reveal", "Reveal"),
        ("y", "copy", "Copy"),
        ("d", "toggle_detail", "Detail"),
        ("j", "move(1)", ""),
        ("k", "move(-1)", ""),
        ("g", "edge('top')", "Top"),
        ("G", "edge('bottom')", "Bottom"),
    ]

    def __init__(self, *, raw_secret: Mapping[str, object], resource_name: str) -> None:
        self._reveal_all = False
        self._revealed_keys: set[str] = set()
        super().__init__(
            kind="Secret",
            resource_name=resource_name,
            entries=decode_secret_entries(raw_secret),
            value_column_name="Value",
            table_id="secret-table",
            detail_id="secret-detail-content",
            detail_panel_id="secret-detail-panel",
            show_detail_by_default=False,
        )

    def _is_revealed(self, key: str) -> bool:
        return self._reveal_all or key in self._revealed_keys

    def _display_value(self, entry: _KeyValueEntry) -> str:
        key, value, is_binary = entry
        if is_binary or self._is_revealed(key):
            return value
        return _MASK

    @override
    def _format_table_value(self, entry: _KeyValueEntry) -> str:
        return _single_line_preview(self._display_value(entry))

    @override
    def _format_detail_value(self, entry: _KeyValueEntry) -> str:
        return self._display_value(entry)

    def _matches_entry(self, entry: _KeyValueEntry, term: str) -> bool:
        if not term:
            return True
        key, value, is_binary = entry
        if term in key.lower():
            return True
        if is_binary:
            return term in value.lower()
        return self._is_revealed(key) and term in value.lower()

    @override
    def apply_search(self, term: str) -> None:
        self._entries = [entry for entry in self._all if self._matches_entry(entry, term)]
        self.sync_rows()
        self._match_status.update(f"{len(self._entries)}/{len(self._all)}" if term else "")

    def _toggle_key(self, key: str) -> None:
        if self._reveal_all:
            self._reveal_all = False
            self._revealed_keys = {entry[0] for entry in self._all if entry[0] != key}
        elif key in self._revealed_keys:
            self._revealed_keys.remove(key)
        else:
            self._revealed_keys.add(key)
        self.apply_search(self._search.value.strip().lower())

    def action_toggle_reveal(self) -> None:
        entry = self._selected_entry()
        if entry is not None:
            self._toggle_key(entry[0])

    def action_toggle_reveal_all(self) -> None:
        self._reveal_all = not self._reveal_all
        self._revealed_keys.clear()
        self.apply_search(self._search.value.strip().lower())

    def action_toggle_detail(self) -> None:
        self._detail_panel.display = not self._detail_panel.display
        self.show_row(self._table.cursor_row)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key.value is not None:
            self._toggle_key(event.row_key.value)


class ConfigMapDataScreen(_KeyValueScreen):
    """ConfigMap key/value viewer with single-line previews and full detail pane."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("y", "copy", "Copy"),
        ("j", "move(1)", ""),
        ("k", "move(-1)", ""),
        ("g", "edge('top')", "Top"),
        ("G", "edge('bottom')", "Bottom"),
    ]

    def __init__(self, *, raw_configmap: Mapping[str, object], resource_name: str) -> None:
        super().__init__(
            kind="ConfigMap",
            resource_name=resource_name,
            entries=format_configmap_entries(raw_configmap),
            value_column_name="Preview",
            table_id="configmap-table",
            detail_id="configmap-detail-content",
            detail_panel_id="configmap-detail-panel",
            show_detail_by_default=True,
        )

    @override
    def apply_search(self, term: str) -> None:
        self._entries = [
            entry
            for entry in self._all
            if not term or term in entry[0].lower() or term in entry[1].lower()
        ]
        self.sync_rows()
        self._match_status.update(f"{len(self._entries)}/{len(self._all)}" if term else "")
