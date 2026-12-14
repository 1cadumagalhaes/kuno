"""Read and validate CHANGELOG.md entries used for releases.

    uv run python scripts/changelog.py check [VERSION]
    uv run python scripts/changelog.py notes VERSION

`check` verifies the project version in pyproject.toml (and optional VERSION,
for example a release tag like v0.3.0) has a matching `## [x.y.z]` section at
the top of CHANGELOG.md. `notes` prints that section for the GitHub release
body.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = ROOT / "CHANGELOG.md"
PYPROJECT = ROOT / "pyproject.toml"

HEADING = re.compile(r"^## \[(?P<version>[^\]]+)\]", re.MULTILINE)


def sections(text: str) -> list[tuple[str, str]]:
    """Return (version, section text with its heading) in file order."""
    headings = list(HEADING.finditer(text))
    result: list[tuple[str, str]] = []
    for index, match in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        result.append((match.group("version"), text[match.start() : end].strip()))
    return result


def project_version() -> str:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def normalize(version: str) -> str:
    return version.removeprefix("v")


def cmd_check(expected: str | None) -> int:
    version = project_version()
    if expected is not None and normalize(expected) != version:
        print(
            f"tag {expected} does not match pyproject.toml version {version}",
            file=sys.stderr,
        )
        return 1
    versions = [entry for entry, _ in sections(CHANGELOG.read_text(encoding="utf-8"))]
    top = versions[0] if versions else "none"
    if top != version:
        print(f"CHANGELOG.md top section is {top}, expected {version}", file=sys.stderr)
        return 1
    print(f"CHANGELOG.md has an entry for {version}")
    return 0


def cmd_notes(version: str) -> int:
    wanted = normalize(version)
    for entry, text in sections(CHANGELOG.read_text(encoding="utf-8")):
        if entry == wanted:
            print(text)
            return 0
    print(f"CHANGELOG.md has no section for {wanted}", file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser("check", help="verify the top CHANGELOG entry")
    check.add_argument("version", nargs="?", help="optional release tag to match")

    notes = subparsers.add_parser("notes", help="print one CHANGELOG section")
    notes.add_argument("version", help="version or release tag")

    args = parser.parse_args()
    if args.command == "check":
        return cmd_check(args.version)
    return cmd_notes(args.version)


if __name__ == "__main__":
    raise SystemExit(main())
