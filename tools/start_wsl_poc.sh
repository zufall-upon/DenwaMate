#!/bin/sh
# Start the existing local console in WSL; this is not an installer.
set -eu
DENWAMATE_PRIVATE=${DENWAMATE_PRIVATE:-"$HOME/_temp/DenwaMate"}
DENWAMATE_REQUIRE_PRIOR_BUDGET=1
export DENWAMATE_PRIVATE DENWAMATE_REQUIRE_PRIOR_BUDGET
case "$DENWAMATE_PRIVATE" in
    /*) ;;
    *) echo "DENWAMATE_PRIVATE must be an absolute path." >&2; exit 1 ;;
esac
PYTHON_ENV="$DENWAMATE_PRIVATE/.sortie-env/python"
if [ -e "$PYTHON_ENV" ]; then
    if [ ! -x "$PYTHON_ENV/bin/python" ]; then
        echo "Existing Python environment is incomplete; left unchanged: $PYTHON_ENV" >&2
        exit 1
    fi
    PYTHON="$PYTHON_ENV/bin/python"
else
    PYTHON=python3
fi
"$PYTHON" -c 'import websockets; from websockets.sync.server import serve; assert websockets.__version__ == "15.0.1", "websockets 15.0.1 required; existing installation left unchanged"'
exec "$PYTHON" "$(dirname "$0")/poc_server.py" --port "${DENWAMATE_PORT:-8765}" "$@"
