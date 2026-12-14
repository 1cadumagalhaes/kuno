"""Tests for the batched terminal palette query and the derived system theme."""

from __future__ import annotations

import io

import pytest

from kuno import system_theme
from kuno.system_theme import (
    ANSI_COLORS,
    MIN_CONTRAST,
    RGB,
    Palette,
    Replies,
    build_system_theme,
    contrast_ratio,
    luminance,
    palette_from_replies,
    palette_query,
    parse_replies,
)

_THEME_VARIABLES = frozenset(
    {
        "text",
        "text-muted",
        "scrollbar",
        "scrollbar-corner",
        "scrollbar-hover",
        "scrollbar-blurred",
        "border",
        "border-blurred",
        "footer-key-foreground",
        "footer-key-background",
        "footer-item-background",
        "footer-foreground",
        "footer-background",
        "footer-description-foreground",
        "footer-description-background",
        "button-color-foreground",
        "button-color-background",
        "block-cursor-text-style",
        "input-cursor-text-style",
        "input-selection-background",
        "breadcrumb",
        "breadcrumb-active",
    }
)
_DARK = Palette(
    background=(20, 8, 13), foreground=(235, 235, 235), ansi=list(system_theme._FALLBACK_ANSI)
)
_LIGHT = Palette(
    background=(240, 240, 240), foreground=(20, 20, 20), ansi=list(system_theme._FALLBACK_ANSI)
)


def _ansi_reply() -> bytes:
    return b"".join(
        f"\x1b]4;{index};#{index:02x}{index:02x}{index:02x}\x1b\\".encode()
        for index in range(ANSI_COLORS)
    )


def test_palette_query_batches_fg_bg_ansi_and_a_da1_sentinel() -> None:
    expected = (
        b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
        + b"".join(f"\x1b]4;{index};?\x1b\\".encode() for index in range(ANSI_COLORS))
        + b"\x1b[c"
    )

    query = palette_query()

    assert query == expected
    assert query.count(b"\x1b]4;") == ANSI_COLORS
    assert query.endswith(b"\x1b[c")


def test_parse_replies_keeps_osc_four_palette_entries_out_of_fg_and_bg() -> None:
    replies = parse_replies(
        b"\x1b]10;rgb:ebeb/ebeb/ebeb\x1b\\"
        b"\x1b]11;#141414\x07"
        b"\x1b]4;10;rgb:0a0a/0a0a/0a0a\x1b\\"
        b"\x1b]4;11;#111111\x1b\\"
        b"\x1b[c"
    )

    assert replies == Replies(
        foreground=(235, 235, 235),
        background=(20, 20, 20),
        ansi={10: (10, 10, 10), 11: (17, 17, 17)},
    )


def test_parse_replies_reads_every_ansi_entry() -> None:
    replies = parse_replies(
        b"\x1b]10;#eeeeee\x1b\\\x1b]11;#111111\x1b\\" + _ansi_reply() + b"\x1b[c"
    )

    assert replies.foreground == (238, 238, 238)
    assert replies.background == (17, 17, 17)
    assert replies.ansi == {index: (index, index, index) for index in range(ANSI_COLORS)}


def test_parse_replies_ignores_an_empty_reply() -> None:
    assert parse_replies(b"") == Replies(foreground=None, background=None, ansi={})
    assert parse_replies(b"\x1b[c") == Replies(foreground=None, background=None, ansi={})


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("rgb:1414/0808/0d0d", (20, 8, 13)),
        ("rgb:14/08/0d", (20, 8, 13)),
        ("rgb:145/45/0", (20, 69, 0)),
        ("#eeeeee", (238, 238, 238)),
        ("#123", (17, 34, 51)),
        ("#112233", (17, 34, 51)),
        ("#fffffffff", (255, 255, 255)),
        ("#000000000000", (0, 0, 0)),
        ("not-a-color", None),
        ("rgb:xyz/xyz/xyz", None),
    ],
)
def test_parse_replies_decodes_rgb_and_hex_color_specs(spec: str, expected: RGB | None) -> None:
    replies = parse_replies(
        b"\x1b]10;rgb:ffff/ffff/ffff\x1b\\\x1b]11;rgb:0000/0000/0000\x1b\\"
        + f"\x1b]4;0;{spec}\x1b\\".encode()
        + b"\x1b[c"
    )

    assert replies.ansi.get(0) == expected


def test_palette_from_replies_needs_both_background_and_foreground() -> None:
    assert palette_from_replies(b"\x1b]10;rgb:ffff/ffff/ffff\x1b\\") is None
    assert palette_from_replies(b"\x1b]11;rgb:0000/0000/0000\x1b\\") is None
    assert palette_from_replies(b"") is None


def test_palette_from_replies_rejects_a_low_contrast_pair() -> None:
    assert contrast_ratio((150, 150, 150), (140, 140, 140)) < MIN_CONTRAST

    replies = b"\x1b]10;rgb:9696/9696/9696\x1b\\\x1b]11;rgb:8c8c/8c8c/8c8c\x1b\\"

    assert palette_from_replies(replies) is None


def test_palette_from_replies_accepts_a_high_contrast_pair() -> None:
    palette = palette_from_replies(b"\x1b]10;#eeeeee\x1b\\\x1b]11;#141414\x1b\\")

    assert palette is not None
    assert palette.foreground == (238, 238, 238)
    assert palette.background == (20, 20, 20)


def test_palette_from_replies_falls_back_when_the_ansi_reply_is_incomplete() -> None:
    palette = palette_from_replies(
        b"\x1b]10;rgb:eeee/eeee/eeee\x1b\\"
        b"\x1b]11;rgb:1414/0808/0d0d\x1b\\"
        b"\x1b]4;0;rgb:1111/1111/1111\x1b\\"
        b"\x1b]4;1;rgb:2222/2222/2222\x1b\\"
    )

    assert palette is not None
    assert palette.foreground == (238, 238, 238)
    assert palette.background == (20, 8, 13)
    assert palette.ansi == system_theme._FALLBACK_ANSI
    assert len(palette.ansi) == ANSI_COLORS


def test_palette_from_replies_keeps_a_complete_ansi_reply() -> None:
    palette = palette_from_replies(
        b"\x1b]10;rgb:eeee/eeee/eeee\x1b\\\x1b]11;rgb:1414/0808/0d0d\x1b\\" + _ansi_reply()
    )

    assert palette is not None
    assert palette.ansi == [(index, index, index) for index in range(ANSI_COLORS)]


def test_query_terminal_palette_returns_none_without_a_tty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(system_theme.sys, "stdin", io.StringIO())

    assert system_theme.query_terminal_palette() is None


@pytest.mark.parametrize(
    ("color", "expected"),
    [((0, 0, 0), 0.0), ((255, 255, 255), 1.0), ((255, 0, 0), 0.2126)],
)
def test_luminance_matches_wcag_relative_luminance(color: RGB, expected: float) -> None:
    assert luminance(color) == pytest.approx(expected, abs=1e-4)


def test_contrast_ratio_spans_one_to_twenty_one() -> None:
    assert contrast_ratio((10, 10, 10), (10, 10, 10)) == pytest.approx(1.0)
    assert contrast_ratio((0, 0, 0), (255, 255, 255)) == pytest.approx(21.0)
    assert contrast_ratio((255, 255, 255), (0, 0, 0)) == pytest.approx(21.0)


def test_build_system_theme_derives_a_dark_theme_from_the_terminal_palette() -> None:
    theme = build_system_theme(_DARK)

    assert theme.name == "system"
    assert theme.dark is True
    assert theme.background == "rgba(20,8,13,0.0)"
    assert set(theme.variables) == set(_THEME_VARIABLES)
    assert len(theme.variables) == 22
    assert theme.variables["block-cursor-text-style"] == "b"
    assert theme.variables["text"] == theme.foreground
    assert theme.primary == theme.accent
    assert len(theme.primary) == 7
    assert theme.primary.startswith("#")


def test_build_system_theme_marks_a_light_palette_as_light() -> None:
    theme = build_system_theme(_LIGHT)

    assert theme.name == "system"
    assert theme.dark is False
    assert theme.background == "rgba(240,240,240,0.0)"
    assert set(theme.variables) == set(_THEME_VARIABLES)
    assert len(theme.variables) == 22
    assert theme.variables["block-cursor-text-style"] == "none"


def test_build_system_theme_falls_back_without_a_palette() -> None:
    theme = build_system_theme()

    assert theme.name == "system"
    assert theme.dark is True
    assert theme.background == "rgba(20,8,13,0.0)"
    assert set(theme.variables) == set(_THEME_VARIABLES)
    assert len(theme.variables) == 22
