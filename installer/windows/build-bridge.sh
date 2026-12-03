#!/bin/sh
# Build the WSL bridge from the archived src/main.rs with the pinned rustc, the
# same way the console compiles it, and label it with the source hash.
# Runs in the build distribution (which needs a C toolchain); a fresh install
# then needs none.
set -eu
TAR=$1
DEBS=$2
OUT=$3
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/app" "$WORK/rt"
tar -xf "$TAR" -C "$WORK/app" src/main.rs
for package in rustc-1.93 libstd-rust-1.93 libstd-rust-1.93-dev; do
    dpkg-deb -x "$DEBS/${package}_"*.deb "$WORK/rt"
done
LD_LIBRARY_PATH="$WORK/rt/usr/lib/x86_64-linux-gnu" "$WORK/rt/usr/lib/rust-1.93/bin/rustc" \
    --edition=2021 "$WORK/app/src/main.rs" -o "$OUT/bridge"
sha256sum "$WORK/app/src/main.rs" | cut -d ' ' -f 1 > "$OUT/bridge.source-sha256"
