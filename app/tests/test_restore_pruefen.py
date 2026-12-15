"""Wiederherstellung: erst vollständig prüfen, dann umschalten; bei Fehlern bleibt alles, wie es war."""
import io
import json
import sqlite3
import tarfile

import pytest

from homepbx import backup, db
from homepbx.crypto import Vault

from .test_web import client, fake_asterisk  # noqa: F401


@pytest.fixture
def env(tmp_path):
    k1, k2 = tmp_path / "k1", tmp_path / "k2"
    v1, v2 = Vault(k1), Vault(k2)
    src = db.connect(tmp_path / "a.sqlite3"); db.init(src)
    src.execute("INSERT INTO trunk(id, name, provider_template, auth_password) VALUES (1, 'Sicherung', 'telekom', ?)",
                (v1.encrypt("tk-pw"),))
    src.execute("INSERT INTO extension(id, internal_number, name, sip_username, sip_password) VALUES (1,'101','A','101',?)",
                (v1.encrypt("pw"),))
    src.commit()
    dst = db.connect(tmp_path / "b.sqlite3"); db.init(dst)
    dst.execute("INSERT INTO trunk(id, name, provider_template, auth_password) VALUES (1, 'Laufend', 'telekom', ?)",
                (v2.encrypt("live-pw"),))
    dst.execute("INSERT INTO app_user(username, password_hash, is_admin, totp_secret) VALUES ('admin', 'h', 1, 'geheim')")
    dst.commit()
    s1, s2 = tmp_path / "s1", tmp_path / "s2"
    s1.mkdir(); s2.mkdir()
    (s1 / "neu.wav").write_bytes(b"RIFF-neu")
    (s2 / "alt.wav").write_bytes(b"RIFF-alt")
    return src, dst, k1, v2, s1, s2


def _trunk_name(conn):
    return db.row(conn, "SELECT name FROM trunk WHERE id = 1")["name"]


def test_valid_restore_keeps_users_2fa_and_access_rules(env):
    src, dst, k1, v2, s1, s2 = env
    db.set_setting(dst, "web_https_only", "1")
    db.set_setting(dst, "web_public_url", "https://pbx.example.org")
    db.set_setting(src, "web_public_url", "https://boese.example.org")
    db.set_setting(src, "area_code", "40")
    data = backup.create(src, k1, s1, "geheim-12345")
    info = backup.restore(data, "geheim-12345", dst, v2, s2)
    assert _trunk_name(dst) == "Sicherung"
    assert v2.decrypt(db.row(dst, "SELECT auth_password FROM trunk")["auth_password"]) == "tk-pw"
    s = db.get_settings(dst)
    assert s["area_code"] == "40"
    assert s["web_https_only"] == "1" and s["web_public_url"] == "https://pbx.example.org"
    u = db.row(dst, "SELECT * FROM app_user WHERE username='admin'")
    assert u["totp_secret"] == "geheim" and u["is_admin"] == 1
    assert (s2 / "neu.wav").read_bytes() == b"RIFF-neu" and (s2 / "alt.wav").exists()
    assert not list(s2.glob(".restore-*"))
    assert info["notes"] == []


def test_rejected_by_check_leaves_everything(env):
    src, dst, k1, v2, s1, s2 = env
    data = backup.create(src, k1, s1, "geheim-12345")
    seen = {}

    def check(candidate):
        seen["trunk"] = _trunk_name(candidate)
        return ["Leitung kaputt."]

    with pytest.raises(backup.BackupError, match="Leitung kaputt"):
        backup.restore(data, "geheim-12345", dst, v2, s2, check=check)
    assert seen["trunk"] == "Sicherung"          # geprüft wurde der neue Stand
    assert _trunk_name(dst) == "Laufend"         # eingespielt wurde nichts
    assert not (s2 / "neu.wav").exists() and not list(s2.glob(".restore-*"))


def test_triggers_views_and_foreign_columns_are_not_taken(env):
    src, dst, k1, v2, s1, s2 = env
    src.executescript("""
        CREATE TRIGGER boese AFTER INSERT ON trunk BEGIN UPDATE setting SET value='1' WHERE key='web_https_only'; END;
        CREATE VIEW ansicht AS SELECT * FROM trunk;
        CREATE TABLE fremd (x TEXT);
        INSERT INTO fremd VALUES ('y');
        ALTER TABLE extension ADD COLUMN extra TEXT DEFAULT 'z';
    """)
    src.commit()
    data = backup.create(src, k1, s1, "geheim-12345")
    backup.restore(data, "geheim-12345", dst, v2, s2)
    objs = {(r["type"], r["name"]) for r in db.rows(dst, "SELECT type, name FROM sqlite_master")}
    assert ("trigger", "boese") not in objs and ("view", "ansicht") not in objs and ("table", "fremd") not in objs
    assert "extra" not in [r["name"] for r in db.rows(dst, "PRAGMA table_info(extension)")]
    assert db.get_settings(dst)["web_https_only"] == "0"
    assert _trunk_name(dst) == "Sicherung"


def test_broken_references_rejected(env):
    src, dst, k1, v2, s1, s2 = env
    src.execute("PRAGMA foreign_keys = OFF")
    src.execute("INSERT INTO ring_group(id, name) VALUES (1, 'G')")
    src.execute("INSERT INTO ring_group_member(ring_group_id, extension_id, position) VALUES (1, 99, 0)")
    src.commit()
    data = backup.create(src, k1, s1, "geheim-12345")
    with pytest.raises(backup.BackupError, match="Verweise"):
        backup.restore(data, "geheim-12345", dst, v2, s2)
    assert _trunk_name(dst) == "Laufend"


def test_newer_schema_rejected(env):
    src, dst, k1, v2, s1, s2 = env
    src.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(db.SCHEMA_VERSION + 1),))
    src.commit()
    data = backup.create(src, k1, s1, "geheim-12345")
    with pytest.raises(backup.BackupError, match="neueren"):
        backup.restore(data, "geheim-12345", dst, v2, s2)
    assert _trunk_name(dst) == "Laufend"


def _repack(data, password, **replace):
    """Sicherung entpacken, Teile austauschen, neu verschlüsseln."""
    from cryptography.fernet import Fernet
    salt = data[len(backup.MAGIC):len(backup.MAGIC) + 16]
    plain = Fernet(backup._key_from_password(password, salt)).decrypt(data[len(backup.MAGIC) + 16:])
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as tin, tarfile.open(fileobj=out, mode="w:gz") as tout:
        for m in tin.getmembers():
            blob = replace.get(m.name, tin.extractfile(m).read())
            m.size = len(blob)
            tout.addfile(m, io.BytesIO(blob))
    return backup.encrypt(out.getvalue(), password)


def test_corrupt_database_rejected(env):
    src, dst, k1, v2, s1, s2 = env
    data = _repack(backup.create(src, k1, s1, "geheim-12345"), "geheim-12345",
                   **{"homepbx.sqlite3": b"SQLite format 3\x00" + b"\x00" * 200})
    with pytest.raises(backup.BackupError):
        backup.restore(data, "geheim-12345", dst, v2, s2)
    assert _trunk_name(dst) == "Laufend"


def test_wrong_key_rejected_before_switch(env):
    src, dst, k1, v2, s1, s2 = env
    from cryptography.fernet import Fernet
    data = _repack(backup.create(src, k1, s1, "geheim-12345"), "geheim-12345",
                   **{"secret.key": Fernet.generate_key()})
    with pytest.raises(backup.BackupError, match="entschlüsseln"):
        backup.restore(data, "geheim-12345", dst, v2, s2)
    assert _trunk_name(dst) == "Laufend"


def test_user_phone_mapping_notes(env):
    src, dst, k1, v2, s1, s2 = env
    # laufend: 101 heißt "Stephie", Benutzer s gehört dazu; in der Sicherung heißt 101 "A"
    dst.execute("INSERT INTO extension(id, internal_number, name, sip_username, sip_password) VALUES (5,'101','Stephie','101',?)",
                (v2.encrypt("pw"),))
    dst.execute("INSERT INTO extension(id, internal_number, name, sip_username, sip_password) VALUES (6,'105','Gast','105',?)",
                (v2.encrypt("pw"),))
    dst.execute("INSERT INTO app_user(username, password_hash, is_admin, extension_id) VALUES ('s', 'h', 0, 5)")
    dst.execute("INSERT INTO app_user(username, password_hash, is_admin, extension_id) VALUES ('g', 'h', 0, 6)")
    dst.commit()
    data = backup.create(src, k1, s1, "geheim-12345")
    info = backup.restore(data, "geheim-12345", dst, v2, s2)
    links = {u["username"]: u["extension_id"] for u in db.rows(dst, "SELECT * FROM app_user")}
    assert links["s"] == 1 and links["g"] is None
    assert any("„s“" in n and "bitte prüfen" in n for n in info["notes"])
    assert any("„g“" in n and "kein Telefon" in n for n in info["notes"])


def test_web_rejects_backup_with_invalid_config(client):  # noqa: F811
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Gut", "auth_password": "x-geheim",
                                         "numbers": "030 5550104"})
    data = client.post("/sicherung/herunterladen", data={"password": "lang-genug-1", "password2": "lang-genug-1"}).content
    # Sicherung manipulieren: ungültiger Leitungsserver
    from cryptography.fernet import Fernet
    salt = data[len(backup.MAGIC):len(backup.MAGIC) + 16]
    plain = Fernet(backup._key_from_password("lang-genug-1", salt)).decrypt(data[len(backup.MAGIC) + 16:])
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as t:
        raw = t.extractfile("homepbx.sqlite3").read()
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as tmp:
        p = pathlib.Path(tmp) / "x.sqlite3"
        p.write_bytes(raw)
        c = sqlite3.connect(p)
        c.execute("UPDATE trunk SET name = 'Kaputt', overrides = ?", (json.dumps({"server": "kein host!"}),))
        c.commit(); c.close()
        bad = _repack(data, "lang-genug-1", **{"homepbx.sqlite3": p.read_bytes()})
    r = client.post("/sicherung/wiederherstellen", files={"file": ("b.hpx", bad)},
                    data={"confirm": "on", "password": "lang-genug-1"})
    assert "nicht eingespielt" in r.text and "unverändert" in r.text
    page = client.get("/leitungen").text
    assert "Gut" in page and "Kaputt" not in page


# ---------------------------------------------------------------- Umschalten: ganz oder gar nicht

PW = "lang-genug-1"


def _snapshot_dir(d):
    return {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file()} if d.is_dir() else {}


def _prepare(client):
    """Stand A sichern, danach Stand B aktiv machen (Telefon umbenannt, Ansagen geändert)."""
    conn = client.app.state.conn
    client.post("/telefone/neu", data={"internal_number": "200", "name": "StandA", "enabled": "on"})
    client.cfg.sounds_dir.mkdir(parents=True, exist_ok=True)
    (client.cfg.sounds_dir / "eins.wav").write_bytes(b"RIFF-A1")
    (client.cfg.sounds_dir / "zwei.wav").write_bytes(b"RIFF-A2")
    client.post("/anwenden")
    data = client.post("/sicherung/herunterladen", data={"password": PW, "password2": PW}).content
    conn.execute("UPDATE extension SET name = 'StandB' WHERE internal_number = '200'")
    conn.commit()
    (client.cfg.sounds_dir / "eins.wav").write_bytes(b"RIFF-B1")
    (client.cfg.sounds_dir / "zwei.wav").write_bytes(b"RIFF-B2")
    client.post("/anwenden")
    return data


def _state(client):
    conn = client.app.state.conn
    return (db.row(conn, "SELECT name FROM extension WHERE internal_number = '200'")["name"],
            _snapshot_dir(client.cfg.sounds_dir), _snapshot_dir(client.cfg.asterisk_dir))


def _restore(client, data):
    return client.post("/sicherung/wiederherstellen", files={"file": ("a.hpx", data)},
                       data={"confirm": "on", "password": PW})


def test_restore_switches_completely(client, fake_asterisk):  # noqa: F811
    data = _prepare(client)
    r = _restore(client, data)
    assert "wiederhergestellt" in r.text
    name, sounds, conf = _state(client)
    assert name == "StandA" and sounds["eins.wav"] == b"RIFF-A1" and sounds["zwei.wav"] == b"RIFF-A2"
    assert "StandA" in conf["pjsip.conf"].decode() + conf["extensions.conf"].decode()


def test_reload_error_keeps_old_state(client, fake_asterisk):  # noqa: F811
    data = _prepare(client)
    before = _state(client)
    fake_asterisk["commands"].clear()
    fake_asterisk["fail_on"].add("dialplan reload")
    r = _restore(client, data)
    assert "Umschalten fehlgeschlagen" in r.text and "wieder aktiv" in r.text and "wiederhergestellt" not in r.text
    assert _state(client) == before                     # Datenbank, Ansagen und Asterisk-Dateien wie vorher
    assert fake_asterisk["commands"].count("dialplan reload") == 2   # Versuch + alte Dateien wieder laden
    assert db.get_settings(client.app.state.conn)["pending_changes"] == "0"


def test_config_write_error_keeps_old_state(client, fake_asterisk, monkeypatch):  # noqa: F811
    import os
    data = _prepare(client)
    before = _state(client)
    real, calls = os.replace, []

    def flaky(src, dst):
        if str(dst).startswith(str(client.cfg.asterisk_dir)) and not str(dst).endswith(".rollback"):
            calls.append(dst)
            if len(calls) == 2:   # die zweite Datei lässt sich nicht schreiben
                raise OSError("Datenträger voll")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    r = _restore(client, data)
    monkeypatch.setattr(os, "replace", real)
    assert "wieder aktiv" in r.text and "Datenträger voll" in r.text
    assert _state(client) == before
    assert not [p for p in client.cfg.asterisk_dir.iterdir() if p.name.startswith(".")]


def test_sound_move_error_keeps_old_state(client, fake_asterisk, monkeypatch):  # noqa: F811
    import os
    data = _prepare(client)
    before = _state(client)
    real, calls = os.replace, []

    def flaky(src, dst):
        if str(dst).startswith(str(client.cfg.sounds_dir)) and ".restore-alt-" not in str(src):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("Ansage gesperrt")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    r = _restore(client, data)
    monkeypatch.setattr(os, "replace", real)
    assert "wieder aktiv" in r.text
    assert _state(client) == before
    assert not list(client.cfg.sounds_dir.glob(".restore-*"))


def test_revoked_phonebook_link_stays_revoked_after_restore(client, fake_asterisk):  # noqa: F811
    conn = client.app.state.conn
    client.get("/telefonbuch")
    old = db.get_settings(conn)["phonebook_token"]
    assert client.get(f"/telefonbuch/abruf/{old}/yealink.xml").status_code == 200
    data = client.post("/sicherung/herunterladen", data={"password": PW, "password2": PW}).content
    client.post("/telefonbuch/abruf-adresse")             # alte Adresse sperren
    new = db.get_settings(conn)["phonebook_token"]
    assert new != old
    r = _restore(client, data)
    assert "wiederhergestellt" in r.text and "Telefonbuch-Adresse dieser Anlage bleibt" in r.text
    assert db.get_settings(conn)["phonebook_token"] == new
    assert client.get(f"/telefonbuch/abruf/{old}/yealink.xml").status_code == 404
    assert client.get(f"/telefonbuch/abruf/{new}/yealink.xml").status_code == 200


def test_phonebook_token_not_in_access_log():
    import logging

    from homepbx.web import RedactPhonebookToken
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("10.0.0.5:1", "GET", "/telefonbuch/abruf/GEHEIM-123/yealink.xml?x=1", "1.1", 200), None)
    assert RedactPhonebookToken().filter(rec)
    assert "GEHEIM" not in rec.getMessage() and "/telefonbuch/abruf/***/yealink.xml" in rec.getMessage()
