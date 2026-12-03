#!/bin/sh
# Stop only DenwaMate processes started from one installation's app directory.
# A graceful stop is requested; nothing is force-killed.
set -u
APP=${1:?app directory required}
case $APP in /*) ;; *) echo "absolute app directory required" >&2; exit 2 ;; esac
pids() {
    for proc in /proc/[0-9]*; do
        [ "${proc#/proc/}" = "$$" ] && continue
        cmd=$(tr '\0' ' ' 2>/dev/null < "$proc/cmdline") || continue
        case $cmd in *"$APP/tools/$1"*) printf '%s ' "${proc#/proc/}" ;; esac
    done
}
wait_gone() {
    i=0
    while [ $i -lt "$1" ]; do
        [ -z "$(pids windows_launcher.py)$(pids poc_server.py)" ] && return 0
        sleep 1
        i=$((i + 1))
    done
    return 1
}
launchers=$(pids windows_launcher.py)
servers=$(pids poc_server.py)
if [ -z "$launchers$servers" ]; then
    echo "DenwaMateは起動していません。"
    exit 0
fi
echo "DenwaMateを停止しています..."
[ -z "$launchers" ] || kill -TERM $launchers 2>/dev/null
if ! wait_gone 35; then
    servers=$(pids poc_server.py)
    [ -z "$servers" ] || kill -TERM $servers 2>/dev/null
    if ! wait_gone 35; then
        echo "停止を確認できませんでした。画面で通話を終えてから、もう一度実行してください。" >&2
        exit 1
    fi
fi
echo "DenwaMateを停止しました。"
