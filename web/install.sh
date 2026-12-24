#!/bin/sh
# Installs AnyGPU on a Mac, or updates it:
#   curl -fsSL https://yesyesyesyesone.github.io/AnyGpu/install.sh | sh
set -eu

stop() { echo "$1" >&2; exit 1; }

# In a function, so nothing runs if only half of this file arrives.
main() {
  zip="${ANYGPU_ZIP:-https://github.com/yesyesyesyesone/AnyGpu/releases/latest/download/AnyGPU-Mac.zip}"
  [ "$(uname -s)" = Darwin ] || stop "This command is for Macs. For Windows and Linux, see https://yesyesyesyesone.github.io/AnyGpu/#download"
  [ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" = 1 ] || stop "The app needs a Mac with an Apple chip (M1 or newer). You can still borrow: open your friend's link in a browser."
  [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 12 ] || stop "AnyGPU needs macOS 12 or newer."

  folder="${ANYGPU_FOLDER:-/Applications}"
  [ -w "$folder" ] || folder="$HOME/Applications"
  mkdir -p "$folder"
  app="$folder/AnyGPU.app"
  if pgrep -f "$app/Contents/MacOS/AnyGPU" >/dev/null; then stop "AnyGPU is open. Quit it, then run this again."; fi

  temp="$(mktemp -d)"
  trap 'rm -rf "$temp"' EXIT
  echo "Downloading AnyGPU..."
  curl -fL --progress-bar "$zip" -o "$temp/AnyGPU.zip" || stop "Couldn't download AnyGPU. Check your internet, then try again."
  ditto -xk "$temp/AnyGPU.zip" "$temp/new"
  [ -x "$temp/new/AnyGPU.app/Contents/MacOS/AnyGPU" ] || stop "That download wasn't complete. Try again."
  rm -rf "$app" # the old version, now that the new one is ready
  mv "$temp/new/AnyGPU.app" "$app"
  echo "AnyGPU is in $folder. Opening it now."
  open "$app"
}
main
