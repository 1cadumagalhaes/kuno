"""Diagnose OSC colour detection: raw replies, parsed palette and the derived theme."""

from __future__ import annotations

import os
import sys
import termios
import tty
from contextlib import suppress

from kuno.system_theme import (
    PALETTE_TIMEOUT,
    build_system_theme,
    palette_query,
    parse_replies,
    query_terminal_palette,
    read_replies,
)

THEME_KEYS = ("text", "text-muted", "border", "breadcrumb-active")


def main() -> int:
    raw = _query_raw()
    print(f"query: {len(palette_query())} bytes, timeout {PALETTE_TIMEOUT}s")
    print(f"raw replies: {raw!r}")
    parsed = parse_replies(raw)
    print(f"foreground: {parsed.foreground}")
    print(f"background: {parsed.background}")
    print(f"ansi entries: {len(parsed.ansi)}")
    for index in sorted(parsed.ansi):
        print(f"  ansi[{index}] = {parsed.ansi[index]}")

    palette = query_terminal_palette()
    if palette is None:
        print("query_terminal_palette() -> None: no TTY, silent terminal or unusable contrast")
        return 1

    print(f"palette: bg={palette.background} fg={palette.foreground} ansi={len(palette.ansi)}")
    theme = build_system_theme(palette)
    print(f"theme: dark={theme.dark} primary={theme.primary} secondary={theme.secondary}")
    for key in THEME_KEYS:
        print(f"  {key} = {theme.variables[key]}")
    return 0


def _query_raw() -> bytes:
    if not sys.stdin.isatty():
        return b""
    fd = sys.stdin.fileno()
    try:
        saved = termios.tcgetattr(fd)
    except (termios.error, OSError):
        return b""

    tty.setraw(fd)
    try:
        os.write(fd, palette_query())
        return read_replies(fd)
    except OSError:
        return b""
    finally:
        with suppress(termios.error, OSError):
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)


if __name__ == "__main__":
    raise SystemExit(main())
