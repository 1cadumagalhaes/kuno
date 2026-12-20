
.PHONY: format format-check lint lint-check lint-unsafe typecheck test run pre-commit check og og-check changelog-page changelog-page-check dev-tools tui-check tui-test

ARGS :=
TU_VERSION ?= 1.6.1

ifdef CTX
ARGS += --context $(CTX)
endif

ifdef NS
ARGS += --namespace $(NS)
endif

format:
	uv run ruff format .

format-check:
	uv run ruff format --check .

lint:
	uv run ruff check --fix .

lint-check:
	uv run ruff check .

lint-unsafe:
	uv run ruff check --fix --unsafe-fixes .

typecheck:
	uv run ty check --error-on-warning

test:
	uv run pytest

run:
	uv run python -m kuno $(ARGS)

pre-commit:
	uv run ruff format .
	uv run ruff check --fix .
	uv run ty check
	uv run pytest

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run ty check --error-on-warning
	uv run python scripts/changelog.py check
	uv run python scripts/workspace_release.py check
	uv run python scripts/build_changelog_page.py --check
	uv run pytest

og:
	uv run --with cairosvg --with pillow python scripts/build_og_cards.py

og-check:
	uv run --with cairosvg --with pillow python scripts/build_og_cards.py --check

changelog-page:
	uv run python scripts/build_changelog_page.py

changelog-page-check:
	uv run python scripts/build_changelog_page.py --check

dev-tools:
	uv run python scripts/install_tu.py --version $(TU_VERSION)

tui-check:
	uv run python scripts/check_tui_terminal.py

tui-test:
	KUNO_REQUIRE_TU=1 uv run pytest -m terminal -v
