"""Tests for Kubernetes quantity parsing and formatting helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kuno.k8s.quantities import (
    format_age,
    format_cpu,
    format_memory,
    format_percent,
    format_use_limit,
    format_use_pct,
    format_use_req,
    parse_cpu_millicores,
    parse_iso_age_seconds,
    parse_memory_bytes,
    parse_since_duration,
    usage_percent,
)

_NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

_NO_TIMESTAMP = (None, 12, True, "", "   ", "not-a-date")

_CPU_CASES: tuple[tuple[object, int | None], ...] = (
    ("250m", 250),
    ("0.5", 500),
    (".5", 500),
    ("1e-3", 1),
    ("2", 2000),
    ("1000m", 1000),
    ("-100m", None),
    ("abc", None),
    ("", None),
    (None, None),
    (4, None),
    (True, None),
)

_MEMORY_CASES: tuple[tuple[object, int | None], ...] = (
    ("128Mi", 128 * 1024**2),
    ("1Ki", 1024),
    ("1Gi", 1024**3),
    ("1Ti", 1024**4),
    ("1Ei", 1024**6),
    ("10M", 10 * 1000**2),
    ("1G", 1000**3),
    ("1T", 1000**4),
    ("100k", 100 * 1000),
    ("1000m", 1),
    ("512", 512),
    (0, 0),
    (4096, 4096),
    (-5, None),
    (True, None),
    (1.5, None),
    ("-10Mi", None),
    ("bogus", None),
    ("", None),
    (None, None),
)

_FORMAT_CPU_CASES: tuple[tuple[int | None, str], ...] = (
    (None, "-"),
    (0, "0"),
    (250, "250m"),
    (1000, "1"),
    (1500, "1500m"),
    (2000, "2"),
)

_FORMAT_MEMORY_CASES: tuple[tuple[int | None, str], ...] = (
    (None, "-"),
    (0, "0B"),
    (1000, "1000B"),
    (1536, "1Ki"),
    (1024**2 - 1, "1023Ki"),
    (1024**2, "1Mi"),
    (3 * 1024**2 + 512, "3Mi"),
    (31832 * 1024, "31Mi"),
    (103672 * 1024, "101Mi"),
    (128 * 1024**2, "128Mi"),
    (1024**3, "1Gi"),
    (1024**4, "1Ti"),
)

_FORMAT_AGE_CASES: tuple[tuple[int | None, str], ...] = (
    (None, "-"),
    (-5, "0s"),
    (0, "0s"),
    (59, "59s"),
    (60, "1m"),
    (3599, "59m"),
    (3600, "1h"),
    (86399, "23h"),
    (86400, "1d"),
    (41 * 86400, "41d"),
)

_SINCE_CASES: tuple[tuple[str, int], ...] = (
    ("1h30m", 5400),
    ("90s", 90),
    ("90", 90),
    ("1d", 86400),
    ("1w", 604800),
    ("1.5h", 5400),
    ("2h30m10s", 9010),
)

_INVALID_SINCE = ("abc", "500ms", "0", "1h 30m", "-5s")


@pytest.mark.parametrize(("value", "expected"), _CPU_CASES)
def test_parse_cpu_millicores(value: object, expected: int | None) -> None:
    assert parse_cpu_millicores(value) == expected


@pytest.mark.parametrize(("value", "expected"), _MEMORY_CASES)
def test_parse_memory_bytes(value: object, expected: int | None) -> None:
    assert parse_memory_bytes(value) == expected


def test_parse_cpu_millicores_truncates_fractions() -> None:
    assert parse_cpu_millicores("100u") == 0
    assert parse_cpu_millicores("1.2345") == 1234


@pytest.mark.parametrize(("value", "expected"), _FORMAT_CPU_CASES)
def test_format_cpu(value: int | None, expected: str) -> None:
    assert format_cpu(value) == expected


@pytest.mark.parametrize(("value", "expected"), _FORMAT_MEMORY_CASES)
def test_format_memory(value: int | None, expected: str) -> None:
    assert format_memory(value) == expected


def test_format_memory_never_reports_zero_mebibytes() -> None:
    assert format_memory(1024**2 - 1) == "1023Ki"
    assert format_memory(1024**2 - 1) != "0Mi"


def test_format_use_req() -> None:
    assert format_use_req(None, None, format_cpu) == "-"
    assert format_use_req(250, 500, format_cpu) == "250m/500m"
    assert format_use_req(None, 100, format_cpu) == "-/100m"
    assert format_use_req(1024**2, None, format_memory) == "1Mi/-"


@pytest.mark.parametrize(
    ("used", "total", "expected"),
    [
        (250, 1000, 25),
        (0, 1000, 0),
        (1000, 1000, 100),
        (1500, 1000, 150),
        (1, 3, 33),
        (2, 3, 67),
        (None, 1000, None),
        (250, None, None),
        (None, None, None),
        (250, 0, None),
        (250, -1000, None),
    ],
)
def test_usage_percent(used: int | None, total: int | None, expected: int | None) -> None:
    assert usage_percent(used, total) == expected


@pytest.mark.parametrize(
    ("used", "total", "expected"),
    [
        (250, 1000, "25%"),
        (0, 1000, "0%"),
        (1500, 1000, "150%"),
        (None, 1000, "-"),
        (250, None, "-"),
        (None, None, "-"),
        (250, 0, "-"),
    ],
)
def test_format_percent(used: int | None, total: int | None, expected: str) -> None:
    assert format_percent(used, total) == expected


@pytest.mark.parametrize(
    ("used", "total", "expected"),
    [
        (250, 1000, "250m/1 25%"),
        (0, 1000, "0/1 0%"),
        (None, None, "-"),
        (None, 1000, "-/1"),
        (250, None, "250m/-"),
        (250, 0, "250m/0"),
    ],
)
def test_format_use_pct(used: int | None, total: int | None, expected: str) -> None:
    assert format_use_pct(used, total, format_cpu) == expected


def test_format_use_pct_accepts_a_memory_formatter() -> None:
    assert format_use_pct(512 * 1024**2, 1024**3, format_memory) == "512Mi/1Gi 50%"


@pytest.mark.parametrize(
    ("used", "req", "lim", "expected"),
    [
        (250, 500, 1000, "250m/1 25%"),
        (None, 500, 1000, "-/1"),
        (250, 500, None, "250m/500m"),
        (None, None, None, "-"),
        (None, None, 1000, "-/1"),
        (250, None, 0, "250m/0"),
        (0, None, 1000, "0/1 0%"),
    ],
)
def test_format_use_limit(
    used: int | None, req: int | None, lim: int | None, expected: str
) -> None:
    assert format_use_limit(used, req, lim, format_cpu) == expected


def test_format_use_limit_falls_back_to_the_request_without_a_limit() -> None:
    assert format_use_limit(250, 500, None, format_cpu) == format_use_req(250, 500, format_cpu)
    assert format_use_limit(250, 500, 1000, format_cpu) == format_use_pct(250, 1000, format_cpu)


@pytest.mark.parametrize(("value", "expected"), _FORMAT_AGE_CASES)
def test_format_age(value: int | None, expected: str) -> None:
    assert format_age(value) == expected


def test_parse_iso_age_seconds_uses_the_offset() -> None:
    assert parse_iso_age_seconds("2026-01-01T10:00:00Z", _NOW) == 7200
    assert parse_iso_age_seconds("2025-12-31T12:00:00+00:00", _NOW) == 86400
    assert parse_iso_age_seconds("2026-01-01T06:00:00-06:00", _NOW) == 0


def test_parse_iso_age_seconds_accepts_naive_moments() -> None:
    naive_now = datetime.fromisoformat("2026-01-01T12:00:00")
    assert parse_iso_age_seconds("2026-01-01T11:59:00", naive_now) == 60


def test_parse_iso_age_seconds_accepts_datetime_instances() -> None:
    assert parse_iso_age_seconds(_NOW - timedelta(minutes=3), _NOW) == 180


def test_parse_iso_age_seconds_clamps_future_timestamps() -> None:
    assert parse_iso_age_seconds("2026-01-02T00:00:00Z", _NOW) == 0


@pytest.mark.parametrize("value", _NO_TIMESTAMP)
def test_parse_iso_age_seconds_rejects_non_timestamps(value: object) -> None:
    assert parse_iso_age_seconds(value, _NOW) is None


@pytest.mark.parametrize(("value", "expected"), _SINCE_CASES)
def test_parse_since_duration(value: str, expected: int) -> None:
    assert parse_since_duration(value) == expected


@pytest.mark.parametrize("value", ["", "   "])
def test_parse_since_duration_blank_means_unbounded(value: str) -> None:
    assert parse_since_duration(value) is None


@pytest.mark.parametrize("value", _INVALID_SINCE)
def test_parse_since_duration_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError, match="duration"):
        parse_since_duration(value)
