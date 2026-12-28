#!/bin/sh
# Unpack the committed source as not-another-pos-VERSION/ under the folder given and print its path.
set -eu

out="$1"
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
test -n "$version"
mkdir -p "$out"
git archive --prefix="not-another-pos-$version/" -o "$out/source.tar" HEAD
tar -xf "$out/source.tar" -C "$out"
rm "$out/source.tar"
printf '%s\n' "$out/not-another-pos-$version"
