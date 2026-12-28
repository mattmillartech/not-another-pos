#!/bin/sh
# Put a private Python 3.15, the hash-locked wheels and the till under /opt/napos in the
# package staging root given. Works offline from packaging/python and packaging/wheelhouse*.
set -eu

staging_root="$1"
prefix="$staging_root/opt/napos"

mkdir -p "$prefix"
# The full version only: uv also leaves a cpython-3.15-* link beside the real folder.
cp -a packaging/python/cpython-3.15.*/ "$prefix/python"
python="$prefix/python/bin/python3"
# This copy is the package's own, so pip may install into it.
rm -f "$prefix/python/lib/python3.15/EXTERNALLY-MANAGED"
"$python" -I -m pip install --disable-pip-version-check --no-index --no-compile \
    --find-links packaging/wheelhouse --only-binary=:all: --require-hashes \
    -r packaging/wheelhouse/requirements.txt
"$python" -I -m pip install --disable-pip-version-check --no-index --no-compile --no-deps \
    packaging/wheelhouse-app/*.whl

# Installed scripts name the staging Python, and nothing but the interpreter is needed here.
find "$prefix/python/bin" -mindepth 1 ! -name 'python*' -delete
# Compile now, since the till cannot write under /opt. Record installed paths, not staging ones.
# PySide6 ships *.tmpl.py templates that are not Python until it fills them in.
"$python" -I -m compileall -q -x '\.tmpl\.py$' -s "$staging_root" -p / "$prefix/python/lib/python3.15/site-packages"

install -d "$staging_root/usr/bin"
for launcher in napos napos-gui; do
    cat > "$staging_root/usr/bin/$launcher" <<'LAUNCHER'
#!/bin/sh
exec /opt/napos/python/bin/python3 -I -m napos "$@"
LAUNCHER
    chmod 0755 "$staging_root/usr/bin/$launcher"
done
