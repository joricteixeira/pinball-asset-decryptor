"""A map's "lamp_fades" and "rgb_raw": the VPX bridge ramps a lamp by the
game's own fade times (the padled fade ring, read by coilmap as the
playfield window reads it) and sends an RGB insert's colour unscaled, so a
colour cycle blends on the table as on the machine."""
import json
import pathlib
import struct
import sys
import threading

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "spike2_emu" / "vpx"))
sys.path.insert(0, str(ROOT / "tools" / "spike2_emu"))

import coilmap  # noqa: E402

NODE, R, G, B = 8, 48, 49, 50
LAMP = 1000 + NODE * 100 + R


def block():
    d = bytearray(coilmap.FADE_ENT_OFF + coilmap.FADE_RING * coilmap.FADE_STRIDE + 64)
    struct.pack_into("<II", d, 0, coilmap.PADLED_MAGIC, 6)
    return d


def fade(d, idx, frm, to, units):
    head = struct.unpack_from("<I", d, coilmap.FADE_HEAD_OFF)[0]
    off = coilmap.FADE_ENT_OFF + (head % coilmap.FADE_RING) * coilmap.FADE_STRIDE
    rise, fall = (units, 0) if to >= frm else (0, units)
    struct.pack_into("<I8B", d, off, 0, NODE, idx, idx, frm, to, rise, fall, 0)
    struct.pack_into("<I", d, coilmap.FADE_HEAD_OFF, head + 1)
    d[20 + NODE * 96 + idx] = to


def test_the_ring_ramps_a_level_and_then_lets_go():
    d, env = block(), {}
    _, seen = coilmap.take_fades(bytes(d), 0.0, env, None, 12)    # first look: no backlog
    fade(d, R, 0, 200, 25)                                         # 300 ms up
    new, seen = coilmap.take_fades(bytes(d), 10.0, env, seen, 12)
    assert new == 1
    e = env[(NODE, R)]
    assert coilmap.fade_level(e, 10.0) == 0
    assert coilmap.fade_level(e, 10.15) == pytest.approx(100)
    assert coilmap.fade_level(e, 10.31) is None


def test_the_first_look_skips_the_backlog():
    d, env = block(), {}
    fade(d, R, 0, 200, 25)
    assert coilmap.take_fades(bytes(d), 0.0, env, None, 12)[0] == 0 and not env


@pytest.fixture
def bridge(tmp_path):
    pc = pytest.importorskip("padcontroller")

    def make(**flags):
        mapping = tmp_path / "m.vpxmap.json"
        mapping.write_text(json.dumps(dict(flags, platform="spike3", lamps={
            "Training 1": {"leds": [[NODE, R], [NODE, G], [NODE, B]], "rgb": True}})))
        vm = pc.VpxMap(None)
        vm.load(str(mapping))
        b = pc.Bridge.__new__(pc.Bridge)
        b.map, b.lamp_state, b.lamp_pending, b.lock = vm, {}, set(), threading.Lock()
        b._fade_env, b._fade_seen = {}, None
        return pc, b
    return make


def test_rgb_raw_keeps_a_dim_colour_dim(bridge):
    d = block()
    d[20 + NODE * 96 + G] = 100                                    # the game's dark green
    pc, b = bridge(rgb_raw=True)
    b._poll_lamps(bytes(d))
    assert b.lamp_state[LAMP] == 100 << 8
    pc, b = bridge()                                               # off: scaled, as before
    b._poll_lamps(bytes(d))
    assert b.lamp_state[LAMP] == 255 << 8


def test_rgb_raw_never_sends_1(bridge):
    d = block()
    d[20 + NODE * 96 + R] = 1
    _, b = bridge(rgb_raw=True)
    b._poll_lamps(bytes(d))
    assert b.lamp_state[LAMP] == 2


def test_a_colour_change_blends_over_the_games_fade(bridge, monkeypatch):
    clock = [100.0]
    pc, b = bridge(lamp_fades=True, rgb_raw=True)
    monkeypatch.setattr(pc.time, "monotonic", lambda: clock[0])
    d = block()
    d[20 + NODE * 96 + R] = 255                                    # red
    b._poll_lamps(bytes(d))                                        # first look
    fade(d, R, 255, 0, 25)                                         # red out, green in, 300 ms
    fade(d, G, 0, 255, 25)
    b._poll_lamps(bytes(d))
    assert b.lamp_state[LAMP] == 255                               # still red at the start
    clock[0] += 0.15
    b._poll_lamps(bytes(d))
    v = b.lamp_state[LAMP]
    assert 100 < (v & 255) < 160 and 100 < (v >> 8 & 255) < 160    # halfway
    clock[0] += 0.2
    b._poll_lamps(bytes(d))
    assert b.lamp_state[LAMP] == 255 << 8 and not b._fade_env      # green, and done


def test_without_lamp_fades_the_colour_steps(bridge):
    _, b = bridge(rgb_raw=True)
    d = block()
    fade(d, G, 0, 255, 25)
    b._poll_lamps(bytes(d))
    b._poll_lamps(bytes(d))
    assert b.lamp_state[LAMP] == 255 << 8


def test_a_fade_that_interrupts_one_starts_where_the_lamp_is():
    d, env = block(), {}
    _, seen = coilmap.take_fades(bytes(d), 0.0, env, None, 12)
    fade(d, R, 0, 240, 25)                                         # up over 300 ms
    _, seen = coilmap.take_fades(bytes(d), 1.0, env, seen, 12)
    fade(d, R, 240, 0, 25)                                         # down, a third of the way up
    coilmap.take_fades(bytes(d), 1.1, env, seen, 12)
    assert coilmap.fade_level(env[(NODE, R)], 1.1) == pytest.approx(80, abs=1)
