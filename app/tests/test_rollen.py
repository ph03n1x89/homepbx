"""Rollen: Administrator darf alles, Benutzer nur das eigene Telefon und den eigenen Zugang."""
import re
import sqlite3
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from homepbx import auth, backup, db, stats
from homepbx.crypto import Vault

from .test_web import client  # noqa: F401  (Fixture: eingeloggter Admin)

PW = "benutzer-pw-1"


def _phone(client, number: str, name: str) -> int:  # noqa: F811
    r = client.post("/telefone/neu", data={"internal_number": number, "name": name, "enabled": "on"},
                    follow_redirects=False)
    return int(re.search(r"/telefone/(\d+)", r.headers["location"]).group(1))


def _login(app, username: str, password: str = PW) -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"username": username, "password": password}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


@pytest.fixture
def setup(client):  # noqa: F811
    """Admin + zwei Telefone mit Mailbox; Benutzer „stephie“ gehört zu Telefon 101."""
    p101 = _phone(client, "101", "Stephie")
    p102 = _phone(client, "102", "Büro")
    for pid, box in ((p101, "801"), (p102, "802")):
        client.post("/mailboxen/neu", data={"number": box, "name": f"Box {box}"})
        bid = db.row(_conn(client), "SELECT id FROM mailbox WHERE number = ?", (box,))["id"]
        _conn(client).execute("UPDATE extension SET mailbox_id = ? WHERE id = ?", (bid, pid))
    _conn(client).commit()
    r = client.post("/benutzer", data={"username": "stephie", "password": PW, "password2": PW,
                                       "role": "benutzer", "extension_id": str(p101)})
    assert "Benutzer „stephie“ angelegt" in r.text
    user = _login(client.app, "stephie")
    return client, user, p101, p102


def _conn(client) -> sqlite3.Connection:  # noqa: F811
    return client.app.state.conn


def test_existing_users_become_admins(tmp_path):
    """Alte Datenbank ohne Rollen-Feld: Spalte kommt dazu, vorhandene Zugänge sind Administratoren."""
    conn = sqlite3.connect(tmp_path / "alt.sqlite3")
    conn.executescript("""
        CREATE TABLE app_user (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, last_login INTEGER);
        INSERT INTO app_user(username, password_hash) VALUES ('admin', 'x');
    """)
    conn.commit()
    conn.close()
    c = db.connect(tmp_path / "alt.sqlite3")
    db.init(c)
    u = db.row(c, "SELECT * FROM app_user WHERE username = 'admin'")
    assert u["is_admin"] == 1 and u["extension_id"] is None


def test_user_lands_on_own_phone(setup):
    admin, user, p101, _ = setup
    r = user.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/mein-telefon"
    page = user.get("/mein-telefon").text
    assert "101 Stephie" in page and "Mailbox 801" in page
    # Menü zeigt nur das Eigene
    assert 'href="/leitungen"' not in page and 'href="/benutzer"' not in page
    assert 'href="/mein-telefon"' in page and 'href="/konto"' in page
    assert user.get("/konto").status_code == 200
    # Admin sieht weiter alles
    assert admin.get("/leitungen").status_code == 200


def test_user_is_blocked_everywhere_else(setup):
    """Jede Route der App, die nicht ausdrücklich für Benutzer gedacht ist, antwortet mit 403 – GET wie POST."""
    admin, user, p101, p102 = setup
    before = _conn(admin).execute("SELECT COUNT(*) FROM extension").fetchone()[0]
    checked = 0
    for route in admin.app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None) or set()
        if not path or path.startswith(auth.PUBLIC_PATHS) or any(
                path == p or path.startswith(p + "/") for p in auth.USER_PATHS) or path in ("/", "/abmelden"):
            continue
        url = re.sub(r"\{[^}]+\}", "1", path)
        for m in methods & {"GET", "POST"}:
            r = user.request(m, url, follow_redirects=False)
            assert r.status_code == 403, (m, url, r.status_code)
            checked += 1
    assert checked > 80
    # nichts wurde verändert
    assert _conn(admin).execute("SELECT COUNT(*) FROM extension").fetchone()[0] == before
    assert db.row(_conn(admin), "SELECT is_admin FROM app_user WHERE username = 'stephie'")["is_admin"] == 0


def test_user_cannot_touch_other_phone(setup):
    admin, user, p101, p102 = setup
    assert user.post(f"/sterncodes/{p102}/umleitung", data={"target": "0170123456"},
                     follow_redirects=False).status_code == 403
    assert user.post(f"/sterncodes/{p102}/nicht-stoeren", data={"on": "1"},
                     follow_redirects=False).status_code == 403
    box802 = db.row(_conn(admin), "SELECT id FROM mailbox WHERE number = '802'")["id"]
    assert user.get(f"/mailboxen/{box802}/nachricht/INBOX/msg0000", follow_redirects=False).status_code == 403


def test_user_mailbox_only_own(setup, tmp_path):
    admin, user, _, _ = setup
    vm = admin.cfg.voicemail_dir
    for box in ("801", "802"):
        d = vm / box / "INBOX"
        d.mkdir(parents=True)
        (d / "msg0000.txt").write_text(f"[message]\ncallerid=<0170{box}>\norigtime=1765000000\nduration=7\nmsg_id=1-{box}\n")
        (d / "msg0000.wav").write_bytes(f"RIFF{box}".encode())
    page = user.get("/mein-telefon").text
    assert "0170801" in page and "0170802" not in page
    r = user.get("/mein-telefon/nachricht/INBOX/msg0000")
    assert r.status_code == 200 and r.content == b"RIFF801"
    # Pfadspiele gehen nicht
    assert user.get("/mein-telefon/nachricht/INBOX/..%2F..%2F802%2FINBOX%2Fmsg0000").status_code == 404
    r = user.post("/mein-telefon/nachricht/INBOX/msg0000/loeschen", follow_redirects=False)
    assert r.status_code == 303 and "msg=" in r.headers["location"]  # Asterisk läuft im Test nicht


def test_user_forward_keeps_phone_locks(setup):
    admin, user, p101, _ = setup
    # Telefon 101 bekommt eine Rufnummer für ausgehende Anrufe, Ausland bleibt gesperrt
    conn = _conn(admin)
    conn.execute("INSERT INTO trunk(id, name, provider_template) VALUES (9, 'T', 'telekom')")
    conn.execute("INSERT INTO number(id, trunk_id, e164) VALUES (9, 9, '+49305550101')")
    conn.execute("UPDATE extension SET outbound_number_id = 9 WHERE id = ?", (p101,))
    conn.commit()
    r = user.post("/mein-telefon/umleitung", data={"target": "0043123456"})
    assert "Auslandsnummern sind für dieses Telefon gesperrt" in r.text
    r = user.post("/mein-telefon/umleitung", data={"target": "09001234"})
    assert "Sondernummern sind für dieses Telefon gesperrt" in r.text
    r = user.post("/mein-telefon/umleitung", data={"target": "0170123456"})
    assert "Asterisk nicht erreichbar" in r.text  # Prüfung bestanden, nur Asterisk fehlt im Test
    r = user.post("/mein-telefon/nicht-stoeren", data={"on": "1"})
    assert "Asterisk nicht erreichbar" in r.text


def test_role_rules(setup):
    admin, user, p101, _ = setup
    me = db.row(_conn(admin), "SELECT id FROM app_user WHERE username = 'admin'")["id"]
    stephie = db.row(_conn(admin), "SELECT id FROM app_user WHERE username = 'stephie'")["id"]
    # Benutzer ohne Telefon geht nicht
    r = admin.post("/benutzer", data={"username": "ohne", "password": PW, "password2": PW, "role": "benutzer"})
    assert "braucht ein Telefon" in r.text
    r = admin.post("/benutzer", data={"username": "xx", "password": PW, "password2": PW, "role": "chef",
                                      "extension_id": str(p101)})
    assert "Bitte eine Rolle wählen" in r.text
    r = admin.post("/benutzer", data={"username": "yy", "password": PW, "password2": PW, "role": "benutzer",
                                      "extension_id": "999"})
    assert "Dieses Telefon gibt es nicht" in r.text
    # sich selbst herabstufen geht nicht (und damit auch nicht der letzte Admin)
    r = admin.post(f"/benutzer/{me}/rolle", data={"role": "benutzer", "extension_id": str(p101)})
    assert "nicht selbst die Administrator-Rechte" in r.text
    # eigenes Telefon als Admin wählen geht
    r = admin.post(f"/benutzer/{me}/rolle", data={"role": "admin", "extension_id": str(p101)})
    assert "ist Administrator" in r.text
    assert 'href="/mein-telefon"' in admin.get("/").text
    # Benutzer befördern: danach darf er alles
    r = admin.post(f"/benutzer/{stephie}/rolle", data={"role": "admin", "extension_id": str(p101)})
    assert "„stephie“ ist Administrator" in r.text
    assert user.get("/leitungen").status_code == 200
    # und zurück: sofort wieder gesperrt (ohne neue Anmeldung)
    admin.post(f"/benutzer/{stephie}/rolle", data={"role": "benutzer", "extension_id": str(p101)})
    assert user.get("/leitungen", follow_redirects=False).status_code == 403
    # Seite zeigt Rolle und Telefon
    page = admin.get("/benutzer").text
    assert "101 Stephie" in page and f'href="/benutzer/{stephie}"' in page
    page = admin.get(f"/benutzer/{stephie}").text
    assert "Rolle und Telefon" in page and "stephie löschen" in page and 'value="benutzer" checked' in page
    # eigene Seite: keine Rollenwahl, kein Löschen
    page = admin.get(f"/benutzer/{me}").text
    assert 'name="role" value="admin"' in page and 'type="radio"' not in page and "löschen" not in page
    assert admin.get("/benutzer/999", follow_redirects=False).status_code == 303


def test_last_admin_cannot_be_demoted(setup):
    admin, user, p101, _ = setup
    conn = _conn(admin)
    other = auth.create_user(conn, "zweit", PW, 1)
    second = _login(admin.app, "zweit")
    me = db.row(conn, "SELECT id FROM app_user WHERE username = 'admin'")["id"]
    # zweiter Admin stuft ersten herab – geht, weil er selbst Admin bleibt
    r = second.post(f"/benutzer/{me}/rolle", data={"role": "benutzer", "extension_id": str(p101)})
    assert "„admin“ ist Benutzer" in r.text
    # jetzt ist „zweit“ der letzte Admin: Sperren/Löschen über andere nicht möglich, Selbst-Herabstufen auch nicht
    r = second.post(f"/benutzer/{other}/rolle", data={"role": "benutzer", "extension_id": str(p101)})
    assert "nicht selbst" in r.text
    assert db.row(conn, "SELECT is_admin FROM app_user WHERE id = ?", (other,))["is_admin"] == 1


def test_phone_deleted_unlinks_user(setup):
    admin, user, p101, _ = setup
    admin.post(f"/telefone/{p101}/loeschen")
    assert db.row(_conn(admin), "SELECT extension_id FROM app_user WHERE username = 'stephie'")["extension_id"] is None
    assert "noch kein Telefon zugeordnet" in user.get("/mein-telefon").text
    assert user.post("/mein-telefon/umleitung", data={"target": "101"}).text.count("Dir ist kein Telefon zugeordnet.") == 1


def test_cli_admin(client, monkeypatch):  # noqa: F811
    from homepbx import cli
    monkeypatch.setenv("HOMEPBX_DATA", str(client.cfg.data_dir))
    auth.create_user(_conn(client), "kind", PW, 0)
    assert cli.main(["admin", "kind"]) == 0
    assert db.row(_conn(client), "SELECT is_admin FROM app_user WHERE username = 'kind'")["is_admin"] == 1
    assert cli.main(["admin", "gibtsnicht"]) == 1


def test_backup_restore_relinks_phone_by_number(tmp_path):
    k1, k2 = tmp_path / "k1", tmp_path / "k2"
    v1, v2 = Vault(k1), Vault(k2)
    src = db.connect(tmp_path / "a.sqlite3"); db.init(src)
    # in der Sicherung: 102 hat id 1, 101 hat id 2
    for i, n in ((1, "102"), (2, "101")):
        src.execute("INSERT INTO extension(id, internal_number, name, sip_username, sip_password) VALUES (?,?,?,?,?)",
                    (i, n, n, n, v1.encrypt("pw")))
    src.commit()
    data = backup.create(src, k1, tmp_path / "s", "geheim-123")
    dst = db.connect(tmp_path / "b.sqlite3"); db.init(dst)
    # laufende Anlage: 101 hat id 1, 103 hat id 3
    for i, n in ((1, "101"), (3, "103")):
        dst.execute("INSERT INTO extension(id, internal_number, name, sip_username, sip_password) VALUES (?,?,?,?,?)",
                    (i, n, n, n, v2.encrypt("pw")))
    dst.execute("INSERT INTO app_user(username, password_hash, is_admin, extension_id) VALUES ('a', 'x', 0, 1)")
    dst.execute("INSERT INTO app_user(username, password_hash, is_admin, extension_id) VALUES ('b', 'x', 0, 3)")
    dst.commit()
    backup.restore(data, "geheim-123", dst, v2, tmp_path / "s2")
    links = {u["username"]: u["extension_id"] for u in db.rows(dst, "SELECT * FROM app_user")}
    assert links == {"a": 2, "b": None}  # 101 jetzt id 2; 103 gibt es in der Sicherung nicht


def _row(src, dst, channel, dstchannel, start, disp="ANSWERED", billsec=10, lastapp="Dial"):
    t = datetime(2026, 12, 10, *start)
    return {"src": src, "dst": dst, "channel": channel, "dstchannel": dstchannel, "lastapp": lastapp,
            "start": t, "end": t, "billsec": billsec, "disposition": disp}


def test_phone_calls_from_cdr():
    phones = {"101", "102"}
    rows = [
        # eingehend, 101 nimmt ab
        _row("0170111", "s", "PJSIP/trunk1-n1-01", "PJSIP/101-02", (9, 0)),
        # eingehend an Gruppe, 102 nimmt ab, 101 klingelte nur
        _row("0170222", "s", "PJSIP/trunk1-n1-03", "PJSIP/101-04", (10, 0), "NO ANSWER", 0),
        _row("0170222", "s", "PJSIP/trunk1-n1-03", "PJSIP/102-05", (10, 0)),
        # 101 ruft raus
        _row("101", "0301234", "PJSIP/101-06", "PJSIP/trunk1-n1-07", (11, 0)),
        # 102 ruft 101 intern
        _row("102", "101", "PJSIP/102-08", "PJSIP/101-09", (12, 0)),
        # betrifft 101 nicht
        _row("102", "0309999", "PJSIP/102-10", "PJSIP/trunk1-n1-11", (13, 0)),
    ]
    calls = stats.phone_calls(rows, "101", phones)
    got = [(c["direction"], c["other"], c["result"]) for c in calls]
    assert got == [
        ("intern", "102", "angenommen"),
        ("ausgehend", "0301234", "angenommen"),
        ("eingehend", "0170222", "anderes Telefon hat abgenommen"),
        ("eingehend", "0170111", "angenommen"),
    ]


# ---------------------------------------------------------------- Anrufliste bei Wiedervergabe

def _cdr_line(src, dst, chan, dstchan, when, disp="ANSWERED", billsec=20):
    t = when.strftime("%Y-%m-%d %H:%M:%S")
    return (f'"","{src}","{dst}","ext-local","","{chan}","{dstchan}","Dial","","{t}","{t}","{t}",'
            f'"{billsec}","{billsec}","{disp}","DOCUMENTATION",""\n')


def test_new_owner_does_not_see_previous_calls(setup):
    """Telefon 101 wird gelöscht und neu für jemand anderen angelegt: der Neue sieht nichts vom Vorgänger."""
    from datetime import timedelta
    admin, user, p101, _ = setup
    old = datetime.now() - timedelta(days=2)
    admin.cfg.cdr_file.write_text(_cdr_line("101", "0301111111", "PJSIP/101-01", "PJSIP/trunk1-n1-02", old))
    # Stephie war vorher schon zugeordnet – aber erst seit eben: auch sie sieht den alten Anruf nicht
    assert "0301111111" not in user.get("/mein-telefon").text
    # Nummer wird neu vergeben
    admin.post(f"/telefone/{p101}/loeschen")
    new101 = _phone(admin, "101", "Max")
    admin.post("/benutzer", data={"username": "max", "password": PW, "password2": PW,
                                  "role": "benutzer", "extension_id": str(new101)})
    maxc = _login(admin.app, "max")
    with open(admin.cfg.cdr_file, "a") as fh:
        fh.write(_cdr_line("101", "0302222222", "PJSIP/101-03", "PJSIP/trunk1-n1-04",
                           datetime.now() + timedelta(seconds=5)))
    page = maxc.get("/mein-telefon").text
    assert "0302222222" in page and "0301111111" not in page
    # Administratoren sehen weiter alles
    calls = admin.get("/anrufe").text
    assert "0301111111" in calls and "0302222222" in calls


def test_reassigning_user_restarts_history(setup):
    from datetime import timedelta
    admin, user, p101, p102 = setup
    since0 = db.row(_conn(admin), "SELECT extension_since FROM app_user WHERE username='stephie'")["extension_since"]
    assert since0 > 0
    uid = db.row(_conn(admin), "SELECT id FROM app_user WHERE username='stephie'")["id"]
    _conn(admin).execute("UPDATE app_user SET extension_since = 1 WHERE id = ?", (uid,))
    _conn(admin).commit()
    # gleiches Telefon erneut gespeichert: Zeitpunkt bleibt
    admin.post(f"/benutzer/{uid}/rolle", data={"role": "benutzer", "extension_id": str(p101)})
    assert db.row(_conn(admin), "SELECT extension_since FROM app_user WHERE id=?", (uid,))["extension_since"] == 1
    # anderes Telefon: neuer Zeitpunkt
    admin.post(f"/benutzer/{uid}/rolle", data={"role": "benutzer", "extension_id": str(p102)})
    assert db.row(_conn(admin), "SELECT extension_since FROM app_user WHERE id=?", (uid,))["extension_since"] > 1


def test_migration_sets_since_for_existing_assignments(tmp_path):
    conn = sqlite3.connect(tmp_path / "alt.sqlite3")
    conn.executescript("""
        CREATE TABLE extension (id INTEGER PRIMARY KEY, internal_number TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
            sip_username TEXT NOT NULL UNIQUE, sip_password TEXT NOT NULL);
        INSERT INTO extension(id, internal_number, name, sip_username, sip_password) VALUES (1,'101','x','101','p');
        CREATE TABLE app_user (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, last_login INTEGER,
            extension_id INTEGER REFERENCES extension(id) ON DELETE SET NULL);
        INSERT INTO app_user(username, password_hash, is_admin, extension_id) VALUES ('s', 'x', 0, 1);
        INSERT INTO app_user(username, password_hash) VALUES ('admin', 'x');
    """)
    conn.commit()
    conn.close()
    c = db.connect(tmp_path / "alt.sqlite3")
    db.init(c)
    rows = {u["username"]: u["extension_since"] for u in db.rows(c, "SELECT * FROM app_user")}
    assert rows["s"] > 1_700_000_000 and rows["admin"] == 0
    db.init(c)  # zweiter Start ändert nichts mehr
    assert db.row(c, "SELECT extension_since FROM app_user WHERE username='s'")["extension_since"] == rows["s"]


def test_phone_calls_since():
    phones = {"101"}
    rows = [_row("101", "0301", "PJSIP/101-01", "PJSIP/trunk1-n1-02", (9, 0)),
            _row("101", "0302", "PJSIP/101-03", "PJSIP/trunk1-n1-04", (12, 0))]
    got = [c["other"] for c in stats.phone_calls(rows, "101", phones, since=datetime(2026, 12, 10, 10, 0))]
    assert got == ["0302"]
