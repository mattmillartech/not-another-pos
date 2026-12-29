#!/bin/sh
# Build the self-contained .deb into build/packages/. Run from the repository root on
# Ubuntu 24.04 with git, uv, build-essential and debhelper.
set -eu

out="$PWD/build/packages"
mkdir -p "$out"
work=$(mktemp -d)
source_dir=$(sh packaging/ci/stage-source.sh "$work")
cd "$source_dir"

uv python install 3.15 --no-bin --install-dir packaging/python
sh packaging/prepare-wheelhouse.sh "$(echo packaging/python/cpython-3.15.*/bin/python3)"
uv export --locked --only-group build --no-emit-project --quiet -o "$work/build-constraints.txt"
uv build --wheel --build-constraints "$work/build-constraints.txt" --require-build-hashes --out-dir packaging/wheelhouse-app

cp -R packaging/debian debian
dpkg-buildpackage -b -us -uc
cp ../*.deb "$out/"
