"""Tests for the lockstep workspace release helpers."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

import pytest
import yaml
from scripts import workspace_release

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.3.0"


def copy_workspace(destination: Path) -> Path:
    """Copy the files `check` and `bump` read into an isolated workspace."""
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "pyproject.toml", destination / "pyproject.toml")
    for source in (REPO_ROOT / "packages").glob("*/pyproject.toml"):
        target = destination / "packages" / source.parent.name / "pyproject.toml"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    workflows = destination / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    for name in ("release.yml", "ci.yml"):
        shutil.copy2(REPO_ROOT / ".github" / "workflows" / name, workflows / name)
    return destination


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """Give each test a throwaway copy of the workspace metadata."""
    return copy_workspace(tmp_path / "workspace")


def edit(path: Path, old: str, new: str) -> None:
    """Replace the first occurrence of `old`, failing loudly when absent."""
    body = path.read_text(encoding="utf-8")
    assert old in body, f"{path} does not contain {old!r}"
    path.write_text(body.replace(old, new, 1), encoding="utf-8")


def run_check(workspace: Path, tag: str | None = None) -> int:
    """Run `check` against the isolated workspace."""
    arguments = ["--root", str(workspace), "check"]
    if tag is not None:
        arguments.append(tag)
    return workspace_release.main(arguments)


def workflow_steps(workspace: Path, job: str) -> list[dict[str, object]]:
    """Return the step list of one release workflow job."""
    path = workspace / ".github" / "workflows" / "release.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return cast("list[dict[str, object]]", document["jobs"][job]["steps"])


def publish_dir(step: dict[str, object]) -> object:
    """Return the `packages-dir` input of one publish step, if any."""
    inputs = step.get("with")
    return inputs.get("packages-dir") if isinstance(inputs, dict) else None


def write_steps(workspace: Path, job: str, steps: list[dict[str, object]]) -> None:
    """Replace the step list of one release workflow job."""
    path = workspace / ".github" / "workflows" / "release.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["jobs"][job]["steps"] = steps
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def test_check_passes_on_this_repository(capsys: pytest.CaptureFixture[str]) -> None:
    assert workspace_release.main(["check"]) == 0
    assert "in lockstep" in capsys.readouterr().out


def test_check_accepts_a_tag_matching_every_version(workspace: Path) -> None:
    assert run_check(workspace, f"v{VERSION}") == 0


def test_check_rejects_a_tag_mismatch(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_check(workspace, "v9.9.9") == 1
    assert "does not match workspace version" in capsys.readouterr().err


def test_check_rejects_a_member_version_drift(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(
        workspace / "packages" / "kuno-helm" / "pyproject.toml",
        f'version = "{VERSION}"',
        'version = "0.4.0"',
    )
    assert run_check(workspace) == 1
    assert "packages/kuno-helm/pyproject.toml: version 0.4.0 != 0.3.0" in capsys.readouterr().err


@pytest.mark.parametrize("dependency", ["kuno==0.2.0", f"kuno>={VERSION}"])
def test_check_rejects_a_member_kuno_dependency_drift(
    workspace: Path, capsys: pytest.CaptureFixture[str], dependency: str
) -> None:
    edit(
        workspace / "packages" / "kuno-keda" / "pyproject.toml",
        f'dependencies = ["kuno=={VERSION}"]',
        f'dependencies = ["{dependency}"]',
    )
    assert run_check(workspace) == 1
    assert f'dependencies must contain "kuno=={VERSION}"' in capsys.readouterr().err


def test_check_rejects_an_unmapped_workspace_source(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(
        workspace / "pyproject.toml",
        "kuno-traefik = { workspace = true }\n",
        "",
    )
    assert run_check(workspace) == 1
    assert "[tool.uv.sources] needs kuno-traefik" in capsys.readouterr().err


def test_check_rejects_an_unpinned_optional_dependency(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(
        workspace / "pyproject.toml",
        f'helm = ["kuno-helm=={VERSION}"]',
        f'helm = ["kuno-helm>={VERSION}"]',
    )
    assert run_check(workspace) == 1
    assert (
        f"[project.optional-dependencies].helm has kuno-helm>={VERSION}, "
        f"expected kuno-helm=={VERSION}"
    ) in capsys.readouterr().err


def test_check_rejects_a_missing_all_entry(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(workspace / "pyproject.toml", f'    "kuno-keda=={VERSION}",\n', "")
    assert run_check(workspace) == 1
    assert f"].all needs kuno-keda=={VERSION}" in capsys.readouterr().err


def test_check_rejects_a_missing_publish_step(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    steps = [
        step
        for step in workflow_steps(workspace, "publish-pypi")
        if publish_dir(step) != "dist/kuno-helm"
    ]
    write_steps(workspace, "publish-pypi", steps)
    assert run_check(workspace) == 1
    error = capsys.readouterr().err
    assert "job publish-pypi must publish" in error
    assert "dist/kuno-helm" in error


def test_check_rejects_publishing_kuno_before_an_extra(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    steps = workflow_steps(workspace, "publish-pypi")
    root_step = next(step for step in steps if publish_dir(step) == "dist/kuno")
    steps.remove(root_step)
    steps.insert(0, root_step)
    write_steps(workspace, "publish-pypi", steps)
    assert run_check(workspace) == 1
    assert "job publish-pypi must publish" in capsys.readouterr().err


def test_bump_rewrites_every_version_and_keeps_check_green(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert workspace_release.main(["--root", str(workspace), "bump", "v0.4.0"]) == 0
    root_pyproject = (workspace / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.4.0"' in root_pyproject
    assert root_pyproject.count("==0.4.0") == 23
    for path in (workspace / "packages").glob("*/pyproject.toml"):
        member = path.read_text(encoding="utf-8")
        assert 'version = "0.4.0"' in member
        assert 'dependencies = ["kuno==0.4.0"]' in member

    capsys.readouterr()
    assert run_check(workspace, "v0.4.0") == 0
    assert "workspace 0.4.0" in capsys.readouterr().out


def test_bump_rejects_a_non_semver_version(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert workspace_release.main(["--root", str(workspace), "bump", "0.4"]) == 1
    assert "is not an X.Y.Z version" in capsys.readouterr().err
