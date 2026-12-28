#!/bin/sh
# Fetch the hash-locked runtime wheels a package build installs offline.
# Run from the source tree's root, with uv on PATH, on the target distribution and architecture.
# The argument is the Python that will run the installed till.
set -eu

python="$1"
mkdir -p packaging/wheelhouse
uv export --locked --no-dev --no-emit-project --quiet -o packaging/wheelhouse/requirements.txt
"$python" -m pip download --disable-pip-version-check --only-binary=:all: --require-hashes \
    -r packaging/wheelhouse/requirements.txt -d packaging/wheelhouse
