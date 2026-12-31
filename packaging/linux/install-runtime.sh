#!/bin/sh
# Install the offline, hash-locked runtime and the till into a package staging root,
# for packages that run on the distribution's own Python (Arch Linux and Fedora).
set -eu

python="$1"
staging_root="$2"
wheelhouse="$3"
app_wheel="$4"
platform="${5:-linux}"
packaging_dir=$(cd "$(dirname "$0")/.." && pwd)
runtime_dir=/usr/lib/napos-runtime
launcher_dir="$staging_root/usr/bin"

test -f "$wheelhouse/requirements.txt"
"$python" -m pip install --disable-pip-version-check --no-index --no-compile \
    --find-links "$wheelhouse" --only-binary=:all: --require-hashes \
    --target "$staging_root$runtime_dir" -r "$wheelhouse/requirements.txt"
"$python" -m pip install --disable-pip-version-check --no-index --no-compile --no-deps \
    --target "$staging_root$runtime_dir" "$app_wheel"

# pip's own scripts name the build's Python, and the agent connector's extra is not packaged.
rm -rf "${staging_root:?}$runtime_dir/bin"
# Prune PySide6 to the allowlisted LGPL-compatible runtime and generate SBOM/notices.
"$python" "$packaging_dir/ci/check_installed.py" prepare \
    --platform "$platform" \
    --prefix "$staging_root$runtime_dir" \
    --site-packages "$staging_root$runtime_dir"
# Compile now, since the till cannot write under /usr. Record installed paths, not staging ones.
# PySide6 ships *.tmpl.py templates that are not Python until it fills them in.
"$python" -m compileall -q -x '\.tmpl\.py$' -s "$staging_root" -p / "$staging_root$runtime_dir"

install -d "$launcher_dir"
for launcher in napos napos-gui; do
    cat > "$launcher_dir/$launcher" <<LAUNCHER
#!/bin/sh
exec /usr/bin/python3 -I -c 'import runpy, sys; sys.path.insert(0, "$runtime_dir"); runpy.run_module("napos", run_name="__main__", alter_sys=True)' "\$@"
LAUNCHER
    chmod 0755 "$launcher_dir/$launcher"
done
