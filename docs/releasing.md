# Releasing

`kuno` publishes eleven distributions from one repository: the `kuno` app and ten `kuno-*` extra packages under `packages/`. They are **lockstep versioned**: one version number, one tag, one release, eleven uploads.

## Lockstep policy

- `pyproject.toml` (root) and every `packages/kuno-*/pyproject.toml` carry the same `version`, currently `0.3.0`.
- Every extra depends on `kuno==X.Y.Z`, and every `kuno-*` requirement in root `[project.optional-dependencies]` is pinned to `==X.Y.Z` (including the `all` group, which must list all ten extras).
- `[tool.uv.sources]` maps each extra to `{ workspace = true }`, so development installs use the local packages while published wheels resolve the same version from PyPI.
- The tag is `vX.Y.Z` and `scripts/workspace_release.py check "$TAG"` refuses to release when the tag, the root version and the member versions disagree.
- Extras are published **before** `kuno`, so the moment `kuno==X.Y.Z` becomes visible on PyPI every `kuno-*==X.Y.Z` extra is already live: `uv tool install "kuno[extra]"` or `"kuno[all]"` then never fails mid-release because a pinned extra is still missing from the index.

`uv run python scripts/workspace_release.py check` verifies all of the above, including that `.github/workflows/release.yml` publishes all ten extras before `kuno` in both `publish-pypi` and `publish-testpypi`. It runs in CI (`ci.yml`), in `make check`, and again in the release workflow.

## PyPI Trusted Publishers

Every distribution publishes with OIDC from `release.yml`; no API tokens exist in the repository. Each needs its own Trusted Publisher entry on PyPI (**Your projects → Publishing → Add a new pending publisher**). The rows below follow the publish order: the ten extras first, `kuno` last.

| Distribution | Owner | Repository | Workflow | Environment | Status |
| --- | --- | --- | --- | --- | --- |
| `kuno-argo-rollouts` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-argo-workflows` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-argocd` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-cert-manager` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-external-secrets` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-gateway-api` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-helm` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-keda` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-prometheus` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno-traefik` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | pending |
| `kuno` | `1cadumagalhaes` | `kuno` | `release.yml` | `release` | configured |

The `release` environment must exist in the repository (Settings → Environments). Dry-runs of the TestPyPI path additionally need a `testpypi` environment, and each distribution needs a TestPyPI Trusted Publisher with `environment: testpypi` if TestPyPI uploads are wanted.

## Release procedure

1. Bump every version in lockstep:

   ```sh
   uv run python scripts/workspace_release.py bump X.Y.Z
   uv sync --all-extras        # or: uv lock, then uv sync --all-extras
   ```

2. Add the `## [X.Y.Z] - YYYY-MM-DD` section to `CHANGELOG.md` (it must be the top section) and refresh the site pages:

   ```sh
   uv run python scripts/build_changelog_page.py
   ```

3. Run the gate locally:

   ```sh
   uv run python scripts/workspace_release.py check
   make check
   uv run python scripts/workspace_release.py build --out-dir dist
   uv run python scripts/workspace_release.py smoke --dist-dir dist/all
   ```

   `build` produces 11 wheels and 11 sdists (22 files in `dist/all/`). `smoke` installs `kuno[argocd]` and `kuno[all]` into throwaway `UV_TOOL_DIR`/`UV_TOOL_BIN_DIR` directories, checks `kuno --version`, and verifies the `kuno.extras` entry points load with no warnings and register the expected views (3 for `argocd`, 33 for `all`).

4. Commit, tag and push:

   ```sh
   git commit -am "chore(release): X.Y.Z"
   git tag vX.Y.Z
   git push origin main --tags
   ```

5. The tag runs `.github/workflows/release.yml`:

   - `verify-and-build` syncs all extras, runs `changelog.py check` and `workspace_release.py check` against the tag, lints, type-checks, runs the non-terminal and terminal test suites, then builds and smoke-tests the distributions and uploads them as the `workspace-dists` artifact.
   - `publish-pypi` downloads the artifact and publishes the ten `kuno-*` extras in alphabetical order, then `kuno`, each with `skip-existing: true` so a re-run only fills gaps.
   - `github-release` attaches `dist/all/*` to the GitHub release with notes from `CHANGELOG.md`.

6. Verify on PyPI that all eleven files for `X.Y.Z` are present, then `uv tool install "kuno[all]==X.Y.Z"` in a clean environment.

### Dry-run and TestPyPI

`workflow_dispatch` runs `verify-and-build` only when `target` is `dry-run` (the default). Selecting `testpypi` additionally runs `publish-testpypi`, which uploads the same eleven distributions to `https://test.pypi.org/legacy/` in the same order. No tag is created and no GitHub release is published on dispatch.

## Troubleshooting

- **`check` fails on the workflow** — a publish step is missing or `kuno` is listed before an extra. The job's step list must stay in sync with `packages/`; adding an extra without a publish step would silently drop it from the release.
- **`uv tool install` fails in `smoke`** — the wheels under `--dist-dir` are stale or incomplete. Re-run `build --out-dir dist`.
- **PyPI rejects an upload as already existing** — `skip-existing: true` covers that, but a partially published version still cannot be rewritten. Bump the patch version instead of re-uploading a changed file.
