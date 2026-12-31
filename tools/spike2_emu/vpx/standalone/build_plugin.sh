#!/bin/bash
# build_plugin.sh - build PAD.Controller's Visual Pinball Standalone plugin.
#
#   ./build_plugin.sh [VPX_TAG]
#
# The plugin is built against the plugin headers of the Visual Pinball it is
# loaded by: the API is marked work in progress upstream, so the tag matters.
# VPX_TAG defaults to the build this was proven on (10.8.1 build 5436). The
# headers are fetched into build/ and never kept in this repository (GPLv3+).
set -euo pipefail
cd "$(dirname "$0")"
TAG=${1:-${VPX_TAG:-v10.8.1-5436-af26b2d93}}
INC=build/vpinball-$TAG
if [ ! -f "$INC/plugins/ScriptablePlugin.h" ]; then
    mkdir -p "$INC/plugins"
    for h in MsgPlugin.h ScriptablePlugin.h; do
        curl -fsSL "https://raw.githubusercontent.com/vpinball/vpinball/$TAG/plugins/plugins/$h" \
            -o "$INC/plugins/$h" || { echo "build_plugin: could not fetch $h for $TAG" >&2; exit 1; }
    done
fi
case "$(uname -s)" in
    Darwin) OUT=build/plugin-pad.dylib
            FLAGS=(-dynamiclib -arch "$(uname -m)" -mmacosx-version-min=12.0) ;;
    *)      OUT=build/plugin-pad.so
            FLAGS=(-shared -fPIC) ;;
esac
${CXX:-c++} -std=c++20 -O2 -Wall -Wno-unknown-pragmas -fvisibility=hidden "${FLAGS[@]}" \
    -I "$INC" padplugin.cpp -o "$OUT"
if [ "$(uname -s)" = Darwin ]; then
    # Visual Pinball's app turns library validation off, so its own signature
    # is not needed: an ad-hoc one is enough for Apple silicon to load it
    codesign -s - -f "$OUT" >/dev/null
fi
echo "built $OUT against Visual Pinball $TAG"
