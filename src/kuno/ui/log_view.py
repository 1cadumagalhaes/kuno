"""A scrollable, selectable log pane backed by a LogStore."""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.style import Style
from rich.text import Lines, Text
from textual.geometry import Size
from textual.message import Message
from textual.scroll_view import ScrollView
from textual.strip import Strip
from typing_extensions import override

from kuno.logs import LogMode, LogStore, format_parsed_plain

if TYPE_CHECKING:
    from collections.abc import Sequence

    from textual import events
    from textual.selection import Selection

    from kuno.logs import ParsedLogLine

_WRAP_CACHE_SIZE = 2_000
_HEIGHT_CACHE_SIZE = 20_000
_ROWS_COMPACT_THRESHOLD = 4_096


class LogView(ScrollView, can_focus=True, inherit_bindings=False):
    """Render a LogStore without rescanning it: only visible lines are wrapped."""

    ALLOW_SELECT = True

    class UserScrolledUp(Message):
        """Posted when mouse-wheel scroll up pauses follow mode."""

    def __init__(
        self,
        *,
        store: LogStore | None = None,
        mode: LogMode = LogMode.RAW,
        wrap: bool = False,
        name: str | None = None,
        id: str | None = None,  # noqa: A002
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes, disabled=disabled)
        self.store = LogStore() if store is None else store
        self.mode = mode
        self.wrap = wrap
        self.selected_seq: int | None = None
        self.follow_mode = True
        self._wrap_cache: OrderedDict[tuple[int, LogMode, int], Lines] = OrderedDict()
        self._heights: dict[int, int] = {}
        self._row_starts: list[int] = [0]
        self._rows_dropped = 0
        self._max_width = 0

    @override
    def on_mount(self) -> None:
        self.sync_from_store()

    def on_resize(self) -> None:
        """Re-wrap and remap rows when the viewport changes."""
        self._wrap_cache.clear()
        self._heights.clear()
        if self.wrap:
            self._recompute_rows()
        self._update_virtual_size()
        self.refresh()

    def on_mouse_scroll_up(self, _event: events.MouseScrollUp) -> None:
        """Pause follow mode when the user scrolls upward with the wheel."""
        if self.follow_mode:
            self.follow_mode = False
            self.post_message(self.UserScrolledUp())

    def append_line(self, raw: str) -> int | None:
        previous = self.store.visible_count
        seq = self.store.append(raw)
        if not self.wrap:
            self._max_width = max(self._max_width, cell_len(raw))
        self._after_change(previous, 0 if seq is None else 1)
        return seq

    def append_batch(self, lines: Sequence[str]) -> list[int]:
        previous = self.store.visible_count
        seqs = self.store.append_many(lines)
        if not self.wrap and lines:
            self._max_width = max(self._max_width, *map(cell_len, lines))
        self._after_change(previous, len(seqs))
        return seqs

    def clear(self) -> None:
        self.store.clear()
        self._wrap_cache.clear()
        self._heights.clear()
        self._row_starts, self._rows_dropped, self._max_width = [0], 0, 0
        self.selected_seq = None
        self._update_virtual_size()
        self.refresh()

    def set_filter(self, text: str) -> None:
        self.store.set_filter(text)
        self._recompute_rows()
        self._update_virtual_size()
        self.refresh()

    def set_mode(self, mode: LogMode) -> None:
        self.store.set_mode(mode)
        self.mode = mode
        self._wrap_cache.clear()
        self._heights.clear()
        self._max_width = 0
        if self.wrap:
            self._recompute_rows()
        else:
            self._row_starts, self._rows_dropped = [0], 0
            self._measure_width()
        self._update_virtual_size()
        self.refresh()

    def set_wrap(self, *, wrap: bool) -> None:
        if wrap == self.wrap:
            return
        self.wrap = wrap
        self._wrap_cache.clear()
        if wrap:
            self._heights.clear()
            self._recompute_rows()
        else:
            self._row_starts, self._rows_dropped, self._max_width = [0], 0, 0
            self._measure_width()
        self.sync_from_store()

    def sync_from_store(self) -> None:
        """Reconcile the row map with the store after an external change."""
        count = self.store.visible_count
        built = len(self._row_starts) - 1 - self._rows_dropped
        if built > count:
            self._recompute_rows()
        elif self.wrap and built < count:
            self._extend_rows(count - built)
        self._update_virtual_size()
        self.refresh()

    def select_seq(self, seq: int | None) -> None:
        if seq != self.selected_seq:
            self.selected_seq = seq
            self.refresh()

    def row_for_seq(self, seq: int) -> int | None:
        """Visual row of a sequence number, if it is visible."""
        index = self.store.index_of_seq(seq)
        if index is None:
            return None
        if not self.wrap:
            return index
        position = self._rows_dropped + index
        if position >= len(self._row_starts):
            return None
        return self._row_starts[position] - self._row_starts[self._rows_dropped]

    def row_height_for_seq(self, seq: int) -> int:
        """Visual row height of a sequence number."""
        index = self.store.index_of_seq(seq)
        if index is None:
            return 1
        return self._height(*self.store.visible_item(index))

    def ensure_row_visible(self, row: int, height: int = 1) -> None:
        """Scroll minimally to keep [row, row + height) inside the viewport."""
        top = self.scroll_offset.y
        view_height = max(self.scrollable_content_region.height, 1)
        if row < top:
            self.scroll_to(y=row, animate=False)
        elif row + max(height, 1) > top + view_height:
            self.scroll_to(y=max(0, row + max(height, 1) - view_height), animate=False)

    def visible_index_at_visual_row(self, visual_y: int) -> int | None:
        """Visible index under an absolute visual row, for click-to-select."""
        located = self._visual_to_index(visual_y)
        return None if located is None else located[0]

    def get_selected_text(self, selection: Selection, *, rendered: bool = True) -> str | None:
        """Extract the selected text, from rendered lines or raw payloads."""
        if self.store.visible_count <= 0:
            return None
        start, end = selection.start, selection.end
        first = self._text_position(
            0 if start is None else start.y, 0 if start is None else start.x
        )
        last = self._text_position(
            self.virtual_size.height - 1 if end is None else end.y, -1 if end is None else end.x
        )
        if first is None or last is None:
            return None
        return self._join_range(min(first, last), max(first, last), rendered=rendered)

    @override
    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        text = self.get_selected_text(selection, rendered=True)
        return None if text is None else (text, "\n")

    @override
    def selection_updated(self, selection: Selection | None) -> None:
        self.refresh()

    @override
    def render_line(self, y: int) -> Strip:
        scroll_x, visual_y = self.scroll_offset.x, self.scroll_offset.y + y
        located = self._visual_to_index(visual_y)
        if located is None:
            return Strip.blank(self.size.width, self.rich_style)
        index, segment = located
        seq, parsed = self.store.visible_item(index)
        lines = self._wrapped(seq, parsed)
        if segment >= len(lines):
            return Strip.blank(self.size.width, self.rich_style)
        text = lines[segment]
        if (selection := self.text_selection) is not None:
            span = selection.get_span(visual_y)
            if span is not None:
                start, end = span
                text = text.copy()
                part_sel = self.screen.get_component_rich_style("screen--selection", partial=True)
                full_sel = self.screen.get_component_rich_style("screen--selection")
                text.stylize(
                    Style(color=part_sel.color, bgcolor=full_sel.bgcolor, reverse=False),
                    start,
                    len(text) if end == -1 else end,
                )
        strip = Strip(text.render(self.app.console), cell_len(text.plain))
        strip = strip.apply_offsets(scroll_x, visual_y)
        return strip.crop_extend(scroll_x, scroll_x + self.size.width, self.rich_style)

    def _wrapped(self, seq: int, parsed: ParsedLogLine) -> Lines:
        width = self._wrap_width()
        key = (seq, self.mode, width)
        if seq != self.selected_seq and (cached := self._wrap_cache.get(key)) is not None:
            self._wrap_cache.move_to_end(key)
            return cached
        text = self.store.render_seq(seq, parsed, self.mode, selected=seq == self.selected_seq)
        lines = Lines([text]) if not self.wrap or width <= 1 else text.wrap(self.app.console, width)
        if seq != self.selected_seq:
            self._wrap_cache[key] = lines
            if len(self._wrap_cache) > _WRAP_CACHE_SIZE:
                self._wrap_cache.popitem(last=False)
        return lines

    def _wrap_width(self) -> int:
        return max(self.size.width - 1, 1)

    def _height(self, seq: int, parsed: ParsedLogLine) -> int:
        if not self.wrap:
            return 1
        if (cached := self._heights.get(seq)) is not None:
            return cached
        text = Text(format_parsed_plain(parsed, self.mode))
        width = self._wrap_width()
        height = len(Lines([text]) if width <= 1 else text.wrap(self.app.console, width))
        self._heights[seq] = height
        while len(self._heights) > _HEIGHT_CACHE_SIZE:
            self._heights.pop(next(iter(self._heights)))
        return height

    def _extend_rows(self, extra: int) -> None:
        total = self._row_starts[-1]
        first = len(self._row_starts) - 1 - self._rows_dropped
        for index in range(first, first + extra):
            total += self._height(*self.store.visible_item(index))
            self._row_starts.append(total)

    def _drop_rows(self, count: int) -> None:
        self._rows_dropped += count
        if self._rows_dropped > _ROWS_COMPACT_THRESHOLD and self._rows_dropped * 2 > len(
            self._row_starts
        ):
            del self._row_starts[: self._rows_dropped]
            self._rows_dropped = 0

    def _recompute_rows(self) -> None:
        self._row_starts = [0]
        self._rows_dropped = 0
        if self.wrap:
            self._extend_rows(self.store.visible_count)

    def _after_change(self, previous_visible: int, added: int) -> None:
        if self.wrap:
            if (dropped := previous_visible + added - self.store.visible_count) > 0:
                self._drop_rows(dropped)
            self.sync_from_store()
        else:
            self._update_virtual_size()
            self.refresh()
        if self.follow_mode:
            self.scroll_end(animate=False, immediate=False, x_axis=False)

    def _update_virtual_size(self) -> None:
        count = self.store.visible_count
        height = self._row_starts[-1] - self._row_starts[self._rows_dropped] if count > 0 else 0
        self.virtual_size = Size(0, height) if self.wrap else Size(max(self._max_width, 1), count)

    def _measure_width(self) -> None:
        rows = (self.store.visible_item(index)[1] for index in range(self.store.visible_count))
        self._max_width = max(
            (cell_len(format_parsed_plain(row, self.mode)) for row in rows), default=0
        )

    def _visual_to_index(self, visual_y: int) -> tuple[int, int] | None:
        count = self.store.visible_count
        if visual_y < 0 or count <= 0:
            return None
        if not self.wrap:
            return (visual_y, 0) if visual_y < count else None
        built = len(self._row_starts) - 1 - self._rows_dropped
        if built < count:
            return None
        row = visual_y + self._row_starts[self._rows_dropped]
        position = max(
            bisect_right(self._row_starts, row, self._rows_dropped) - 1, self._rows_dropped
        )
        if position - self._rows_dropped >= count:
            return None
        return position - self._rows_dropped, row - self._row_starts[position]

    def _text_position(self, visual_row: int, column: int) -> tuple[int, int] | None:
        located = self._visual_to_index(visual_row)
        if located is None:
            return None
        index, segment = located
        seq, parsed = self.store.visible_item(index)
        lines = self._wrapped(seq, parsed)
        total = sum(len(line.plain) for line in lines)
        if column < 0 or segment >= len(lines):
            return index, total
        offset = sum(len(lines[position].plain) for position in range(segment))
        return index, offset + min(column, len(lines[segment].plain))

    def _join_range(self, first: tuple[int, int], last: tuple[int, int], *, rendered: bool) -> str:
        first_index, first_offset = first
        last_index, last_offset = last
        if not rendered and self.mode is LogMode.STRUCTURED:
            return "\n".join(
                self.store.visible_item(index)[1].raw
                for index in range(first_index, last_index + 1)
            )
        parts: list[str] = []
        for index in range(first_index, last_index + 1):
            seq, parsed = self.store.visible_item(index)
            text = self.store.render_seq(seq, parsed, self.mode).plain if rendered else parsed.raw
            if index == first_index == last_index:
                parts.append(text[first_offset:last_offset])
            elif index == first_index:
                parts.append(text[first_offset:])
            elif index == last_index:
                parts.append(text[:last_offset])
            else:
                parts.append(text)
        return "\n".join(parts)
