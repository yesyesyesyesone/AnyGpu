#!/usr/bin/env bash
# Starts AnyGPU: a local relay (unless ANYGPU_RELAY points at another one) and the app window.
#   ./start.sh            normal use
#   ./start.sh --demo     try both sides on one computer, without pausing when you move the mouse
set -euo pipefail
cd "$(dirname "$0")"

PORT="${ANYGPU_PORT:-8765}"
RELAY_PORT="${ANYGPU_RELAY_PORT:-8766}"
RELAY="${ANYGPU_RELAY:-ws://127.0.0.1:${RELAY_PORT}/ws}"
URL="http://localhost:${PORT}"
PIDS=()

venv_python() {
  if [ -x .venv/bin/python ]; then echo .venv/bin/python
  elif [ -x .venv/Scripts/python.exe ]; then echo .venv/Scripts/python.exe
  fi
}

PY="$(venv_python)"
if [ -z "$PY" ]; then
  echo "First run: setting up Python packages. This takes a minute."
  "$(command -v python3 || command -v python)" -m venv .venv
  PY="$(venv_python)"
  "$PY" -m pip install --quiet -r requirements.txt
fi

healthy() {  # healthy <port>: is one of our servers answering there?
  "$PY" - "$1" 2>/dev/null <<'PYEOF'
import json, sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
assert json.load(opener.open(f"http://127.0.0.1:{sys.argv[1]}/health", timeout=1))["ok"]
PYEOF
}

wait_for() {  # wait_for <port> <what>
  for _ in $(seq 1 50); do
    if healthy "$1"; then return 0; fi
    sleep 0.2
  done
  echo "The $2 didn't start on port $1. Is another program using that port?" >&2
  exit 1
}

cleanup() {
  trap - EXIT INT TERM
  for pid in ${PIDS[@]+"${PIDS[@]}"}; do kill "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if healthy "$PORT"; then
  echo "AnyGPU is already running at $URL. Close that copy first, or pick another port: ANYGPU_PORT=8775 ./start.sh" >&2
  exit 1
fi

if [ -z "${ANYGPU_RELAY:-}" ] && ! healthy "$RELAY_PORT"; then
  PORT="$RELAY_PORT" HOST=127.0.0.1 "$PY" -m relay.server >"${TMPDIR:-/tmp}/anygpu-relay.log" 2>&1 &
  PIDS+=($!)
  wait_for "$RELAY_PORT" relay
fi

"$PY" -m ui.server --relay "$RELAY" --port "$PORT" "$@" &
APP=$!
PIDS+=("$APP")
wait_for "$PORT" app
echo "AnyGPU is running at $URL  (press Ctrl+C to stop)"

if [ -z "${ANYGPU_NO_OPEN:-}" ]; then
  if command -v open >/dev/null; then open "$URL"
  elif command -v xdg-open >/dev/null; then xdg-open "$URL" >/dev/null 2>&1 &
  elif command -v start >/dev/null; then start "$URL"
  fi
fi
wait "$APP"
