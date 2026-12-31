#!/bin/bash
# boxscreen.sh - show the running Stern box's picture in Screen Sharing again.
#
#   bash tools/spike2_emu/docker/boxscreen.sh            # the Spike 3 box, else the Spike 2 one
#   bash tools/spike2_emu/docker/boxscreen.sh pad-spike2
#
# Apple's `container` gives a box a new address at every start, and the box's
# published 127.0.0.1 port stops passing data after a while. This looks the
# address up and connects to the box directly (VNC password: pinball).
set -u
C=${PAD_CONTAINER:-container}
command -v "$C" >/dev/null 2>&1 || C=/opt/homebrew/bin/container
boxes=${1:-"${PAD_BOX3_NAME:-pad-spike3} ${PAD_BOX_NAME:-pad-spike2}"}
for box in $boxes; do
    # plutil reads the JSON (python3 may be Apple's install dialog on a Mac)
    ip=$("$C" inspect "$box" 2>/dev/null |
         plutil -extract 0.status.networks.0.ipv4Address raw -o - - 2>/dev/null)
    ip=${ip%%/*}
    if [ -n "$ip" ]; then
        echo "[boxscreen] $box is at $ip: opening vnc://$ip:5900 (VNC password: pinball)"
        exec open "vnc://:pinball@$ip:5900"
    fi
done
echo "[boxscreen] no Stern box is running ($boxes). Start the game on PAD's Emulate tab first." >&2
exit 1
