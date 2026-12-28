#!/usr/bin/env bash
# Build a self-contained Ubuntu 24.04 .deb installing not-another-pos and its
# locked Python 3.12 virtual environment under /opt/napos.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: packaging/build-deb.sh [--version VERSION] [--output-dir DIR] [--python PATH]

Options:
  --version VERSION  Debian package version (defaults to pyproject.toml [project].version;
                     a leading 'v' from git tags is stripped).
  --output-dir DIR   Directory where the .deb will be written (default: dist).
  --python PATH      Python 3.12 interpreter path (default: /usr/bin/python3.12).
  -h, --help         Show this help text.
EOF
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

OUTPUT_DIR="$REPO_ROOT/dist"
VERSION_OVERRIDE=""
PYTHON_BIN="/usr/bin/python3.12"

while [ "$#" -gt 0 ]; do
    case "$1" in
        --version)
            [ "$#" -ge 2 ] || { echo "Missing value for --version" >&2; exit 2; }
            VERSION_OVERRIDE="$2"
            shift 2
            ;;
        --output-dir)
            [ "$#" -ge 2 ] || { echo "Missing value for --output-dir" >&2; exit 2; }
            OUTPUT_DIR="$2"
            shift 2
            ;;
        --python)
            [ "$#" -ge 2 ] || { echo "Missing value for --python" >&2; exit 2; }
            PYTHON_BIN="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

for cmd in uv dpkg dpkg-deb; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "Required command not found: $cmd" >&2
        exit 1
    fi
done

if [ ! -x "$PYTHON_BIN" ]; then
    echo "Python 3.12 interpreter not found or not executable: $PYTHON_BIN" >&2
    exit 1
fi

PY_VERSION="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [ "$PY_VERSION" != "3.12" ]; then
    echo "Expected Python 3.12 for Ubuntu 24.04 packaging, got $PY_VERSION from $PYTHON_BIN" >&2
    exit 1
fi

if [ -n "$VERSION_OVERRIDE" ]; then
    RAW_VERSION="${VERSION_OVERRIDE#v}"
else
    RAW_VERSION="$("$PYTHON_BIN" - "$REPO_ROOT/pyproject.toml" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as fh:
    data = tomllib.load(fh)
print(data["project"]["version"])
PY
)"
fi

if ! printf '%s' "$RAW_VERSION" | grep -Eq '^[0-9][A-Za-z0-9.+:~-]*$'; then
    echo "Invalid Debian package version: $RAW_VERSION" >&2
    exit 1
fi

ARCH="$(dpkg --print-architecture)"
INSTALL_PREFIX="/opt/napos"
VENV_TARGET="$INSTALL_PREFIX/.venv"

STAGING_DIR="$(mktemp -d)"
cleanup() {
    rm -rf "$STAGING_DIR"
}
trap cleanup EXIT

STAGED_PREFIX="$STAGING_DIR$INSTALL_PREFIX"
STAGED_VENV="$STAGING_DIR$VENV_TARGET"

mkdir -p "$STAGED_PREFIX/bin" "$STAGING_DIR/usr/bin" "$STAGING_DIR/DEBIAN"

# Build the locked runtime virtual environment under /opt/napos/.venv without dev dependencies
# and install not-another-pos non-editably so the package is completely self-contained.
(
    cd "$REPO_ROOT"
    UV_PROJECT_ENVIRONMENT="$STAGED_VENV" uv sync \
        --locked \
        --no-dev \
        --no-editable \
        --python "$PYTHON_BIN"
)

# Rewrite staged venv path references inside text scripts under .venv/bin to /opt/napos/.venv
# so installed executables never reference the temporary build staging directory.
"$PYTHON_BIN" - "$STAGED_VENV" "$VENV_TARGET" <<'PY'
from pathlib import Path
import sys

staged_venv = sys.argv[1].encode("utf-8")
target_venv = sys.argv[2].encode("utf-8")
bin_dir = Path(sys.argv[1]) / "bin"

for entry in bin_dir.iterdir():
    if entry.is_symlink() or not entry.is_file():
        continue
    data = entry.read_bytes()
    if b"\x00" in data:
        continue
    if staged_venv in data:
        entry.write_bytes(data.replace(staged_venv, target_venv))
PY

# Remove build-machine direct_url.json metadata for the local project wheel if present.
find "$STAGED_VENV" -name "direct_url.json" -path "*/not_another_pos-*.dist-info/*" -delete

# Verify required console entry points exist inside the locked venv.
for entry in napos napos-gui; do
    if [ ! -x "$STAGED_VENV/bin/$entry" ]; then
        echo "Expected launcher missing from packaged venv: $STAGED_VENV/bin/$entry" >&2
        exit 1
    fi
    cat > "$STAGED_PREFIX/bin/$entry" <<EOF
#!/bin/sh
exec $VENV_TARGET/bin/$entry "\$@"
EOF
    chmod 0755 "$STAGED_PREFIX/bin/$entry"
    ln -s "$INSTALL_PREFIX/bin/$entry" "$STAGING_DIR/usr/bin/$entry"
done

# Ensure no runtime data files are ever bundled under /opt/napos.
find "$STAGED_PREFIX" \( -name "*.db" -o -name "*.key" -o -name "till.lock" \) -delete

INSTALLED_SIZE="$(du -sk "$STAGING_DIR" --exclude="$STAGING_DIR/DEBIAN" | awk '{print $1}')"

cat > "$STAGING_DIR/DEBIAN/control" <<EOF
Package: not-another-pos
Version: $RAW_VERSION
Section: misc
Priority: optional
Architecture: $ARCH
Maintainer: Not Another POS Maintainers <maintainers@example.invalid>
Installed-Size: $INSTALLED_SIZE
Depends: python3 (>= 3.12), python3 (<< 3.13), libglib2.0-0t64, libegl1, libgl1, libxkbcommon0, libxkbcommon-x11-0, libfontconfig1, libdbus-1-3, libx11-xcb1, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-shape0, libxcb-sync1, libxcb-util1, libxcb-xfixes0
Description: Free and open-source point of sale for small shops and market stalls
 Native Qt 6 touch-screen point-of-sale application installed under /opt/napos
 with locked Python 3.12 dependencies and encrypted local SQLCipher storage.
 Runtime data directories remain outside /opt/napos for clean rollbacks.
EOF

mkdir -p "$OUTPUT_DIR"
DEB_PATH="$OUTPUT_DIR/not-another-pos_${RAW_VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$STAGING_DIR" "$DEB_PATH"

echo "Built $DEB_PATH"
