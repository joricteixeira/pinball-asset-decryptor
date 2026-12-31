"""s3launch.sh blames the OTP key only when the key is the problem.

A store build that failed for any other reason (the Mac box missing
core/ext4_reader.py, a full disk) used to say "the card could not be
decrypted: unlock it once with YOUR card's OTP key", and the user went on
re-entering a key that was fine.
"""
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCH = os.path.join(ROOT, "tools", "spike3_emu", "s3launch.sh")
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(not (BASH and os.path.isfile(LAUNCH)),
                                reason="bash or the Spike 3 rig not present")


def _why(tmp_path, build_output):
    """build_failed's sentence for a store build that printed *build_output*."""
    with open(LAUNCH, encoding="utf-8") as f:
        src = f.read()
    start = src.index("build_failed() {")
    end = src.index("\n}\n", start) + 3
    log = tmp_path / "build.log"
    log.write_text(build_output, encoding="utf-8")
    script = src[start:end] + '\nbuild_failed "$1"\n'
    out = subprocess.run([BASH, "-c", script, "x", str(log)],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_no_key_says_there_is_no_key(tmp_path):
    why = _why(tmp_path, "s3store: no Spike 3 OTP keyfile for card.raw. Give --key\n")
    assert why.startswith("PAD has no OTP key for this card."), why


def test_a_wrong_key_says_it_does_not_unlock_this_card(tmp_path):
    why = _why(tmp_path, "[s3store] x: key from /pad/s3in/keyfile/padkeys.json\n"
                         "s3store: the key did not open p@1234 (bad keyslot)\n")
    assert "does not unlock this card" in why, why


def test_any_other_failure_names_its_cause_and_not_the_key(tmp_path):
    why = _why(tmp_path,
               "[s3store] x: key from /pad/s3in/keyfile/padkeys.json\n"
               "Traceback (most recent call last):\n"
               "  File \"s3store.py\", line 336, in _app_stern\n"
               "FileNotFoundError: [Errno 2] No such file or directory: "
               "'/pad/app/pinball_decryptor/core/ext4_reader.py'\n\n")
    assert why.startswith("the card could not be copied into the Spike 3 store: "
                          "FileNotFoundError"), why
    assert "OTP" not in why, why
