"""Tests for kuno's cached per-context UI state."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kuno.state import CACHE_APP_DIR, STATE_FILENAME, KunoState, state_path

if TYPE_CHECKING:
    from pathlib import Path


def test_state_path_honors_xdg_cache_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))

    assert state_path() == cache / "kuno" / "state.json"
    assert CACHE_APP_DIR == "kuno"
    assert STATE_FILENAME == "state.json"


def test_state_path_falls_back_to_the_home_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    assert state_path() == tmp_path / "home" / ".cache" / "kuno" / "state.json"


def test_state_path_treats_an_empty_xdg_cache_home_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    assert state_path() == tmp_path / "home" / ".cache" / "kuno" / "state.json"


def test_kuno_state_defaults_to_the_xdg_cache_path() -> None:
    assert KunoState().path == state_path()


def test_kuno_state_round_trips_namespaces_through_orjson(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = KunoState(path=path)
    assert state.namespace_for("prod") is None

    state.remember_namespace("prod", "payments")
    state.remember_namespace("staging", "default")

    raw = path.read_text(encoding="utf-8")
    assert raw.startswith('{\n  "namespaces": {')
    assert '"prod": "payments"' in raw
    assert '"staging": "default"' in raw

    reloaded = KunoState(path=path)
    assert reloaded.namespace_for("prod") == "payments"
    assert reloaded.namespace_for("staging") == "default"
    assert reloaded.namespaces == {"prod": "payments", "staging": "default"}


def test_kuno_state_overwrites_the_namespace_of_a_context(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = KunoState(path=path)
    state.remember_namespace("prod", "payments")
    state.remember_namespace("prod", "billing")

    assert KunoState(path=path).namespace_for("prod") == "billing"


def test_kuno_state_ignores_a_missing_file(tmp_path: Path) -> None:
    state = KunoState(path=tmp_path / "missing" / "state.json")

    assert state.namespaces == {}
    assert state.namespace_for("prod") is None


@pytest.mark.parametrize(
    "content",
    [b"{ not json", b"[1, 2]", b'"text"', b'{"namespaces": []}', b'{"namespaces": null}'],
    ids=["corrupt", "array", "string", "list-payload", "null-payload"],
)
def test_kuno_state_ignores_unusable_payloads(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "state.json"
    path.write_bytes(content)

    assert KunoState(path=path).namespaces == {}


def test_kuno_state_drops_entries_that_are_not_strings(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_bytes(b'{"namespaces": {"prod": "payments", "staging": 7, "bill": null}}')

    assert KunoState(path=path).namespaces == {"prod": "payments"}


def test_kuno_state_ignores_a_path_it_cannot_read(tmp_path: Path) -> None:
    assert KunoState(path=tmp_path).namespaces == {}


def test_kuno_state_keeps_memory_when_saving_fails(tmp_path: Path) -> None:
    state = KunoState(path=tmp_path)

    state.remember_namespace("prod", "payments")

    assert state.namespace_for("prod") == "payments"
    assert state.namespaces == {"prod": "payments"}
