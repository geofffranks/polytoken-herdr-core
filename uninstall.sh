#!/bin/sh
set -eu
here=$(cd "$(dirname "$0")" && pwd -P)
launcher=$HOME/.local/bin/polytoken-herdr
if [ -L "$launcher" ] && [ "$(readlink "$launcher")" = "$here/bin/polytoken-herdr" ]; then
  "${POLYTOKEN_HERDR_PYTHON:-python3}" "$here/polytoken_herdr/entry.py" remove-app
  rm "$launcher"
fi
