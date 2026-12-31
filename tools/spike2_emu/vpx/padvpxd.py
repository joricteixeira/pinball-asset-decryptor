#!/usr/bin/env python3
"""padvpxd.py - PAD.Controller for Visual Pinball Standalone on a Mac.

Visual Pinball on Windows creates PAD.Controller through COM (padcontroller.py,
a pywin32 server). Visual Pinball Standalone has no COM: its plugins provide
the script objects instead (PinMAME's plugin is how it has VPinMAME.Controller).
PAD's plugin (standalone/padplugin.cpp) claims "PAD.Controller" that way and
hands every call the table makes on it to this daemon over a Unix socket.
The daemon answers with the same PadController the COM server uses, so the
numbering, the maps, the board-fired coils and the switch fakes are the
Windows ones. The run is found in the Mac's emulator box (macbox.py).

THE SOCKET: one connection per table, one line per call, one line back.

    G <tab> <name> [<tab> <arg>]...    a property read or a method call
    P <tab> <name> [<tab> <arg>]...    a property write (the value is last)

  A value, in a call or in a reply:
    n           nothing (Empty, Null, an object, void)
    b0 / b1     a boolean
    i<int>      an integer
    d<float>    a floating-point number
    s<text>     a string, with \\ \\t \\n \\r escaped
    a<rows>,<cols>:<v>,<v>,...   rows of integers (ChangedLamps, ChangedSolenoids)
    !<text>     the call failed: the script sees the message

The table closing (the connection ending) stops the bridge, which releases
every switch it holds; the game keeps running in the box.

    python3 padvpxd.py [--socket PATH] [--once]
    PAD_VPX_SOCK     the socket's path (~/.pad-vpx/padvpxd.sock)
"""
import argparse
import os
import socket
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import padcontroller as pc  # noqa: E402

SOCK = os.path.join(os.path.expanduser("~"), ".pad-vpx", "padvpxd.sock")

#: the calls a Mac answers here, not through the bridge: DOF and B2S.Server
#: are Windows programs (Visual Pinball Standalone brings its own B2S)
LOCAL = {"paddofinit": False, "paddof": None, "paddoffinish": None,
         "padb2s": False, "padb2sfinish": None}


def sock_path():
    return os.environ.get("PAD_VPX_SOCK") or SOCK


# ---------------------------------------------------------------- values

_ESC = {"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"}
_UNESC = {"\\": "\\", "t": "\t", "n": "\n", "r": "\r"}


def escape(text):
    return "".join(_ESC.get(c, c) for c in text)


def unescape(text):
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            out.append(_UNESC.get(text[i + 1], text[i + 1]))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def decode(tok):
    """One value off the socket."""
    if not tok or tok == "n":
        return None
    kind, body = tok[0], tok[1:]
    if kind == "b":
        return body not in ("", "0")
    if kind == "i":
        return int(body)
    if kind == "d":
        return float(body)
    if kind == "s":
        return unescape(body)
    raise ValueError("a value it cannot read: %r" % tok[:20])


def _num(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, float):
        return int(round(v))
    return int(v)


def encode(v):
    """One value for the socket."""
    if v is None:
        return "n"
    if isinstance(v, bool):
        return "b1" if v else "b0"
    if isinstance(v, int):
        return "i%d" % v
    if isinstance(v, float):
        return "d%r" % v
    if isinstance(v, str):
        return "s" + escape(v)
    if isinstance(v, (list, tuple)):
        rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in v]
        if not rows:
            return "n"
        cols = max(len(r) for r in rows)
        cells = []
        for r in rows:
            cells.extend(_num(x) for x in r)
            cells.extend([0] * (cols - len(r)))
        return "a%d,%d:%s" % (len(rows), cols, ",".join(str(c) for c in cells))
    return "n"                    # an object (Games, Settings): nothing to hand over


# ---------------------------------------------------------------- calls

class Session:
    """One table's PAD.Controller."""

    def __init__(self, controller=None):
        self.ctl = controller or pc.PadController()

    def call(self, line):
        """One request line in, one reply line out (no newline)."""
        parts = line.rstrip("\r\n").split("\t")
        op, name = parts[0], (parts[1] if len(parts) > 1 else "")
        key = name.lower()
        try:
            args = [decode(t) for t in parts[2:]]
            if key in LOCAL and sys.platform != "win32":
                return encode(LOCAL[key]) if op == "G" else "n"
            if op == "P":
                self.ctl._put(key, args)
                return "n"
            if op == "G":
                return encode(self.ctl._get(key, args))
            return "!PAD.Controller: an unknown request %r" % op[:8]
        except Exception as exc:                            # noqa: BLE001
            pc.log("%s%r failed: %s" % (name, tuple(parts[2:]), exc))
            return "!" + escape("PAD.Controller: %s" % exc)

    def close(self):
        b = self.ctl.bridge
        try:
            if b.running:
                pc.log("the table closed without Stop: stopping the bridge")
                b.stop()
        except Exception as exc:                            # noqa: BLE001
            pc.log("stop on close: %s" % exc)


def serve_conn(conn, make_session=Session):
    """Answer one table until it closes the connection."""
    s = make_session()
    pc.log("padvpxd: a table connected")
    f = conn.makefile("rwb", buffering=0)
    try:
        while True:
            raw = f.readline()
            if not raw:
                break
            reply = s.call(raw.decode("utf-8", "replace"))
            f.write(reply.encode("utf-8") + b"\n")
    except (OSError, ValueError):
        pass
    finally:
        s.close()
        try:
            f.close()
            conn.close()
        except OSError:
            pass
        pc.log("padvpxd: the table closed")


def listen(path):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    os.chmod(path, 0o600)
    srv.listen(2)
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--socket", default=sock_path())
    ap.add_argument("--once", action="store_true", help="serve one table, then exit")
    a = ap.parse_args(argv)
    srv = listen(a.socket)
    print("padvpxd: listening on %s (log: %s)" % (a.socket, pc.LOG), flush=True)
    try:
        while True:
            conn, _ = srv.accept()
            if a.once:
                serve_conn(conn)
                return 0
            # a table that opens while another is closing is served beside it
            threading.Thread(target=serve_conn, args=(conn,), daemon=True).start()
    except KeyboardInterrupt:
        return 0
    finally:
        srv.close()
        try:
            os.unlink(a.socket)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
