#!/usr/bin/env bash
# Builds AnyGPU.app and starts it once, to be sure it does. GitHub builds it too, so this is for when it has no Mac free.
#   ./mac-app.sh            makes dist/AnyGPU-Mac.zip
#   ./mac-app.sh --upload   also puts it on GitHub, where the website's Mac command gets it (needs: gh auth login)
set -euo pipefail
cd "$(dirname "$0")"

PY=build/mac-venv/bin/python
[ -x "$PY" ] || python3 -m venv build/mac-venv
"$PY" -m pip install --quiet -r requirements-app.txt
"$PY" -m PyInstaller --noconfirm --log-level WARN desktop.spec

# Its own ports and home folder, so it doesn't touch a copy you're using. The window closes by itself.
home="$(mktemp -d)"
trap 'rm -rf "$home"' EXIT
HOME="$home" ANYGPU_TEST_WINDOW=3 ANYGPU_PORT=18765 ANYGPU_RELAY_PORT=18766 ANYGPU_WIFI_PORT=18767 \
  dist/AnyGPU.app/Contents/MacOS/AnyGPU | tee "$home/said"
grep -q "^WINDOW AnyGPU" "$home/said" || { echo "The app didn't start properly." >&2; exit 1; }

rm -f dist/AnyGPU-Mac.zip
ditto -c -k --keepParent dist/AnyGPU.app dist/AnyGPU-Mac.zip
echo "Made dist/AnyGPU-Mac.zip"

if [ "${1:-}" = --upload ]; then
  gh release upload app dist/AnyGPU-Mac.zip --clobber --repo yesyesyesyesone/AnyGpu
  echo "It's on GitHub."
fi
