"""Apple's own `container` as the Mac engine for the Stern rig.

emulate_core.mac_engine() picks it on Apple silicon + macOS 26+ when it is
installed; padbox.sh then runs every docker command through docker/acbox.sh.
"""
import os
import subprocess
import sys

import pytest

from pinball_decryptor.webui import emulate_core

RIG = os.path.join(os.path.dirname(__file__), "..", "tools", "spike2_emu")
ACBOX = os.path.join(RIG, "docker", "acbox.sh")
PADBOX = os.path.join(RIG, "docker", "padbox.sh")


@pytest.fixture
def apple_mac(monkeypatch, tmp_path):
    monkeypatch.delenv("PAD_MAC_ENGINE", raising=False)
    tool = tmp_path / "container"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PAD_CONTAINER", str(tool))
    monkeypatch.setattr(emulate_core.sys, "platform", "darwin")
    monkeypatch.setattr(emulate_core.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(emulate_core.platform, "mac_ver",
                        lambda: ("26.5.2", ("", "", ""), "arm64"))
    return tool


def test_apple_silicon_on_26_with_the_tool_uses_it(apple_mac):
    assert emulate_core.mac_engine() == "container"
    label, kind, path = emulate_core.docker_engine()
    assert (label, kind, path) == (emulate_core.APPLE_CONTAINER_LABEL, "cli",
                                   str(apple_mac))


def test_docker_can_be_kept(apple_mac, monkeypatch):
    monkeypatch.setenv("PAD_MAC_ENGINE", "docker")
    assert emulate_core.mac_engine() == "docker"


@pytest.mark.parametrize("machine,ver", [("x86_64", "26.1"),
                                         ("arm64", "15.6"),
                                         ("arm64", "")])
def test_a_mac_that_cannot_run_it_keeps_docker(apple_mac, monkeypatch,
                                               machine, ver):
    monkeypatch.setattr(emulate_core.platform, "machine", lambda: machine)
    monkeypatch.setattr(emulate_core.platform, "mac_ver",
                        lambda: (ver, ("", "", ""), machine))
    assert emulate_core.mac_engine() == "docker"


def test_not_installed_keeps_docker(apple_mac, monkeypatch, tmp_path):
    monkeypatch.setenv("PAD_CONTAINER", str(tmp_path / "nowhere"))
    assert emulate_core.mac_engine() == "docker"


def test_state_is_the_system_status(apple_mac):
    assert emulate_core.docker_state() == "ok"
    apple_mac.write_text("#!/bin/sh\nexit 1\n")
    assert emulate_core.docker_state() == "stopped"


def test_rig_cmd_tells_padbox_the_engine(apple_mac):
    cmd = emulate_core.rig_cmd("status.sh", env=["PAD_X=1"])
    assert cmd[:3] == ["/usr/bin/env", "PAD_MAC_ENGINE=container", "PAD_X=1"]
    assert cmd[-2:] == [os.path.join(emulate_core.rig_dir(), "docker",
                                     "padbox.sh"), "status.sh"]


# ---- acbox.sh, against a container that records what it was asked ----

INSPECT = """[{"variants":[
 {"config":{"architecture":"amd64","config":{"Entrypoint":["/wrong"],"User":"x"}}},
 {"config":{"architecture":"arm64","config":{
   "Entrypoint":["/bin/bash","/pad/entrypoint.sh"],
   "Cmd":["watch.sh","30"],"User":"pad"}}}]}]"""


@pytest.fixture
def fake_container(tmp_path):
    if sys.platform != "darwin":
        pytest.skip("acbox.sh reads the image with macOS's plutil")
    log = tmp_path / "calls"
    tool = tmp_path / "container"
    (tmp_path / "inspect.json").write_text(INSPECT)
    tool.write_text(
        "#!/bin/bash\n"
        'printf "%s\\x1e\\n" "$*" >> "' + str(log) + '"\n'
        'case "$1 ${2:-}" in\n'
        '  "image inspect") cat "' + str(tmp_path / "inspect.json") + '" ;;\n'
        '  "image list") printf "NAME TAG DIGEST\\npad-spike2-emu c1 a\\n'
        'pad-spike2-emu c2 b\\nother c1 c\\n" ;;\n'
        '  "volume list") echo have-vol ;;\n'
        "esac\n")
    tool.chmod(0o755)

    def box(*args):
        out = subprocess.run(["bash", ACBOX] + list(args), capture_output=True,
                             text=True, env=dict(os.environ,
                                                 PAD_CONTAINER=str(tool),
                                                 PAD_BOX_CPUS="3",
                                                 PAD_BOX_MEMORY="4096M"))
        # one call per record: the run's prelude spans lines
        calls = (log.read_text().split("\x1e\n")[:-1] if log.exists()
                 else [])
        log.unlink(missing_ok=True)
        return out, calls
    return box


def test_run_starts_as_root_and_drops_to_the_images_user(fake_container):
    out, calls = fake_container(
        "run", "--rm", "--name", "pad-spike2", "--cap-add", "SYS_ADMIN",
        "--device", "/dev/fuse", "--security-opt", "seccomp=unconfined",
        "-p", "127.0.0.1:5902:5900", "-v", "pad-spike2-home:/pad/home",
        "-e", "PAD_VNC_PORT=5900", "pad-spike2-emu:c1", "watch.sh", "30")
    assert out.returncode == 0, out.stderr
    run = calls[-1]
    assert run.startswith("run --rm --name pad-spike2 --cap-add SYS_ADMIN "
                          "-p 127.0.0.1:5902:5900 -v pad-spike2-home:/pad/home "
                          "-e PAD_VNC_PORT=5900 --cpus 3 --memory 4096M "
                          "--cap-add CAP_SYS_ADMIN -u 0 --entrypoint /bin/bash "
                          "pad-spike2-emu:c1 -c ")
    assert "--device" not in run and "--security-opt" not in run
    # the prelude, then: user, the image's entrypoint (arm64's), the command
    assert run.endswith(" prelude pad /bin/bash /pad/entrypoint.sh watch.sh 30")
    assert "binfmt.sh" in run and "chmod 666 /dev/fuse" in run


def test_run_keeps_a_given_user_entrypoint_and_privilege(fake_container):
    _, calls = fake_container("run", "--rm", "--privileged", "-u", "0",
                              "--entrypoint", "/bin/bash", "img:1",
                              "/pad/rig/slots.sh", "--list")
    run = calls[-1]
    assert "--cap-add ALL" in run and "--privileged" not in run
    assert run.endswith(" prelude 0 /bin/bash /pad/rig/slots.sh --list")


def test_run_with_no_command_uses_the_images(fake_container):
    _, calls = fake_container("run", "-it", "img:1")
    assert calls[-1].startswith("run -it ")
    assert calls[-1].endswith(" prelude pad /bin/bash /pad/entrypoint.sh watch.sh 30")


def test_the_other_commands(fake_container):
    assert fake_container("info")[1] == ["system status"]
    assert fake_container("ps", "--format", "{{.Names}}")[1] == ["list -q"]
    assert fake_container("exec", "-u", "0", "-i", "box", "bash", "x")[1] == \
        ["exec -u 0 -i box bash x"]
    assert fake_container("rmi", "a:b")[1] == ["image delete a:b"]
    assert fake_container("pull", "r/a:b")[1] == ["image pull r/a:b"]
    assert fake_container("tag", "r/a:b", "a:b")[1] == ["image tag r/a:b a:b"]
    assert fake_container("build", "-t", "a:b", "/d")[1] == \
        ["build --progress plain -t a:b /d"]
    assert fake_container("stop", "-t", "5", "box")[1] == ["stop -t 5 box"]
    out, _ = fake_container("images", "pad-spike2-emu", "--format", "x")
    assert out.stdout.split() == ["pad-spike2-emu:c1", "pad-spike2-emu:c2"]


def test_volume_create_is_a_no_op_on_one_that_is_there(fake_container):
    assert fake_container("volume", "create", "have-vol")[1] == ["volume list -q"]
    assert fake_container("volume", "create", "new-vol")[1] == \
        ["volume list -q", "volume create new-vol"]


def test_padbox_uses_acbox_and_skips_what_one_vm_per_box_breaks():
    box = open(PADBOX).read()
    assert 'if [ "${PAD_MAC_ENGINE:-}" = container ]; then' in box
    assert '"$SELF/acbox.sh"' in box
    assert '[ "${PAD_MAC_ENGINE:-}" = container ] && pad_docker_can_share()' in box
    assert '[ "${1:-}" = watch.sh ] && [ "${PAD_MAC_ENGINE:-}" != container ]' in box
    # the shim comes before the first docker command
    assert box.index('"$SELF/acbox.sh"') < box.index("docker info >/dev/null")
