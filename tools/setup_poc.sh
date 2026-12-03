#!/bin/sh
# Ubuntu 26.04 amd64 only. Extract pinned packages into a private, reusable tree.
set -eu
# --download-only DIR fetches the pinned packages for an offline installer.
# DENWAMATE_DEBS=DIR extracts those same pinned packages instead of downloading.
DOWNLOAD_ONLY=
if [ "${1:-}" = --download-only ]; then
    if [ $# -ne 2 ] || [ ! -d "$2" ]; then
        echo "Usage: setup_poc.sh --download-only EXISTING_DIRECTORY" >&2
        exit 1
    fi
    DOWNLOAD_ONLY=$2
fi
PRIVATE=${DENWAMATE_PRIVATE:-/home/user/_temp/DenwaMate}
BASE="$PRIVATE/.sortie-env"
RUNTIME=${DENWAMATE_RUNTIME:-"$BASE/runtime"}
DOWNLOADS="$PRIVATE/downloads"
LIB="$RUNTIME/usr/lib/x86_64-linux-gnu"

if [ -z "$DOWNLOAD_ONLY" ] && { [ -e "$RUNTIME" ] || [ -L "$RUNTIME" ]; }; then
    if [ ! -L "$RUNTIME" ] && [ -d "$RUNTIME" ] &&
       [ -x "$RUNTIME/usr/sbin/asterisk" ] && [ -x "$RUNTIME/usr/lib/rust-1.93/bin/rustc" ] &&
       [ -f "$RUNTIME/usr/lib/x86_64-linux-gnu/asterisk/modules/app_audiosocket.so" ] &&
       [ -f "$RUNTIME/usr/lib/x86_64-linux-gnu/asterisk/modules/chan_pjsip.so" ] &&
       [ -f "$RUNTIME/usr/share/asterisk/documentation/core-en_US.xml" ] &&
       ls "$RUNTIME"/usr/lib/rust-1.93/lib/rustlib/x86_64-unknown-linux-gnu/lib/libstd-*.rlib >/dev/null 2>&1 &&
       LD_LIBRARY_PATH="$LIB" "$RUNTIME/usr/sbin/asterisk" -V | grep -q '22.5.2' &&
       LD_LIBRARY_PATH="$LIB" "$RUNTIME/usr/lib/rust-1.93/bin/rustc" --version | grep -q 'rustc 1.93.1'; then
        echo "Reusing private Asterisk 22.5.2 and Rust 1.93.1 in $RUNTIME"
        exit 0
    fi
    echo "Existing private runtime is incomplete or incompatible; left unchanged: $RUNTIME" >&2
    exit 1
fi

if [ "$(dpkg --print-architecture)" != amd64 ] || ! grep -q '^VERSION_ID="26.04"' /etc/os-release; then
    echo "This bounded setup requires Ubuntu 26.04 amd64; no system packages changed." >&2
    exit 1
fi
set -- \
  'asterisk=1:22.5.2~dfsg+~cs6.15.60671435-1' \
  'asterisk-modules=1:22.5.2~dfsg+~cs6.15.60671435-1' \
  'rustc-1.93=1.93.1+dfsg-0ubuntu6' \
  'libstd-rust-1.93=1.93.1+dfsg-0ubuntu6' \
  'libstd-rust-1.93-dev=1.93.1+dfsg-0ubuntu6'
URIPARSER='liburiparser1=0.9.8+dfsg-2build1'
XSLT='libxslt1.1=1.1.45-0.1'
if [ -n "$DOWNLOAD_ONLY" ]; then
    cd "$DOWNLOAD_ONLY"
    apt-get download "$@" "$URIPARSER" "$XSLT"
    echo "Pinned packages downloaded: $DOWNLOAD_ONLY"
    exit 0
fi
mkdir -p "$RUNTIME" "$PRIVATE/logs"
if [ -n "${DENWAMATE_DEBS:-}" ]; then
    cd "$DENWAMATE_DEBS"
else
    mkdir -p "$DOWNLOADS"
    cd "$DOWNLOADS"
    # The private Asterisk binary needs these shared libraries if they are not installed.
    if ! ldconfig -p | grep -q 'liburiparser.so.1 '; then
        set -- "$@" "$URIPARSER"
    fi
    if ! ldconfig -p | grep -q 'libxslt.so.1 '; then
        set -- "$@" "$XSLT"
    fi
    apt-get download "$@"
fi
for package in asterisk_*.deb asterisk-modules_*.deb rustc-1.93_*.deb libstd-rust-1.93_*.deb libstd-rust-1.93-dev_*.deb; do
    [ -f "$package" ] || { echo "Missing downloaded package: $package" >&2; exit 1; }
    dpkg-deb -x "$package" "$RUNTIME"
done
if ! ldconfig -p | grep -q 'liburiparser.so.1 '; then
    for package in liburiparser1_*.deb; do dpkg-deb -x "$package" "$RUNTIME"; done
fi
if ! ldconfig -p | grep -q 'libxslt.so.1 '; then
    for package in libxslt1.1_*.deb; do dpkg-deb -x "$package" "$RUNTIME"; done
fi
LD_LIBRARY_PATH="$LIB" "$RUNTIME/usr/sbin/asterisk" -V
LD_LIBRARY_PATH="$LIB" "$RUNTIME/usr/lib/rust-1.93/bin/rustc" --version
echo "Private runtime ready: $RUNTIME"
