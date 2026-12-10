#!/bin/sh
# DenwaMate Ubuntu/Kubuntu user-space installer. No system changes, except the
# fixed-line ufw rules that are added with sudo only after the person agrees.
#
# Installs a clean copy of this repository (git-archive equivalent) into a
# per-user prefix, prepares a private Python virtualenv with websockets 15.0.1
# at $DENWAMATE_PRIVATE/.sortie-env/python (the location tools/start_wsl_poc.sh
# reads), installs denwamate-start/denwamate-stop launchers and an optional
# desktop entry, and records every created artifact in install.json.
#
# Nothing is overwritten: if any target already exists with other content the
# installer stops. Private data under --private is never removed here.
set -eu
umask 022

PROG=${0##*/}
WEBSOCKETS_PIN=15.0.1

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
XDG_DATA_HOME=${XDG_DATA_HOME:-"$HOME/.local/share"}
PREFIX=
PRIVATE=
PORT=8765
DESKTOP=1
BROWSER=
FIREWALL=1

usage() {
    cat <<EOF
$PROG - DenwaMate Ubuntu/Kubuntu user-space installer (no sudo)

Usage: sh $PROG [options]

Options:
  --prefix DIR        Application directory
                      (default: ${XDG_DATA_HOME}/denwamate/app)
  --private DIR       Private data directory (DENWAMATE_PRIVATE)
                      (default: ${XDG_DATA_HOME}/denwamate/private)
  --port PORT         Port for denwamate-start (default: 8765)
  --browser CMD       Browser command used by "denwamate-start --open" and the
                      desktop entry (default: xdg-open, the desktop default)
  --no-desktop-entry  Do not create a .desktop entry in
                      ${XDG_DATA_HOME}/applications
  --no-firewall       Do not offer the fixed-line ufw rules now (they can be
                      added later with installer/ubuntu/fixed-line-firewall.sh)
  -h, --help          Show this help

The Python environment is prepared with
  python3 -m venv --system-site-packages \$DENWAMATE_PRIVATE/.sortie-env/python
and websockets==$WEBSOCKETS_PIN verified. Nothing outside --prefix/--private
(and, unless --no-desktop-entry, a new .desktop file) is created. Existing
non-empty targets are never overwritten; the installer stops instead.
EOF
}

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
while [ $# -gt 0 ]; do
    case $1 in
        --prefix)        [ $# -ge 2 ] || { echo "$PROG: --prefix needs a value" >&2; exit 2; }
                         PREFIX=$2; shift 2 ;;
        --prefix=*)      PREFIX=${1#--prefix=}; shift ;;
        --private)       [ $# -ge 2 ] || { echo "$PROG: --private needs a value" >&2; exit 2; }
                         PRIVATE=$2; shift 2 ;;
        --private=*)     PRIVATE=${1#--private=}; shift ;;
        --port)          [ $# -ge 2 ] || { echo "$PROG: --port needs a value" >&2; exit 2; }
                         PORT=$2; shift 2 ;;
        --port=*)        PORT=${1#--port=}; shift ;;
        --browser)       [ $# -ge 2 ] || { echo "$PROG: --browser needs a value" >&2; exit 2; }
                         BROWSER=$2; shift 2 ;;
        --browser=*)     BROWSER=${1#--browser=}; shift ;;
        --no-desktop-entry) DESKTOP=0; shift ;;
        --no-firewall)   FIREWALL=0; shift ;;
        -h|--help)       usage; exit 0 ;;
        *)               echo "$PROG: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
die() { echo "$PROG: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# absolutize a path without requiring it to exist (reject "..")
abspath() {
    case $1 in
        /*) printf '%s\n' "$1" ;;
        *)  printf '%s/%s\n' "$(pwd)" "$1" ;;
    esac
}

check_no_dotdot() {
    case /$1/ in
        */../*|*/..|*//..) die "path must not contain '..': $1" ;;
    esac
}

# ---------------------------------------------------------------------------
# Resolve paths
# ---------------------------------------------------------------------------
[ -n "$PREFIX" ] || PREFIX="$XDG_DATA_HOME/denwamate/app"
[ -n "$PRIVATE" ] || PRIVATE="$XDG_DATA_HOME/denwamate/private"

PREFIX=$(abspath "$PREFIX"); check_no_dotdot "$PREFIX"
PRIVATE=$(abspath "$PRIVATE"); check_no_dotdot "$PRIVATE"
XDG_DATA_HOME=$(abspath "$XDG_DATA_HOME"); check_no_dotdot "$XDG_DATA_HOME"

# Validate port: decimal integer 1..65535
case $PORT in
    ''|*[!0-9]*) die "invalid --port: $PORT" ;;
esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "invalid --port: $PORT"

# Source repository root (this script lives in installer/ubuntu/)
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
[ -d "$SRC/tools" ] || die "cannot find repository tools/ next to installer (looked in $SRC)"
[ -f "$SRC/tools/start_wsl_poc.sh" ] || die "missing $SRC/tools/start_wsl_poc.sh"
[ -f "$SRC/web/index.html" ] || die "missing $SRC/web/index.html"

# ---------------------------------------------------------------------------
# Requirements (no sudo): python3 + venv, tar, and git for git-archive output
# ---------------------------------------------------------------------------
have python3 || die "python3 is required"
have tar || die "tar is required"
PYTHON=$(command -v python3)
"$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' \
    || die "python3 >= 3.9 is required"

VENV="$PRIVATE/.sortie-env/python"
WS_CHECK='import websockets; from websockets.sync.server import serve; assert websockets.__version__ == "'"$WEBSOCKETS_PIN"'", "websockets '"$WEBSOCKETS_PIN"' required"'

# ---------------------------------------------------------------------------
# Never overwrite: every target must be absent or an empty directory
# ---------------------------------------------------------------------------
dir_is_empty() { [ -d "$1" ] && [ -z "$(ls -A "$1" 2>/dev/null)" ]; }

if [ -e "$PREFIX" ] || [ -L "$PREFIX" ]; then
    if [ -L "$PREFIX" ]; then die "refusing to overwrite symlink: $PREFIX"; fi
    if ! dir_is_empty "$PREFIX"; then die "target already exists and is not empty: $PREFIX"; fi
fi

if [ -e "$PRIVATE" ] || [ -L "$PRIVATE" ]; then
    if [ -L "$PRIVATE" ]; then die "refusing to overwrite symlink: $PRIVATE"; fi
    [ -d "$PRIVATE" ] || die "private target exists and is not a directory: $PRIVATE"
fi

# Python env must not already exist (never rebuild/overwrite an existing env)
if [ -e "$VENV" ] || [ -L "$VENV" ]; then die "Python environment already exists, left unchanged: $VENV"; fi

# .sortie-env parent: create if absent; refuse if it is not a directory
SORTE_ENV="$PRIVATE/.sortie-env"
if [ -e "$SORTE_ENV" ] && [ ! -d "$SORTE_ENV" ]; then die "not a directory: $SORTE_ENV"; fi

APPS_DIR="$XDG_DATA_HOME/applications"
DESKTOP_FILE="$APPS_DIR/denwamate.desktop"
if [ "$DESKTOP" -eq 1 ]; then
    if [ -e "$DESKTOP_FILE" ] || [ -L "$DESKTOP_FILE" ]; then
        die "desktop entry already exists, left unchanged: $DESKTOP_FILE"
    fi
fi

# Launchers and sidecar must not already exist inside a fresh prefix (checked
# above by requiring empty PREFIX).

# ---------------------------------------------------------------------------
# Undo this run's own changes if anything below fails or is interrupted, so a
# failed install can simply be retried. Pre-existing content is never removed.
# ---------------------------------------------------------------------------
MADE_PREFIX= MADE_PRIVATE= MADE_SORTE_ENV= MADE_LOGS= MADE_VENV= MADE_APPS_DIR= MADE_DESKTOP= INSTALLED=
[ -e "$PREFIX" ] || MADE_PREFIX=1
[ -e "$PRIVATE" ] || MADE_PRIVATE=1
[ -e "$SORTE_ENV" ] || MADE_SORTE_ENV=1
[ -e "$PRIVATE/logs" ] || MADE_LOGS=1
[ -e "$APPS_DIR" ] || MADE_APPS_DIR=1
cleanup() {
    [ -z "$INSTALLED" ] || return 0
    echo "$PROG: install did not complete; undoing this run's changes" >&2
    [ -z "$MADE_DESKTOP" ] || rm -f "$DESKTOP_FILE"
    [ -z "$MADE_APPS_DIR" ] || rmdir "$APPS_DIR" 2>/dev/null || true
    if [ -n "$MADE_PRIVATE" ]; then
        rm -rf "$PRIVATE"
    else
        [ -z "$MADE_VENV" ] || rm -rf "$VENV"
        [ -z "$MADE_SORTE_ENV" ] || rm -rf "$SORTE_ENV"
        [ -z "$MADE_LOGS" ] || rmdir "$PRIVATE/logs" 2>/dev/null || true
    fi
    if [ -n "$MADE_PREFIX" ]; then
        rm -rf "$PREFIX"
    elif [ -d "$PREFIX" ]; then
        # The prefix was an existing empty directory: empty it again.
        find "$PREFIX" -mindepth 1 -delete 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP

# ---------------------------------------------------------------------------
# Track created artifacts
# ---------------------------------------------------------------------------
CREATED_TMP="$PREFIX/.install-created.tmp"
mkdir -p "$PREFIX"
chmod 700 "$PREFIX" 2>/dev/null || true
: > "$CREATED_TMP"

# ---------------------------------------------------------------------------
# Private data directory (retained on uninstall)
# ---------------------------------------------------------------------------
PRIVATE_EXISTED=1
if [ ! -d "$PRIVATE" ]; then PRIVATE_EXISTED=0; fi
mkdir -p "$PRIVATE"
chmod 700 "$PRIVATE"
mkdir -p "$SORTE_ENV"
mkdir -p "$PRIVATE/logs"

# ---------------------------------------------------------------------------
# Extract a clean copy: git archive HEAD equivalent, with a tar fallback
# ---------------------------------------------------------------------------
extract_source() {
    if have git && git -C "$SRC" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        # git archive emits only tracked files; no .git, no private data.
        git -C "$SRC" archive --format=tar HEAD | tar -x -C "$PREFIX"
    else
        # Fallback: tar-copy excluding VCS, private and cache directories.
        ( cd "$SRC" && tar -c \
            --exclude=.git --exclude=.github \
            --exclude=.sortie-env --exclude=.venv --exclude=venv \
            --exclude=__pycache__ --exclude='*.pyc' \
            --exclude=application-private --exclude=budget-private \
            --exclude=private --exclude=.env --exclude='.env.*' \
            --exclude=node_modules --exclude=target --exclude=dist \
            . ) | tar -x -C "$PREFIX"
    fi
}

extract_source

# Record every extracted artifact (files and directories) under PREFIX.
# The temp list itself lives in PREFIX and is removed below.
{
    ( cd "$PREFIX" && find . -mindepth 1 \
        ! -name "$(basename "$CREATED_TMP")" -print )
} | while IFS= read -r rel; do
    rel=${rel#./}
    if [ -d "$PREFIX/$rel" ]; then kind=dir; else kind=file; fi
    printf '%s\t%s\n' "$kind" "$PREFIX/$rel" >> "$CREATED_TMP"
done

# ---------------------------------------------------------------------------
# Prepare Python environment at $DENWAMATE_PRIVATE/.sortie-env/python
#   python3 -m venv --system-site-packages ... + websockets==15.0.1
# ---------------------------------------------------------------------------
MADE_VENV=1
"$PYTHON" -m venv --system-site-packages "$VENV"
[ -x "$VENV/bin/python" ] || die "venv python missing: $VENV/bin/python"

if ! "$VENV/bin/python" -c "$WS_CHECK" >/dev/null 2>&1; then
    # Not provided by system-site-packages: install pinned websockets (needs pip+network)
    if "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
        "$VENV/bin/python" -m pip install --no-input "websockets==$WEBSOCKETS_PIN" >/dev/null
    fi
fi
"$VENV/bin/python" -c "$WS_CHECK" \
    || die "websockets $WEBSOCKETS_PIN is not available in $VENV (and pip install failed)"

# record the private venv + sortie-env dir we created
printf '%s\t%s\n' tree "$VENV" >> "$CREATED_TMP"
printf '%s\t%s\n' dir  "$SORTE_ENV" >> "$CREATED_TMP"

# ---------------------------------------------------------------------------
# Install launchers: denwamate-start / denwamate-stop + env sidecar
# ---------------------------------------------------------------------------
BINDIR="$PREFIX/bin"
mkdir -p "$BINDIR"

SELF_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

# locate shipped launcher sources (next to this installer)
START_SRC="$SELF_DIR/denwamate-start"
STOP_SRC="$SELF_DIR/denwamate-stop"
[ -f "$START_SRC" ] || die "missing launcher source: $START_SRC"
[ -f "$STOP_SRC" ] || die "missing launcher source: $STOP_SRC"

cp "$START_SRC" "$BINDIR/denwamate-start"
cp "$STOP_SRC"  "$BINDIR/denwamate-stop"
chmod 755 "$BINDIR/denwamate-start" "$BINDIR/denwamate-stop"

ENV_SIDE="$BINDIR/denwamate-start.env"
# shell-quoted KEY=value, safe to source; caller env still overrides
"$PYTHON" - "$ENV_SIDE" "$PROG" "$PREFIX" "$PRIVATE" "$PORT" "$BROWSER" <<'PY'
import shlex, sys
path, prog, app, private, port, browser = sys.argv[1:7]
with open(path, "w", encoding="utf-8") as fh:
    fh.write("# generated by %s; read by denwamate-start/denwamate-stop\n" % prog)
    fh.write("DENWAMATE_APP=${DENWAMATE_APP:-%s}\n" % shlex.quote(app))
    fh.write("DENWAMATE_PRIVATE=${DENWAMATE_PRIVATE:-%s}\n" % shlex.quote(private))
    fh.write("DENWAMATE_PORT=${DENWAMATE_PORT:-%s}\n" % shlex.quote(port))
    if browser:
        fh.write("DENWAMATE_BROWSER=${DENWAMATE_BROWSER:-%s}\n" % shlex.quote(browser))
PY
chmod 644 "$ENV_SIDE"

printf '%s\t%s\n' dir  "$BINDIR" >> "$CREATED_TMP"
printf '%s\t%s\n' file "$BINDIR/denwamate-start" >> "$CREATED_TMP"
printf '%s\t%s\n' file "$BINDIR/denwamate-stop" >> "$CREATED_TMP"
printf '%s\t%s\n' file "$ENV_SIDE" >> "$CREATED_TMP"

# pid + log paths created at runtime by denwamate-start; recorded for uninstall
PIDFILE="$PRIVATE/denwamate.pid"
LOGFILE="$PRIVATE/logs/denwamate-start.log"
printf '%s\t%s\n' file "$PIDFILE" >> "$CREATED_TMP"
printf '%s\t%s\n' file "$LOGFILE" >> "$CREATED_TMP"

# ---------------------------------------------------------------------------
# Optional desktop entry
# ---------------------------------------------------------------------------
if [ "$DESKTOP" -eq 1 ]; then
    mkdir -p "$APPS_DIR"
    MADE_DESKTOP=1
    {
        printf '[Desktop Entry]\n'
        printf 'Type=Application\n'
        printf 'Version=1.0\n'
        printf 'Name=DenwaMate\n'
        printf 'GenericName=AI Reception\n'
        printf 'Comment=DenwaMate local reception console\n'
        printf 'Comment[ja]=DenwaMateの受付画面を開きます\n'
        printf 'Exec=%s/bin/denwamate-start --open\n' "$PREFIX"
        printf 'Icon=%s/installer/ubuntu/denwamate.png\n' "$PREFIX"
        printf 'Actions=stop;\n'
        printf 'Terminal=false\n'
        printf 'Categories=Utility;Network;\n'
        printf 'Keywords=denwamate;reception;\n'
        printf '\n[Desktop Action stop]\n'
        printf 'Name=Stop DenwaMate\n'
        printf 'Name[ja]=DenwaMateを停止\n'
        printf 'Exec=%s/bin/denwamate-stop\n' "$PREFIX"
    } > "$DESKTOP_FILE"
    chmod 644 "$DESKTOP_FILE"
    printf '%s\t%s\n' file "$DESKTOP_FILE" >> "$CREATED_TMP"
    command -v update-desktop-database >/dev/null 2>&1 && \
        update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------------------
# Write install.json receipt (schema + full created list), record itself
# ---------------------------------------------------------------------------
RECEIPT="$PREFIX/install.json"

"$PYTHON" - "$CREATED_TMP" "$RECEIPT" "$PROG" "$PREFIX" "$PRIVATE" "$PORT" \
    "$VENV" "$WEBSOCKETS_PIN" "$SRC" "$BINDIR" "$PIDFILE" "$LOGFILE" \
    "$PRIVATE_EXISTED" "${DESKTOP_FILE:-}" <<'PY'
import json, sys
(tmp, receipt, prog, prefix, private, port, venv, pin, src, bindir,
 pidfile, logfile, private_existed, desktop_file) = sys.argv[1:15]

created = []
seen = set()
with open(tmp, "r", encoding="utf-8", errors="surrogateescape") as fh:
    for line in fh:
        line = line.rstrip("\n")
        if not line:
            continue
        kind, _, path = line.partition("\t")
        if path in seen:
            continue
        seen.add(path)
        created.append({"path": path, "kind": kind})

# deepest-first ordering aid for uninstall
created.sort(key=lambda e: e["path"].count("/"), reverse=True)

doc = {
    "schema": "denwamate-ubuntu-install/1",
    "tool": "installer/ubuntu/install.sh",
    "app": prefix,
    "prefix": prefix,
    "private": private,
    "port": int(port),
    "python": venv + "/bin/python",
    "python_env": venv,
    "websockets": pin,
    "start": bindir + "/denwamate-start",
    "stop": bindir + "/denwamate-stop",
    "pidfile": pidfile,
    "logfile": logfile,
    "source": src,
    "private_dir_created_by_installer": private_existed == "0",
    "desktop_entry": desktop_file or None,
    "created": created + [{"path": receipt, "kind": "file"}],
}
with open(receipt, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, ensure_ascii=False, indent=2, sort_keys=True)
    fh.write("\n")
PY

rm -f "$CREATED_TMP"
INSTALLED=1

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
echo "DenwaMate installed."
echo "  app:      $PREFIX"
echo "  private:  $PRIVATE"
echo "  port:     $PORT"
echo "  receipt:  $RECEIPT"
echo "  start:    $BINDIR/denwamate-start"
echo "  stop:     $BINDIR/denwamate-stop"
echo "Private data under --private is kept; uninstall with installer/ubuntu/uninstall.sh."
if [ "$DESKTOP" -eq 1 ]; then
    echo "  desktop entry: $DESKTOP_FILE"
fi

# ---------------------------------------------------------------------------
# Fixed line (Hikari Denwa router): when ufw is enabled, offer to open the
# call ports for the router's local subnet only. sudo only after "y". The
# record lives outside the app so that an update keeps it.
# ---------------------------------------------------------------------------
FIREWALL_RECORD="$XDG_DATA_HOME/denwamate/fixed-line-firewall.rules"
if [ "$FIREWALL" -eq 1 ] && [ "$(sh "$SELF_DIR/fixed-line-firewall.sh" status)" = enabled ] && [ ! -s "$FIREWALL_RECORD" ]; then
    echo ""
    if [ -t 0 ]; then
        mkdir -p "$XDG_DATA_HOME/denwamate"
        sh "$SELF_DIR/fixed-line-firewall.sh" offer "$FIREWALL_RECORD" ||
            echo "$PROG: warning: the fixed-line firewall rules were not added" >&2
    else
        echo "ufw is enabled. For the fixed line, run later:"
        echo "  sh $PREFIX/installer/ubuntu/fixed-line-firewall.sh offer $FIREWALL_RECORD"
    fi
fi
