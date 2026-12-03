#!/bin/sh
# Remove what one DenwaMate installation created inside WSL, identified by its
# install ID. Private data (history, keys) is removed only on request.
set -eu
APP= PRIVATE= ID= REMOVE_PRIVATE=
while [ $# -gt 0 ]; do
    case $1 in
        --app) APP=$2; shift 2 ;;
        --private) PRIVATE=$2; shift 2 ;;
        --install-id) ID=$2; shift 2 ;;
        --remove-private) REMOVE_PRIVATE=1; shift ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done
printf '%s' "$ID" | grep -Eq '^[0-9a-f]{32}$' || { echo "導入IDが不正です" >&2; exit 2; }
for path in "$APP" "$PRIVATE"; do
    case $path in /*) ;; *) echo "絶対パスが必要です: $path" >&2; exit 2 ;; esac
done
owned() { [ -f "$1/.denwamate-install-id" ] && [ "$(cat "$1/.denwamate-install-id")" = "$ID" ]; }
status=0
remove() {
    if [ ! -e "$1" ]; then
        return 0
    elif owned "$1"; then
        rm -rf "$1"
        echo "削除しました: $1"
    else
        echo "この導入の作成物と確認できないため残しました: $1" >&2
        status=1
    fi
}
remove "$APP"
for path in "$PRIVATE/.sortie-env/runtime" "$PRIVATE/.sortie-env/python"; do
    if [ -e "$path" ] && ! owned "$path"; then
        echo "既存の環境なので残しました: $path"
    else
        remove "$path"
    fi
done
rmdir "$PRIVATE/.sortie-env" 2>/dev/null || true
if [ -n "$REMOVE_PRIVATE" ]; then
    remove "$PRIVATE"
elif [ -e "$PRIVATE" ]; then
    echo "履歴とAPIキーは残しました: $PRIVATE"
fi
exit $status
