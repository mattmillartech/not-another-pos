# AGENTS.md

## Local CI checks

Run these commands from the repository root using the locked `uv` environment before opening or updating a pull request (they match `.github/workflows/ci.yml`, including bundled `PySide6` `.pyi` stubs and `sqlcipher3`):

```bash
uv sync --locked --extra agent
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python scripts/lint_qml.py
uv run --locked --extra agent mypy src/napos scripts packaging/ci/check_installed.py packaging/ci/retire_legacy_binaries.py packaging/windows/napos-kiosk-watch.pyw
uv run --locked actionlint
QT_QPA_PLATFORM=offscreen uv run --locked --extra agent pytest -n auto
```

On Linux, also check packaging shell scripts (matches the Linux `test` job in `.github/workflows/ci.yml`):

```bash
find packaging -type f -name '*.sh' -print0 | sort -z | xargs -0 -n 1 sh -n
find packaging -type f -name '*.sh' -print0 | sort -z | xargs -0 shellcheck
```

On Windows (`pwsh`), also check packaging PowerShell scripts (matches the Windows `test` job in `.github/workflows/ci.yml`):

```powershell
Get-ChildItem -Path packaging -Recurse -Filter '*.ps1' | ForEach-Object {
    $tokens = $null; $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$tokens, [ref]$errors)
    if ($errors.Count -gt 0) { $errors | Format-Table Extent, Message -AutoSize; exit 1 }
}
Invoke-ScriptAnalyzer -Path packaging -Recurse -Severity Error, Warning
```

On Windows (PowerShell), mirror the Windows CI pytest flags (`--dist loadscope` with 4 workers to reduce concurrent SQLCipher file contention):

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv run --locked --extra agent pytest -n 4 --dist loadscope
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

The local `mypy` hook runs `uv run --locked --extra agent mypy src/napos scripts packaging/ci/check_installed.py packaging/ci/retire_legacy_binaries.py packaging/windows/napos-kiosk-watch.pyw` on Python changes and requires a synced `uv` environment (`uv sync --locked --extra agent`). The local `actionlint` hook runs `uv run --locked actionlint` on `.github/workflows/*.yml` and `.github/workflows/*.yaml` changes. The `shellcheck` hook lints `.sh` scripts under `packaging/`.

When upgrading `ruff` in `uv.lock`, keep `rev` for `astral-sh/ruff-pre-commit` in `.pre-commit-config.yaml` pinned to the same version so local hooks and CI stay aligned.

## Docs-only sanity check

For documentation-only changes limited to the allowlisted paths (`README.md`, `docs/art/*.svg`), run the same bounded docs sanity and release/license consistency checks used by the CI docs-only path:

```bash
python3 scripts/ci_docs_only.py verify
python3 packaging/ci/check_installed.py verify-release-gate
```
