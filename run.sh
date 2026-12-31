#!/bin/bash
# run.sh - start Pinball Asset Decryptor from this checkout, with the Stern
# emulator on Apple's own `container` tool (no Docker, no Colima).
#
#   ./run.sh
set -u
cd "$(dirname "$0")" || exit 1

branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null)
[ -f tools/spike2_emu/docker/acbox.sh ] ||
    echo "warning: on branch '$branch', which has no Apple container support (git switch apple-container)" >&2

# Python: the checkout's own .venv, made the first time
if [ ! -x .venv/bin/python ]; then
    echo "making .venv (first run only)"
    python3 -m venv .venv && .venv/bin/pip install -q -r requirements/requirements.txt || exit 1
fi
.venv/bin/python -c "import webview, bottle" 2>/dev/null ||
    .venv/bin/pip install -q -r requirements/requirements.txt || exit 1

# Apple's container: installed and running, so the Emulate tab is ready
PATH=$PATH:/opt/homebrew/bin:/usr/local/bin
if ! command -v container >/dev/null 2>&1; then
    echo "Apple's container tool is not installed: brew install container" >&2
    exit 1
fi
if ! container system status >/dev/null 2>&1; then
    echo "starting Apple's container system"
    container system start || exit 1
fi

exec .venv/bin/python -m pinball_decryptor "$@"
