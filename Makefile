
.PHONY: format format-check lint lint-check lint-unsafe typecheck test run pre-commit check og og-check

ARGS :=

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
	uv run pytest

og:
	uv run --with cairosvg --with pillow python scripts/build_og_cards.py

og-check:
	uv run --with cairosvg --with pillow python scripts/build_og_cards.py --check
