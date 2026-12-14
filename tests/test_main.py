"""Tests for the ``python -m kuno`` entry point."""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
from importlib.metadata import entry_points
from pathlib import Path

import pytest

import kuno.__main__ as package_main
import kuno.cli


def test_package_main_reexports_the_cli_entrypoint() -> None:
    assert package_main.main is kuno.cli.main


@pytest.mark.parametrize("code", [0, 3])
def test_run_module_executes_main_and_propagates_its_exit_code(
    code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_main(argv: list[str] | None = None) -> int:
        calls.append([] if argv is None else list(argv))
        return code

    monkeypatch.setattr(kuno.cli, "main", fake_main)
    monkeypatch.delitem(sys.modules, "kuno.__main__", raising=False)

    with pytest.raises(SystemExit) as excinfo:
        runpy.run_module("kuno", run_name="__main__")

    assert excinfo.value.code == code
    assert calls == [[]]


def test_console_script_points_at_the_cli_entrypoint() -> None:
    matches = [entry for entry in entry_points(group="console_scripts") if entry.name == "kuno"]

    assert [entry.value for entry in matches] == ["kuno.cli:main"]


def test_module_invocation_prints_the_version() -> None:
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

    result = subprocess.run(
        [sys.executable, "-m", "kuno", "--version"],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        timeout=120,
    )

    assert result.returncode == 0
    assert result.stdout == "kuno 0.3.0\n"
    assert result.stderr == ""
