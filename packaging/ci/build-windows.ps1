# Build the Windows installer into build\packages\. Run from the repository root with uv
# on PATH and Inno Setup 6 installed (it is on GitHub's windows-2025 image).
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

$root = (Get-Location).Path
$build = Join-Path $root "build"
$payload = Join-Path $build "payload"
$packages = Join-Path $build "packages"
New-Item -ItemType Directory -Force -Path $payload, $packages | Out-Null

$version = [regex]::Match((Get-Content -Raw pyproject.toml), '(?m)^version = "([^"]+)"').Groups[1].Value
if (-not $version) { throw "No version in pyproject.toml." }

# A private Python that travels with the till, so the computer needs none of its own.
uv python install 3.15 --no-bin --no-registry --install-dir "$build\python-dist"
# The full version only: uv also leaves a cpython-3.15-* junction beside the real folder.
$dist = @(Get-ChildItem -Directory "$build\python-dist" -Filter "cpython-3.15.*")
if ($dist.Count -ne 1) { throw "Expected one Python in $build\python-dist, found $($dist.Count)." }
Copy-Item -Recurse $dist[0].FullName "$payload\python"
$python = "$payload\python\python.exe"
Remove-Item -Force -ErrorAction SilentlyContinue "$payload\python\Lib\EXTERNALLY-MANAGED"

uv export --locked --no-dev --no-emit-project --quiet -o "$build\requirements.txt"
& $python -I -m pip install --disable-pip-version-check --no-compile --only-binary=:all: --require-hashes -r "$build\requirements.txt"
uv build --wheel --out-dir "$build\wheel"
$wheel = (Get-Item "$build\wheel\*.whl").FullName
& $python -I -m pip install --disable-pip-version-check --no-compile --no-deps $wheel

# pip's .exe launchers name this build folder. The shortcuts call pythonw.exe instead.
Remove-Item -Recurse -Force "$payload\python\Scripts"
# PySide6 ships *.tmpl.py templates that are not Python until it fills them in.
& $python -I -m compileall -q -x '\.tmpl\.py$' -s $payload "$payload\python\Lib\site-packages"

$compiler = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
& $compiler /Qp "/DAppVersion=$version" "/DPayload=$payload" "/O$packages" "$root\packaging\windows\napos.iss"
