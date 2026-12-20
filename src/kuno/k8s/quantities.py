"""Parse and format Kubernetes quantities; parsers return ``None`` instead of raising."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

_QUANTITY = re.compile(
    r"^(?P<number>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"(?P<suffix>Ki|Mi|Gi|Ti|Pi|Ei|k|M|G|T|P|E|m|u|n)?$"
)
_BINARY_SUFFIXES = ("Ki", "Mi", "Gi", "Ti", "Pi", "Ei")
_DECIMAL_SUFFIXES = ("k", "M", "G", "T", "P", "E")

#: Bytes per suffix: binary powers of 1024, then decimal powers of 1000.
_MEMORY_BYTES: dict[str, int] = {
    suffix: base**power
    for base, suffixes in ((1024, _BINARY_SUFFIXES), (1000, _DECIMAL_SUFFIXES))
    for power, suffix in enumerate(suffixes, 1)
}
#: Millicores per CPU unit are ``10 ** power`` for the suffix's power.
_CPU_POWER: dict[str, int] = {"": 3, "m": 0, "u": -3, "n": -6}
_CPU_POWER |= dict(zip(_DECIMAL_SUFFIXES, (6, 9, 12, 15, 18, 21), strict=True))
_MEMORY_FORMAT = (("Ti", 1024**4), ("Gi", 1024**3), ("Mi", 1024**2))
_SINCE_TOKEN = re.compile(r"(?P<amount>\d+(?:\.\d+)?)(?P<unit>ms|s|m|h|d|w)?")
_SINCE_SECONDS: dict[str, int] = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def _split(value: object) -> tuple[Decimal, str] | None:
    """Split a quantity into its numeric part and suffix, or ``None``."""
    if not isinstance(value, str):
        return None
    match = _QUANTITY.match(value.strip())
    if match is None:
        return None
    suffix = match.group("suffix")
    try:
        amount = Decimal(match.group("number"))
    except InvalidOperation:
        return None
    if amount < 0:
        return None
    return amount, suffix if isinstance(suffix, str) else ""


def parse_cpu_millicores(value: object) -> int | None:
    """Parse a CPU quantity (``250m``, ``0.5``, ``1e-3``) into millicores."""
    parsed = _split(value)
    if parsed is None:
        return None
    power = _CPU_POWER.get(parsed[1])
    return None if power is None else int(parsed[0] * Decimal(10) ** power)


def parse_memory_bytes(value: object) -> int | None:
    """Parse memory into bytes: ``Ki``..``Ei``, ``k``..``E``, ``m``, ints, exponents."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    parsed = _split(value)
    if parsed is None:
        return None
    amount, suffix = parsed
    if suffix == "m":
        return int(amount / 1000)
    factor = _MEMORY_BYTES.get(suffix)
    if factor is None and not suffix:
        factor = 1
    return None if factor is None else int(amount * factor)


def format_cpu(millicores: int | None) -> str:
    """Render millicores the way kubectl does (``250m``, ``2``)."""
    if millicores is None:
        return "-"
    return str(millicores // 1000) if millicores % 1000 == 0 else f"{millicores}m"


def format_memory(num_bytes: int | None) -> str:
    """Render bytes with a binary suffix, never collapsing to ``0Mi``."""
    if num_bytes is None:
        return "-"
    for suffix, factor in _MEMORY_FORMAT:
        if num_bytes >= factor and num_bytes % factor == 0:
            return f"{num_bytes // factor}{suffix}"
    if num_bytes >= 1024**2:
        return f"{num_bytes // 1024**2}Mi"
    return f"{num_bytes // 1024}Ki" if num_bytes >= 1024 else f"{num_bytes}B"


def format_use_req(use: int | None, req: int | None, fmt: Callable[[int | None], str]) -> str:
    """Render ``usage/request`` for one resource, or ``-`` when both are absent."""
    return "-" if use is None and req is None else f"{fmt(use)}/{fmt(req)}"


def usage_percent(used: int | None, total: int | None) -> int | None:
    """Usage as a whole percentage of ``total``, or ``None`` when it is unknown."""
    if used is None or total is None or total <= 0:
        return None
    return round(used * 100 / total)


def format_percent(used: int | None, total: int | None) -> str:
    """Render usage as ``42%``, or ``-`` when the percentage is unknown."""
    pct = usage_percent(used, total)
    return "-" if pct is None else f"{pct}%"


def format_use_pct(used: int | None, total: int | None, fmt: Callable[[int | None], str]) -> str:
    """Render ``usage/total percent%``, degrading to the ratio when the total is unusable."""
    if used is None and total is None:
        return "-"
    pct = usage_percent(used, total)
    return f"{fmt(used)}/{fmt(total)} {pct}%" if pct is not None else f"{fmt(used)}/{fmt(total)}"


def format_use_limit(
    used: int | None, req: int | None, lim: int | None, fmt: Callable[[int | None], str]
) -> str:
    """Render usage against the limit when one exists, else against the request."""
    if lim is not None:
        return format_use_pct(used, lim, fmt)
    return format_use_req(used, req, fmt)


def format_age(age_seconds: int | None) -> str:
    """Render a coarse kubectl-style age (``12s``, ``5m``, ``3h``, ``41d``)."""
    if age_seconds is None:
        return "-"
    seconds = max(age_seconds, 0)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h" if seconds < 86400 else f"{seconds // 86400}d"


def _iso_moment(ts: object) -> datetime | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        return datetime.fromisoformat(ts.strip())
    except ValueError:
        return None


def parse_iso_age_seconds(ts: object, now: datetime) -> int | None:
    """Age in whole seconds of an RFC3339 timestamp, clamped at zero."""
    moment = ts if isinstance(ts, datetime) else _iso_moment(ts)
    if moment is None:
        return None
    reference = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return max(int((reference - aware).total_seconds()), 0)


def parse_since_duration(value: str) -> int | None:
    """Parse a kubectl ``--since`` value (``1h30m``, ``90s``, ``90``); ``""`` is no bound."""
    text = value.strip()
    if not text:
        return None
    total = Decimal(0)
    position = 0
    while position < len(text):
        match = _SINCE_TOKEN.match(text, position)
        if match is None:
            raise ValueError(f"Invalid since duration: {value!r}")
        amount = Decimal(match.group("amount"))
        unit = match.group("unit") or ""
        total += amount / 1000 if unit == "ms" else amount * _SINCE_SECONDS[unit]
        position = match.end()
    seconds = int(total)
    if seconds <= 0:
        raise ValueError(f"Since duration must be positive: {value!r}")
    return seconds
