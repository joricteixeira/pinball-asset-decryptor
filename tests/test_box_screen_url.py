"""Screen Sharing reaches a Stern box on Apple's `container` at the box's own
address: the box gets a new one at every start, and its published 127.0.0.1
port stops passing data after a while."""
import json
import subprocess

from pinball_decryptor.webui import emulate_core as ec

FALLBACK = "vnc://:pinball@localhost:5902"


def _inspect(addresses):
    def run(argv, **kw):
        box = argv[-1]
        if box not in addresses:
            return subprocess.CompletedProcess(argv, 1, b"[]")
        doc = [{"status": {"networks": [{"ipv4Address": addresses[box] + "/24"}]}}]
        return subprocess.CompletedProcess(argv, 0, json.dumps(doc).encode())
    return run


def _engine(monkeypatch, engine, addresses):
    monkeypatch.setattr(ec, "mac_engine", lambda: engine)
    monkeypatch.setattr(ec, "container_tool", lambda: "/opt/homebrew/bin/container")
    monkeypatch.setattr(ec.subprocess, "run", _inspect(addresses))


def test_container_box_is_reached_at_its_own_address(monkeypatch):
    _engine(monkeypatch, "container", {"pad-spike3": "192.168.64.29"})
    assert ec.box_screen_url("pad-spike3", FALLBACK) == "vnc://:pinball@192.168.64.29:5900"


def test_the_first_box_that_is_up_wins(monkeypatch):
    _engine(monkeypatch, "container", {"pad-spike3": "192.168.64.31"})
    assert ec.box_screen_url(["pad-spike2", "pad-spike3"], FALLBACK) == "vnc://:pinball@192.168.64.31:5900"


def test_no_box_up_keeps_the_published_port(monkeypatch):
    _engine(monkeypatch, "container", {})
    assert ec.box_screen_url("pad-spike3", FALLBACK) == FALLBACK


def test_docker_keeps_the_published_port(monkeypatch):
    _engine(monkeypatch, "docker", {"pad-spike3": "192.168.64.29"})
    assert ec.box_screen_url("pad-spike3", FALLBACK) == FALLBACK
