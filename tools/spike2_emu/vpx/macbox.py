#!/usr/bin/env python3
"""macbox.py - a Spike 3 run inside the Mac's emulator box, for a table
playing in Visual Pinball Standalone on the same Mac.

On Windows the controller reaches a run through WSL: padlink.py started with
wsl.exe pushes padled and the merged switches up a pipe (PAD-1306), and the
few files it needs beside them come through wsl.exe as well (PAD-1437, a run
whose files Windows cannot open). On a Mac the run is in a container box
(docker/padbox.sh, Apple's `container` through acbox.sh), which publishes
only its VNC port and keeps the slots on a volume the Mac cannot open. That
is the same shape as PAD-1437's unshared run, with `docker exec -i` /
`container exec -i` in place of wsl.exe: BoxRig is a Rig whose commands go
into the box, and every other part of the controller is the Windows one.

The box holds one Spike 3 game at a time (padbox.sh refuses a second), on
/var/tmp/pad-s3/slot<N>; s3launch.sh removes the slot's padled before a run,
so the newest padled in a box that is up is the live run's.

    PAD_MAC_ENGINE   "container" for Apple's engine; else docker if it is on
                     PATH, else container
    PAD_BOX3_NAME    the Spike 3 box's name (padbox.sh's NAME3, pad-spike3)
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import padcontroller as pc
import padlaunch

BOX3 = "pad-spike3"
S3_SLOTS = "/var/tmp/pad-s3"
BOX_RIG = "/pad/app/tools/spike2_emu"      # padbox.sh mounts the app's tools here


# Visual Pinball starts the helper with the system PATH, which lacks the
# folders Homebrew and Docker Desktop put `container` and `docker` in.
_ENGINE_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
_path = os.environ.get("PATH", "").split(os.pathsep)
os.environ["PATH"] = os.pathsep.join(_path + [d for d in _ENGINE_DIRS if d not in _path])


def engine():
    """The container engine's command: Apple's `container` or docker."""
    want = os.environ.get("PAD_MAC_ENGINE", "")
    if want == "container":
        return "container"
    if want in ("docker", "colima", "podman"):
        return "podman" if want == "podman" else "docker"
    if shutil.which("docker"):
        return "docker"
    return "container"


def box_name():
    return os.environ.get("PAD_BOX3_NAME") or BOX3


class BoxRig(pc.Rig):
    """Where a Spike 3 run in the Mac's box is, and how to reach into it."""

    boxed = True
    share = False

    def __init__(self, title=None, record=None, emu="spike3", eng=None, box=None,
                 runner=None):
        self.emu = emu or "spike3"
        self.engine = eng or engine()
        self.box = box or box_name()
        # the gates that ask "is there somewhere to run a command" read it
        self.distro = self.box
        self.title = title
        slot = (record or {}).get("slot") if record else None
        if slot is None:
            slot = self.live_slot(runner=runner)
        self.slot = slot or 0
        self.root = "%s/slot%d" % (S3_SLOTS, self.slot) if slot else None
        # never a path on the Mac: read_block() on it finds nothing, and the
        # controller goes through the box for everything (as PAD-1437 does)
        self.dump = "%s:%s/dump" % (self.box, self.root or S3_SLOTS)
        self.how = ("%s box %s, slot %s" % (self.engine, self.box, self.slot) if slot
                    else "%s box %s: no Spike 3 game is running in it" % (self.engine, self.box))

    # -- how to reach in
    def exec_head(self):
        return [self.engine, "exec", "-i", "-u", "0", self.box]

    def rig_file(self, name):
        return "%s/%s" % (BOX_RIG, name)

    def local_dir(self):
        import tempfile
        return os.path.join(tempfile.gettempdir(), "pad-vpx-fetched",
                            "%s-slot%s" % (self.box, self.slot or 0))

    def live_slot(self, runner=None):
        """The slot of the run up in the box (the newest padled), or None:
        no box, or no game in it."""
        r = self._wsl(["sh", "-c", 'ls -t %s/slot*/dump/padled 2>/dev/null | head -n 1' % S3_SLOTS],
                      timeout=10, runner=runner)
        if r is None or r.returncode != 0:
            return None
        out = (r.stdout or b"").decode("ascii", "replace").strip()
        tail = out[len(S3_SLOTS) + len("/slot"):].split("/", 1)[0] if out.startswith(S3_SLOTS + "/slot") else ""
        return int(tail) if tail.isdigit() else None

    def box_up(self, runner=None):
        """Is the box running at all (it answers a command)?"""
        r = self._wsl(["true"], timeout=10, runner=runner)
        return r is not None and r.returncode == 0


REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))


def _core():
    """The Emulate tab's own Spike 3 commands (pinball_decryptor's
    emulate_core): the box, the key file and the sound, started as the tab
    starts them, so the two never drift."""
    if REPO not in sys.path:
        sys.path.insert(0, REPO)
    from pinball_decryptor.webui import emulate_core
    return emulate_core


def card_for(title):
    """The card a table starts its game from: the one recorded for the title
    (`padvpx card`, the library), else the Emulate tab's card when it is
    this game's. None when neither is."""
    card = padlaunch.card_for(title, "spike3")
    if card:
        return card
    try:
        with open(_settings_file(), encoding="utf-8") as f:
            card = json.load(f).get("emulate_card") or ""
    except Exception as exc:                                # noqa: BLE001
        pc.log("the Emulate tab's card could not be read: %s" % exc)
        return None
    game = (padlaunch.game_for(title) or title or "").lower()
    if card and game and os.path.isfile(card) and os.path.basename(card).lower().startswith(game + "-"):
        return card
    return None


def _playing(cmd):
    """A run a table starts is for playing: shown and with sound, whatever
    the environment that started Visual Pinball says about hidden runs."""
    if not cmd or os.path.basename(cmd[0]) != "env":
        return cmd
    keep = [a for a in cmd[1:] if not a.startswith(("PAD_HIDDEN=", "PAD_VISIBLE=", "PAD_AUDIO="))]
    return [cmd[0], "PAD_HIDDEN=0"] + keep


class BoxLaunch:
    """A Spike 3 game in the Mac's box for a table: started here (`own`), or
    one already starting there (the Emulate tab's), which is waited for and
    left alone at Stop."""

    boxed = True
    SLOT = 1          # the box holds one Spike 3 game, on the Emulate tab's first slot
    MINUTES = 240     # the Emulate tab's S3_MINUTES

    def __init__(self, title, card=None, rig=None, own=True):
        self.title, self.card, self.rig, self.own = title, card, rig, own
        self.slot = self.SLOT
        self.proc = None
        self.logfile = os.path.join(tempfile.gettempdir(), "padvpx-box.log")
        self.log_from = 0
        self.screen_shown = False

    def start(self):
        ec = _core()
        keyfile = ec.spike3_keyfile(self.card)
        ctl = os.path.join(os.path.dirname(_settings_file()), "audio_ctl.json")
        cmd = _playing(ec.spike3_launch_cmd(self.card, self.slot, self.MINUTES, audio=True,
                                            keyfile=keyfile,
                                            audio_ctl=ctl if os.path.isfile(ctl) else None,
                                            # Guided Setup comes up at every boot (no factory
                                            # identity): walked to Save & Exit, as the Windows
                                            # table launch does (PAD-1560), since the table has
                                            # no way to the service buttons
                                            walk_setup=True))
        try:
            self.log_from = os.path.getsize(self.logfile)
        except OSError:
            self.log_from = 0
        out = open(self.logfile, "ab")
        out.write(("\n=== %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(cmd))).encode())
        out.flush()
        self.log_from = out.tell()
        # its own session: the run outlives a table that is closed without Stop
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        out.close()
        pc.log("started the Spike 3 box for %s from %s (log %s)" % (self.title, self.card, self.logfile))
        notify("Starting %s. The game takes a minute or two to boot." % self.title)
        return self.slot

    def alive(self):
        if self.own:
            return self.proc is not None and self.proc.poll() is None
        return self.rig is not None and self.rig.box_up()

    def show_screen(self):
        """Screen Sharing on the game's picture, once. By default only the
        LCD (lcdscreen.py on localhost:5903); `padvpx screen desktop` shows
        the box's whole desktop instead, as the Emulate tab opens it."""
        if self.screen_shown:
            return
        self.screen_shown = True
        try:
            url = lcd_screen_url(box_name()) if padlaunch.screen() == "lcd" else None
            url = url or _core().box_screen_url(box_name(), "vnc://:pinball@localhost:5902")
            subprocess.Popen(["open", url], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:                            # noqa: BLE001
            pc.log("Screen Sharing not opened: %s" % exc)

    def stop(self):
        """What this started, it stops; a game started elsewhere is left."""
        if not self.own or self.proc is None:
            return
        try:
            subprocess.run(_core().spike3_stop_cmd(self.slot), stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        except Exception as exc:                            # noqa: BLE001
            pc.log("the box's stop failed: %s" % exc)
        for _ in range(30):
            if self.proc.poll() is not None:
                break
            time.sleep(0.5)
        else:
            self.proc.terminate()
        pc.log("stopped the Spike 3 box this table started")


LCD_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "docker", "lcdscreen.py")


def lcd_screen_url(box, port=None, wait=5.0):
    """vnc:// for the game's LCD alone, starting lcdscreen.py for *box* if
    nothing answers on its port yet. None if it did not come up."""
    port = port or int(os.environ.get("PAD_LCD_VNC_PORT") or 5903)

    def up():
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            return False

    if not up():
        log = open(os.path.join(tempfile.gettempdir(), "padvpx-lcd.log"), "ab")
        # its own session: it serves the LCD for as long as the box is up
        subprocess.Popen([sys.executable, LCD_SCRIPT, "--box", box, "--port", str(port),
                          "--engine", engine()],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)
        log.close()
        end = time.time() + wait
        while not up():
            if time.time() > end:
                pc.log("the LCD screen did not come up on port %d" % port)
                return None
            time.sleep(0.2)
    return "vnc://:pinball@localhost:%d" % port


def notify(text):
    """A macOS notification, so a table that is starting its game shows it."""
    try:
        subprocess.Popen(["osascript", "-e", 'display notification %s with title "PAD"'
                          % json.dumps(text)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def _settings_file():
    _core()
    from pinball_decryptor.core import config
    return config.SETTINGS_FILE


def no_run_message(rig):
    """What the table says when there is no game to play against."""
    if not rig.box_up():
        return ("PAD's emulator box (%s) is not running. Start the Spike 3 game on PAD's "
                "Emulate tab, wait for its attract mode, then open the table again." % rig.box)
    return ("No Spike 3 game is running in PAD's emulator box. Start it on PAD's Emulate "
            "tab, wait for its attract mode, then open the table again.")


if __name__ == "__main__":
    rig = BoxRig()
    print("rig: %s" % rig.how)
    print("exec: %s" % " ".join(rig.exec_head()))
    if rig.root:
        print("padled mark in the box: %s" % pc.block_in_wsl(rig))
        print("link: %s" % " ".join(rig.helper_cmd("padlink.py")))
    else:
        print(no_run_message(rig))
    raise SystemExit(0 if rig.root else 1)
