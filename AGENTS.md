# Agent Instructions

## Local CI Checks

Run these commands from the repository root using the locked `uv` environment so dependencies (including bundled `PySide6` `.pyi` stubs and `sqlcipher3`) match CI:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy src/napos
QT_QPA_PLATFORM=offscreen uv run --locked pytest
```

To auto-format Python files with Ruff:

```sh
uv run --locked ruff format .
```

## Pre-commit Hooks

Install the configured pre-commit hooks locally (optional, recommended):

```sh
pre-commit install
```

Or run them without installing globally:

```sh
uvx pre-commit run --all-files
```

When upgrading `ruff` in `uv.lock`, keep `rev` for `astral-sh/ruff-pre-commit` in `.pre-commit-config.yaml` pinned to the same version so local hooks and CI stay aligned.
