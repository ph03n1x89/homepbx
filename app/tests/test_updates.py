import json
import time

from homepbx import updates

from .test_web import client  # noqa: F401

APT = """Listing...
libssl3t64/stable-security 3.5.1-1+deb13u2 amd64 [upgradable from: 3.5.1-1+deb13u1]
tzdata/stable-updates 2026b-0+deb13u1 all [upgradable from: 2026a-0+deb13u1]
"""


def test_parse_apt():
    p = updates.parse_apt(APT)
    assert [x["name"] for x in p] == ["libssl3t64", "tzdata"]
    assert p[0]["security"] and not p[1]["security"]
    assert p[0]["old"] == "3.5.1-1+deb13u1"


def test_latest_asterisk_and_newer():
    listing = '<a href="asterisk-22.9.0.tar.gz">x</a> asterisk-22.12.0.tar.gz asterisk-22.13.1.tar.gz asterisk-23.1.0.tar.gz'
    assert updates.latest_asterisk(listing, 22) == "22.13.1"
    assert updates.installed_asterisk("Asterisk 22.12.0\n") == "22.12.0"
    assert updates.newer("22.12.0", "22.13.1") and not updates.newer("22.12.0", "22.12.0")


def test_updates_page(client):
    page = client.get("/updates").text
    assert "Noch keine Prüfung" in page
    client.cfg.updates_file.write_text(json.dumps({
        "checked_at": int(time.time()), "errors": [], "packages": updates.parse_apt(APT),
        "asterisk_installed": "22.12.0", "asterisk_latest": "22.13.1", "reboot_required": False}))
    page = client.get("/updates").text
    assert "libssl3t64" in page and "Sicherheit" in page and "22.13.1" in page
    assert "Asterisk 22.13.1 verfügbar" in client.get("/").text
    r = client.post("/updates/pruefen")
    assert r.status_code == 200 and client.cfg.updates_request.exists()


def test_publish_writes_atomically_into_own_dir(tmp_path):
    out = tmp_path / "status"
    out.mkdir(mode=0o755)
    updates.publish(out / "updates.json", '{"ok": 1}')
    assert json.loads((out / "updates.json").read_text()) == {"ok": 1}
    assert oct((out / "updates.json").stat().st_mode & 0o777) == "0o644"
    assert [p.name for p in out.iterdir()] == ["updates.json"]  # keine Reste


def test_publish_refuses_symlinked_or_group_writable_dir(tmp_path):
    import os

    import pytest

    real = tmp_path / "real"
    real.mkdir(mode=0o755)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(RuntimeError):
        updates.publish(link / "updates.json", "{}")
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o775)
    with pytest.raises(RuntimeError):
        updates.publish(shared / "updates.json", "{}")


def test_publish_does_not_follow_planted_symlink(tmp_path):
    """Selbst eine Verknüpfung am Zielnamen wird ersetzt, nicht beschrieben."""
    out = tmp_path / "status"
    out.mkdir(mode=0o755)
    victim = tmp_path / "victim"
    victim.write_text("unverändert")
    (out / "updates.json").symlink_to(victim)
    updates.publish(out / "updates.json", "{}")
    assert victim.read_text() == "unverändert"
    assert not (out / "updates.json").is_symlink()


def test_main_writes_status_outside_app_data(tmp_path, monkeypatch):
    data, status = tmp_path / "data", tmp_path / "status"
    data.mkdir()
    status.mkdir(mode=0o755)
    (data / "updates.request").write_text("1")
    monkeypatch.setenv("HOMEPBX_DATA", str(data))
    monkeypatch.setenv("HOMEPBX_UPDATES_DIR", str(status))
    monkeypatch.setattr(updates, "_run", lambda cmd, timeout=600: (1, ""))
    import pytest

    with pytest.raises(SystemExit):
        updates.main()
    assert (status / "updates.json").exists()
    assert not (data / "updates.json").exists() and not (data / "updates.request").exists()


def test_app_reads_status_from_separate_dir(tmp_path):
    from homepbx.config import Config

    cfg = Config(data_dir=tmp_path / "d", asterisk_dir=tmp_path, providers_dir=tmp_path, cdr_file=tmp_path,
                 ami_host="", ami_port=0, ami_user="", ami_secret_file=tmp_path, updates_dir=tmp_path / "u")
    assert cfg.updates_file == tmp_path / "u" / "updates.json"
    assert cfg.updates_request == tmp_path / "d" / "updates.request"
