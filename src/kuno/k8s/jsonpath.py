"""Lightweight JSONPath evaluator for CRD ``additionalPrinterColumns``."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from kuno.k8s.quantities import format_age, parse_iso_age_seconds

if TYPE_CHECKING:
    from datetime import datetime

_INDEX_RE = re.compile(r"^\d+$")
_QUOTED_KEY_RE = re.compile(r"""^(?:"([^"]*)"|'([^']*)')$""")
_FILTER_RE = re.compile(
    r"^\?\(\s*@\.([A-Za-z0-9_.-]+)\s*==\s*"
    r"(?:\"([^\"]*)\"|'([^']*)'|(-?\d+(?:\.\d+)?|true|false))\s*\)$"
)


def _scalar_to_str(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value) or None
    return None


def _strip_braces(expr: str) -> str | None:
    cleaned = expr.strip()
    if not cleaned:
        return None
    if cleaned.startswith("{"):
        if not cleaned.endswith("}"):
            return None
        cleaned = cleaned[1:-1].strip()
        return cleaned or None
    if cleaned.endswith("}"):
        return None
    return cleaned


def _read_segment(text: str, pos: int) -> tuple[str, int] | None:
    length = len(text)
    if text[pos] == "[":
        end = text.find("]", pos + 1)
        if end == -1:
            return None
        return text[pos : end + 1], end + 1
    chars: list[str] = []
    while pos < length:
        char = text[pos]
        if char == "\\" and pos + 1 < length and text[pos + 1] == ".":
            chars.append(".")
            pos += 2
            continue
        if char in ".[]":
            break
        chars.append(char)
        pos += 1
    return ("".join(chars), pos) if chars else None


def _tokenize(expr: str) -> list[str] | None:
    cleaned = _strip_braces(expr)
    if cleaned is None:
        return None
    cleaned = cleaned.removeprefix("$").lstrip(".")
    if not cleaned:
        return []
    tokens: list[str] = []
    pos = 0
    length = len(cleaned)
    while pos < length:
        if cleaned[pos] == ".":
            pos += 1
            if pos >= length or cleaned[pos] == ".":
                return None
            continue
        segment = _read_segment(cleaned, pos)
        if segment is None:
            return None
        token, pos = segment
        tokens.append(token)
    return tokens


def _match_filter(item: object, field_path: str, expected: str) -> bool:
    if not isinstance(item, Mapping):
        return False
    current: object = item
    for part in field_path.split("."):
        if not isinstance(current, Mapping):
            return False
        current = current.get(part)
    if current is None:
        return False
    if isinstance(current, bool):
        return ("true" if current else "false") == expected
    return str(current) == expected


def _step_bracket(current: object, expr: str) -> tuple[list[object], bool] | None:
    if expr == "*":
        return (list(current), True) if isinstance(current, list) else None
    if _INDEX_RE.match(expr):
        if isinstance(current, list) and (index := int(expr)) < len(current):
            return [current[index]], False
        return None
    if (quoted := _QUOTED_KEY_RE.match(expr)) is not None:
        key = quoted.group(1) if quoted.group(1) is not None else quoted.group(2)
        if isinstance(current, Mapping) and key in current:
            return [current[key]], False
        return None
    filt = _FILTER_RE.match(expr)
    if filt is None or not isinstance(current, list):
        return None
    field_path = filt.group(1)
    expected = filt.group(2) if filt.group(2) is not None else filt.group(3)
    if expected is None:
        expected = filt.group(4)
    return [item for item in current if _match_filter(item, field_path, expected)], False


def _step_values(values: list[object], token: str) -> tuple[list[object], bool]:
    next_values: list[object] = []
    used_wildcard = False
    if token.startswith("["):
        inner = token[1:-1].strip()
        for value in values:
            step = _step_bracket(value, inner)
            if step is None:
                continue
            items, wildcard = step
            next_values.extend(items)
            used_wildcard = used_wildcard or wildcard
        return next_values, used_wildcard
    next_values = [
        value[token] for value in values if isinstance(value, Mapping) and token in value
    ]
    return next_values, False


def eval_jsonpath(obj: Mapping[str, object], expr: str) -> object:
    """Evaluate a safe subset of JSONPath against ``obj``, returning ``None`` when absent."""
    tokens = _tokenize(expr)
    if tokens is None:
        return None
    if not tokens:
        return obj
    values: list[object] = [obj]
    wildcard_used = False
    for token in tokens:
        values, step_wildcard = _step_values(values, token)
        wildcard_used = wildcard_used or step_wildcard
        if not values:
            return None
    if wildcard_used:
        scalars = [text for item in values if (text := _scalar_to_str(item)) is not None]
        if scalars:
            return ",".join(scalars)
        non_none = [item for item in values if item is not None]
        return non_none or None
    if len(values) == 1:
        return values[0]
    scalars = [text for item in values if (text := _scalar_to_str(item)) is not None]
    if len(scalars) == len(values):
        return ",".join(scalars)
    return values


def _format_sequence(value: list[object] | tuple[object, ...]) -> str:
    parts = [text for item in value if (text := _scalar_to_str(item)) is not None]
    return ",".join(parts) if parts else "-"


def format_printer_value(value: object, col_type: str, now: datetime) -> str:
    """Format a CRD ``additionalPrinterColumns`` value for display."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        if not value:
            return "-"
        return format_age(parse_iso_age_seconds(value, now)) if col_type == "date" else value
    if isinstance(value, (list, tuple)):
        return _format_sequence(value)
    if isinstance(value, Mapping):
        return "-" if not value else ",".join(f"{k}={v}" for k, v in value.items())
    return str(value)
