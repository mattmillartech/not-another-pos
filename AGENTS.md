# AGENTS.md

## Local CI checks

Run these commands from the repository root using the locked `uv` environment before opening or updating a pull request (they match `.github/workflows/ci.yml`, including bundled `PySide6` `.pyi` stubs and `sqlcipher3`):

```bash
uv sync --locked --extra agent
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked --extra agent mypy src/napos
QT_QPA_PLATFORM=offscreen uv run --locked --extra agent pytest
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

When upgrading `ruff` in `uv.lock`, keep `rev` for `astral-sh/ruff-pre-commit` in `.pre-commit-config.yaml` pinned to the same version so local hooks and CI stay aligned.

## Ubuntu 24.04 `.deb` packaging and verification

Run these commands on Ubuntu 24.04 to reproduce the `.deb` build and packaged SQLCipher verification executed in `.github/workflows/ci.yml` and `.github/workflows/release.yml`:

```bash
packaging/build-deb.sh --output-dir dist
sudo apt-get update && sudo apt-get install -y ./dist/not-another-pos_*.deb
packaging/verify-deb.sh
```

To generate and check the release checksums file locally:

```bash
(cd dist && sha256sum *.deb > SHA256SUMS && sha256sum -c SHA256SUMS)
```
