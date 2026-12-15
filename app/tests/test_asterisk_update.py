"""Signaturprüfung für Asterisk-Downloads (install/asterisk-lib.sh) und Update-Skript."""
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "install" / "asterisk-lib.sh"
KEY = REPO / "install" / "keys" / "asterisk-release-key.asc"
PINNED = "F2FC93DB7587BD1FB49E045A5D984BE337191CE7"

needs_gpg = pytest.mark.skipif(not (shutil.which("gpg") and shutil.which("gpgv")), reason="gpg/gpgv fehlt")


def _gpg(home, *args, **kw):
    return subprocess.run(["gpg", "--homedir", str(home), "--batch", "--yes", *args],
                          check=True, capture_output=True, **kw)


def _new_key(home: Path, name: str) -> str:
    home.mkdir(mode=0o700)
    _gpg(home, "--passphrase", "", "--quick-gen-key", f"{name} <{name}@example.test>", "ed25519", "sign", "never")
    out = _gpg(home, "--with-colons", "--list-keys").stdout.decode()
    return next(line.split(":")[9] for line in out.splitlines() if line.startswith("fpr"))


@pytest.fixture
def signed(tmp_path):
    """Test-Tarball, signiert mit einem eigenen Testschlüssel; liefert Pfade + Umgebung."""
    home = tmp_path / "gnupg"
    fpr = _new_key(home, "release")
    tar = tmp_path / "asterisk-22.99.0.tar.gz"
    tar.write_bytes(b"inhalt")
    _gpg(home, "--armor", "--detach-sign", "-o", str(tar) + ".asc", str(tar))
    (tmp_path / "asterisk-22.99.0.sha256").write_text(hashlib.sha256(b"inhalt").hexdigest() + "  " + tar.name + "\n")
    keyfile = tmp_path / "key.asc"
    keyfile.write_bytes(_gpg(home, "--armor", "--export", fpr).stdout)
    env = {**os.environ, "ASTERISK_KEY_FILE": str(keyfile), "ASTERISK_KEY_FPR": fpr, "GNUPGHOME": str(home)}
    return tar, env, tmp_path


def _verify(tar: Path, env: dict, sig: Path | None = None, sums: Path | None = None):
    sig = sig or Path(str(tar) + ".asc")
    sums = sums or tar.with_name(tar.name.replace(".tar.gz", ".sha256"))
    return subprocess.run(["bash", "-c", f'. "{LIB}"; ast_verify "$1" "$2" "$3"', "x", str(tar), str(sig), str(sums)],
                          env=env, capture_output=True, text=True)


def test_shipped_key_is_pinned_asterisk_team_key(tmp_path):
    if not shutil.which("gpg"):
        pytest.skip("gpg fehlt")
    out = subprocess.run(["gpg", "--homedir", str(tmp_path), "--with-colons", "--show-keys", str(KEY)],
                         capture_output=True, text=True, check=True).stdout
    fprs = [line.split(":")[9] for line in out.splitlines() if line.startswith("fpr")]
    assert fprs[0] == PINNED
    assert "asteriskteam@digium.com" in out
    assert PINNED in LIB.read_text()


@needs_gpg
def test_valid_signature_and_checksum_pass(signed):
    tar, env, _ = signed
    r = _verify(tar, env)
    assert r.returncode == 0, r.stderr
    assert "in Ordnung" in r.stdout


@needs_gpg
def test_modified_tarball_fails(signed):
    tar, env, _ = signed
    tar.write_bytes(b"manipuliert")
    r = _verify(tar, env)
    assert r.returncode == 1 and "Signatur" in r.stderr


@needs_gpg
def test_signature_from_other_key_fails(signed):
    """Gültige Signatur, aber von einem fremden Schlüssel: muss abgelehnt werden."""
    tar, env, tmp = signed
    other = tmp / "other"
    _new_key(other, "fremd")
    _gpg(other, "--armor", "--detach-sign", "-o", str(tmp / "fremd.asc"), str(tar))
    r = _verify(tar, env, sig=tmp / "fremd.asc")
    assert r.returncode == 1 and "nicht vom" in r.stderr


@needs_gpg
def test_wrong_pinned_fingerprint_fails(signed):
    tar, env, _ = signed
    r = _verify(tar, {**env, "ASTERISK_KEY_FPR": PINNED})
    assert r.returncode == 1


@needs_gpg
def test_wrong_checksum_fails(signed):
    tar, env, tmp = signed
    bad = tmp / "bad.sha256"
    bad.write_text("0" * 64 + "  x\n")
    r = _verify(tar, env, sums=bad)
    assert r.returncode == 1 and "SHA-256" in r.stderr


@pytest.mark.parametrize("args", [[], ["23.1.0"], ["22.13"], ["22.13.0-rc1"], ["22.13.0", "--egal"]])
def test_update_script_rejects_bad_arguments(args):
    if os.geteuid() != 0:
        pytest.skip("Skript prüft zuerst auf root")
    r = subprocess.run(["bash", str(REPO / "install" / "update-asterisk.sh"), *args], capture_output=True, text=True)
    assert r.returncode == 2


def test_scripts_parse():
    for name in ("asterisk-lib.sh", "install-asterisk.sh", "update-asterisk.sh"):
        subprocess.run(["bash", "-n", str(REPO / "install" / name)], check=True)
