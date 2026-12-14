#!/usr/bin/env bash
# OpenApply installer for macOS and Linux. In Terminal:
#
#   curl -fsSL https://raw.githubusercontent.com/PujaSridhar/openapply/main/install.sh | bash
#
# (Or download this file, read it, then run: bash install.sh)
# It puts OpenApply in ~/openapply (set OPENAPPLY_DIR to change that), makes a private
# Python environment there, installs the browser the apply agent uses, adds a double-click
# launcher, and opens the dashboard's Setup page. Running it again updates OpenApply and keeps
# your settings, resume and job list. It needs no admin password and changes nothing else.
set -euo pipefail

DIR="${OPENAPPLY_DIR:-$HOME/openapply}"
REPO="${OPENAPPLY_REPO:-https://github.com/PujaSridhar/openapply.git}"
say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
mac() { [ "$(uname)" = "Darwin" ]; }

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
if [ -z "$PY" ]; then
  if mac; then
    say "OpenApply needs Python 3.10 or newer. Get the macOS installer from https://www.python.org/downloads/, install it, then run this command again."
  else
    say "OpenApply needs Python 3.10 or newer with venv (for example: sudo apt install python3 python3-venv), then run this command again."
  fi
  exit 1
fi
if ! command -v git >/dev/null 2>&1; then
  if mac; then
    say "OpenApply needs git. A window will ask to install Apple's command line tools: press Install, then run this command again."
    xcode-select --install 2>/dev/null || true
  else
    say "OpenApply needs git (for example: sudo apt install git), then run this command again."
  fi
  exit 1
fi

if [ -d "$DIR/.git" ]; then
  say "Updating OpenApply in $DIR"
  git -C "$DIR" pull --ff-only -q || say "Couldn't update (you may have changed files there); carrying on with what's there."
else
  say "Downloading OpenApply to $DIR"
  git clone -q --depth 1 "$REPO" "$DIR"
fi
cd "$DIR"

say "Setting up its Python environment (a minute or two)"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -e ".[pdf,apply]"

say "Installing the browser the apply agent uses"
.venv/bin/python -m playwright install chromium >/dev/null

LAUNCHER="$DIR/OpenApply.command"
cat > "$LAUNCHER" <<LAUNCH
#!/bin/bash
# Double-click to open OpenApply. Close this window (or press Ctrl+C) to stop it.
cd "$DIR" || exit 1
exec "$DIR/.venv/bin/openapply" dashboard
LAUNCH
chmod +x "$LAUNCHER"
if mac && [ -d "$HOME/Desktop" ]; then
  ln -sf "$LAUNCHER" "$HOME/Desktop/OpenApply.command"
  WHERE="Next time, double-click OpenApply on your Desktop."
else
  WHERE="Next time, run: $LAUNCHER"
fi

say "Done. Opening the dashboard's Setup page in your browser. $WHERE"
exec .venv/bin/openapply dashboard
