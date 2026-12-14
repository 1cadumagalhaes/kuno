"""Detect the terminal palette with one batched OSC query and derive a Textual theme."""

from __future__ import annotations

import math
import os
import re
import select
import sys
import termios
import time
import tty
from contextlib import suppress
from typing import NamedTuple

from textual.color import Color
from textual.theme import Theme

RGB = tuple[int, int, int]
ANSI_COLORS = 16
PALETTE_TIMEOUT = 0.15
MIN_CONTRAST = 1.5
MUTED_CONTRAST = 3.0

_RGB_RE = re.compile(r"rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)")
_HEX_RE = re.compile(r"#([0-9a-fA-F]{12}|[0-9a-fA-F]{9}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})")
_ANSI_SPEC_RE = re.compile(r"4;(\d+);(.+)")
_DA1_RE = re.compile(rb"\x1b\[\?[0-9;]*c")

_FALLBACK_HEX = (
    "27181e c7506a 8bc4a0 c4a882 7a8ec4 a87bb5 7bb5a8 d1c6cb "
    "51464a e07088 a0d4b0 d4b892 8a9ed4 ba8bc5 8bc5b8 ebebeb"
)

_FALLBACK_ANSI: list[RGB] = [Color.parse(f"#{spec}").rgb for spec in _FALLBACK_HEX.split()]


class Palette(NamedTuple):
    background: RGB
    foreground: RGB
    ansi: list[RGB]


class Replies(NamedTuple):
    """Terminal answers: OSC 10 fg, OSC 11 bg and OSC 4 palette entries, kept apart."""

    foreground: RGB | None
    background: RGB | None
    ansi: dict[int, RGB]


def palette_query() -> bytes:
    """Build the one batched query: fg, bg, palette 0-15 and a DA1 sentinel."""
    ansi = b"".join(f"\x1b]4;{index};?\x1b\\".encode() for index in range(ANSI_COLORS))
    return b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\" + ansi + b"\x1b[c"


def read_replies(fd: int, timeout: float = PALETTE_TIMEOUT) -> bytes:
    """Read replies until the DA1 sentinel arrives or the deadline passes."""
    deadline = time.monotonic() + timeout
    buffer = bytearray()
    while (remaining := deadline - time.monotonic()) > 0:
        readable, _, _ = select.select([fd], [], [], remaining)
        if not readable:
            break
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buffer.extend(chunk)
        if _DA1_RE.search(buffer):
            break
    return bytes(buffer)


def query_terminal_palette() -> Palette | None:
    """Query the terminal for fg, bg and ANSI 0-15. Must run before the TUI starts."""
    if not sys.stdin.isatty():
        return None
    fd = sys.stdin.fileno()
    try:
        saved = termios.tcgetattr(fd)
    except (termios.error, OSError):
        return None
    tty.setraw(fd)
    try:
        os.write(fd, palette_query())
        replies = read_replies(fd)
    except OSError:
        return None
    finally:
        with suppress(termios.error, OSError):
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    return palette_from_replies(replies)


def palette_from_replies(replies: bytes) -> Palette | None:
    """Turn raw terminal replies into a palette, or None when the terminal stays silent."""
    parsed = parse_replies(replies)
    if parsed.background is None or parsed.foreground is None:
        return None
    if contrast_ratio(parsed.foreground, parsed.background) < MIN_CONTRAST:
        return None
    return Palette(parsed.background, parsed.foreground, _dense_ansi(parsed.ansi))


def parse_replies(data: bytes) -> Replies:
    """Parse the OSC 10/11/4 replies of one batched query into a ``Replies``."""
    foreground: RGB | None = None
    background: RGB | None = None
    ansi: dict[int, RGB] = {}
    for part in _DA1_RE.sub(b"", data).decode("utf-8", "replace").split("\x1b]")[1:]:
        payload = part.rstrip("\x07\x1b\\ \t\r\n")
        if (index_match := _ANSI_SPEC_RE.match(payload)) is not None:
            color = _parse_color_spec(index_match.group(2))
            if color is not None:
                ansi[int(index_match.group(1))] = color
            continue
        key, _, spec = payload.partition(";")
        color = _parse_color_spec(spec)
        if color is not None and key == "10":
            foreground = color
        elif color is not None and key == "11":
            background = color
    return Replies(foreground, background, ansi)


def luminance(color: RGB) -> float:
    """WCAG relative luminance, 0 for black and 1 for white."""
    linear = [
        (scaled / 12.92) if scaled <= 0.04045 else math.pow((scaled + 0.055) / 1.055, 2.4)
        for scaled in (value / 255 for value in color)
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(first: RGB, second: RGB) -> float:
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def build_system_theme(palette: Palette | None = None) -> Theme:
    """Derive a Textual theme from the terminal palette, falling back to cosmic-rose."""
    colors = _fallback_palette() if palette is None else palette
    background, foreground = colors.background, colors.foreground
    ansi = [*colors.ansi[:ANSI_COLORS], *_FALLBACK_ANSI[len(colors.ansi) :]][:ANSI_COLORS]
    all_colors = [*ansi, background, foreground]
    grays = _grayscale(background, all_colors)
    accent = _accent(ansi, background, foreground)
    dark = luminance(background) < 0.5
    surface = _snap(all_colors, _shift(background, 8))
    panel = _snap(all_colors, _shift(background, 16))
    muted = _muted(grays, background, 6 if dark else 4)
    secondary = ansi[5]
    active = secondary if contrast_ratio(secondary, surface) >= 2.5 else ansi[3]

    return Theme(
        name="system",
        primary=_rgb(accent),
        secondary=_rgb(secondary),
        accent=_rgb(accent),
        foreground=_rgb(foreground),
        # Transparent RGB keeps terminal transparency while giving Textual's
        # ANSIToTruecolor.dim_color a valid RGB triplet (ansi_default leaves triplet=None).
        background=f"rgba({background[0]},{background[1]},{background[2]},0.0)",
        surface=_rgb(surface),
        panel=_rgb(panel),
        error=_rgb(ansi[1]),
        success=_rgb(ansi[2]),
        warning=_rgb(ansi[3]),
        dark=dark,
        variables={
            "text": _rgb(foreground),
            "text-muted": _rgb(muted),
            "scrollbar": _rgb(grays[3]),
            "scrollbar-corner": _rgb(background),
            "scrollbar-hover": _rgb(grays[5]),
            "scrollbar-blurred": _rgb(grays[2]),
            "border": _rgb(accent),
            "border-blurred": _rgb(grays[4]),
            "footer-key-foreground": _rgb(foreground),
            "footer-key-background": _rgb(accent),
            "footer-item-background": _rgb(background),
            "footer-foreground": _rgb(foreground),
            "footer-background": _rgb(background),
            "footer-description-foreground": _rgb(foreground),
            "footer-description-background": _rgb(background),
            "button-color-foreground": _rgb(background),
            "button-color-background": _rgb(accent),
            "block-cursor-text-style": "b" if dark else "none",
            "input-cursor-text-style": "reverse",
            "input-selection-background": _rgb(accent),
            "breadcrumb": _rgb(accent),
            "breadcrumb-active": _rgb(active),
        },
    )


def _parse_color_spec(value: str) -> RGB | None:
    if (rgb_match := _RGB_RE.search(value)) is not None:
        red, green, blue = rgb_match.groups()
        return (_channel(red), _channel(green), _channel(blue))
    if (hex_match := _HEX_RE.search(value)) is None:
        return None
    digits = hex_match.group(1)
    width = len(digits) // 3
    return (
        _channel(digits[:width]),
        _channel(digits[width : width * 2]),
        _channel(digits[width * 2 :]),
    )


def _channel(value: str) -> int:
    return round(int(value, 16) / (16 ** len(value) - 1) * 255)


def _dense_ansi(parsed: dict[int, RGB]) -> list[RGB]:
    """The terminal's 16 ANSI colors, or the fallback set when the reply is incomplete."""
    if all(index in parsed for index in range(ANSI_COLORS)):
        return [parsed[index] for index in range(ANSI_COLORS)]
    return list(_FALLBACK_ANSI)


def _accent(ansi: list[RGB], background: RGB, foreground: RGB) -> RGB:
    """The palette color that stays most visible on both the terminal bg and fg."""
    candidates = [color for index, color in enumerate(ansi) if index not in (0, 8)]
    return max(
        candidates,
        key=lambda color: min(contrast_ratio(color, background), contrast_ratio(color, foreground)),
    )


def _muted(grays: list[RGB], background: RGB, start: int) -> RGB:
    for color in grays[start:]:
        if contrast_ratio(color, background) >= MUTED_CONTRAST:
            return color
    return grays[-1]


def _shift(color: RGB, amount: int) -> RGB:
    red, green, blue = color
    return (min(red + amount, 255), min(green + amount, 255), min(blue + amount, 255))


def _blend(start: RGB, end: RGB, ratio: float) -> RGB:
    return (
        round(start[0] + (end[0] - start[0]) * ratio),
        round(start[1] + (end[1] - start[1]) * ratio),
        round(start[2] + (end[2] - start[2]) * ratio),
    )


def _snap(palette: list[RGB], color: RGB) -> RGB:
    return min(palette, key=lambda candidate: math.dist(candidate, color))


def _grayscale(background: RGB, palette: list[RGB], steps: int = 12) -> list[RGB]:
    endpoint = (255, 255, 255) if luminance(background) < 0.5 else (0, 0, 0)
    return [
        _snap(palette, _blend(background, endpoint, index / (steps - 1))) for index in range(steps)
    ]


def _rgb(color: RGB) -> str:
    return Color(*color).hex


def _fallback_palette() -> Palette:
    """Fallback when the terminal does not answer OSC queries (cosmic-rose)."""
    return Palette(background=(20, 8, 13), foreground=(235, 235, 235), ansi=list(_FALLBACK_ANSI))
