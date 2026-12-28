#!/bin/sh
# Build the Arch package from the PKGBUILD into build/packages/. Run as root from the
# repository root on Arch Linux with git, uv and the PKGBUILD's makedepends.
set -eu

out="$PWD/build/packages"
mkdir -p "$out"
work=$(mktemp -d)
source_dir=$(sh packaging/ci/stage-source.sh "$work")
(cd "$source_dir" && sh packaging/prepare-wheelhouse.sh /usr/bin/python3)
tar -czf "$work/$(basename "$source_dir").tar.gz" -C "$work" "$(basename "$source_dir")"
cp packaging/arch/PKGBUILD "$work/"

# makepkg refuses to run as root.
useradd -m builder
chown -R builder "$work"
(cd "$work" && runuser -u builder -- makepkg --nodeps)
cp "$work"/*.pkg.tar.* "$out/"
