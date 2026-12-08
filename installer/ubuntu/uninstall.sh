#!/bin/sh
# DenwaMate Ubuntu/Kubuntu uninstaller. No sudo.
#
# Stops the server started by denwamate-start, then removes ONLY artifacts
# recorded in the install.json receipt. Unrecorded files are left in place.
# Private data (reception history, API keys, everything under --private) is
# KEPT by default; remove it only with --remove-private-data.
set -eu
umask 022

PROG=${0##*/}

XDG_DATA_HOME=${XDG_DATA_HOME:-"$HOME/.local/share"}
PREFIX=
REMOVE_PRIVATE=0
KEEP_FIREWALL=0

usage() {
    cat <<EOF
$PROG - DenwaMate Ubuntu/Kubuntu uninstaller (no sudo)

Usage: sh $PROG [options]

Options:
  --prefix DIR           Application directory containing install.json
                         (default: ${XDG_DATA_HOME}/denwamate/app)
  --remove-private-data  Also delete the private data directory recorded in
                         the receipt (reception history, API keys, ...).
                         Off by default: private data is kept.
  --keep-firewall        Keep the fixed-line ufw rules (for an update). By
                         default the rules DenwaMate added are removed (sudo).
  -h, --help             Show this help

Only artifacts listed in the install.json receipt are removed. Unrecorded
files are not touched. Use the matching install.sh options to locate a
non-default installation.
EOF
}

while [ $# -gt 0 ]; do
    case $1 in
        --prefix)   [ $# -ge 2 ] || { echo "$PROG: --prefix needs a value" >&2; exit 2; }
                    PREFIX=$2; shift 2 ;;
        --prefix=*) PREFIX=${1#--prefix=}; shift ;;
        --remove-private-data) REMOVE_PRIVATE=1; shift ;;
        --keep-firewall) KEEP_FIREWALL=1; shift ;;
        -h|--help)  usage; exit 0 ;;
        *)          echo "$PROG: unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

die() { echo "$PROG: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

[ -n "$PREFIX" ] || PREFIX="$XDG_DATA_HOME/denwamate/app"
case $PREFIX in /*) ;; *) PREFIX=$(pwd)/$PREFIX ;; esac

RECEIPT="$PREFIX/install.json"
[ -f "$RECEIPT" ] || die "no install receipt found: $RECEIPT"
have python3 || die "python3 is required to read $RECEIPT"
PYTHON=$(command -v python3)

# Locate private dir from receipt (fall back to recorded env sidecar)
PRIVATE=$("$PYTHON" - "$RECEIPT" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8")).get("private", ""))
except Exception:
    print("")
PY
)

# ---------------------------------------------------------------------------
# 1) Stop only what we started
# ---------------------------------------------------------------------------
STOP="$PREFIX/bin/denwamate-stop"
if [ -x "$STOP" ]; then
    "$STOP" || die "could not confirm DenwaMate stopped; nothing was removed"
elif [ -n "$PRIVATE" ] && [ -f "$PRIVATE/denwamate.pid" ]; then
    die "denwamate-stop is missing but a pid file exists; stop DenwaMate first, nothing was removed"
fi

# ---------------------------------------------------------------------------
# 1b) Fixed line: remove exactly the ufw rules DenwaMate added (recorded
#     outside the app, so an update with --keep-firewall keeps them).
# ---------------------------------------------------------------------------
FIREWALL_RECORD="$XDG_DATA_HOME/denwamate/fixed-line-firewall.rules"
FIREWALL_SCRIPT="$PREFIX/installer/ubuntu/fixed-line-firewall.sh"
[ -f "$FIREWALL_SCRIPT" ] || FIREWALL_SCRIPT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/fixed-line-firewall.sh"
if [ "$KEEP_FIREWALL" -eq 0 ] && [ -s "$FIREWALL_RECORD" ]; then
    if [ -f "$FIREWALL_SCRIPT" ]; then
        sh "$FIREWALL_SCRIPT" remove "$FIREWALL_RECORD" ||
            echo "$PROG: warning: some fixed-line firewall rules remain (listed in $FIREWALL_RECORD)" >&2
    else
        echo "$PROG: warning: fixed-line firewall rules remain (listed in $FIREWALL_RECORD)" >&2
    fi
fi

# ---------------------------------------------------------------------------
# 2) Remove ONLY recorded artifacts (files first, then empty dirs, deepest
#    first). Unrecorded content is preserved.
# ---------------------------------------------------------------------------
"$PYTHON" - "$RECEIPT" "$REMOVE_PRIVATE" "$PRIVATE" <<'PY'
import json, os, shutil, sys

receipt, remove_private, private = sys.argv[1], sys.argv[2] == "1", sys.argv[3]

try:
    doc = json.load(open(receipt, encoding="utf-8"))
except Exception as exc:
    print("cannot read receipt %s: %s" % (receipt, exc), file=sys.stderr)
    sys.exit(1)

created = doc.get("created", [])
prefix = doc.get("app") or doc.get("prefix") or ""
private = doc.get("private") or private

# never remove anything outside recorded artifacts / private (safety belt)
def safe(p):
    p = os.path.abspath(p)
    if p in ("", os.sep, os.path.expanduser("~")):
        return False
    return True

files = [e for e in created if e.get("kind") == "file"]
dirs  = [e for e in created if e.get("kind") == "dir"]
trees = [e for e in created if e.get("kind") == "tree"]

removed, kept = [], []

# a) remove recorded files (and symlinks)
for e in files:
    p = e["path"]
    if not safe(p):
        kept.append(p); continue
    if os.path.islink(p) or os.path.isfile(p):
        try:
            os.remove(p); removed.append(p)
        except OSError as exc:
            print("could not remove file %s: %s" % (p, exc), file=sys.stderr); kept.append(p)
    # already gone: fine

# b) remove recorded directory trees (e.g. private venv) - root was recorded
for e in sorted(trees, key=lambda e: len(e["path"]), reverse=True):
    p = e["path"]
    if not safe(p):
        kept.append(p); continue
    if os.path.islink(p):
        os.remove(p); removed.append(p); continue
    if os.path.isdir(p):
        try:
            shutil.rmtree(p); removed.append(p)
        except OSError as exc:
            print("could not remove tree %s: %s" % (p, exc), file=sys.stderr); kept.append(p)

# b2) private Rust/Asterisk runtime, only when denwamate-start provisioned it for this app
runtime = os.path.join(private, ".sortie-env", "runtime") if private else ""
marker = os.path.join(runtime, ".denwamate-provisioned-for")
if runtime and os.path.isfile(marker) and not os.path.islink(runtime):
    with open(marker, encoding="utf-8") as fh:
        owner = fh.read().strip()
    if prefix and os.path.abspath(owner) == os.path.abspath(prefix):
        shutil.rmtree(runtime); removed.append(runtime)
    else:
        kept.append(runtime)

# c) remove recorded empty directories, deepest first; keep if not empty
for e in sorted(dirs, key=lambda e: len(e["path"]), reverse=True):
    p = e["path"]
    if not safe(p):
        kept.append(p); continue
    if os.path.isdir(p) and not os.path.islink(p):
        try:
            os.rmdir(p); removed.append(p)
        except OSError:
            kept.append(p)   # not empty / not created empty -> keep

# d) remove application prefix itself if now empty
if prefix and safe(prefix) and os.path.isdir(prefix):
    try:
        os.rmdir(prefix); removed.append(prefix)
    except OSError:
        kept.append(prefix)

# e) optional private data removal (explicit flag only)
if remove_private and private and not doc.get("private_dir_created_by_installer"):
    print("private data directory existed before install; kept: %s" % private)
elif remove_private and private and safe(private):
    # do not delete the private dir itself if it holds no DenwaMate data...
    if os.path.isdir(private):
        try:
            shutil.rmtree(private); removed.append(private + " (private data)")
        except OSError as exc:
            print("could not remove private data %s: %s" % (private, exc), file=sys.stderr)
            kept.append(private)
    elif os.path.islink(private) or os.path.isfile(private):
        os.remove(private); removed.append(private)

print("removed %d artifacts" % len(removed))
if kept:
    print("kept %d (unrecorded / not empty / missing):" % len(kept))
    for p in sorted(set(kept)):
        print("  keep: %s" % p)
PY

# 3) drop private dir we may have created if empty (kept data wins)
if [ -n "$PRIVATE" ] && [ "$REMOVE_PRIVATE" -eq 0 ]; then
    rmdir "$PRIVATE/.sortie-env" 2>/dev/null || true
fi

echo "$PROG: done."
