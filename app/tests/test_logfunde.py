"""Behebungen aus der Log-Auswertung: Favicon, HEAD /login, verständliche Formularfehler,
Asterisk-Grundeinstellungen (Module, Entity ID, users.conf), systemd-Unit und logrotate."""
import subprocess
from pathlib import Path

from .test_auth_ui import anon  # noqa: F401
from .test_web import client  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "install" / "asterisk-lib.sh"


def test_favicon_without_login(anon):  # noqa: F811
    r = anon.get("/favicon.ico", follow_redirects=False)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


def test_head_login(anon):  # noqa: F811
    assert anon.head("/login").status_code == 200


def test_missing_form_field_redirects_back_with_message(client):  # noqa: F811
    r = client.post("/fax", data={"email": "a@example.org"}, follow_redirects=False,
                    headers={"referer": "http://testserver/fax/neu?msg=alt"})
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/fax/neu?msg=") and "alt" not in loc
    assert "Pflichtfelder" in client.get(loc).text


def test_missing_form_field_never_redirects_elsewhere(client):  # noqa: F811
    r = client.post("/fax", data={}, follow_redirects=False, headers={"referer": "http://testserver//boese.example/x"})
    assert r.status_code == 400 and "Pflichtfelder" in r.text


def _bash(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'set -euo pipefail; . "{LIB}"; {script}', "x", *args],
                          capture_output=True, text=True)


SAMPLE_MODULES = "[modules]\nautoload=yes\nnoload => chan_alsa.so\n\n[global]\n"
SAMPLE_ASTERISK = "[directories](!)\nastetcdir => /etc/asterisk\n\n[options]\n;entityid=00:11:22:33:44:55\nrunuser = asterisk\n"


def test_tune_config(tmp_path):
    (tmp_path / "modules.conf").write_text(SAMPLE_MODULES)
    (tmp_path / "asterisk.conf").write_text(SAMPLE_ASTERISK)
    (tmp_path / "users.conf").write_text("[general]\n")
    r = _bash('ast_tune_config "$1" S1 "AA:BB:CC:00:11:22"; echo "changed=$AST_CHANGED"', str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert "changed=1" in r.stdout
    mods = (tmp_path / "modules.conf").read_text()
    # Block steht im Abschnitt [modules], nicht in [global]
    assert mods.index("noload => res_config_pgsql.so") < mods.index("[global]")
    for m in ("cdr_radius", "res_phoneprov", "res_adsi", "app_adsiprog", "res_pjsip_publish_asterisk",
              "chan_console", "app_jack"):
        assert f"noload => {m}.so" in mods
    assert "noload => chan_alsa.so" in mods
    conf = (tmp_path / "asterisk.conf").read_text()
    assert "[options]\nentityid = aa:bb:cc:00:11:22\n" in conf
    assert not (tmp_path / "users.conf").exists()
    assert (tmp_path / "users.conf.vor-homepbx-S1").exists()
    assert (tmp_path / "modules.conf.vor-homepbx-S1").read_text() == SAMPLE_MODULES

    # zweiter Lauf: nichts mehr zu tun, keine doppelten Einträge
    r = _bash('ast_tune_config "$1" S2 "aa:bb:cc:00:11:22"; echo "changed=$AST_CHANGED"', str(tmp_path))
    assert "changed=0" in r.stdout, r.stderr
    assert (tmp_path / "modules.conf").read_text() == mods
    assert (tmp_path / "asterisk.conf").read_text().count("entityid =") == 1
    assert not (tmp_path / "modules.conf.vor-homepbx-S2").exists()


def test_tune_config_updates_old_block(tmp_path):
    r = _bash('ast_tune_config "$1" S1 ""; AST_NOLOAD+=(res_neu); ast_tune_config "$1" S2 ""; echo "changed=$AST_CHANGED"',
              str(tmp_path))
    assert "changed=1" in r.stdout, r.stderr
    mods = (tmp_path / "modules.conf").read_text()
    assert mods.count("HomePBX: nicht benötigte Module (Anfang") == 1 and "noload => res_neu.so" in mods


def test_tune_config_keeps_existing_entityid_and_skips_bad_mac(tmp_path):
    (tmp_path / "asterisk.conf").write_text("[options]\nentityid = 02:00:00:00:00:01\n")
    _bash('ast_tune_config "$1" S1 "aa:bb:cc:00:11:22"', str(tmp_path))
    assert (tmp_path / "asterisk.conf").read_text() == "[options]\nentityid = 02:00:00:00:00:01\n"
    (tmp_path / "asterisk.conf").write_text("[options]\n")
    _bash('ast_tune_config "$1" S1 "00:00:00:00:00:00"', str(tmp_path))
    assert "entityid" not in (tmp_path / "asterisk.conf").read_text()


def test_unit_written_once(tmp_path):
    unit = tmp_path / "asterisk.service"
    r = _bash('ast_write_unit "$1" && echo neu; ast_write_unit "$1" && echo neu2 || echo gleich', str(unit))
    assert r.stdout.split() == ["neu", "gleich"], r.stderr
    text = unit.read_text()
    assert "ExecStart=/usr/sbin/asterisk -mqf" in text and "Type=simple" in text


def test_logrotate_config(tmp_path):
    f = tmp_path / "lr"
    assert _bash('ast_write_logrotate "$1"', str(f)).returncode == 0
    text = f.read_text()
    assert "/var/log/asterisk/messages.log" in text and "logger reload" in text
    paths = [ln for ln in text.splitlines() if ln.startswith("/var/log")][0]
    assert "cdr-csv" not in paths


def test_install_scripts_parse():
    for name in ("install-homepbx.sh", "update.sh", "install.sh"):
        subprocess.run(["bash", "-n", str(REPO / "install" / name)], check=True)
