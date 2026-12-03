#!/bin/sh
# DenwaMate installer, WSL side. Called by Install.ps1 with a verified payload.
# Installs only into new directories it records; reuses an existing private
# data directory (history and keys) without changing its contents.
set -eu
PAYLOAD= APP= PRIVATE= ID= RESULT=
while [ $# -gt 0 ]; do
    case $1 in
        --payload) PAYLOAD=$2 ;;
        --app) APP=$2 ;;
        --private) PRIVATE=$2 ;;
        --install-id) ID=$2 ;;
        --result) RESULT=$2 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift 2
done
fail() { echo "$*" >&2; exit 1; }
DATA=${XDG_DATA_HOME:-$HOME/.local/share}/denwamate
APP=${APP:-$DATA/app}
PRIVATE=${PRIVATE:-$DATA/private}
for path in "$APP" "$PRIVATE" "$PAYLOAD" "$RESULT"; do
    case $path in /*) ;; *) fail "絶対パスが必要です: $path" ;; esac
done
printf '%s' "$ID" | grep -Eq '^[0-9a-f]{32}$' || fail "導入IDが不正です"
[ -f "$PAYLOAD/app.tar" ] || fail "配布物がありません: $PAYLOAD"
if [ "$(dpkg --print-architecture 2>/dev/null)" != amd64 ] || ! grep -q '^VERSION_ID="26.04"' /etc/os-release; then
    fail "Ubuntu 26.04 (amd64) のWSLが必要です。"
fi
command -v python3 >/dev/null || fail "python3 がありません: sudo apt install python3"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || fail "Python 3.12以上が必要です。"
[ ! -e "$APP" ] || fail "導入先が既にあります: $APP (先にアンインストールしてください)"
case "$PRIVATE/" in "$APP/"*) fail "導入先とデータ置き場は分けてください。" ;; esac
case "$APP/" in "$PRIVATE/"*) fail "導入先とデータ置き場は分けてください。" ;; esac

PYENV=$PRIVATE/.sortie-env/python
RUNTIME=$PRIVATE/.sortie-env/runtime
made_app= made_private= made_python= made_runtime= done=
cleanup() {
    [ -z "$done" ] || return 0
    echo "導入を取り消しています..." >&2
    [ -z "$made_runtime" ] || rm -rf "$RUNTIME"
    [ -z "$made_python" ] || rm -rf "$PYENV"
    [ -z "$made_private" ] || rm -rf "$PRIVATE"
    [ -z "$made_app" ] || rm -rf "$APP"
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP

mkdir -p "$APP"
made_app=1
tar -xf "$PAYLOAD/app.tar" -C "$APP"
printf '%s\n' "$ID" > "$APP/.denwamate-install-id"
if [ ! -e "$PRIVATE" ]; then
    mkdir -p "$PRIVATE"
    made_private=1
    chmod 700 "$PRIVATE"
    printf '%s\n' "$ID" > "$PRIVATE/.denwamate-install-id"
fi

if [ -e "$PYENV" ]; then
    echo "既存のPython環境を再利用します: $PYENV"
else
    mkdir -p "$PRIVATE/.sortie-env"
    made_python=1
    python3 -m venv --without-pip "$PYENV"
    "$PYENV/bin/python" - "$PAYLOAD/python/websockets-15.0.1-py3-none-any.whl" <<'EOF'
import sys, sysconfig, zipfile
with zipfile.ZipFile(sys.argv[1]) as wheel:
    wheel.extractall(sysconfig.get_paths()["purelib"])
EOF
    printf '%s\n' "$ID" > "$PYENV/.denwamate-install-id"
fi
"$PYENV/bin/python" -c 'import websockets; assert websockets.__version__ == "15.0.1"' ||
    fail "Python環境に websockets 15.0.1 がありません: $PYENV"

[ -e "$RUNTIME" ] || made_runtime=1
DENWAMATE_PRIVATE=$PRIVATE DENWAMATE_RUNTIME=$RUNTIME DENWAMATE_DEBS=$PAYLOAD/linux/debs sh "$APP/tools/setup_poc.sh"
[ -z "$made_runtime" ] || printf '%s\n' "$ID" > "$RUNTIME/.denwamate-install-id"

# Prebuilt bridge from the same src/main.rs; the console uses it via DENWAMATE_BRIDGE.
LIB=$RUNTIME/usr/lib/x86_64-linux-gnu
mkdir -p "$APP/.denwamate"
cp "$PAYLOAD/linux/bridge" "$PAYLOAD/linux/bridge.source-sha256" "$APP/.denwamate/"
chmod 755 "$APP/.denwamate/bridge"
[ "$(sha256sum "$APP/src/main.rs" | cut -d ' ' -f 1)" = "$(cat "$APP/.denwamate/bridge.source-sha256")" ] ||
    fail "同梱ブリッジのソースが一致しません。"
if ldd "$APP/.denwamate/bridge" | grep -q 'not found'; then
    ldd "$APP/.denwamate/bridge" >&2
    fail "ブリッジに必要な共有ライブラリが不足しています。"
fi
MISSING=$(LD_LIBRARY_PATH=$LIB ldd "$RUNTIME/usr/sbin/asterisk" | grep 'not found' || true)
if [ -n "$MISSING" ]; then
    echo "$MISSING" >&2
    fail "Asteriskに必要な共有ライブラリが不足しています。上の名前のパッケージを sudo apt install で追加してください。"
fi

printf 'APP=%s\nPRIVATE=%s\n' "$APP" "$PRIVATE" > "$RESULT"
done=1
echo "WSL側の導入が完了しました: $APP"
