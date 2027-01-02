#Requires -Version 7.4
# Build the Windows installer into build\packages\. Run from the repository root with uv
# on PATH and Inno Setup 6 installed (it is on GitHub's windows-2025 image).
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

$root = (Get-Location).Path
$build = Join-Path $root "build"
$payload = Join-Path $build "payload"
$packages = Join-Path $build "packages"
# Start clean: an earlier build's files would be packaged, and a second Python nested in the first.
foreach ($old in $payload, "$build\python-dist", "$build\wheel") {
    if (Test-Path $old) { Remove-Item -Recurse -Force $old }
}
New-Item -ItemType Directory -Force -Path $payload, $packages | Out-Null

$version = [regex]::Match((Get-Content -Raw pyproject.toml), '(?m)^version = "([^"]+)"').Groups[1].Value
if (-not $version) { throw "No version in pyproject.toml." }

# A private Python that travels with the till, so the computer needs none of its own.
uv python install 3.15 --no-bin --no-registry --install-dir "$build\python-dist"
# The full version only: uv also leaves a cpython-3.15-* junction beside the real folder.
$dist = @(Get-ChildItem -Directory "$build\python-dist" -Filter "cpython-3.15.*")
if ($dist.Count -ne 1) { throw "Expected one Python in $build\python-dist, found $($dist.Count)." }
$runtime = "$payload\napos-runtime"
Copy-Item -Recurse $dist[0].FullName $runtime
$python = "$runtime\python.exe"
Remove-Item -Force -ErrorAction SilentlyContinue "$runtime\Lib\EXTERNALLY-MANAGED"

uv export --locked --no-dev --no-emit-project --quiet -o "$build\requirements.txt"
& $python -I -m pip install --disable-pip-version-check --no-compile --only-binary=:all: --require-hashes -r "$build\requirements.txt"
uv export --locked --only-group build --no-emit-project --quiet -o "$build\build-constraints.txt"
uv build --wheel --build-constraints "$build\build-constraints.txt" --require-build-hashes --out-dir "$build\wheel"
$wheel = (Get-Item "$build\wheel\*.whl").FullName
& $python -I -m pip install --disable-pip-version-check --no-compile --no-deps $wheel

# pip's .exe launchers name this build folder. The shortcuts call pythonw.exe and napos.cmd calls python.exe.
Remove-Item -Recurse -Force "$runtime\Scripts"
# Prune PySide6 to the allowlisted LGPL-compatible runtime and generate SBOM/notices.
& $python -I "$root\packaging\ci\check_installed.py" prepare `
    --platform windows `
    --prefix $payload `
    --site-packages "$runtime\Lib\site-packages" `
    --python-root $runtime
# PySide6 ships *.tmpl.py templates that are not Python until it fills them in.
# The bytecode is tied to no file time, which installing can shift, so none is compiled again.
& $python -I -m compileall -q -f --invalidation-mode unchecked-hash -x '\.tmpl\.py$|[\\/]tests?[\\/]' -s $payload "$runtime\Lib"

Copy-Item "$root\packaging\windows\napos-kiosk-watch.pyw" $payload
Copy-Item "$root\packaging\windows\napos.cmd" $payload
Copy-Item "$root\packaging\THIRD_PARTY_COMPLIANCE.md" $payload
Copy-Item "$root\LICENSE" $payload
Copy-Item "$root\CHANGE_DATES.md" $payload

$compiler = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
& $compiler /Qp "/DAppVersion=$version" "/DPayload=$payload" "/O$packages" "$root\packaging\windows\napos.iss"
