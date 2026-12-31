#!/bin/bash
# install_plugin.sh - put PAD.Controller into Visual Pinball Standalone.
#
#   ./install_plugin.sh [--app PATH] [--table-dir DIR]
#   ./install_plugin.sh --uninstall [--app PATH]
#
# Builds the plugin (build_plugin.sh) and copies it into the app's
# Contents/PlugIns/pad: Standalone loads plugins from its own bundle only, so
# an update of the app takes it out again and this has to be run once more.
# Writes ~/.pad-vpx/padvpxd.cmd, the command the plugin starts the helper
# with when a table creates PAD.Controller and the helper is not up.
# --table-dir also puts PADSPIKE2.vbs beside the table, without its
# `Option Explicit` (Standalone's VBScript checks it before core.vbs loads).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
VPX=$(cd "$HERE/.." && pwd)
REPO=$(cd "$VPX/../../.." && pwd)
APP=/Applications/VPinballX_BGFX.app
TABLES=""
UNINSTALL=0
while [ $# -gt 0 ]; do
    case "$1" in
        --app) APP=$2; shift ;;
        --table-dir) TABLES=$2; shift ;;
        --uninstall) UNINSTALL=1 ;;
        *) echo "install_plugin: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
DEST="$APP/Contents/PlugIns/pad"
[ -d "$APP/Contents/PlugIns" ] || { echo "install_plugin: $APP has no Contents/PlugIns (Visual Pinball 10.8.1 or later?)" >&2; exit 1; }
if [ "$UNINSTALL" = 1 ]; then
    rm -rf "$DEST"
    echo "removed $DEST"
    exit 0
fi
"$HERE/build_plugin.sh"
mkdir -p "$DEST"
cp "$HERE/build/plugin-pad.dylib" "$HERE/plugin.cfg" "$DEST/"
echo "installed $DEST"
PY=python3
[ -x "$REPO/.venv/bin/python" ] && PY="$REPO/.venv/bin/python"
mkdir -p "$HOME/.pad-vpx"
printf "PAD_MAC_ENGINE=%s '%s' '%s'\n" "${PAD_MAC_ENGINE:-container}" "$PY" "$VPX/padvpxd.py" > "$HOME/.pad-vpx/padvpxd.cmd"
echo "helper command: $(cat "$HOME/.pad-vpx/padvpxd.cmd")"
# Visual Pinball keeps a new plugin switched off until its ini says Enable = 1.
INI="${PAD_VPX_INI:-$HOME/Library/Application Support/VPinballX/10.8/VPinballX.ini}"
if [ -f "$INI" ]; then
    "$PY" - "$INI" <<'EOF'
import re, sys
path = sys.argv[1]
text = open(path, encoding="utf-8", errors="surrogateescape").read()
m = re.search(r"(?ms)^\[Plugin\.PAD\]\s*\n(.*?)(?=^\[|\Z)", text)
if m is None:
    text = text.rstrip("\n") + "\n\n[Plugin.PAD]\nEnable = 1\n"
elif re.search(r"(?m)^Enable\s*=", m.group(1)):
    body = re.sub(r"(?m)^Enable\s*=.*$", "Enable = 1", m.group(1), count=1)
    text = text[:m.start(1)] + body + text[m.end(1):]
else:
    text = text[:m.start(1)] + "Enable = 1\n" + text[m.start(1):]
open(path, "w", encoding="utf-8", errors="surrogateescape").write(text)
EOF
    echo "switched the PAD plugin on in $INI"
else
    echo "no $INI yet: start Visual Pinball once, then run this again to switch the plugin on"
fi
if [ -n "$TABLES" ]; then
    grep -v '^Option Explicit' "$VPX/PADSPIKE2.vbs" > "$TABLES/PADSPIKE2.vbs"
    echo "wrote $TABLES/PADSPIKE2.vbs"
fi
