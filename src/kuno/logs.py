"""Parsing, formatting, and bounded storage for pod log lines."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

import orjson
from rich.text import Text

from kuno.models import LogMode

if TYPE_CHECKING:
    from collections.abc import Sequence

_PREFIX_RE = re.compile(r"^(\[[^\]]+\])\s+(.*)$")
_EXT_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\S+)\s+(\{.*\})$")
_ISO_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")

_TIMESTAMP_KEYS = ("timestamp", "time", "ts", "@timestamp")
_LEVEL_KEYS = ("level", "severity", "lvl")
_MESSAGE_KEYS = ("message", "msg")
_CATEGORY_KEYS = ("category", "logger", "component", "module")
_RESERVED_KEYS = frozenset({*_TIMESTAMP_KEYS, *_LEVEL_KEYS, *_MESSAGE_KEYS, *_CATEGORY_KEYS})

_DEFAULT_MAX_LINES = 100_000
_RENDER_CACHE_SIZE = 2_000
_VISIBLE_COMPACT_THRESHOLD = 4_096


@dataclass(frozen=True, slots=True)
class ParsedLogLine:
    """A log line split into the parts the UI can display."""

    raw: str
    is_json: bool = False
    timestamp: str | None = None
    level: str | None = None
    message: str | None = None
    category: str | None = None
    fields: tuple[tuple[str, str], ...] = ()
    prefix: str = ""


def parse_log_line(line: str) -> ParsedLogLine:
    """Parse a raw log line, skipping JSON decoding for plain text lines."""
    prefix_match = _PREFIX_RE.match(line)
    prefix = prefix_match.group(1) if prefix_match is not None else ""
    payload = prefix_match.group(2) if prefix_match is not None else line

    stamped: str | None = None
    if payload[:1].isdigit() and (stamp_match := _EXT_TS_RE.match(payload)) is not None:
        stamped, payload = str(stamp_match.group(1)), str(stamp_match.group(2))

    data = _load_object(payload) if payload.startswith("{") else None
    if data is None:
        return ParsedLogLine(raw=line, message=payload, prefix=prefix)
    timestamp = _first(data, _TIMESTAMP_KEYS)
    return ParsedLogLine(
        raw=line,
        is_json=True,
        timestamp=stamped if timestamp is None else timestamp,
        level=_first(data, _LEVEL_KEYS),
        message=_first(data, _MESSAGE_KEYS),
        category=_first(data, _CATEGORY_KEYS),
        fields=tuple((k, _stringify(v)) for k, v in data.items() if k not in _RESERVED_KEYS),
        prefix=prefix,
    )


def format_parsed_plain(parsed: ParsedLogLine, mode: LogMode) -> str:
    """Render a parsed line as unstyled text."""
    return render_parsed_rich(parsed, mode).plain


def format_log_line(line: str, mode: LogMode) -> str:
    """Parse and format a raw log line as plain text."""
    return format_parsed_plain(parse_log_line(line), mode)


def render_parsed_rich(parsed: ParsedLogLine, mode: LogMode, *, selected: bool = False) -> Text:
    """Render a parsed line as styled text."""
    structured = mode == LogMode.STRUCTURED and parsed.is_json
    text = _structured_text(parsed) if structured else Text(parsed.raw)
    if selected:
        text.stylize("reverse")
    return text


class LogStore:
    """Bounded store of parsed lines whose visible view is maintained incrementally.

    Visible sequence numbers live in one append-only list with a moving head, so
    appending or evicting a line stays O(1) per line; filter changes rebuild the
    view exactly once.
    """

    def __init__(self, *, max_lines: int = _DEFAULT_MAX_LINES) -> None:
        self._lines: deque[tuple[int, ParsedLogLine]] = deque(maxlen=max(max_lines, 1))
        self._next_seq = 0
        self._mode = LogMode.RAW
        self._filter = ""
        self._needle = ""
        self._visible_seqs: list[int] = []
        self._visible_start = 0
        self._render_cache: OrderedDict[tuple[int, LogMode], Text] = OrderedDict()

    @property
    def mode(self) -> LogMode:
        return self._mode

    @property
    def filter_text(self) -> str:
        return self._filter

    @property
    def total_count(self) -> int:
        return len(self._lines)

    @property
    def visible_count(self) -> int:
        return len(self._visible_seqs) - self._visible_start

    def append(self, raw: str) -> int | None:
        """Append a raw line, returning its sequence number when it is visible."""
        seq = self._next_seq
        self._next_seq += 1
        parsed = parse_log_line(raw)
        maxlen = self._lines.maxlen
        evicted = self._lines[0][0] if maxlen is not None and len(self._lines) >= maxlen else None
        self._lines.append((seq, parsed))
        if evicted is not None and self._peek_visible() == evicted:
            self._visible_start += 1
            self._compact_visible()
        if not self._matches(parsed):
            return None
        self._visible_seqs.append(seq)
        return seq

    def append_many(self, lines: Sequence[str]) -> list[int]:
        """Append several raw lines, returning the sequence numbers that are visible."""
        return [seq for raw in lines if (seq := self.append(raw)) is not None]

    def set_filter(self, text: str) -> None:
        """Apply a case-insensitive substring filter and rebuild the visible view."""
        self._filter = text
        self._needle = text.lower()
        self._rebuild_visible()

    def set_mode(self, mode: LogMode) -> None:
        """Switch display mode and rebuild the visible view."""
        self._mode = mode
        self._rebuild_visible()

    def clear(self) -> None:
        self._lines.clear()
        self._next_seq = 0
        self._visible_seqs.clear()
        self._visible_start = 0
        self._render_cache.clear()

    def visible_item(self, index: int) -> tuple[int, ParsedLogLine]:
        """Return the (sequence number, parsed line) at a visible index."""
        count = self.visible_count
        normalized = index + count if index < 0 else index
        if not 0 <= normalized < count:
            raise IndexError(index)
        seq = self._visible_seqs[self._visible_start + normalized]
        return seq, self._lines[seq - self._lines[0][0]][1]

    def index_of_seq(self, seq: int) -> int | None:
        """Return the visible index of a sequence number, if it is visible."""
        position = bisect_left(self._visible_seqs, seq, self._visible_start)
        if position >= len(self._visible_seqs) or self._visible_seqs[position] != seq:
            return None
        return position - self._visible_start

    def last_visible_seq(self) -> int | None:
        """Sequence number of the last visible line, if any."""
        return self._visible_seqs[-1] if self.visible_count > 0 else None

    def render_seq(
        self, seq: int, parsed: ParsedLogLine, mode: LogMode, *, selected: bool = False
    ) -> Text:
        """Render a line, reusing a bounded cache for repaint-heavy scrolling."""
        if selected:
            return render_parsed_rich(parsed, mode, selected=True)
        key = (seq, mode)
        if (cached := self._render_cache.get(key)) is not None:
            self._render_cache.move_to_end(key)
            return cached
        text = self._render_cache[key] = render_parsed_rich(parsed, mode)
        if len(self._render_cache) > _RENDER_CACHE_SIZE:
            self._render_cache.popitem(last=False)
        return text

    def _matches(self, parsed: ParsedLogLine) -> bool:
        if not self._needle:
            return True
        if self._needle in parsed.raw.lower():
            return True
        return (
            self._mode is LogMode.STRUCTURED
            and parsed.is_json
            and self._needle in format_parsed_plain(parsed, LogMode.STRUCTURED).lower()
        )

    def _peek_visible(self) -> int | None:
        if self._visible_start >= len(self._visible_seqs):
            return None
        return self._visible_seqs[self._visible_start]

    def _compact_visible(self) -> None:
        start = self._visible_start
        if start > _VISIBLE_COMPACT_THRESHOLD and start * 2 > len(self._visible_seqs):
            del self._visible_seqs[:start]
            self._visible_start = 0

    def _rebuild_visible(self) -> None:
        self._visible_seqs = [seq for seq, parsed in self._lines if self._matches(parsed)]
        self._visible_start = 0


def _load_object(payload: str) -> dict[str, object] | None:
    try:
        loaded: object = orjson.loads(payload)
    except orjson.JSONDecodeError:
        return None
    return {str(key): value for key, value in loaded.items()} if isinstance(loaded, dict) else None


def _first(data: dict[str, object], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _stringify(value: object) -> str:
    if isinstance(value, str):
        return value
    return orjson.dumps(value, option=orjson.OPT_SORT_KEYS).decode("utf-8")


def _structured_text(parsed: ParsedLogLine) -> Text:
    text = Text()
    started = False
    for value, style in (
        (parsed.prefix, "dim"),
        (_short_timestamp(parsed.timestamp) if parsed.timestamp is not None else "", "dim"),
        (parsed.level.upper() if parsed.level is not None else "", _level_style(parsed.level)),
        (parsed.category or "", "dim cyan"),
        (parsed.message or "", ""),
    ):
        if value:
            if started:
                text.append(" ")
            text.append(value, style=style)
            started = True
    for key, value in parsed.fields:
        if started:
            text.append(" ")
        text.append(key, style="magenta")
        text.append("=")
        text.append(value)
        started = True
    return text


def _level_style(level: str | None) -> str:
    value = (level or "").lower()
    if value in {"error", "fatal", "critical"}:
        return "bold red"
    if value in {"warn", "warning"}:
        return "bold yellow"
    return "blue" if value == "debug" else "green"


def _short_timestamp(timestamp: str) -> str:
    if _ISO_RE.match(timestamp):
        return f"{timestamp[5:10]} {timestamp[11:19]}"
    try:
        return datetime.fromisoformat(timestamp).strftime("%m-%d %H:%M:%S")
    except ValueError:
        return timestamp
