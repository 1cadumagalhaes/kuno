"""Tests for the command-line entry point: parser, arguments, and startup."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kuno import cli
from kuno.app import SPLASH_LOGO, KunoApp
from kuno.config import KunoConfig
from kuno.models import StartupConfig
from kuno.system_theme import Palette


def test_build_parser_declares_the_program_and_every_flag() -> None:
    parser = cli.build_parser()

    assert parser.prog == "kuno"
    assert parser.description == "A terminal UI for Kubernetes."
    options = {option for action in parser._actions for option in action.option_strings}
    assert options == {
        "-h",
        "--help",
        "-v",
        "--version",
        "-c",
        "--ctx",
        "--context",
        "-n",
        "--ns",
        "--namespace",
        "-A",
        "--all-namespaces",
        "--readonly",
        "--read-only",
        "--kubeconfig",
        "--view",
        "-d",
        "--debug",
    }


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], StartupConfig()),
        (["-c", "prod"], StartupConfig(context="prod")),
        (["--ctx", "prod"], StartupConfig(context="prod")),
        (["--context", "prod"], StartupConfig(context="prod")),
        (["-n", "payments"], StartupConfig(namespace="payments")),
        (["--ns", "payments"], StartupConfig(namespace="payments")),
        (["--namespace", "payments"], StartupConfig(namespace="payments")),
        (
            ["-c", "prod", "--namespace", "payments"],
            StartupConfig(context="prod", namespace="payments"),
        ),
        (["-A"], StartupConfig(all_namespaces=True)),
        (["--all-namespaces"], StartupConfig(all_namespaces=True)),
        (["--readonly"], StartupConfig(read_only=True)),
        (["--read-only"], StartupConfig(read_only=True)),
        (
            ["-A", "--read-only"],
            StartupConfig(all_namespaces=True, read_only=True),
        ),
        (["--kubeconfig", "/tmp/kc"], StartupConfig(kubeconfig="/tmp/kc")),  # noqa: S108
        (["--view", "nodes"], StartupConfig(initial_view="nodes")),
    ],
)
def test_parse_args_supports_every_alias(argv: list[str], expected: StartupConfig) -> None:
    config, debug = cli.parse_args(argv)

    assert config == expected
    assert debug is False


@pytest.mark.parametrize("flag", ["-d", "--debug"])
def test_parse_args_enables_debugging(flag: str) -> None:
    config, debug = cli.parse_args([flag])

    assert config == StartupConfig()
    assert debug is True


def test_parse_args_dedupes_repeated_identical_flags() -> None:
    config, debug = cli.parse_args(
        [
            "-c",
            "prod",
            "--context",
            "prod",
            "-n",
            "a",
            "--ns",
            "a",
            "--kubeconfig",
            "/tmp/kc",  # noqa: S108
            "--kubeconfig",
            "/tmp/kc",  # noqa: S108
        ]
    )

    assert config == StartupConfig(context="prod", namespace="a", kubeconfig="/tmp/kc")  # noqa: S108
    assert debug is False


def test_parse_args_dedupes_repeated_identical_views() -> None:
    config, debug = cli.parse_args(["--view", "pods", "--view", "pods"])

    assert config == StartupConfig(initial_view="pods")
    assert debug is False


@pytest.mark.parametrize(
    ("argv", "match"),
    [
        (
            ["-c", "prod", "--context", "stage"],
            "conflicting values provided for context: 'prod', 'stage'",
        ),
        (
            ["-n", "payments", "--namespace", "billing"],
            "conflicting values provided for namespace: 'payments', 'billing'",
        ),
        (
            ["-c", "a", "-c", "b", "-c", "a"],
            "conflicting values provided for context: 'a', 'b'",
        ),
        (
            ["--kubeconfig", "/tmp/kc1", "--kubeconfig", "/tmp/kc2"],  # noqa: S108
            "conflicting values provided for kubeconfig: '/tmp/kc1', '/tmp/kc2'",
        ),
        (
            ["--view", "pods", "--view", "nodes"],
            "conflicting values provided for view: 'pods', 'nodes'",
        ),
    ],
)
def test_parse_args_rejects_conflicting_repeated_flags(
    argv: list[str], match: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.parse_args(argv)

    assert excinfo.value.code == 2
    assert match in capsys.readouterr().err


def test_get_version_reads_the_installed_metadata() -> None:
    assert cli._get_version() == "0.3.0"


@pytest.mark.parametrize("flag", ["-v", "--version"])
def test_main_prints_the_version_and_exits(
    flag: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main([flag], config=KunoConfig(path=tmp_path / "config.toml"))

    assert excinfo.value.code == 0
    assert capsys.readouterr().out == "kuno 0.3.0\n"


def test_main_runs_the_app_with_the_merged_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, object] = {}

    def fake_run(self: KunoApp) -> None:
        captured["startup_config"] = self.startup_config
        captured["kuno_config"] = self.kuno_config
        captured["terminal_palette"] = self._terminal_palette
        captured["debug_enabled"] = self.debug_enabled

    monkeypatch.setattr("kuno.app.KunoApp.run", fake_run)
    monkeypatch.setattr("kuno.system_theme.query_terminal_palette", lambda: None)
    config = KunoConfig(
        path=tmp_path / "config.toml",
        default_context="cfg-context",
        default_namespace="cfg-namespace",
    )

    result = cli.main(["-n", "cli-namespace"], config=config)

    assert result == 0
    assert captured["startup_config"] == StartupConfig(
        context="cfg-context", namespace="cli-namespace"
    )
    assert captured["kuno_config"] is config
    assert captured["terminal_palette"] is None
    assert captured["debug_enabled"] is False
    assert capsys.readouterr().out == f"{SPLASH_LOGO}\n"


@pytest.mark.parametrize(("argv", "expected"), [([], []), (["-d"], ["enabled"])])
def test_main_only_enables_debug_logging_with_the_flag(
    argv: list[str],
    expected: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []

    def fake_enable() -> logging.Logger:
        calls.append("enabled")
        return logging.getLogger("kuno-test")

    monkeypatch.setattr("kuno.app.KunoApp.run", lambda self: None)
    monkeypatch.setattr("kuno.cli._enable_debug_logging", fake_enable)

    assert cli.main(argv, config=KunoConfig(path=tmp_path / "config.toml")) == 0
    assert calls == expected
    assert capsys.readouterr().out == f"{SPLASH_LOGO}\n"


def test_terminal_palette_is_only_queried_for_system_themes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    palette = Palette(background=(0, 0, 0), foreground=(255, 255, 255), ansi=[])
    queries: list[str] = []

    def fake_query() -> Palette:
        queries.append("queried")
        return palette

    monkeypatch.setattr("kuno.system_theme.query_terminal_palette", fake_query)

    assert frozenset({"system", "textual-ansi"}) == cli.SYSTEM_THEMES
    assert cli._terminal_palette("nord") is None
    assert cli._terminal_palette("gruvbox") is None
    assert queries == []
    assert cli._terminal_palette("system") is palette
    assert cli._terminal_palette("textual-ansi") is palette
    assert queries == ["queried", "queried"]


def test_importing_cli_does_not_import_textual_or_kubernetes() -> None:
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "import kuno.cli\n"
                "heavy = sorted({n.split('.')[0] for n in sys.modules})\n"
                "heavy = [n for n in heavy if n in {'textual', 'kubernetes'}]\n"
                "print(heavy)\n"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        timeout=120,
    )

    assert result.returncode == 0
    assert result.stdout.strip() == "[]"
    assert result.stderr == ""
