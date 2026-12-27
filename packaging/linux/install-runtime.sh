#!/bin/sh
# Install the target distribution's offline, hash-locked runtime into a package staging root.
set -eu

python="$1"
staging_root="$2"
wheelhouse="$3"
runtime_dir=/usr/lib/napos-runtime
launcher_dir="$staging_root/usr/bin"

test -f "$wheelhouse/requirements.txt"
"$python" -m pip install --disable-pip-version-check --no-index \
    --find-links "$wheelhouse" --only-binary=:all: --require-hashes \
    --target "$staging_root$runtime_dir" -r "$wheelhouse/requirements.txt"

install -d "$launcher_dir"
for launcher in napos napos-gui; do
    cat > "$launcher_dir/$launcher" <<LAUNCHER
#!/bin/sh
export PYTHONPATH=$runtime_dir
exec /usr/bin/python3 -P -m napos "\$@"
LAUNCHER
    chmod 0755 "$launcher_dir/$launcher"
done
