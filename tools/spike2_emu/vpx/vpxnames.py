#!/usr/bin/env python3
"""vpxnames.py - a VBScript block of the game's own switch, lamp and coil
numbers, named, for a table written for PAD.Controller from the start.

    python vpxnames.py <title> <the title's tables dir> [--out FILE]

The tables dir is the run's tables/<title> (switch_list.txt, device_xy.txt,
group_node_exact.txt; a Spike 3 run's bridge writes them). The numbers are
the controller's (padcontroller.py): a switch is 1000 + its id, an LED is
1000 + node * 100 + its index, a coil is the number the title's map gives it
(<title>.vpxmap.json `solenoids`, ~/.pad-vpx/maps first). Names are made VBScript-safe:

    Const swLEFT_OUTLANE = 1053
    Const lLEFT_BALL_SAVE = 1884
    Const solTROUGH = 1

An LED whose index is 100 or more (a cabinet or topper strip) has no number
of its own in that scheme and is left out, said in a comment.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def vb_name(prefix, name, seen):
    base = prefix + (re.sub(r"[^A-Za-z0-9]+", "_", name.upper()).strip("_") or "X")
    out, n = base, 2
    while out.lower() in seen:
        out, n = "%s_%d" % (base, n), n + 1
    seen.add(out.lower())
    return out


def group_nodes(path):
    out = {}
    try:
        for line in open(path, encoding="utf-8"):
            p = line.split()
            if len(p) == 2 and p[0].isdigit() and p[1].isdigit():
                out[int(p[0])] = int(p[1])
    except OSError:
        pass
    return out


def switches(path):
    out = []
    for line in open(path, encoding="utf-8", errors="replace"):
        p = line.split(None, 4)
        if len(p) == 5 and p[0].isdigit():
            out.append((int(p[0]), p[4].strip()))
    return out


DEVICE = re.compile(r"^(\w+)\s+(.+?)\s+(-?\d+)\s+(-?\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s*$")


def devices(path):
    """[(class, name, x, y, group, index)] from device_xy.txt."""
    out = []
    for line in open(path, encoding="utf-8", errors="replace"):
        if line.startswith("#"):
            continue
        m = DEVICE.match(line.rstrip("\n"))
        if m:
            c, name, x, y, _w, _h, g, i = m.groups()[:8]
            out.append((c, name.strip(), int(x), int(y), int(g), int(i)))
    return out


def _map_for(title):
    """The title's map: the player's own (~/.pad-vpx/maps) first, then the kit's."""
    for d in (os.path.join(os.path.expanduser("~"), ".pad-vpx", "maps"), HERE):
        p = os.path.join(d, "%s.vpxmap.json" % title)
        if os.path.exists(p):
            return p
    return os.path.join(HERE, "%s.vpxmap.json" % title)


def block(title, tables, map_path=None):
    nodes = group_nodes(os.path.join(tables, "group_node_exact.txt"))
    seen = set()
    lines = ["' %s: the game's own numbers for PAD.Controller (vpxnames.py)" % title, "",
             "' switches: Controller.Switch(n) = True / False"]
    for sid, name in switches(os.path.join(tables, "switch_list.txt")):
        lines.append("Const %s = %d" % (vb_name("sw", name, seen), 1000 + sid))
    lines += ["", "' playfield and cabinet LEDs: ChangedLamps / Controller.Lamp(n)"]
    skipped = 0
    for c, name, x, y, g, i in devices(os.path.join(tables, "device_xy.txt")):
        if c != "led":
            continue
        node = nodes.get(g, g + 1)
        if i >= 100:
            skipped += 1
            continue
        lines.append("Const %s = %d" % (vb_name("l", name, seen), 1000 + node * 100 + i))
    if skipped:
        lines.append("' %d LEDs at index 100 or more (cabinet, speaker and topper strips) have no number" % skipped)
    mp = map_path or _map_for(title)
    try:
        sols = json.load(open(mp, encoding="utf-8")).get("solenoids", {})
    except (OSError, ValueError):
        sols = {}
    lines += ["", "' coils: SolCallback(n), from %s" % os.path.basename(mp)]
    for k, v in sorted(((k, v) for k, v in sols.items() if k.isdigit()), key=lambda kv: int(kv[0])):
        lines.append("Const %s = %d" % (vb_name("sol", v.get("name", "COIL_" + k), seen), int(k)))
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("title")
    ap.add_argument("tables")
    ap.add_argument("--map")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    text = block(a.title, a.tables, a.map)
    if a.out:
        open(a.out, "w", encoding="utf-8", newline="\r\n").write(text)
        print("wrote %s" % a.out)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
