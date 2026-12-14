# Contributing to Kuno

Thank you for your interest in contributing to Kuno!

## Getting Started

1. Fork the repository
2. Clone your fork: `git clone https://github.com/1cadumagalhaes/kuno.git`
3. Create a branch: `git checkout -b my-feature`

## Development Setup

1. Install [uv](https://docs.astral.sh/uv/)
2. `uv sync`
3. `make check` (format, lint, typecheck, changelog check, tests)

Optional: `make dev-tools` installs the pinned [terminal-use](https://github.com/flipbit03/terminal-use) (`tu`) binary for real-terminal UI checks (`make tui-check`).

## How to Contribute

### Reporting Bugs

Open an issue using the bug report template. Include:
- Steps to reproduce
- Expected behavior
- Actual behavior
- Environment details (OS, Kubernetes version, etc.)

### Requesting Features

Open an issue using the feature request template. Describe:
- The problem you're trying to solve
- Your proposed solution
- Any alternatives you've considered

### Submitting Changes

1. Make your changes
2. Add tests if applicable
3. Ensure all tests pass
4. Open a pull request

## Releasing

Releases are cut from a tag. The Release workflow checks that the tag matches `pyproject.toml` and the top `CHANGELOG.md` section, publishes to PyPI, and creates the GitHub Release from that changelog section.

1. Add the release notes to `CHANGELOG.md` under a new `## [x.y.z] - YYYY-MM-DD` heading at the top, then run `make changelog-page` to rebuild `site/changelog/` and `site/en/changelog/` (`make check` fails when they are stale).
2. Bump `version` in `pyproject.toml` and run `uv lock` to refresh `uv.lock`.
3. Commit, tag `vX.Y.Z`, and push the tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
4. Watch the Release workflow create the GitHub Release titled `kuno vX.Y.Z`.

Preview or backfill release notes locally with `uv run python scripts/changelog.py notes vX.Y.Z`; `make check` runs the same changelog validation locally.

## Code Style

- Follow standard conventions for the language in use
- Write clear commit messages
- Keep PRs focused and manageable

## License

By contributing, you agree that your contributions will be licensed under the Apache License 2.0.