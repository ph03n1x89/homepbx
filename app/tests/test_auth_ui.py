"""Anmeldung, Benutzerverwaltung, neue Seiten und SIP-Log."""
import pytest
from fastapi.testclient import TestClient

from homepbx import auth, siplog
from homepbx.web import create_app

from .test_web import client  # noqa: F401  (Fixture: eingeloggter Admin)


@pytest.fixture
def anon(client):  # noqa: F811
    """Zweiter Browser ohne Anmeldung, gleiche App."""
    c = TestClient(client.app)
    c.cfg = client.cfg
    return c


def test_password_hashing():
    h = auth.hash_password("sehr-geheim-1")
    assert h.startswith("scrypt$") and "sehr-geheim-1" not in h
    assert auth.verify_password("sehr-geheim-1", h)
    assert not auth.verify_password("falsch", h)
    assert not auth.verify_password("x", "kaputt")


def _fresh_cfg(tmp_path):
    from .test_web import Config, PROVIDERS

    return Config(data_dir=tmp_path / "d", asterisk_dir=tmp_path / "a", providers_dir=PROVIDERS,
                  cdr_file=tmp_path / "c", ami_host="127.0.0.1", ami_port=1, ami_user="x",
                  ami_secret_file=tmp_path / "s")


def test_first_start_requires_setup(tmp_path):
    cfg = _fresh_cfg(tmp_path)
    c = TestClient(create_app(cfg))
    r = c.get("/telefone", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/einrichten"
    assert "Einrichtungsschlüssel" in c.get("/einrichten").text
    key = cfg.setup_key_file.read_text().strip()
    assert len(auth._normalize_key(key)) == 16
    assert oct(cfg.setup_key_file.stat().st_mode & 0o777) == "0o600"
    r = c.post("/einrichten", data={"username": "max", "password": "kurz", "password2": "kurz", "setup_key": key})
    assert "mindestens 10 Zeichen" in r.text
    # Schlüssel klein geschrieben und ohne Bindestriche wird auch akzeptiert
    r = c.post("/einrichten", data={"username": "max", "password": "lang-genug-1", "password2": "lang-genug-1",
                                    "setup_key": key.replace("-", "").lower()})
    assert r.status_code == 200 and "Übersicht" in r.text
    assert not cfg.setup_key_file.exists()  # einmalig: nach der Einrichtung gelöscht
    # danach ist die Einrichtung gesperrt
    r = TestClient(c.app).get("/einrichten", follow_redirects=False)
    assert r.headers["location"] == "/login"


def test_setup_without_or_with_wrong_key_is_refused(tmp_path):
    cfg = _fresh_cfg(tmp_path)
    app = create_app(cfg)
    c = TestClient(app)
    data = {"username": "boese", "password": "lang-genug-1", "password2": "lang-genug-1"}
    r = c.post("/einrichten", data=data)
    assert "stimmt nicht" in r.text
    r = c.post("/einrichten", data={**data, "setup_key": "AAAA-BBBB-CCCC-DDDD"})
    assert "stimmt nicht" in r.text
    assert auth.user_count(app.state.conn) == 0
    # nach 5 Fehlversuchen wird gebremst – auch der richtige Schlüssel muss warten
    for _ in range(3):
        c.post("/einrichten", data={**data, "setup_key": "falsch"})
    r = c.post("/einrichten", data={**data, "setup_key": cfg.setup_key_file.read_text().strip()})
    assert "Fehlversuche" in r.text and auth.user_count(app.state.conn) == 0


def test_setup_parallel_requests_create_only_one_admin(tmp_path):
    import threading

    cfg = _fresh_cfg(tmp_path)
    app = create_app(cfg)
    key = cfg.setup_key_file.read_text().strip()
    results = []

    def run(name):
        r = TestClient(app).post("/einrichten", data={"username": name, "password": "lang-genug-1",
                                                      "password2": "lang-genug-1", "setup_key": key},
                                 follow_redirects=False)
        results.append(r.headers.get("location"))

    threads = [threading.Thread(target=run, args=(f"admin{i}",)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert auth.user_count(app.state.conn) == 1
    assert results.count("/") == 1


def test_first_user_is_inserted_only_once(tmp_path):
    from homepbx import db

    conn = db.connect(tmp_path / "x.sqlite3")
    db.init(conn)
    assert auth.create_first_user(conn, "a", "lang-genug-1")
    assert auth.create_first_user(conn, "b", "lang-genug-1") is None
    assert auth.user_count(conn) == 1


def test_existing_installation_needs_no_key_and_old_key_is_removed(tmp_path):
    cfg = _fresh_cfg(tmp_path)
    app = create_app(cfg)
    auth.create_user(app.state.conn, "admin", "lang-genug-1")
    assert cfg.setup_key_file.exists()
    create_app(cfg)  # Neustart des Dienstes
    assert not cfg.setup_key_file.exists()


def test_cli_password_removes_setup_key(tmp_path, monkeypatch):
    from homepbx import cli

    cfg = _fresh_cfg(tmp_path)
    create_app(cfg)
    assert cfg.setup_key_file.exists()
    monkeypatch.setenv("HOMEPBX_DATA", str(cfg.data_dir))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "lang-genug-1")
    assert cli.main(["passwort", "notfall"]) == 0
    assert not cfg.setup_key_file.exists()
    assert cli.main(["einrichtungsschluessel"]) == 1


def test_login_required_and_redirect_back(anon):
    r = anon.get("/telefone?x=1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/telefone%3Fx%3D1"
    assert anon.get("/static/style.css").status_code == 200
    r = anon.post("/login", data={"username": "admin", "password": "falsch", "next": "/telefone"})
    assert "falsch" in r.text
    r = anon.post("/login", data={"username": "admin", "password": "sehr-geheim-1", "next": "/telefone"},
                  follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/telefone"
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    # offene Weiterleitung auf fremde Seiten ist nicht möglich
    r = anon.post("/login", data={"username": "admin", "password": "sehr-geheim-1", "next": "//evil.example"},
                  follow_redirects=False)
    assert r.headers["location"] == "/"


def test_login_throttle(anon):
    for _ in range(5):
        anon.post("/login", data={"username": "admin", "password": "falsch"})
    r = anon.post("/login", data={"username": "admin", "password": "sehr-geheim-1"})
    assert "Zu viele Fehlversuche" in r.text


def test_logout(client):  # noqa: F811
    client.post("/abmelden")
    assert client.get("/", follow_redirects=False).status_code == 303


def test_cross_site_post_blocked(client):  # noqa: F811
    r = client.post("/telefone/neu", data={"internal_number": "300", "name": "X"},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/telefone/neu", data={"internal_number": "300", "name": "X", "enabled": "on"},
                    headers={"Origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 303


def test_user_management(client, anon):  # noqa: F811
    r = client.post("/benutzer", data={"username": "anna", "password": "auch-geheim-2", "password2": "auch-geheim-2"})
    assert "angelegt" in r.text and "anna" in r.text
    r = client.post("/benutzer", data={"username": "Anna", "password": "auch-geheim-2", "password2": "auch-geheim-2"})
    assert "gibt es schon" in r.text
    # selbst sperren/löschen geht nicht
    assert "nicht selbst" in client.post("/benutzer/1/sperren").text
    assert "nicht selbst" in client.post("/benutzer/1/loeschen").text
    # anna meldet sich an, wird gesperrt und fliegt raus
    anon.post("/login", data={"username": "anna", "password": "auch-geheim-2"})
    assert anon.get("/", follow_redirects=False).status_code == 200
    assert "gesperrt" in client.post("/benutzer/2/sperren").text
    assert anon.get("/", follow_redirects=False).status_code == 303
    client.post("/benutzer/2/sperren")
    r = client.post("/benutzer/2/passwort", data={"password": "neu-und-lang-3", "password2": "neu-und-lang-3"})
    assert "Passwort gesetzt" in r.text
    assert "gelöscht" in client.post("/benutzer/2/loeschen").text


def test_own_password_change(client):  # noqa: F811
    r = client.post("/konto", data={"current": "falsch", "password": "neu-und-lang-3", "password2": "neu-und-lang-3"})
    assert "stimmt nicht" in r.text
    r = client.post("/konto", data={"current": "sehr-geheim-1", "password": "neu-und-lang-3",
                                    "password2": "neu-und-lang-3"})
    assert "Passwort geändert" in r.text
    assert client.get("/", follow_redirects=False).status_code == 200  # eigene Sitzung bleibt


def test_layout_and_new_edit_pages(client):  # noqa: F811
    page = client.get("/").text
    assert 'class="sidebar"' in page and "Rufnummern angemeldet" in page and "admin" in page
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "T", "auth_password": "x",
                                        "numbers": "030 5550104"})
    for url in ["/externe-ziele/neu", "/ansagen/neu", "/fax/neu", "/benutzer", "/konto", "/protokolle/sip",
                "/protokolle/sip?ansicht=mitschnitt"]:
        assert client.get(url).status_code == 200, url
    client.post("/externe-ziele", data={"name": "Handy", "number": "0170 1", "via_number_id": "1"})
    assert "Handy" in client.get("/externe-ziele/1").text
    client.post("/fax", data={"name": "Fax Büro", "email": "fax@example.test"})
    assert "fax@example.test" in client.get("/fax/1").text
    client.post("/ansagen", data={"name": "Urlaub", "audio_id": "", "then": "hangup:"})
    assert "Urlaub" in client.get("/ansagen/1").text


SAMPLE_LOG = """[Dec  9 15:01:02] VERBOSE[123] res_pjsip_logger.c: <--- Transmitting SIP request (512 bytes) to TCP:217.0.0.1:5060 --->
REGISTER sip:tel.t-online.de SIP/2.0
Call-ID: abc123
CSeq: 2 REGISTER
Authorization: Digest username="anonymous@t-online.de", realm="x", nonce="n", response="0123456789abcdef"

[Dec  9 15:01:02] VERBOSE[123] res_pjsip_logger.c: <--- Received SIP response (300 bytes) from TCP:217.0.0.1:5060 --->
SIP/2.0 200 OK
Call-ID: abc123
CSeq: 2 REGISTER

[Dec  9 15:01:10] VERBOSE[123] res_pjsip_logger.c: <--- Transmitting SIP request (300 bytes) to UDP:192.168.20.85:5060 --->
OPTIONS sip:200@192.168.20.85 SIP/2.0
CSeq: 5 OPTIONS

[Dec  9 15:01:11] WARNING[99] res_pjsip_outbound_registration.c: Registration to 'sip:tel.t-online.de' failed
[Dec  9 15:01:12] NOTICE[99] pbx.c: something else entirely
"""


def test_sip_trace_parsing_and_masking():
    msgs = siplog.parse_trace(SAMPLE_LOG)
    assert [m["dir"] for m in msgs] == ["→", "←", "→"]
    assert msgs[0]["method"] == "REGISTER" and msgs[1]["status"] == "200 OK" and msgs[1]["cseq"] == "REGISTER"
    assert "0123456789abcdef" not in msgs[0]["text"] and 'response="***"' in msgs[0]["text"]
    assert len(siplog.filter_trace(msgs)) == 2  # OPTIONS ausgeblendet
    assert len(siplog.filter_trace(msgs, hide_options=False)) == 3
    assert len(siplog.filter_trace(msgs, "192.168.20.85", hide_options=False)) == 1


def test_sip_events(tmp_path):
    log = tmp_path / "messages.log"
    log.write_text(SAMPLE_LOG)
    ev = siplog.events(log)
    assert ev[0]["level"] == "WARNING" and "Registration" in ev[0]["text"]
    assert all("something else" not in e["text"] for e in ev)
    assert any("something else" in e["text"] for e in siplog.events(log, only_sip=False))
    assert siplog.events(log, level="WARNING")[0]["level"] == "WARNING"


def test_sip_trace_offset_and_download(client):  # noqa: F811
    log = client.cfg.sip_trace_log
    log.write_text("[Dec  9 14:00:00] VERBOSE[1] res_pjsip_logger.c: <--- Received SIP request (1 bytes) from UDP:1.2.3.4:5060 --->\nINVITE sip:alt SIP/2.0\n\n")
    client.app.state.conn.execute("UPDATE setting SET value = ? WHERE key = 'sip_trace_offset'", (str(log.stat().st_size),))
    client.app.state.conn.commit()
    with open(log, "a") as fh:
        fh.write(SAMPLE_LOG)
    page = client.get("/protokolle/sip?ansicht=mitschnitt").text
    assert "REGISTER" in page and "sip:alt" not in page
    txt = client.get("/protokolle/sip/mitschnitt.txt").text
    assert "0123456789abcdef" not in txt and "sip:alt" not in txt
    # Start ohne Asterisk meldet einen Fehler statt abzustürzen
    assert "konnte nicht starten" in client.post("/protokolle/sip/start").text


def test_de_time():
    from homepbx import siplog
    assert siplog.de_time("Dec  9 15:16:51") == "09.12. 15:16:51"
    assert siplog.de_time("2026-12-09 15:16:51") == "2026-12-09 15:16:51"


def test_calls_show_target_names(client):
    from homepbx import db
    conn = client.app.state.conn
    conn.execute("INSERT INTO mailbox (id, number, name) VALUES (7, '800', 'Familie')")
    conn.commit()
    client.cfg.cdr_file.write_text(
        '"","0171","m7","vm-boxes","","PJSIP/t-1","","VoiceMail","800@homepbx,s",'
        '"2026-12-09 11:22:37","2026-12-09 11:22:40","2026-12-09 11:22:43",6,3,"ANSWERED","DOCUMENTATION","",""\n'
    )
    page = client.get("/anrufe").text
    assert "Mailbox 800 Familie" in page


def test_ivr_unassigned_keys_stay_unassigned(client):
    import re
    client.post("/telefone/neu", data={"internal_number": "102", "name": "Büro", "ring_seconds": "30",
                                       "max_contacts": "1", "enabled": "on", "noanswer_mode": "hangup"})
    p = {"name": "Menü", "audio_id": "", "timeout": "5", "retries": "2", "timeout_target": "hangup:"}
    for k in "0123456789*#":
        p[f"key_{k}"] = "extension:1" if k == "2" else ""
    r = client.post("/sprachmenues/neu", data=p)
    page = r.text
    sel = re.search(r'<select name="key_3"[^>]*>(.*?)</select>', page, re.S).group(1)
    assert re.search(r'<option value="" selected>', sel)
    sel2 = re.search(r'<select name="key_2"[^>]*>(.*?)</select>', page, re.S).group(1)
    assert re.search(r'<option value="extension:1" selected>', sel2)
    # Reihenfolge bleibt: Telefone vor Externe Ziele
    assert page.index("Telefone") < page.index("Sonstiges")
