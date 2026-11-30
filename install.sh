#!/bin/sh
# Install the icon and session commands. Remove only this checkout's retired links.
set -eu
here=$(cd "$(dirname "$0")" && pwd -P)
herdr_home=${HERDR_APP_HOME:-$HOME/.config/herdr-app}
skills=${POLYTOKEN_HERDR_SKILLS:-$HOME/.claude/skills}
launcher=$HOME/.local/bin/polytoken-herdr

mkdir -p "$HOME/.local/bin"
if [ -e "$launcher" ] || [ -L "$launcher" ]; then
  if [ ! -L "$launcher" ] || [ "$(readlink "$launcher")" != "$here/bin/polytoken-herdr" ]; then
    echo "Refusing to replace a launcher not linked to this checkout: $launcher" >&2
    exit 1
  fi
else
  ln -s "$here/bin/polytoken-herdr" "$launcher"
fi
"${POLYTOKEN_HERDR_PYTHON:-python3}" "$here/polytoken_herdr/entry.py" install-app --home "$herdr_home"

remove_old_link() {
  if [ -L "$2" ] && [ "$(readlink "$2")" = "$1" ]; then
    rm "$2"
    printf 'Removed retired link: %s\n' "$2"
  fi
}
remove_old_link "$here/mods/polytoken" "$herdr_home/mods/polytoken"
remove_old_link "$here/skill/polytoken-herdr" "$skills/polytoken-herdr"
printf 'Installed Polytoken icon and session commands in %s\n' "$herdr_home"
