"""Visual Pinball Standalone on a Mac playing a Spike 3 run in PAD's emulator
box: the box rig (macbox.BoxRig), the daemon the plugin talks to (padvpxd),
and the whole Python side run for real against a padlink.py on this machine."""
import os
import socket
import struct
import subprocess
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RIG = os.path.join(ROOT, "tools", "spike2_emu")
VPX = os.path.join(RIG, "vpx")
for p in (RIG, VPX):
    if p not in sys.path:
        sys.path.insert(0, p)

pc = pytest.importorskip("padcontroller")
import coilmap  # noqa: E402
import macbox  # noqa: E402
import padsw  # noqa: E402
import padvpxd  # noqa: E402


class _Done:
    def __init__(self, rc=0, out=b""):
        self.returncode, self.stdout = rc, out


def _runner(answers):
    """subprocess.run that records the command and answers from `answers`."""
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        for word, ans in answers:
            if word in " ".join(cmd):
                return ans
        return _Done(1)
    run.seen = seen
    return run


# ---------------------------------------------------------------- the box rig

def test_the_box_rig_reaches_in_with_the_engines_exec(monkeypatch):
    monkeypatch.setenv("PAD_MAC_ENGINE", "container")
    run = _runner([("padled", _Done(0, b"/var/tmp/pad-s3/slot3/dump/padled\n"))])
    rig = macbox.BoxRig("walking_dead_remastered_le", runner=run)
    assert rig.exec_head() == ["container", "exec", "-i", "-u", "0", "pad-spike3"]
    assert run.seen[0][:6] == rig.exec_head()
    assert (rig.slot, rig.root) == (3, "/var/tmp/pad-s3/slot3")
    assert rig.boxed and not rig.share
    cmd = rig.helper_cmd("padlink.py", "PAD_LINK_READ=9")
    assert cmd[:7] == rig.exec_head() + ["env"]
    assert "PAD_ROOT=/var/tmp/pad-s3/slot3" in cmd and "PAD_SLOT=3" in cmd
    assert cmd[-2:] == ["python3", "/pad/app/tools/spike2_emu/padlink.py"]
    assert cmd.index("PAD_LINK_READ=9") < cmd.index("python3")
    # never a path on the Mac: the controller reads nothing over a share
    assert pc.read_block(rig.led_path(), 4) is None


def test_docker_is_taken_when_no_engine_is_named(monkeypatch):
    monkeypatch.delenv("PAD_MAC_ENGINE", raising=False)
    monkeypatch.setattr(macbox.shutil, "which", lambda n: "/usr/bin/docker" if n == "docker" else None)
    assert macbox.engine() == "docker"
    monkeypatch.setattr(macbox.shutil, "which", lambda n: None)
    assert macbox.engine() == "container"
    monkeypatch.setenv("PAD_BOX3_NAME", "other-box")
    rig = macbox.BoxRig(runner=_runner([]))
    assert rig.exec_head()[-1] == "other-box"


def test_no_game_in_the_box_says_what_to_do(monkeypatch):
    run = _runner([("true", _Done(0))])            # the box answers, no padled in it
    rig = macbox.BoxRig(runner=run)
    assert rig.root is None and rig.slot == 0
    monkeypatch.setattr(rig, "box_up", lambda runner=None: True)
    assert "No Spike 3 game is running" in macbox.no_run_message(rig)
    monkeypatch.setattr(rig, "box_up", lambda runner=None: False)
    assert "is not running" in macbox.no_run_message(rig)


def test_the_padled_mark_is_read_inside_the_box(monkeypatch):
    run = _runner([("ls -t", _Done(0, b"/var/tmp/pad-s3/slot1/dump/padled\n")),
                   ("od", _Done(0, b" 50 4c 45 44\n"))])
    rig = macbox.BoxRig(runner=run)
    assert pc.block_in_wsl(rig, runner=run) is True
    assert run.seen[-1][:6] == rig.exec_head() and run.seen[-1][6] == "od"


def test_the_windows_rig_commands_are_unchanged():
    rig = pc.Rig.__new__(pc.Rig)
    rig.distro, rig.root, rig.slot = "PAD-Runtime", "/home/u/spike2root", 0
    head = rig.exec_head()
    assert head == ["wsl.exe", "-d", "PAD-Runtime", "-e"]
    cmd = rig.helper_cmd("padlink.py", "PAD_LINK_READ=5")
    assert cmd[:5] == head + ["env"] and cmd[-2] == "python3" and cmd[-1].endswith("/padlink.py")


def test_a_spike2_title_on_a_mac_is_refused_plainly(monkeypatch):
    monkeypatch.setattr(pc.sys, "platform", "darwin")
    b = pc.Bridge()
    b.map = pc.VpxMap(None)                          # no map: a Spike 2 title
    with pytest.raises(RuntimeError, match="Spike 3 tables only"):
        b._new_rig()


# ---------------------------------------------------------------- the wire

def test_values_go_both_ways():
    for v in (None, True, False, 0, -7, 1036, 2.5, "", "a\tb\nc\\d"):
        assert padvpxd.decode(padvpxd.encode(v)) == v
    assert padvpxd.encode([[1001, 1], [1002, 0]]) == "a2,2:1001,1,1002,0"
    assert padvpxd.encode([[40, True]]) == "a1,2:40,1"
    assert padvpxd.encode([]) == "n"


class _Ctl:
    def __init__(self):
        self.calls = []
        self.bridge = type("B", (), {"running": False})()

    def _put(self, key, args):
        self.calls.append(("put", key, args))

    def _get(self, key, args):
        self.calls.append(("get", key, args))
        if key == "boom":
            raise RuntimeError("no run")
        return {"changedlamps": [[1001, 1]], "version": "03060000"}.get(key, 0)


def test_a_session_hands_each_call_to_the_controller():
    ctl = _Ctl()
    s = padvpxd.Session(ctl)
    assert s.call("P\tSwitch\ti1036\tb1\n") == "n"
    assert s.call("G\tChangedLamps") == "a1,2:1001,1"
    assert s.call("G\tVersion") == "s03060000"
    assert s.call("G\tboom").startswith("!PAD.Controller: no run")
    assert ctl.calls[0] == ("put", "switch", [1036, True])
    # DOF and B2S.Server are Windows programs: answered here on a Mac
    if sys.platform != "win32":
        assert s.call("G\tPadDOFInit\tsx\tsy") == "b0"
        assert ("get", "paddofinit", ["x", "y"]) not in ctl.calls


# ---------------------------------------------------------------- for real

def _fake_run(tmp_path):
    """A slot as s3leds.py and s3keys.py leave it: padled with its mark and
    one LED lit, padsw with its mark."""
    slot = tmp_path / "slot1"
    (slot / "dump").mkdir(parents=True)
    led = bytearray(pc.READ_N)
    struct.pack_into("<I", led, 0, coilmap.PADLED_MAGIC)
    struct.pack_into("<I", led, 4, 8)
    led[20 + 3] = 255                                  # node 0 LED 3 lit
    (slot / "dump" / "padled").write_bytes(bytes(led))
    sw = bytearray(4096)
    struct.pack_into("<I", sw, padsw.OFF_MAGIC, padsw.MAGIC)
    (slot / "dump" / "padsw").write_bytes(bytes(sw))
    return slot


class _HereRig(macbox.BoxRig):
    """The box rig with the "box" being this machine."""

    def __init__(self, root):
        self.emu, self.engine, self.box, self.distro = "spike3", "here", "here", "here"
        self.slot, self.root, self.title = 1, str(root), None
        self.dump = "here:%s/dump" % root
        self.how = "this machine"

    def exec_head(self):
        return []

    def rig_file(self, name):
        return os.path.join(RIG, name)


def test_a_table_plays_through_padvpxd_and_padlink(tmp_path, monkeypatch):
    slot = _fake_run(tmp_path)
    monkeypatch.setattr(pc, "LOG", str(tmp_path / "padcontroller.log"))
    monkeypatch.setattr(pc.sys, "platform", "darwin")
    monkeypatch.setattr(pc.Bridge, "_new_rig", lambda self: _HereRig(slot))
    monkeypatch.setattr(pc.Bridge, "_read_tables", lambda self, data: None)
    import tempfile
    path = os.path.join(tempfile.mkdtemp(prefix="pv", dir="/tmp"), "d.sock")    # AF_UNIX: 104 bytes
    srv = padvpxd.listen(path)
    t = threading.Thread(target=lambda: padvpxd.serve_conn(srv.accept()[0]), daemon=True)
    t.start()
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.connect(path)
    f = c.makefile("rwb", buffering=0)

    def call(*parts):
        f.write(("\t".join(parts) + "\n").encode())
        return f.readline().decode().rstrip("\n")

    try:
        assert call("P", "GameName", "s") == "n"
        assert call("G", "Run") == "n", open(pc.LOG).read()[-2000:]
        assert call("G", "Running") == "b1"
        lamps = ""
        end = time.monotonic() + 10
        while time.monotonic() < end and str(pc.lamp_number(0, 3)) not in lamps:
            got = call("G", "ChangedLamps")
            lamps += got if got.startswith("a") else ""
            time.sleep(0.05)
        assert "%d,1" % pc.lamp_number(0, 3) in lamps
        # a switch the table closes reaches the run's padsw through padlink
        assert call("P", "Switch", "i1062", "b1") == "n"
        end = time.monotonic() + 10
        held = 0
        while time.monotonic() < end and not held:
            held = (slot / "dump" / "padsw").read_bytes()[padsw.OFF_SCR_HELD + 62]
            time.sleep(0.05)
        assert held == 1
        assert call("G", "Stop") == "n"
    finally:
        f.close()
        c.close()
        t.join(10)
        srv.close()
    # the table gone: every switch let go
    assert (slot / "dump" / "padsw").read_bytes()[padsw.OFF_SCR_HELD + 62] == 0


# ---------------------------------------------------------------- the plugin

STANDALONE = os.path.join(VPX, "standalone")


def _plugin_headers():
    build = os.path.join(STANDALONE, "build")
    try:
        names = sorted(n for n in os.listdir(build) if n.startswith("vpinball-"))
    except OSError:
        return None
    for n in names:
        if os.path.exists(os.path.join(build, n, "plugins", "ScriptablePlugin.h")):
            return os.path.join(build, n)
    return None


@pytest.mark.skipif(sys.platform == "win32", reason="Visual Pinball Standalone's plugin is for macOS and Linux")
def test_the_plugin_plays_the_table_through_padvpxd(tmp_path, monkeypatch):
    """The plugin loaded as Visual Pinball loads it (plugin_harness.cpp),
    PAD.Controller's members called on it, all the way to the run's blocks."""
    import shutil as _sh
    inc = _plugin_headers()
    cxx = _sh.which("c++") or _sh.which("clang++") or _sh.which("g++")
    if not inc or not cxx:
        pytest.skip("needs a C++ compiler and the plugin headers (standalone/build_plugin.sh fetches them)")
    ext = "dylib" if sys.platform == "darwin" else "so"
    lib, harness = str(tmp_path / ("plugin-pad." + ext)), str(tmp_path / "harness")
    shared = ["-dynamiclib"] if sys.platform == "darwin" else ["-shared", "-fPIC"]
    subprocess.run([cxx, "-std=c++20", "-O1", "-fvisibility=hidden", *shared, "-I", inc,
                    os.path.join(STANDALONE, "padplugin.cpp"), "-o", lib], check=True)
    subprocess.run([cxx, "-std=c++20", "-O1", "-I", inc, os.path.join(STANDALONE, "plugin_harness.cpp"),
                    "-o", harness] + ([] if sys.platform == "darwin" else ["-ldl"]), check=True)

    slot = _fake_run(tmp_path)
    monkeypatch.setattr(pc, "LOG", str(tmp_path / "padcontroller.log"))
    monkeypatch.setattr(pc.sys, "platform", "darwin")
    monkeypatch.setattr(pc.Bridge, "_new_rig", lambda self: _HereRig(slot))
    monkeypatch.setattr(pc.Bridge, "_read_tables", lambda self, data: None)
    import tempfile
    path = os.path.join(tempfile.mkdtemp(prefix="pv", dir="/tmp"), "d.sock")
    srv = padvpxd.listen(path)
    t = threading.Thread(target=lambda: padvpxd.serve_conn(srv.accept()[0]), daemon=True)
    t.start()
    lamp = pc.lamp_number(0, 3)
    try:
        r = subprocess.run([harness, lib, "Version/0", "GameName/1=s", "Run/0", "Running/0",
                            "sleep/300", "ChangedLamps/0", "Switch/2=i1062,b1", "sleep/300",
                            "Switch/1=i1062", "Lamp/1=i%d" % lamp, "Games/1=sx", "Stop/0"],
                           env=dict(os.environ, PAD_VPX_SOCK=path, HOME=str(tmp_path)),
                           capture_output=True, text=True, timeout=60)
    finally:
        t.join(15)
        srv.close()
    out = r.stdout
    assert r.returncode == 0, r.stderr + out
    assert "claimed PAD_Controller" in out
    assert "Version/0: 03060000" in out
    assert "Run/0: ok" in out and "Running/0: 1" in out, out + open(pc.LOG).read()[-1500:]
    lamps = next(ln for ln in out.splitlines() if ln.startswith("ChangedLamps/0: "))
    cells = lamps.split()[-1].split(",")                 # the first read: every lamp, once
    pairs = dict(zip(cells[0::2], cells[1::2]))
    assert pairs[str(lamp)] == "1" and set(pairs.values()) == {"0", "1"}
    assert "Lamp/1: 1" in out
    assert "Games/1: (PAD_Game)" in out
    assert "error" not in out
    sw = (slot / "dump" / "padsw").read_bytes()
    assert sw[padsw.OFF_SCR_HELD + 62] == 0, "released when the table closed"


# ---------------------------------------------------------------- autostart

class _EmptyBox(macbox.BoxRig):
    """The box rig with no game in it; `up`: the box itself answers."""

    def __init__(self, up):
        self.emu, self.engine, self.box, self.distro = "spike3", "container", "pad-spike3", "pad-spike3"
        self.slot, self.root, self.title, self.up = 0, None, None, up
        self.dump, self.how = "pad-spike3:/var/tmp/pad-s3/dump", "the box, no game"

    def box_up(self, runner=None):
        return self.up


def _run_bridge(monkeypatch, tmp_path, up, started):
    monkeypatch.setattr(pc, "LOG", str(tmp_path / "padcontroller.log"))
    monkeypatch.setattr(pc.sys, "platform", "darwin")
    monkeypatch.setattr(pc.Bridge, "_new_rig", lambda self: _EmptyBox(up))
    monkeypatch.setattr(pc.Bridge, "_attach_unshared", lambda self, data, wait_s=None: False)
    monkeypatch.setattr(pc, "read_block", lambda path, n: None)
    monkeypatch.setattr(pc.Bridge, "_poll_loop", lambda self: None)
    monkeypatch.setattr(macbox, "card_for", lambda title: "/cards/pokemon_pro-0_88_0_spike3.raw")
    monkeypatch.setattr(macbox.BoxLaunch, "start", lambda self: started.append(self) or 1)
    b = pc.Bridge()
    b.map = pc.VpxMap(None)
    b.map.platform = "spike3"
    b.title = "pokemon_pro"
    b.run()
    return b


def test_a_table_starts_its_game_when_none_is_running(monkeypatch, tmp_path):
    monkeypatch.delenv("PAD_VPX_AUTOSTART", raising=False)
    monkeypatch.setattr(macbox.padlaunch, "kit_load", lambda: {})
    started = []
    b = _run_bridge(monkeypatch, tmp_path, up=False, started=started)
    assert len(started) == 1 and b.launch.own and b.launch.card.endswith("spike3.raw")


def test_a_game_already_starting_is_waited_for_not_started_again(monkeypatch, tmp_path):
    monkeypatch.delenv("PAD_VPX_AUTOSTART", raising=False)
    started = []
    b = _run_bridge(monkeypatch, tmp_path, up=True, started=started)
    assert not started and b.launch is not None and not b.launch.own
    b.launch.stop()                                   # left alone: nothing to stop


def test_autostart_off_says_to_start_the_game_first(monkeypatch, tmp_path):
    monkeypatch.setenv("PAD_VPX_AUTOSTART", "0")
    with pytest.raises(RuntimeError, match="Emulate tab"):
        _run_bridge(monkeypatch, tmp_path, up=False, started=[])


def test_autostart_reads_the_environment_then_the_kit(monkeypatch):
    import padlaunch
    monkeypatch.delenv("PAD_VPX_AUTOSTART", raising=False)
    monkeypatch.setattr(padlaunch, "kit_load", lambda: {})
    assert padlaunch.autostart() is True                      # on by default
    monkeypatch.setattr(padlaunch, "kit_load", lambda: {"autostart": False})
    assert padlaunch.autostart() is False
    monkeypatch.setenv("PAD_VPX_AUTOSTART", "1")
    assert padlaunch.autostart() is True


def test_a_table_started_run_is_shown_and_heard():
    cmd = ["/usr/bin/env", "PAD_MAC_ENGINE=container", "PAD_HIDDEN=1", "PAD_VISIBLE=0",
           "PAD_AUDIO=0", "bash", "padbox.sh", "s3launch.sh", "card", "1", "240", "--audio"]
    out = macbox._playing(cmd)
    assert out[:2] == ["/usr/bin/env", "PAD_HIDDEN=0"]
    assert not any(a.startswith(("PAD_VISIBLE=", "PAD_AUDIO=")) for a in out)
    assert out[-5:] == cmd[-5:]


def test_the_emulate_tabs_card_is_found_for_its_game_only(monkeypatch, tmp_path):
    card = tmp_path / "pokemon_pro-0_88_0_spike3.Release.64G.sdcard-secure.raw"
    card.write_bytes(b"")
    settings = tmp_path / "settings.json"
    settings.write_text('{"emulate_card": "%s"}' % card)
    monkeypatch.setattr(macbox.padlaunch, "card_for", lambda title, platform: None)
    monkeypatch.setattr(macbox, "_settings_file", lambda: str(settings))
    assert macbox.card_for("pokemon_pro") == str(card)
    assert macbox.card_for("pokemon_le") is None              # another game's card is not taken


def _lcdscreen():
    d = os.path.join(RIG, "docker")
    if d not in sys.path:
        sys.path.insert(0, d)
    import lcdscreen
    return lcdscreen


def test_the_lcd_screen_reaches_in_through_exec_as_the_display_user():
    cmd = _lcdscreen().exec_cmd("container", "pad-spike3")
    assert cmd[:6] == ["container", "exec", "-i", "-u", "0", "pad-spike3"]
    inner = cmd[-1]
    assert '("padglhost"' in inner and '"-clip"' in inner  # the game's window, nothing else
    assert "-threads" in inner and "-once" in inner and "nsenter" in inner  # threaded, one viewer each, shared memory


def test_the_lcd_screen_carries_a_viewers_bytes_both_ways():
    ls = _lcdscreen()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    # a stand-in for the box: greets like VNC, then echoes what it is sent
    box = [sys.executable, "-u", "-c",
           "import os,sys\nos.write(1,b'RFB 003.008\\n')\n"
           "while True:\n d=os.read(0,99)\n if not d: break\n os.write(1,d.upper())"]
    t = threading.Thread(target=lambda: ls.serve_one(srv.accept()[0], box), daemon=True)
    t.start()
    c = socket.create_connection(("127.0.0.1", port), timeout=10)
    assert c.recv(12) == b"RFB 003.008\n"
    c.sendall(b"hello")
    assert c.recv(5) == b"HELLO"
    c.close()
    t.join(10)
    assert not t.is_alive()                                  # a viewer that leaves ends its exec


def test_the_screen_shown_is_the_lcd_unless_asked_for_the_desktop(monkeypatch):
    import padlaunch
    monkeypatch.delenv("PAD_VPX_SCREEN", raising=False)
    monkeypatch.setattr(padlaunch, "kit_load", lambda: {})
    assert padlaunch.screen() == "lcd"
    monkeypatch.setattr(padlaunch, "kit_load", lambda: {"screen": "desktop"})
    assert padlaunch.screen() == "desktop"
    monkeypatch.setenv("PAD_VPX_SCREEN", "lcd")
    assert padlaunch.screen() == "lcd"

    opened = []
    monkeypatch.setattr(macbox.subprocess, "Popen", lambda cmd, **kw: opened.append(cmd))
    monkeypatch.setattr(macbox, "lcd_screen_url", lambda box: "vnc://:pinball@localhost:5903")
    macbox.BoxLaunch("pokemon_pro").show_screen()
    assert opened == [["open", "vnc://:pinball@localhost:5903"]]

    class _Core:
        @staticmethod
        def box_screen_url(box, fallback):
            return "vnc://:pinball@192.168.64.3:5900"
    monkeypatch.setenv("PAD_VPX_SCREEN", "desktop")
    monkeypatch.setattr(macbox, "_core", lambda: _Core)
    opened.clear()
    macbox.BoxLaunch("pokemon_pro").show_screen()
    assert opened == [["open", "vnc://:pinball@192.168.64.3:5900"]]
