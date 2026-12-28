# AGENTS.md

## Local CI checks

Run these commands from the repository root using the locked `uv` environment before opening or updating a pull request (they match `.github/workflows/ci.yml`, including bundled `PySide6` `.pyi` stubs and `sqlcipher3`):

```bash
uv sync --locked --extra agent
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked --extra agent mypy src/napos scripts
QT_QPA_PLATFORM=offscreen uv run --locked --extra agent pytest -n auto
```

To auto-format Python files with Ruff:

```bash
uv run --locked ruff format .
```

## Pre-commit hooks

Install the configured pre-commit hooks locally (optional, recommended):

```bash
pre-commit install
```

Or run them without installing globally:

```bash
uvx pre-commit run --all-files
```

The local `mypy` hook runs `uv run --locked --extra agent mypy src/napos scripts` on Python changes and requires a synced `uv` environment (`uv sync --locked --extra agent`).

When upgrading `ruff` in `uv.lock`, keep `rev` for `astral-sh/ruff-pre-commit` in `.pre-commit-config.yaml` pinned to the same version so local hooks and CI stay aligned.
