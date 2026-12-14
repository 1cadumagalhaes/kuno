"""Tests for log parsing, the bounded LogStore, and the LogView row map."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.geometry import Offset
from textual.selection import Selection
from typing_extensions import override

from kuno.logs import LogMode, LogStore, format_log_line, format_parsed_plain, parse_log_line
from kuno.ui.log_view import LogView

if TYPE_CHECKING:
    from textual.events import Click

_JSON_LINES = [
    '{"level":"info","message":"boom","logger":"app"}',
    '{"level":"error","message":"failed","logger":"worker"}',
]
_LONG_MESSAGE = "m" * 156
_LONG_JSON = '{"level":"info","message":"' + _LONG_MESSAGE + '","logger":"app"}'


class LogViewApp(App[None]):
    """Host app for a single LogView."""

    def __init__(self, *, wrap: bool = False) -> None:
        super().__init__()
        self.wrap_logs = wrap

    @override
    def compose(self) -> ComposeResult:
        yield LogView(wrap=self.wrap_logs, id="log-view")


class ClickTrackingLogView(LogView):
    """LogView that records which visible index each click lands on."""

    def __init__(self) -> None:
        super().__init__(id="log-view")
        self.clicked_indexes: list[int | None] = []

    def on_click(self, event: Click) -> None:
        visual_row = int(event.y) + self.scroll_offset.y
        self.clicked_indexes.append(self.visible_index_at_visual_row(visual_row))


class ClickApp(App[None]):
    """Host app for a click-tracking LogView."""

    @override
    def compose(self) -> ComposeResult:
        yield ClickTrackingLogView()


def test_parse_log_line_splits_a_pod_prefix() -> None:
    parsed = parse_log_line("[api-1] ready to serve")

    assert parsed.raw == "[api-1] ready to serve"
    assert parsed.prefix == "[api-1]"
    assert parsed.message == "ready to serve"
    assert parsed.is_json is False
    assert parsed.timestamp is None
    assert parsed.fields == ()


def test_parse_log_line_reads_an_external_iso_timestamp() -> None:
    line = '[api-1] 2026-04-03T12:00:00Z {"level":"error","message":"failed"}'

    parsed = parse_log_line(line)

    assert parsed.is_json is True
    assert parsed.timestamp == "2026-04-03T12:00:00Z"
    assert parsed.level == "error"
    assert parsed.message == "failed"
    assert parsed.category is None
    assert parsed.prefix == "[api-1]"
    assert parsed.fields == ()


def test_parse_log_line_prefers_the_timestamp_inside_the_json() -> None:
    line = '2026-04-03T12:00:00Z {"timestamp":"json-ts","level":"info","message":"m"}'

    assert parse_log_line(line).timestamp == "json-ts"


@pytest.mark.parametrize("key", ["timestamp", "time", "ts", "@timestamp"])
def test_parse_log_line_accepts_every_timestamp_key(key: str) -> None:
    parsed = parse_log_line('{"' + key + '":"stamp","message":"m"}')

    assert parsed.timestamp == "stamp"


@pytest.mark.parametrize("key", ["level", "severity", "lvl"])
def test_parse_log_line_accepts_every_level_key(key: str) -> None:
    parsed = parse_log_line('{"' + key + '":"warn","message":"m"}')

    assert parsed.level == "warn"


@pytest.mark.parametrize("key", ["message", "msg"])
def test_parse_log_line_accepts_every_message_key(key: str) -> None:
    parsed = parse_log_line('{"' + key + '":"boom"}')

    assert parsed.message == "boom"


@pytest.mark.parametrize("key", ["category", "logger", "component", "module"])
def test_parse_log_line_accepts_every_category_key(key: str) -> None:
    parsed = parse_log_line('{"' + key + '":"api","message":"m"}')

    assert parsed.category == "api"


def test_parse_log_line_keeps_extra_fields_stringified_in_order() -> None:
    parsed = parse_log_line('{"message":"m","user_id":42,"nested":{"b":1,"a":2},"ok":true}')

    assert parsed.fields == (("user_id", "42"), ("nested", '{"a":2,"b":1}'), ("ok", "true"))
    assert parsed.is_json is True


def test_parse_log_line_treats_plain_text_as_a_message() -> None:
    parsed = parse_log_line("plain line")

    assert parsed.is_json is False
    assert parsed.message == "plain line"
    assert parsed.raw == "plain line"
    assert parsed.prefix == ""


def test_parse_log_line_falls_back_when_the_json_does_not_parse() -> None:
    parsed = parse_log_line('{"broken": ')

    assert parsed.is_json is False
    assert parsed.message == '{"broken": '


@pytest.mark.parametrize("line", ["[1, 2, 3]", '"text"', "42", "null"])
def test_parse_log_line_ignores_json_that_is_not_an_object(line: str) -> None:
    assert parse_log_line(line).is_json is False


def test_parse_log_line_ignores_an_iso_stamp_without_json() -> None:
    parsed = parse_log_line("2026-04-03T12:00:00Z not json")

    assert parsed.timestamp is None
    assert parsed.message == "2026-04-03T12:00:00Z not json"


def test_format_log_line_renders_structured_json() -> None:
    line = (
        '{"timestamp":"2026-04-03T12:00:00Z","level":"warn",'
        '"message":"boom","logger":"worker","user_id":123}'
    )

    assert format_log_line(line, LogMode.STRUCTURED) == (
        "04-03 12:00:00 WARN worker boom user_id=123"
    )
    assert format_log_line(line, LogMode.RAW) == line


def test_format_log_line_keeps_the_prefix_of_structured_json() -> None:
    line = '[api-1] 2026-04-03T12:00:00Z {"level":"error","message":"failed"}'

    assert format_log_line(line, LogMode.STRUCTURED) == "[api-1] 04-03 12:00:00 ERROR failed"


@pytest.mark.parametrize("mode", list(LogMode))
def test_format_log_line_keeps_plain_text_untouched(mode: LogMode) -> None:
    assert format_log_line("plain line", mode) == "plain line"


def test_log_store_numbers_lines_and_tracks_visibility() -> None:
    store = LogStore()

    assert store.append("first") == 0
    assert store.append_many(["second", "third"]) == [1, 2]
    assert store.total_count == 3
    assert store.visible_count == 3
    assert store.last_visible_seq() == 2
    assert store.visible_item(0)[1].raw == "first"
    assert store.visible_item(-1)[1].raw == "third"


def test_log_store_visible_item_rejects_out_of_range_indexes() -> None:
    store = LogStore()
    store.append_many(["one", "two"])

    with pytest.raises(IndexError):
        store.visible_item(2)
    with pytest.raises(IndexError):
        store.visible_item(-3)


def test_log_store_starts_empty() -> None:
    store = LogStore()

    assert store.total_count == 0
    assert store.visible_count == 0
    assert store.last_visible_seq() is None
    with pytest.raises(IndexError):
        store.visible_item(0)


def test_log_store_evicts_the_oldest_lines_at_maxlen() -> None:
    store = LogStore(max_lines=2)

    store.append_many(["one", "two", "three"])

    assert store.total_count == 2
    assert store.visible_count == 2
    assert [store.visible_item(index)[1].raw for index in range(2)] == ["two", "three"]
    assert store.index_of_seq(0) is None
    assert store.index_of_seq(1) == 0


def test_log_store_clamps_max_lines_to_at_least_one() -> None:
    store = LogStore(max_lines=0)

    store.append_many(["a", "b"])

    assert store.total_count == 1
    assert store.visible_item(0)[1].raw == "b"


def test_log_store_advances_the_visible_head_when_a_visible_line_evicts() -> None:
    store = LogStore(max_lines=2)
    store.set_filter("keep")

    assert store.append("drop-one") is None
    assert store.append("keep-one") == 1
    assert store.append("drop-two") is None
    assert store.append("keep-two") == 3

    assert store.total_count == 2
    assert store.visible_count == 1
    assert store.visible_item(0)[0] == 3
    objects = store._lines
    assert objects[0][1].message == "drop-two"
    # The head moved instead of the visible list being rebuilt: that is the O(1) path.
    assert store._visible_start == 1


def test_log_store_filter_is_a_case_insensitive_substring_match() -> None:
    store = LogStore()
    store.append_many(["INFO Alpha ready", "warn beta", "error GAMMA"])

    store.set_filter("gamma")
    assert store.visible_count == 1
    assert store.visible_item(0)[1].raw == "error GAMMA"
    assert store.filter_text == "gamma"
    assert store.index_of_seq(0) is None
    assert store.index_of_seq(2) == 0

    store.set_filter("")
    assert store.visible_count == 3


def test_log_store_filter_matches_the_structured_rendering_only_in_structured_mode() -> None:
    store = LogStore()
    store.append(_JSON_LINES[0])

    store.set_filter("info app")
    assert store.visible_count == 0

    store.set_mode(LogMode.STRUCTURED)
    assert store.mode is LogMode.STRUCTURED
    assert store.visible_count == 1
    assert store.index_of_seq(0) == 0


def test_log_store_appended_lines_respect_an_active_filter() -> None:
    store = LogStore()
    store.set_filter("keep")

    assert store.append("drop") is None
    assert store.append("keep me") == 1
    assert store.visible_count == 1
    assert store.total_count == 2


def test_log_store_clear_resets_sequences_and_views() -> None:
    store = LogStore()
    store.append_many(["a", "b"])

    store.clear()

    assert store.total_count == 0
    assert store.visible_count == 0
    assert store.last_visible_seq() is None
    assert store.append("c") == 0


def test_log_store_render_seq_reuses_cached_paintings() -> None:
    store = LogStore()
    store.append(_JSON_LINES[0])
    seq, parsed = store.visible_item(0)

    first = store.render_seq(seq, parsed, LogMode.RAW)

    assert store.render_seq(seq, parsed, LogMode.RAW) is first
    assert store.render_seq(seq, parsed, LogMode.STRUCTURED) is not first
    assert first.plain == _JSON_LINES[0]


def test_log_store_render_seq_bypasses_the_cache_for_the_selected_line() -> None:
    store = LogStore()
    store.append(_JSON_LINES[0])
    seq, parsed = store.visible_item(0)
    plain = store.render_seq(seq, parsed, LogMode.RAW)

    selected = store.render_seq(seq, parsed, LogMode.RAW, selected=True)

    assert selected is not plain
    assert selected.plain == plain.plain
    assert "reverse" in str(selected.spans[0].style)
    assert plain.spans == []


def test_log_store_handles_ten_thousand_lines_quickly() -> None:
    store = LogStore()
    lines = [
        f"2026-04-03T12:00:{index % 60:02d}Z line-{index} "
        + json.dumps({"level": "info", "message": f"m{index}"})
        for index in range(10_000)
    ]

    started = time.perf_counter()
    store.append_many(lines)
    appended = time.perf_counter() - started

    started = time.perf_counter()
    store.set_filter("m4242")
    filtered = time.perf_counter() - started

    assert store.total_count == 10_000
    assert store.visible_count == 1
    assert store.visible_item(0)[1].raw.endswith('"m4242"}')
    assert appended < 5.0
    assert filtered < 1.0


async def test_log_view_set_mode_remeasures_the_unwrapped_width() -> None:
    app = LogViewApp()
    async with app.run_test(size=(60, 10)) as pilot:
        view = app.query_one("#log-view", LogView)
        view.append_batch(_JSON_LINES)
        await pilot.pause()

        widest_raw = max(cell_len(line) for line in _JSON_LINES)
        assert view.virtual_size.width == widest_raw
        assert view.virtual_size.height == 2
        assert view._row_starts == [0]

        view.set_mode(LogMode.STRUCTURED)
        await pilot.pause()

        widest_structured = max(
            cell_len(format_parsed_plain(parse_log_line(line), LogMode.STRUCTURED))
            for line in _JSON_LINES
        )
        assert widest_structured < widest_raw
        assert view.mode is LogMode.STRUCTURED
        assert view.virtual_size.width == widest_structured
        assert view.virtual_size.height == 2
        assert view._row_starts == [0]


async def test_log_view_set_mode_rebuilds_the_wrapped_row_map() -> None:
    app = LogViewApp(wrap=True)
    async with app.run_test(size=(40, 12)) as pilot:
        view = app.query_one("#log-view", LogView)
        view.append_batch([_LONG_JSON, "short"])
        await pilot.pause()

        raw_rows = view._row_starts[-1]
        assert raw_rows > 5
        assert len(view._row_starts) == view.store.visible_count + 1
        assert view.virtual_size.height == raw_rows
        assert view.virtual_size.width == 0

        view.set_mode(LogMode.STRUCTURED)
        await pilot.pause()

        structured_rows = view._row_starts[-1]
        assert structured_rows < raw_rows
        assert view.virtual_size.height == structured_rows
        assert len(view._row_starts) == view.store.visible_count + 1
        assert view.row_for_seq(0) == 0


async def test_log_view_selection_returns_rendered_text_or_raw_json() -> None:
    app = LogViewApp()
    async with app.run_test(size=(60, 10)) as pilot:
        view = app.query_one("#log-view", LogView)
        view.append_batch(_JSON_LINES)
        view.set_mode(LogMode.STRUCTURED)
        await pilot.pause()
        selection = Selection(Offset(0, 0), Offset(60, 0))

        assert view.get_selected_text(selection, rendered=True) == "INFO app boom"
        assert view.get_selected_text(selection, rendered=False) == _JSON_LINES[0]

        view.set_mode(LogMode.RAW)
        await pilot.pause()
        assert view.get_selected_text(selection, rendered=True) == _JSON_LINES[0]
        assert view.get_selected_text(selection, rendered=False) == _JSON_LINES[0]


async def test_log_view_selection_is_empty_without_visible_lines() -> None:
    app = LogViewApp()
    async with app.run_test(size=(60, 10)) as pilot:
        view = app.query_one("#log-view", LogView)
        selection = Selection(None, None)

        assert view.get_selected_text(selection) is None
        assert view.get_selection(selection) is None

        view.append_batch(_JSON_LINES)
        await pilot.pause()
        assert view.get_selected_text(Selection(Offset(0, 40), Offset(0, 50))) is None


async def test_log_view_click_maps_visual_rows_to_visible_indexes() -> None:
    app = ClickApp()
    async with app.run_test(size=(40, 12)) as pilot:
        view = app.query_one("#log-view", ClickTrackingLogView)
        view.append_batch(["alpha", "beta", "gamma"])
        await pilot.pause()
        await pilot.click(view, offset=(0, 2))
        await pilot.pause()

        assert view.clicked_indexes == [2]
        assert view.visible_index_at_visual_row(3) is None

        view.clear()
        view.set_wrap(wrap=True)
        view.append_batch(["alpha", _LONG_JSON, "gamma"])
        view.sync_from_store()
        await pilot.pause()
        starts = view._row_starts
        await pilot.click(view, offset=(0, starts[1]))
        await pilot.click(view, offset=(0, starts[2]))
        await pilot.pause()

        assert view.clicked_indexes[-2:] == [1, 2]
        assert view.visible_index_at_visual_row(0) == 0
        assert view.visible_index_at_visual_row(starts[1] + 1) == 1
        assert view.visible_index_at_visual_row(starts[2] - 1) == 1
        assert view.visible_index_at_visual_row(starts[-1]) is None


async def test_log_view_wrap_toggle_across_resize_recomputes_heights() -> None:
    app = LogViewApp()
    async with app.run_test(size=(80, 12)) as pilot:
        view = app.query_one("#log-view", LogView)
        view.set_wrap(wrap=True)
        view.append_batch(["short", _LONG_MESSAGE])
        await pilot.pause()
        wide_height = view.virtual_size.height

        view.set_wrap(wrap=False)
        await pilot.resize_terminal(32, 12)
        await pilot.pause()
        assert view._heights == {}

        view.set_wrap(wrap=True)
        await pilot.pause()
        assert view.virtual_size.height > wide_height
