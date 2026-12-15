import re
"""Nicht stören/Umleitung, Statistik, Sicherung."""
from datetime import date, datetime

import pytest

from homepbx import backup, db, phonestate, stats
from homepbx.crypto import Vault

from .test_web import client, fake_asterisk  # noqa: F401


# ---------------------------------------------------------------- Nicht stören / Umleitung

def test_parse_db():
    text = "/HOMEPBX_CF/100                                    : 01701234567\n/HOMEPBX_CF/101 : 102\n1 results found."
    assert phonestate.parse_db(text, "HOMEPBX_CF") == {"100": "01701234567", "101": "102"}
    assert phonestate.parse_db("0 results found.", "HOMEPBX_DND") == {}


def test_check_target():
    ext = {"internal_number": "100", "outbound_number_id": 1, "allow_international": 0, "allow_premium": 0}
    assert phonestate.check_target("0170 123 4567", ext, {"100", "101"}) == "01701234567"
    assert phonestate.check_target("101", ext, {"100", "101"}) == "101"
    for bad in ("", "100", "0049170123", "09001234", "555"):
        with pytest.raises(phonestate.StateError):
            phonestate.check_target(bad, ext, {"100", "101"})
    with pytest.raises(phonestate.StateError):
        phonestate.check_target("0170123", {**ext, "outbound_number_id": None}, {"100"})


def test_star_code_page(client):
    client.post("/telefone/neu", data={"internal_number": "100", "name": "Mac", "enabled": "on"})
    page = client.get("/sterncodes").text
    assert "*76" in page and "*21" in page and "**Nummer" in page and "100 Mac" in page
    # Asterisk läuft im Test nicht: Fehler wird freundlich gemeldet
    r = client.post("/sterncodes/1/umleitung", data={"target": "0170123456"}, follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/sterncodes/1/umleitung", data={"target": "100"})
    assert "nicht auf sich selbst" in r.text


# ---------------------------------------------------------------- Statistik

def _row(src, dst, channel, dstchannel, lastapp, start, billsec, disp):
    t = datetime.strptime(start, "%Y-%m-%d %H:%M:%S").astimezone()
    return {"src": src, "dst": dst, "channel": channel, "dstchannel": dstchannel, "lastapp": lastapp,
            "start": t, "end": t, "billsec": billsec, "disposition": disp}


def test_stats_summary():
    rows = [
        # eingehend auf Nummer 3, Gruppe: 100 klingelt erfolglos, 102 nimmt an
        _row("01701111", "g1", "PJSIP/trunk1-n3-00000001", "PJSIP/100-00000002", "Dial", "2026-12-09 10:00:00", 0, "NO ANSWER"),
        _row("01701111", "g1", "PJSIP/trunk1-n3-00000001", "PJSIP/102-00000003", "Dial", "2026-12-09 10:00:00", 42, "ANSWERED"),
        # eingehend, verpasst
        _row("01702222", "100", "PJSIP/trunk1-n3-00000004", "PJSIP/100-00000005", "Dial", "2026-12-09 11:00:00", 0, "NO ANSWER"),
        # eingehend, Mailbox
        _row("anonymous", "m1", "PJSIP/trunk1-n2-00000006", "", "VoiceMail", "2026-12-08 12:00:00", 20, "ANSWERED"),
        # ausgehend über Nummer 1
        _row("100", "0305550142", "PJSIP/100-00000007", "PJSIP/trunk1-n1-00000008", "Dial", "2026-12-09 12:00:00", 60, "ANSWERED"),
        # intern
        _row("100", "102", "PJSIP/100-00000009", "PJSIP/102-0000000a", "Dial", "2026-12-09 13:00:00", 5, "ANSWERED"),
        # Sterncode (zählt nicht)
        _row("100", "*76", "PJSIP/100-0000000b", "", "Playback", "2026-12-09 14:00:00", 1, "ANSWERED"),
        # zu alt
        _row("01703333", "100", "PJSIP/trunk1-n3-0000000c", "", "Dial", "2026-10-01 10:00:00", 0, "NO ANSWER"),
    ]
    s = stats.summarize(rows, {"100", "102"}, 7, date(2026, 12, 9))
    t = s["totals"]
    assert (t["in"], t["out"], t["intern"]) == (3, 1, 1)
    assert (t["angenommen"], t["verpasst"], t["Mailbox"]) == (1, 1, 1)
    assert s["per_number"][3]["in"] == 2 and s["per_number"][3]["verpasst"] == 1
    assert s["per_number"][1]["out"] == 1
    assert [c["caller"] for c in s["missed"]] == ["01702222"]
    assert s["days"][0]["date"] == date(2026, 12, 9) and s["days"][0]["in"] == 2
    assert len(s["days"]) == 7


def test_stats_page(client):
    client.cfg.cdr_file.write_text(
        '"","01702222","100","ext-local","","PJSIP/trunk1-n1-00000004","PJSIP/100-00000005","Dial","",'
        f'"{datetime.now():%Y-%m-%d %H:%M:%S}","","{datetime.now():%Y-%m-%d %H:%M:%S}","20","0","NO ANSWER","DOCUMENTATION",""\n')
    page = client.get("/statistik?tage=7").text
    assert "Verpasste Anrufe" in page and "01702222" in page


# ---------------------------------------------------------------- Sicherung

def test_backup_roundtrip(tmp_path):
    k1, k2 = tmp_path / "k1", tmp_path / "k2"
    v1, v2 = Vault(k1), Vault(k2)
    src = db.connect(tmp_path / "a.sqlite3"); db.init(src)
    src.execute("INSERT INTO trunk(name, provider_template, auth_password) VALUES ('T', 'telekom', ?)", (v1.encrypt("tk-pw"),))
    src.execute("INSERT INTO app_user(username, password_hash) VALUES ('alt', 'x')")
    src.commit()
    sounds = tmp_path / "s1"; sounds.mkdir(); (sounds / "a1.wav").write_bytes(b"RIFF")
    data = backup.create(src, k1, sounds, "geheim-123")
    assert backup.is_encrypted(data)
    with pytest.raises(backup.BackupError):
        backup.inspect(data, "falsch")
    assert backup.inspect(data, "geheim-123")["sounds"] == 1

    dst = db.connect(tmp_path / "b.sqlite3"); db.init(dst)
    dst.execute("INSERT INTO app_user(username, password_hash) VALUES ('max', 'y')"); dst.commit()
    target_sounds = tmp_path / "s2"
    backup.restore(data, "geheim-123", dst, v2, target_sounds)
    t = db.row(dst, "SELECT * FROM trunk")
    assert t["name"] == "T" and v2.decrypt(t["auth_password"]) == "tk-pw"
    # Benutzer der laufenden Installation bleiben
    assert [u["username"] for u in db.rows(dst, "SELECT * FROM app_user")] == ["max"]
    assert (target_sounds / "a1.wav").read_bytes() == b"RIFF"


def test_backup_rejects_garbage(tmp_path):
    with pytest.raises(backup.BackupError):
        backup.inspect(b"kein tar")


def test_backup_web(client, fake_asterisk):  # noqa: F811
    r = client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "MeineLeitung",
                                             "auth_password": "streng-geheim", "numbers": "030 5550104"})
    # ohne Passwort, zu kurz oder ungleich: keine Datei
    for pw, pw2 in [("", ""), ("kurz", "kurz"), ("lang-genug-1", "lang-genug-2")]:
        r = client.post("/sicherung/herunterladen", data={"password": pw, "password2": pw2})
        assert "content-disposition" not in r.headers
    r = client.post("/sicherung/herunterladen", data={"password": "lang-genug-1", "password2": "lang-genug-1"})
    assert r.status_code == 200 and "verschluesselt.hpx" in r.headers["content-disposition"]
    data = r.content
    assert backup.is_encrypted(data) and b"streng-geheim" not in data
    client.post("/leitungen/1/loeschen")
    assert "MeineLeitung" not in client.get("/leitungen").text
    r = client.post("/sicherung/wiederherstellen", files={"file": ("b.hpx", data)},
                    data={"confirm": "on", "password": "falsch-falsch"})
    assert "Passwort passt nicht" in r.text
    r = client.post("/sicherung/wiederherstellen", files={"file": ("b.hpx", data)},
                    data={"confirm": "on", "password": "lang-genug-1"})
    assert "wiederhergestellt" in r.text
    assert "MeineLeitung" in client.get("/leitungen").text
    # ohne Bestätigung passiert nichts
    r = client.post("/sicherung/wiederherstellen", files={"file": ("b.hpx", data)}, data={})
    assert "bestätigen" in r.text
    page = client.get("/sicherung").text
    assert "vor-wiederherstellung" in page
    # automatische Sicherung nur verschlüsselt herunterladen
    name = re.search(r'<option value="(vor-wiederherstellung-[^"]+)">', page).group(1)
    r = client.post("/sicherung/datei", data={"name": name, "password": "", "password2": ""})
    assert "content-disposition" not in r.headers
    r = client.post("/sicherung/datei", data={"name": name, "password": "lang-genug-3", "password2": "lang-genug-3"})
    assert backup.is_encrypted(r.content) and backup.inspect(r.content, "lang-genug-3")["number"] == 0  # Stand vor dem Einspielen
    assert client.post("/sicherung/datei", data={"name": "../homepbx.sqlite3", "password": "lang-genug-3",
                                                  "password2": "lang-genug-3"}).status_code == 404
    assert client.get(f"/sicherung/datei/{name}").status_code in (404, 405)


def test_backup_check_and_old_unencrypted(client, fake_asterisk):  # noqa: F811
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "L", "auth_password": "x-geheim",
                                         "numbers": "030 5550104"})
    data = client.post("/sicherung/herunterladen",
                       data={"password": "lang-genug-1", "password2": "lang-genug-1"}).content
    r = client.post("/sicherung/pruefen", files={"file": ("b.hpx", data)}, data={"password": "lang-genug-1"})
    assert "in Ordnung" in r.text and "1 Rufnummern" in r.text and "nicht verschlüsselt" not in r.text
    r = client.post("/sicherung/pruefen", files={"file": ("b.hpx", data)}, data={"password": "falsch"})
    assert "Prüfung fehlgeschlagen" in r.text
    # Sicherung im alten Format ohne Passwort: lässt sich prüfen und einspielen, mit Warnhinweis
    c = client.cfg
    plain = backup.create(client.app.state.conn, c.key_file, c.sounds_dir, "")
    r = client.post("/sicherung/pruefen", files={"file": ("alt.tar.gz", plain)}, data={})
    assert "nicht verschlüsselt" in r.text
    r = client.post("/sicherung/wiederherstellen", files={"file": ("alt.tar.gz", plain)}, data={"confirm": "on"})
    assert "wiederhergestellt" in r.text and "nicht verschlüsselt" in r.text


def test_saved_states_restore_and_delete(client, fake_asterisk):
    # jedes Anwenden speichert einen kompletten Stand
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Erste", "auth_password": "x-geheim",
                                         "numbers": "030 5550104"})
    r = client.post("/anwenden")
    assert "Der neue Stand ist gespeichert" in r.text and "<details" in r.text
    client.post("/leitungen/1", data={"name": "Zweite", "password": "", "enabled": "on"})
    client.post("/anwenden")
    page = client.get("/sicherung").text
    names = re.findall(r'action="/sicherung/stand/(angewendet-[^/"]+)/zurueck"', page)
    assert len(names) >= 1 and "Nach „Änderungen anwenden“" in page
    assert "Zweite" in client.get("/leitungen").text
    oldest = names[-1]
    r = client.post(f"/sicherung/stand/{oldest}/zurueck")
    assert "Stand vom" in r.text and "wiederhergestellt" in r.text
    assert "Erste" in client.get("/leitungen").text
    assert "Vor einer Wiederherstellung" in client.get("/sicherung").text
    # löschen, unzulässige Namen abweisen
    assert client.post("/sicherung/stand/..%2Fhomepbx.sqlite3/loeschen").status_code == 404
    assert client.post("/sicherung/stand/irgendwas.tar.gz/zurueck").status_code == 404
    client.post(f"/sicherung/stand/{oldest}/loeschen")
    assert f"/sicherung/stand/{oldest}/" not in client.get("/sicherung").text


def test_saved_states_keep_limit(tmp_path):
    from homepbx import backup as b
    d = tmp_path / "s"
    for i in range(3):
        (d).mkdir(exist_ok=True)
        (d / f"angewendet-2026010{i}-000000.tar.gz").write_bytes(b"x")
    b.save_local(b"y", d, "angewendet", keep=2)
    assert len(list(d.glob("angewendet-*"))) == 2


def test_password_problem():
    assert backup.password_problem("", "")
    assert backup.password_problem("a" * 9, "a" * 9)
    assert backup.password_problem("a" * 10, "b" * 10)
    assert backup.password_problem("a" * 10, "a" * 10) is None


def test_cli_backup_roundtrip(client, tmp_path, monkeypatch):
    from homepbx import cli
    c = client.cfg
    monkeypatch.setenv("HOMEPBX_DATA", str(c.data_dir))
    monkeypatch.setenv("HOMEPBX_SOUNDS", str(c.sounds_dir))
    target = tmp_path / "s.hpx"
    monkeypatch.setenv("HOMEPBX_BACKUP_PASSWORD", "kurz")
    assert cli.main(["sicherung", str(target)]) == 2 and not target.exists()
    monkeypatch.setenv("HOMEPBX_BACKUP_PASSWORD", "lang-genug-1")
    assert cli.main(["sicherung", str(target)]) == 0
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    assert backup.is_encrypted(target.read_bytes())
    assert cli.main(["sicherung-pruefen", str(target)]) == 0
    monkeypatch.setenv("HOMEPBX_BACKUP_PASSWORD", "falsch-falsch")
    assert cli.main(["sicherung-pruefen", str(target)]) == 1


def test_restart_ignores_dropped_connection(monkeypatch):
    from homepbx import apply as applymod
    from homepbx.ami import AMIError

    class Fake:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def command(self, cmd):
            raise AMIError("Verbindung zu Asterisk unterbrochen")

    assert "startet neu" in applymod.restart_asterisk(Fake())


def test_own_address_and_settings_hint(client):
    from homepbx.web import own_address
    addr = own_address()
    assert addr == "" or not addr.startswith("127.")
    page = client.get("/einstellungen").text
    assert "Leer lassen" in page


def test_pretty_numbers():
    from homepbx.web import pretty
    assert pretty("+49305550101", area="30") == "030 5550101"
    assert pretty("+4915112345678") == "0151 12345678"
    assert pretty("+4930123456") == "030123456"
    assert pretty("123") == "123"


def test_base_accessibility(client):
    page = client.get("/einstellungen").text
    assert 'href="#inhalt"' in page and 'id="inhalt"' in page
    assert 'aria-current="page"' in page and 'aria-label="Hauptmenü"' in page
    assert 'aria-expanded="false"' in page
