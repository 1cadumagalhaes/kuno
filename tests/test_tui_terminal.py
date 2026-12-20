"""Real-terminal end-to-end tests driving kuno inside ``terminal-use`` (``tu``)."""

from __future__ import annotations

import os
import re
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from tests.tu_harness import (
    EXPECTED_TEXT,
    FakeKubeCluster,
    TuSession,
    find_tu,
    isolated_env,
    list_sessions,
)

if TYPE_CHECKING:
    from collections.abc import Generator

pytestmark = pytest.mark.terminal


def _require_tu() -> None:
    if find_tu() is not None:
        return
    message = "terminal-use (tu) is not installed; run `make dev-tools`"
    if os.environ.get("KUNO_REQUIRE_TU") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _wait_for_config(session: TuSession, needle: str, *, timeout_s: float = 5.0) -> str:
    deadline = time.monotonic() + timeout_s
    path = session.env.config_path
    while True:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        if needle in text:
            return text
        if time.monotonic() >= deadline:
            raise AssertionError(f"config.toml did not contain {needle!r}; got:\n{text}")
        time.sleep(0.05)


@contextmanager
def _open_session() -> Generator[tuple[FakeKubeCluster, TuSession]]:
    _require_tu()
    name: str | None = None
    try:
        with (
            FakeKubeCluster() as cluster,
            isolated_env(cluster.port) as env,
            TuSession(env=env) as session,
        ):
            name = session.name
            session.wait_text("storefront-7d9f", timeout_ms=25000)
            yield cluster, session
    finally:
        if name is not None:
            active_names = [entry.get("name") for entry in list_sessions()]
            assert name not in active_names, f"leaked tu session: {name}"


def test_startup_navigation_and_view_switches() -> None:
    with _open_session() as (_cluster, session):
        screen = session.screenshot_text()
        for needle in EXPECTED_TEXT:
            assert needle in screen

        session.press("j", "i")
        info = session.wait_text("pod/catalog-55bd")
        assert "Pod Info" in info
        assert "pod/catalog-55bd" in info

        session.press("k")
        back_info = session.wait_text("pod/storefront-7d9f")
        assert "pod/storefront-7d9f" in back_info
        session.press("i")
        session.wait_absent("Pod Info")

        session.press("N")
        ns_screen = session.wait_text("default")
        assert "Namespaces" in ns_screen
        assert "default" in ns_screen

        session.press("C")
        ctx_screen = session.wait_text("Contexts")
        assert "Contexts" in ctx_screen
        assert "demo-cluster" in ctx_screen

        session.press("P")
        pods_screen = session.wait_text("storefront-7d9f")
        assert "Pods" in pods_screen
        assert "storefront-7d9f" in pods_screen

        session.press("?")
        shortcuts = session.wait_text("SHORTCUTS")
        assert "SHORTCUTS" in shortcuts
        assert ":config" in shortcuts

        session.press("Escape")
        session.wait_absent("SHORTCUTS")


def _type_command(session: TuSession, text: str) -> str:
    session.press(":")
    session.wait_text(r"│:│.*command")
    session.type_text(text)
    return session.wait_text(r"│:│.*" + re.escape(text))


def _run_command(session: TuSession, text: str) -> None:
    _type_command(session, text)
    session.press("Enter")


def test_command_bar_theme_persistence_and_quit() -> None:
    with _open_session() as (_cluster, session):
        _type_command(session, "pods")
        suggestions = session.wait_text("▸ pods")
        assert "▸ pods" in suggestions
        session.press("Escape")
        session.wait_absent(r"│:│")

        _run_command(session, "namespaces")
        session.wait_absent(r"│:│")
        assert "Namespaces" in session.wait_text("Namespaces")

        _run_command(session, "pods")
        session.wait_absent(r"│:│")
        assert "storefront-7d9f" in session.wait_text("storefront-7d9f")

        _run_command(session, "theme nord")
        session.wait_absent(r"│:│")
        assert 'theme = "nord"' in _wait_for_config(session, 'theme = "nord"')

        _run_command(session, "theme")
        session.wait_absent(r"│:│")
        assert 'theme = "system"' in _wait_for_config(session, 'theme = "system"')

        _run_command(session, "nope")
        error_screen = session.wait_text("Unknown command: nope")
        assert "Unknown command: nope" in error_screen
        session.press("Escape")
        session.wait_absent(r"│:│")

        _run_command(session, "q")
        status = session.wait_exit(timeout_s=10.0)
        assert status.get("alive") is False
        assert status.get("exit_code") == 0


def test_viewers_logs_yaml_describe_and_events() -> None:
    with _open_session() as (_cluster, session):
        session.press("l")
        logs_screen = session.wait_text("Logs — storefront-7d9f")
        assert "Logs — storefront-7d9f" in logs_screen
        logs_body = session.wait_text("order accepted|booting storefront-7d9f")
        assert "order accepted" in logs_body or "booting storefront-7d9f" in logs_body
        session.press("Escape")
        session.wait_absent("Logs — storefront-7d9f")

        session.press("y")
        yaml_screen = session.wait_text("example.invalid/storefront-7d9f:1.4.2")
        assert "YAML — storefront-7d9f" in yaml_screen
        assert "example.invalid/storefront-7d9f:1.4.2" in yaml_screen
        session.press("Escape")
        session.wait_absent("YAML — storefront-7d9f")

        session.press("d")
        describe_screen = session.wait_text("Scheduled")
        assert "Describe — storefront-7d9f" in describe_screen
        assert "node-a" in describe_screen
        assert "Scheduled" in describe_screen
        session.press("Escape")
        session.wait_absent("Describe — storefront-7d9f")

        session.press("Ctrl+E")
        events_screen = session.wait_text("Scheduled")
        assert "Events — pod/storefront-7d9f" in events_screen
        assert "Scheduled" in events_screen
        session.press("Escape")
        session.wait_absent("Events — pods/storefront-7d9f")


def test_delete_confirmation_cancel_and_confirm() -> None:
    with _open_session() as (cluster, session):
        session.press("Ctrl+D")
        modal = session.wait_text("Delete pod/storefront-7d9f")
        assert "Delete pod/storefront-7d9f" in modal
        session.press("n")
        session.wait_absent("Delete pod/storefront-7d9f")
        assert cluster.deleted_paths == []

        session.press("Ctrl+D")
        modal_again = session.wait_text("Delete pod/storefront-7d9f")
        assert "Delete pod/storefront-7d9f" in modal_again
        session.press("y")
        after = session.wait_text("3 pods")
        assert "3 pods" in after
        assert cluster.deleted_paths == ["/api/v1/namespaces/storefront/pods/storefront-7d9f"]
