#!/bin/sh
# Installs agy-ssh-remote as a global Antigravity plugin.
#
#   ./install.sh            link this checkout into ~/.gemini/config/plugins/ssh-remote
#   ./install.sh --copy     copy it instead of linking
#   ./install.sh --uninstall
#
# mcp_config.json needs the absolute path of the server script, so it is
# generated here from mcp_config.template.json.
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
root="${AGY_CONFIG_DIR:-$HOME/.gemini/config}"
dest="$root/plugins/ssh-remote"

if [ "${1:-}" = "--uninstall" ]; then
  rm -rf "$dest"
  echo "removed $dest"
  exit 0
fi

command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
command -v ssh >/dev/null || { echo "OpenSSH client (ssh) is required" >&2; exit 1; }

mkdir -p "$root/plugins"
if [ "${1:-}" = "--copy" ]; then
  rm -rf "$dest"
  mkdir -p "$dest"
  cp -R "$here/plugin.json" "$here/hooks.json" "$here/ssh_remote" "$here/skills" "$here/rules" "$dest/"
  target="$dest"
else
  if [ -e "$dest" ] && [ ! -L "$dest" ]; then
    echo "$dest exists and is not a link; remove it or use --copy" >&2
    exit 1
  fi
  rm -f "$dest"
  ln -s "$here" "$dest"
  target="$here"
fi

sed "s|__PLUGIN_ROOT__|$target|g" "$here/mcp_config.template.json" > "$target/mcp_config.json"
echo "installed at $dest (plugin files in $target)"
echo "server script: $target/ssh_remote/mcp_server.py"
echo "Start a new agy session; the plugin loads by itself. Validate with: agy plugin validate $dest"
