#!/bin/sh
# Ubuntu 26.04 amd64 only. Extract pinned packages into a private, reusable tree.
set -eu
PRIVATE=${DENWAMATE_PRIVATE:-/home/user/_temp/DenwaMate}
BASE="$PRIVATE/.sortie-env"
RUNTIME=${DENWAMATE_RUNTIME:-"$BASE/runtime"}
DOWNLOADS="$PRIVATE/downloads"
LIB="$RUNTIME/usr/lib/x86_64-linux-gnu"

if [ -e "$RUNTIME" ] || [ -L "$RUNTIME" ]; then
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
mkdir -p "$DOWNLOADS" "$RUNTIME" "$PRIVATE/logs"
cd "$DOWNLOADS"
set -- \
  'asterisk=1:22.5.2~dfsg+~cs6.15.60671435-1' \
  'asterisk-modules=1:22.5.2~dfsg+~cs6.15.60671435-1' \
  'rustc-1.93=1.93.1+dfsg-0ubuntu6' \
  'libstd-rust-1.93=1.93.1+dfsg-0ubuntu6' \
  'libstd-rust-1.93-dev=1.93.1+dfsg-0ubuntu6'
# The private Asterisk binary needs this shared library if it is not installed.
if ! ldconfig -p | grep -q 'liburiparser.so.1 '; then
    set -- "$@" 'liburiparser1=0.9.8+dfsg-2build1'
fi
apt-get download "$@"
for package in asterisk_*.deb asterisk-modules_*.deb rustc-1.93_*.deb libstd-rust-1.93_*.deb libstd-rust-1.93-dev_*.deb; do
    [ -f "$package" ] || { echo "Missing downloaded package: $package" >&2; exit 1; }
    dpkg-deb -x "$package" "$RUNTIME"
done
if ! ldconfig -p | grep -q 'liburiparser.so.1 '; then
    for package in liburiparser1_*.deb; do dpkg-deb -x "$package" "$RUNTIME"; done
fi
LD_LIBRARY_PATH="$LIB" "$RUNTIME/usr/sbin/asterisk" -V
LD_LIBRARY_PATH="$LIB" "$RUNTIME/usr/lib/rust-1.93/bin/rustc" --version
echo "Private runtime ready: $RUNTIME"
