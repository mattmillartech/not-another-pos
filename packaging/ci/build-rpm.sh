#!/bin/sh
# Build the .rpm into build/packages/. Run from the repository root on Fedora with git,
# uv and the spec's BuildRequires.
set -eu

out="$PWD/build/packages"
mkdir -p "$out"
work=$(mktemp -d)
source_dir=$(sh packaging/ci/stage-source.sh "$work")
(cd "$source_dir" && sh packaging/prepare-wheelhouse.sh /usr/bin/python3)
mkdir -p "$work/rpmbuild/SOURCES"
tar -czf "$work/rpmbuild/SOURCES/$(basename "$source_dir").tar.gz" -C "$work" "$(basename "$source_dir")"
rpmbuild --define "_topdir $work/rpmbuild" -bb packaging/fedora/not-another-pos.spec
cp "$work"/rpmbuild/RPMS/*/*.rpm "$out/"
