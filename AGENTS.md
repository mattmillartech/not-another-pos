# Agent Instructions

## Local CI Checks

Run these commands from the repository root using the locked `uv` environment so dependencies (including bundled `PySide6` `.pyi` stubs and `sqlcipher3`) match CI:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked mypy src/napos
QT_QPA_PLATFORM=offscreen uv run --locked pytest
```
