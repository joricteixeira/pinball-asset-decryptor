#!/usr/bin/env python3
"""lcdscreen.py - the game's LCD alone, on vnc://localhost:5903 (Mac boxes).

    lcdscreen.py [--box pad-spike3] [--port 5903] [--engine container]

Screen Sharing on the box's own port shows the whole X desktop: the LCD, the
virtual playfield and openbox around them. This serves only the game's window
(padglhost's), so the viewer is just the backglass screen.

No port is published for it. Each viewer that connects gets its own
`<engine> exec -i` into the box, which starts an x11vnc cropped to the LCD on
a port only the box can reach, for that viewer alone, and carries its bytes
over the exec's stdin/stdout. That is the path PAD's sound and VPX link
already take, so it keeps working when Apple's `container` stops passing data
on a published 127.0.0.1 port.
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading

PORT = int(os.environ.get("PAD_LCD_VNC_PORT") or 5903)

# Runs inside the box, once per viewer.
INNER = r'''
import os, socket, subprocess, sys, threading, time
disp = os.environ.get("DISPLAY") or ":99"
wid = None
for _ in range(240):                       # the game's window comes up late in boot
    try:
        tree = subprocess.run(["xwininfo", "-root", "-tree"], env=dict(os.environ, DISPLAY=disp),
                              capture_output=True, text=True).stdout
    except OSError:
        tree = ""
    for line in tree.splitlines():
        if '("padglhost"' in line:
            wid = line.split()[0]
            break
    if wid:
        break
    time.sleep(0.5)
if not wid:
    sys.stderr.write("lcdscreen: the game's LCD window is not up\n")
    sys.exit(1)
# an exec the Mac side has dropped can leave its x11vnc behind, orphaned
# (its parent, this script, gone): those are ended. Other viewers' stay.
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        cmd = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
        ppid = open("/proc/%s/stat" % pid).read().rsplit(")", 1)[1].split()[1]
    except OSError:
        continue
    if cmd[:1] == [b"x11vnc"] and b"/tmp/lcdscreen.log" in cmd and ppid == "1":
        os.kill(int(pid), 9)
# where the window sits on the screen: x11vnc crops the whole screen to it
# (-clip), its fast path, instead of following the window (-id), which polls
geo = subprocess.run(["xwininfo", "-id", wid], env=dict(os.environ, DISPLAY=disp),
                     capture_output=True, text=True).stdout
g = dict(l.strip().split(":", 1) for l in geo.splitlines() if ":" in l)
clip = "%sx%s+%s+%s" % tuple(g[k].strip() for k in ("Width", "Height",
                                                   "Absolute upper-left X", "Absolute upper-left Y"))
# a port of its own, reachable only inside the box (-localhost), for this
# viewer alone (-once: x11vnc ends when the viewer leaves). Not -inetd: that
# mode hangs with -threads, and unthreaded x11vnc reads the viewer's messages
# in the loop that sends the picture, which then freezes now and then.
s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()
# exec lands in its own IPC namespace, where the X server's shared memory is
# out of reach; nsenter joins the box's (pid 1's), as the display user
pw = __import__("pwd").getpwnam("pad")
vnc = subprocess.Popen(["nsenter", "-t", "1", "-i", "-S", str(pw.pw_uid), "-G", str(pw.pw_gid),
                        "env", "HOME=" + pw.pw_dir, "x11vnc", "-display", disp, "-clip", clip,
                        "-localhost", "-rfbport", str(port), "-once", "-threads", "-viewonly",
                        "-rfbauth", "/pad/home/.vncpw", "-q", "-o", "/tmp/lcdscreen.log"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, close_fds=True)
a = None
for _ in range(100):
    try:
        a = socket.create_connection(("127.0.0.1", port))
        break
    except OSError:
        time.sleep(0.1)
if a is None:
    vnc.kill()
    sys.stderr.write("lcdscreen: x11vnc did not come up\n")
    sys.exit(1)
a.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
def up():
    while True:
        d = os.read(0, 65536)
        if not d:
            break
        a.sendall(d)
    vnc.kill()                             # the viewer left
    a.close()
threading.Thread(target=up, daemon=True).start()
try:
    while True:
        d = a.recv(65536)
        if not d:
            break
        os.write(1, d)
except OSError:
    pass
vnc.kill()
'''


def engine():
    want = (os.environ.get("PAD_MAC_ENGINE") or "").strip().lower()
    if want in ("container", "docker"):
        return want
    return "docker" if shutil.which("docker") else "container"


def exec_cmd(eng, box):
    return [eng, "exec", "-i", "-u", "0", box, "python3", "-u", "-c", INNER]


def pump(src_read, dst_write, done):
    try:
        while True:
            d = src_read(65536)
            if not d:
                break
            dst_write(d)
    except OSError:
        pass
    done()


def serve_one(conn, cmd):
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, bufsize=0)

    def to_box(d):
        proc.stdin.write(d)
        proc.stdin.flush()

    def close_all():
        for f in (lambda: conn.shutdown(socket.SHUT_RDWR), conn.close,
                  proc.stdin.close, proc.kill):
            try:
                f()
            except OSError:
                pass

    threading.Thread(target=pump, args=(conn.recv, to_box, close_all), daemon=True).start()
    pump(lambda n: os.read(proc.stdout.fileno(), n), conn.sendall, close_all)
    proc.wait()


def listening(port):
    """True when something already answers on 127.0.0.1:*port*."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--box", default=os.environ.get("PAD_BOX_NAME") or "pad-spike3")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--engine", default=None)
    args = ap.parse_args(argv)
    cmd = exec_cmd(args.engine or engine(), args.box)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("127.0.0.1", args.port))
    except OSError as exc:
        print("[lcdscreen] port %d is taken (%s)" % (args.port, exc), file=sys.stderr)
        return 1
    srv.listen(4)
    print("[lcdscreen] the LCD of %s is on vnc://localhost:%d" % (args.box, args.port), flush=True)
    while True:
        conn, _ = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=serve_one, args=(conn, cmd), daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
