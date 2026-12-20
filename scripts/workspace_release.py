"""Keep the kuno workspace packages versioned and published in lockstep.

    uv run python scripts/workspace_release.py check [TAG]
    uv run python scripts/workspace_release.py bump VERSION
    uv run python scripts/workspace_release.py build --out-dir dist
    uv run python scripts/workspace_release.py smoke --dist-dir dist/all

`check` proves that `kuno` and every `packages/kuno-*` extra share one version,
are wired into the workspace and every extra group, and that the release
workflow publishes all 10 extras before `kuno`. `bump` rewrites those versions
in place, `build` produces 11 wheels plus 11 sdists, and `smoke` installs the
built distributions into throwaway uv tool directories.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any, cast

import yaml

ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = "packages"
ROOT_PACKAGE = "kuno"
RELEASE_WORKFLOW = Path(".github") / "workflows" / "release.yml"
PUBLISH_ACTION = "pypa/gh-action-pypi-publish@release/v1"
PUBLISH_JOBS = ("publish-pypi", "publish-testpypi")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
PROJECT_VERSION_RE = re.compile(r'^version\s*=\s*"[^"]*"', re.MULTILINE)
KUNO_PIN_RE = re.compile(r"(?P<name>kuno-[a-z0-9-]+)\s*(?:==|>=)\s*[0-9][^\s\"']*")
MEMBER_KUNO_DEP_RE = re.compile(r'"(?P<name>kuno)\s*(?:==|>=)\s*[^"]*"')
REQUIREMENT_RE = re.compile(r"^(?P<name>kuno[a-z0-9-]*)(?P<spec>.*)$")

ARGOCD_VIEW_IDS = frozenset(
    {
        "argocd:applications",
        "argocd:applicationsets",
        "argocd:appprojects",
    }
)

# Mirrors tests/test_extras_integration.py (EXPECTED_VIEW_IDS): 31 CRD views plus
# the two kuno-helm release views.
EXPECTED_VIEW_IDS = frozenset(
    {
        "argocd:applications",
        "argocd:applicationsets",
        "argocd:appprojects",
        "argo-workflows:workflows",
        "argo-workflows:cronworkflows",
        "argo-workflows:workflowtemplates",
        "argo-rollouts:rollouts",
        "argo-rollouts:analysisruns",
        "traefik:ingressroutes",
        "traefik:ingressroutetcps",
        "traefik:middlewares",
        "traefik:tlsstores",
        "cert-manager:certificates",
        "cert-manager:certificaterequests",
        "cert-manager:issuers",
        "cert-manager:clusterissuers",
        "cert-manager:challenges",
        "external-secrets:externalsecrets",
        "external-secrets:secretstores",
        "external-secrets:clustersecretstores",
        "gateway-api:gateways",
        "gateway-api:httproutes",
        "gateway-api:grpcroutes",
        "gateway-api:referencegrants",
        "prometheus:servicemonitors",
        "prometheus:podmonitors",
        "prometheus:prometheusrules",
        "prometheus:alertmanagers",
        "keda:scaledobjects",
        "keda:scaledjobs",
        "keda:triggerauthentications",
        "helm:releases",
        "helm:revisions",
    }
)

SMOKE_SCRIPT = r"""
import json
import logging
import sys
from importlib.metadata import entry_points
from pathlib import Path

import kuno
from kuno.ext import ENTRY_POINT_GROUP, get_registry, load_extras, reset_registry

expected_ids = frozenset(json.loads(sys.argv[1]))
expected_entry_points = frozenset(json.loads(sys.argv[2]))
tool_dir = Path(sys.argv[3]).resolve()

messages = []


class _Capture(logging.Handler):
    def emit(self, record):
        messages.append(record.getMessage())


logger = logging.getLogger("kuno.ext")
logger.addHandler(_Capture())
logger.setLevel(logging.WARNING)

found = frozenset(ep.name for ep in entry_points(group=ENTRY_POINT_GROUP))
reset_registry()
load_extras(force=True)
view_ids = frozenset(spec.view_id for spec in get_registry().all_extras())

problems = []
imported_from = getattr(kuno, "__file__", None)
if imported_from is None:
    problems.append(f"kuno has no __file__, expected an install under {tool_dir}")
else:
    resolved = Path(imported_from).resolve()
    if not resolved.is_relative_to(tool_dir):
        problems.append(f"kuno imported from {resolved}, expected it under {tool_dir}")
if found != expected_entry_points:
    problems.append(f"entry points {sorted(found)} != {sorted(expected_entry_points)}")
if messages:
    problems.append(f"extras emitted warnings: {messages}")
if view_ids != expected_ids:
    problems.append(
        "views missing={} unexpected={}".format(
            sorted(expected_ids - view_ids), sorted(view_ids - expected_ids)
        )
    )
if problems:
    print("\n".join(problems), file=sys.stderr)
    sys.exit(1)
print(f"loaded {len(found)} extras and {len(view_ids)} views")
"""


class ReleaseError(Exception):
    """Raised when a workspace file cannot be read, parsed or rewritten."""


def load_toml(path: Path) -> dict[str, Any]:
    """Parse one TOML file, reporting the culprit path on failure."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        msg = f"cannot read {path}: {error}"
        raise ReleaseError(msg) from error
    except tomllib.TOMLDecodeError as error:
        msg = f"{path}: invalid TOML: {error}"
        raise ReleaseError(msg) from error


def table(value: object) -> dict[str, Any]:
    """Return ``value`` when it is a table, otherwise an empty table."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def seq(value: object) -> list[Any]:
    """Return ``value`` when it is an array, otherwise an empty array."""
    return cast("list[Any]", value) if isinstance(value, list) else []


def text(value: object, default: str = "") -> str:
    """Return a non-empty string, otherwise ``default``."""
    return value if isinstance(value, str) and value else default


def strings(value: object) -> list[str]:
    """Return the string items of an array, dropping anything else."""
    return [item for item in seq(value) if isinstance(item, str)]


def project_of(path: Path) -> dict[str, Any]:
    """Return the ``[project]`` table of a pyproject file."""
    return table(load_toml(path).get("project"))


def member_pyprojects(root: Path) -> list[Path]:
    """Return every workspace member pyproject file, in directory order."""
    return sorted((root / PACKAGES_DIR).glob("*/pyproject.toml"))


def member_names(root: Path) -> list[str]:
    """Return every workspace member distribution name."""
    return [text(project_of(path).get("name")) for path in member_pyprojects(root)]


def member_entry_points(root: Path) -> list[str]:
    """Return every ``kuno.extras`` entry point name declared by a member."""
    names: list[str] = []
    for path in member_pyprojects(root):
        group = table(table(project_of(path).get("entry-points")).get("kuno.extras"))
        names.extend(str(key) for key in group)
    return sorted(names)


def workspace_version(root: Path) -> str:
    """Return the root package version that every member must match."""
    version = text(project_of(root / "pyproject.toml").get("version"))
    if not version:
        msg = f"{root / 'pyproject.toml'} has no [project] version"
        raise ReleaseError(msg)
    return version


def report(errors: list[str], summary: str) -> int:
    """Print one error per line and return the process exit code."""
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print(summary)
    return 0


def publish_steps(document: object, job: str) -> list[str]:
    """Return the ``packages-dir`` of every PyPI publish step in ``job``."""
    jobs = table(document).get("jobs")
    result: list[str] = []
    for step in seq(table(table(jobs).get(job)).get("steps")):
        if not isinstance(step, dict):
            continue
        if step.get("uses") != PUBLISH_ACTION:
            continue
        result.append(text(table(step.get("with")).get("packages-dir"), "<missing packages-dir>"))
    return result


def publish_errors(root: Path, names: list[str]) -> list[str]:
    """Verify the release workflow publishes each extra before ``kuno``."""
    path = root / RELEASE_WORKFLOW
    rel = RELEASE_WORKFLOW.as_posix()
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        return [f"{rel}: cannot read workflow: {error}"]
    except yaml.YAMLError as error:
        return [f"{rel}: invalid YAML: {error}"]
    expected = [f"dist/{name}" for name in names] + [f"dist/{ROOT_PACKAGE}"]
    errors: list[str] = []
    for job in PUBLISH_JOBS:
        found = publish_steps(document, job)
        if found != expected:
            errors.append(
                f"{rel}: job {job} must publish {', '.join(expected)} in that order, "
                f"found {', '.join(found) or 'nothing'}"
            )
    return errors


def member_errors(root: Path, version: str, data: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Verify every workspace member and return its errors plus names."""
    optional = table(table(data.get("project")).get("optional-dependencies"))
    sources = table(table(table(data.get("tool")).get("uv")).get("sources"))
    all_group = strings(optional.get("all"))
    errors: list[str] = []
    names: list[str] = []
    for path in member_pyprojects(root):
        rel = path.relative_to(root).as_posix()
        member = project_of(path)
        name = text(member.get("name"))
        names.append(name)
        member_version = text(member.get("version"), "missing")
        if member_version != version:
            errors.append(f"{rel}: version {member_version} != {version}")
        dependencies = strings(member.get("dependencies"))
        if f"kuno=={version}" not in dependencies:
            errors.append(
                f'{rel}: dependencies must contain "kuno=={version}", found {dependencies}'
            )
        if not table(table(member.get("entry-points")).get("kuno.extras")):
            errors.append(f'{rel}: missing [project.entry-points."kuno.extras"] entry')
        if table(sources.get(name)).get("workspace") is not True:
            errors.append(
                f"pyproject.toml: [tool.uv.sources] needs {name} = {{ workspace = true }}"
            )
        if f"{name}=={version}" not in all_group:
            errors.append(
                f"pyproject.toml: [project.optional-dependencies].all needs {name}=={version}"
            )
    return errors, names


def check(root: Path, tag: str | None) -> int:
    """Verify lockstep versions, workspace wiring and the release workflow."""
    data = load_toml(root / "pyproject.toml")
    project = table(data.get("project"))
    version = text(project.get("version"))
    if not version:
        return report([f"{root / 'pyproject.toml'}: missing [project] version"], "")

    errors: list[str] = []
    if tag is not None and tag.removeprefix("v") != version:
        errors.append(f"tag {tag} does not match workspace version {version}")

    optional = table(project.get("optional-dependencies"))
    member_failures, names = member_errors(root, version, data)
    errors.extend(member_failures)

    for group, entries in optional.items():
        for entry in strings(entries):
            match = REQUIREMENT_RE.match(entry.strip())
            if match is None:
                continue
            wanted = f"{match['name']}=={version}"
            if entry.strip() != wanted:
                errors.append(
                    f"pyproject.toml: [project.optional-dependencies].{group} has {entry}, expected {wanted}"
                )

    errors.extend(publish_errors(root, names))
    return report(errors, f"workspace {version}: kuno and {len(names)} extras are in lockstep")


def bump(root: Path, version: str) -> int:
    """Rewrite the root and every member to ``version`` in place."""
    wanted = version.removeprefix("v")
    if not VERSION_RE.match(wanted):
        return report([f"{version} is not an X.Y.Z version"], "")

    errors: list[str] = []
    root_path = root / "pyproject.toml"
    body = root_path.read_text(encoding="utf-8")
    updated, version_hits = PROJECT_VERSION_RE.subn(f'version = "{wanted}"', body, count=1)
    updated, pin_hits = KUNO_PIN_RE.subn(lambda match: f"{match['name']}=={wanted}", updated)
    if version_hits == 0:
        errors.append(f"{root_path}: missing [project] version")
    if pin_hits == 0:
        errors.append(f"{root_path}: no kuno-* pins in [project.optional-dependencies]")
    if not errors and updated != body:
        root_path.write_text(updated, encoding="utf-8")

    members = member_pyprojects(root)
    for path in members:
        rel = path.relative_to(root).as_posix()
        body = path.read_text(encoding="utf-8")
        updated, version_hits = PROJECT_VERSION_RE.subn(f'version = "{wanted}"', body, count=1)
        updated, dep_hits = MEMBER_KUNO_DEP_RE.subn(f'"kuno=={wanted}"', updated)
        if version_hits == 0:
            errors.append(f"{rel}: missing [project] version")
            continue
        if dep_hits == 0:
            errors.append(f'{rel}: missing "kuno==..." dependency')
            continue
        if updated != body:
            path.write_text(updated, encoding="utf-8")

    summary = f"bumped kuno and {len(members)} extras to {wanted}; run `uv sync --all-extras` to refresh uv.lock"
    return report(errors, summary)


def run(
    command: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one command with bounded, captured output."""
    return subprocess.run(  # noqa: S603
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def tail(message: str, lines: int = 15) -> str:
    """Keep the last ``lines`` lines of a subprocess message."""
    kept = [line for line in message.splitlines() if line.strip()][-lines:]
    return " | ".join(kept)


def build(root: Path, out_dir: Path) -> int:
    """Build one wheel and one sdist per workspace package plus root."""
    version = workspace_version(root)
    packages = [ROOT_PACKAGE, *member_names(root)]
    all_dir = out_dir / "all"
    if all_dir.exists():
        shutil.rmtree(all_dir)
    all_dir.mkdir(parents=True)
    errors: list[str] = []

    for name in packages:
        package_dir = out_dir / name
        process = run(
            ["uv", "build", "--package", name, "--out-dir", str(package_dir), "--clear"],
            cwd=root,
        )
        if process.returncode != 0:
            errors.append(f"uv build --package {name} failed: {tail(process.stderr)}")
            continue
        wheels = sorted(package_dir.glob("*.whl"))
        sdists = sorted(package_dir.glob("*.tar.gz"))
        normalized = name.replace("-", "_")
        if len(wheels) != 1 or not wheels[0].name.startswith(f"{normalized}-{version}-"):
            errors.append(
                f"{name}: expected one {normalized}-{version}-*.whl, found {[p.name for p in wheels]}"
            )
        if len(sdists) != 1 or sdists[0].name != f"{normalized}-{version}.tar.gz":
            errors.append(
                f"{name}: expected {normalized}-{version}.tar.gz, found {[p.name for p in sdists]}"
            )
        for artifact in [*wheels, *sdists]:
            shutil.copy2(artifact, all_dir / artifact.name)

    produced = sorted(all_dir.iterdir())
    expected = 2 * len(packages)
    if len(produced) != expected:
        errors.append(f"{all_dir}: expected {expected} artifacts, found {len(produced)}")

    return report(errors, f"built {len(packages)} distributions for {version} into {all_dir}")


def tool_install(env_root: Path, dist_dir: Path, requirement: str) -> tuple[Path, Path, list[str]]:
    """Install ``requirement`` into an isolated uv tool directory."""
    dist_dir = dist_dir.resolve()
    tool_dir = env_root / "tool"
    bin_dir = env_root / "bin"
    tool_dir.mkdir(parents=True)
    bin_dir.mkdir(parents=True)
    env = {**os.environ, "UV_TOOL_DIR": str(tool_dir), "UV_TOOL_BIN_DIR": str(bin_dir)}
    process = run(
        [
            "uv",
            "tool",
            "install",
            "--reinstall",
            "--no-sources",
            "--find-links",
            str(dist_dir),
            requirement,
        ],
        cwd=env_root,
        env=env,
    )
    if process.returncode != 0:
        return tool_dir, bin_dir, [f"uv tool install {requirement} failed: {tail(process.stderr)}"]
    return tool_dir, bin_dir, []


def smoke_scenario(
    env_root: Path,
    dist_dir: Path,
    requirement: str,
    *,
    version: str,
    expected_ids: frozenset[str],
    expected_entry_points: frozenset[str],
) -> list[str]:
    """Install one requirement and verify the CLI version and loaded extras."""
    tool_dir, bin_dir, errors = tool_install(env_root, dist_dir, requirement)
    if errors:
        return errors
    binary = bin_dir / ROOT_PACKAGE
    if not binary.exists():
        return [f"{requirement}: uv tool install did not create {binary}"]
    process = run([str(binary), "--version"])
    if process.returncode != 0:
        return [f"{requirement}: kuno --version failed: {tail(process.stderr)}"]
    reported = process.stdout.strip()
    if reported != f"{ROOT_PACKAGE} {version}":
        return [f"{requirement}: kuno --version reported {reported!r}, expected kuno {version}"]
    python = tool_dir / ROOT_PACKAGE / "bin" / "python"
    if not python.exists():
        return [f"{requirement}: no interpreter at {python}"]
    process = run(
        [
            str(python),
            "-c",
            SMOKE_SCRIPT,
            json.dumps(sorted(expected_ids)),
            json.dumps(sorted(expected_entry_points)),
            str(tool_dir.resolve()),
        ]
    )
    if process.returncode != 0:
        return [f"{requirement}: extras smoke test failed: {tail(process.stderr)}"]
    print(f"smoke ok: {requirement} -> {reported} ({process.stdout.strip()})")
    return []


def smoke(root: Path, dist_dir: Path) -> int:
    """Install the built distributions in isolated tool dirs and probe extras."""
    version = workspace_version(root)
    entry_points = member_entry_points(root)
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="kuno-smoke-") as temporary:
        env_root = Path(temporary)
        errors.extend(
            smoke_scenario(
                env_root / "argocd",
                dist_dir,
                f"{ROOT_PACKAGE}[argocd]=={version}",
                version=version,
                expected_ids=ARGOCD_VIEW_IDS,
                expected_entry_points=frozenset({"argocd"}),
            )
        )
        errors.extend(
            smoke_scenario(
                env_root / "all",
                dist_dir,
                f"{ROOT_PACKAGE}[all]=={version}",
                version=version,
                expected_ids=EXPECTED_VIEW_IDS,
                expected_entry_points=frozenset(entry_points),
            )
        )
    return report(errors, f"smoke passed for kuno[argocd] and kuno[all] {version}")


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch to one subcommand."""
    parser = argparse.ArgumentParser(prog="workspace_release.py", description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="workspace root (default: repo root)"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser(
        "check", help="verify lockstep versions and the release workflow"
    )
    check_parser.add_argument("tag", nargs="?", help="release tag to match, for example v0.3.0")

    bump_parser = subparsers.add_parser("bump", help="rewrite every package version in lockstep")
    bump_parser.add_argument("version", help="new version, for example 0.4.0 or v0.4.0")

    build_parser = subparsers.add_parser("build", help="build all workspace distributions")
    build_parser.add_argument(
        "--out-dir", type=Path, required=True, help="directory receiving per-package builds"
    )

    smoke_parser = subparsers.add_parser(
        "smoke", help="install built distributions in isolated uv tools"
    )
    smoke_parser.add_argument(
        "--dist-dir", type=Path, required=True, help="directory holding wheels and sdists"
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            return check(args.root, args.tag)
        if args.command == "bump":
            return bump(args.root, args.version)
        if args.command == "build":
            return build(args.root, args.out_dir)
        return smoke(args.root, args.dist_dir)
    except ReleaseError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
