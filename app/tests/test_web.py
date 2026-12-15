import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from homepbx.config import Config
from homepbx.web import create_app, to_e164

from .conftest import PROVIDERS


@pytest.fixture
def client(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "data",
        asterisk_dir=tmp_path / "asterisk",
        providers_dir=PROVIDERS,
        cdr_file=tmp_path / "Master.csv",
        ami_host="127.0.0.1",
        ami_port=1,  # nicht erreichbar: Asterisk laeuft im Test nicht
        ami_user="homepbx",
        ami_secret_file=tmp_path / "none",
        asterisk_log=tmp_path / "messages.log",
        sip_trace_log=tmp_path / "homepbx-sip.log",
        sounds_dir=tmp_path / "sounds",
        voicemail_dir=tmp_path / "vm",
        fax_dir=tmp_path / "fax",
        bin_dir=tmp_path / "bin",
    )
    app = create_app(cfg)
    c = TestClient(app)
    c.cfg = cfg
    key = cfg.setup_key_file.read_text().strip()
    r = c.post("/einrichten", data={"username": "admin", "password": "sehr-geheim-1", "password2": "sehr-geheim-1",
                                    "setup_key": key})
    assert r.status_code == 200
    return c


def test_to_e164():
    assert to_e164("030 5550104", "49", "30") == "+49305550104"
    assert to_e164("+49 30 5550104", "49", "") == "+49305550104"
    assert to_e164("0049 30 5550104", "49", "") == "+49305550104"
    assert to_e164("5550104", "49", "30") == "+49305550104"


def test_pages_render_empty(client):
    for url in ["/", "/leitungen", "/leitungen/neu", "/leitungen/neu?vorlage=custom", "/telefone", "/telefone/neu",
                "/gruppen", "/gruppen/neu", "/externe-ziele", "/eingehend", "/ausgehend", "/anrufe", "/einstellungen",
                "/mailboxen", "/mailboxen/neu", "/sprachmenues", "/sprachmenues/neu", "/zeitplaene",
                "/zeitplaene/neu", "/ansagen", "/fax"]:
        r = client.get(url)
        assert r.status_code == 200, url
    assert "Asterisk ist gerade nicht erreichbar" in client.get("/").text


def _id_from(location: str) -> int:
    return int(re.search(r"/(\d+)", location).group(1))


def test_full_flow_and_apply(client):
    r = client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Telekom",
                                             "auth_password": "streng-geheim",
                                             "numbers": "030 5550104\n030 5550101"},
                    follow_redirects=False)
    assert r.status_code == 303
    trunk_id = _id_from(r.headers["location"])
    page = client.get(f"/leitungen/{trunk_id}").text
    assert "0305550104" in page and "streng-geheim" not in page

    r = client.post("/telefone/neu", data={"internal_number": "200", "name": "Zoiper Mac", "device_kind": "zoiper",
                                           "outbound_number_id": "1", "ring_seconds": "30", "max_contacts": "1",
                                           "enabled": "on"}, follow_redirects=False)
    ext_id = _id_from(r.headers["location"])
    detail = client.get(f"/telefone/{ext_id}").text
    assert "Zugangsdaten" in detail
    # doppelte interne Nummer wird abgelehnt
    r = client.post("/telefone/neu", data={"internal_number": "200", "name": "X"})
    assert "schon vergeben" in r.text

    client.post("/gruppen/neu", data={"name": "Alle", "internal_number": "600", "members": [str(ext_id)],
                                      "strategy": "all", "ring_seconds": "20", "fallback": "hangup:"})
    client.post("/externe-ziele", data={"name": "Handy", "number": "0170 0000000", "via_number_id": "1"})
    client.post("/eingehend/1", data={"target": f"extension:{ext_id}"})
    client.post("/eingehend/2", data={"target": "ring_group:1"})
    client.post("/regeln", data={"match": "anonymous", "prefix": "", "number_id": "", "target": "hangup:"})

    assert "Änderungen anwenden" in client.get("/").text
    r = client.post("/anwenden")
    assert r.status_code == 200
    assert "konnte nicht neu geladen werden" in r.text  # kein Asterisk im Test

    pjsip = (client.cfg.asterisk_dir / "pjsip.conf").read_text()
    ext = (client.cfg.asterisk_dir / "extensions.conf").read_text()
    assert "client_uri=sip:+49305550104@tel.t-online.de" in pjsip
    assert "password=streng-geheim" in pjsip
    assert "[200]" in pjsip
    assert "exten => +49305550104,1,Goto(in-n1,s,1)" in ext
    assert "Goto(ext-local,200,1)" in ext
    assert "Goto(ring-groups,g1,1)" in ext
    # Passwort steht verschluesselt in der Datenbank
    raw = (client.cfg.data_dir / "homepbx.sqlite3").read_bytes()
    assert b"streng-geheim" not in raw
    # Dateien nur fuer Eigentuemer und Gruppe lesbar
    assert oct((client.cfg.asterisk_dir / "pjsip.conf").stat().st_mode & 0o777) == "0o640"


def test_apply_blocks_on_errors(client):
    client.post("/leitungen/neu", data={"provider_template": "telekom", "auth_password": "x",
                                        "numbers": "030 5550104"})
    client.post("/gruppen/neu", data={"name": "Leer", "strategy": "all", "ring_seconds": "20", "fallback": "hangup:"})
    r = client.post("/anwenden")
    assert "keine Telefone" in r.text
    assert not (client.cfg.asterisk_dir / "pjsip.conf").exists()


def test_password_unchanged_when_empty(client):
    client.post("/leitungen/neu", data={"provider_template": "telekom", "auth_password": "alt", "numbers": ""})
    client.post("/leitungen/1", data={"name": "Telekom", "enabled": "on", "auth_password": ""})
    from homepbx import db
    row = db.row(client.app.state.conn, "SELECT auth_password FROM trunk WHERE id = 1")
    assert client.app.state.vault.decrypt(row["auth_password"]) == "alt"


def test_calls_page_reads_cdr(client):
    client.cfg.cdr_file.write_text(
        '"","100","+49305550104","in-n1","""Max"" <100>","PJSIP/100-1","PJSIP/200-2","Dial","PJSIP/200,30",'
        '"2026-12-09 11:22:37","2026-12-09 11:22:40","2026-12-09 11:22:43",6,3,"ANSWERED","DOCUMENTATION","",""\n'
    )
    page = client.get("/anrufe").text
    assert "angenommen" in page and "0305550104" in page  # Nummern lesbar (wie im Telefonbuch)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg fehlt")
def test_etappe3_flow(client, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr("homepbx.mailer.send_test", lambda cfg, to, language=None: sent.append((cfg, to)))
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Telekom", "auth_password": "x",
                                        "numbers": "030 5550101\n030 5550104"})
    client.post("/telefone/neu", data={"internal_number": "102", "name": "Büro", "outbound_number_id": "1",
                                       "enabled": "on"})
    # Audiodatei hochladen
    src = tmp_path / "hallo.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    str(src)], check=True)
    r = client.post("/audio", data={"name": "Begrüßung"}, files={"file": ("hallo.mp3", src.read_bytes(), "audio/mpeg")})
    assert "hochgeladen" in r.text
    assert client.get("/audio/1/anhoeren").status_code == 200
    r = client.post("/audio", data={"name": "Kaputt"}, files={"file": ("x.mp3", b"kein ton", "audio/mpeg")})
    assert "umwandeln" in r.text
    assert db_count(client, "audio") == 1

    # Mailbox, Ansage, Sprachmenü, Zeitplan, Fax
    r = client.post("/mailboxen/neu", data={"number": "800", "name": "Familie", "email": "a@example.test",
                                            "attach": "on", "greeting_audio_id": "1"}, follow_redirects=False)
    assert r.headers["location"].startswith("/mailboxen/1")
    assert "Familie" in client.get("/mailboxen/1").text
    client.post("/ansagen", data={"name": "Urlaub", "audio_id": "1", "then": "voicemail:1"})
    client.post("/sprachmenues/neu", data={"name": "Hauptmenü", "audio_id": "1", "key_1": "extension:1",
                                           "key_2": "voicemail:1", "key_3": "", "timeout": "5", "retries": "2",
                                           "timeout_target": "voicemail:1"})
    page = client.get("/sprachmenues").text
    assert '<span class="fl-key">1</span>' in page and "102 Büro" in page
    assert '<span class="fl-key">2</span>' in page and "800 Familie" in page
    client.post("/zeitplaene/neu", data={"name": "Bürozeiten", "mode": "auto",
                                         "days_0": ["mon", "fri"], "start_0": "08:00", "end_0": "18:00",
                                         "days_1": [], "start_1": "", "end_1": "",
                                         "open_target": "ivr:1", "closed_target": "announcement:1"})
    assert '<span class="li-days">Mo, Fr</span> 08:00–18:00' in client.get("/zeitplaene").text
    client.post("/fax", data={"name": "Fax", "email": "fax@example.test"})
    client.post("/eingehend/1", data={"target": "time_plan:1"})
    client.post("/eingehend/2", data={"target": "fax:1"})
    client.post("/telefone/1", data={"name": "Büro", "outbound_number_id": "1", "noanswer": "voicemail:1",
                                     "mailbox_id": "1", "enabled": "on"})

    # E-Mail-Einstellungen: Passwort wird nicht angezeigt
    client.post("/einstellungen/mail", data={"smtp_host": "smtp.example.test", "smtp_port": "587",
                                             "smtp_security": "starttls", "smtp_user": "u",
                                             "smtp_password": "mail-geheim", "smtp_from": "telefon@example.test"})
    page = client.get("/einstellungen").text
    assert "mail-geheim" not in page and "gespeichert" in page
    r = client.post("/einstellungen/mail/test", data={"to": "max@example.test"})
    assert "Test-E-Mail" in r.text and sent[0][0]["password"] == "mail-geheim"

    r = client.post("/anwenden")
    assert "konnte nicht neu geladen werden" in r.text, r.text
    files = {p.name for p in client.cfg.asterisk_dir.iterdir()}
    assert {"voicemail.conf", "mail.json", "extensions.conf"} <= files
    ext = (client.cfg.asterisk_dir / "extensions.conf").read_text()
    assert "Goto(time-plans,t1,1)" in ext and "VoiceMail(800@homepbx,s)" in ext
    assert str(client.cfg.sounds_dir / "audio-1") in ext

    for url in ["/sprachmenues/1", "/zeitplaene/1", "/mailboxen", "/mailboxen/1", "/fax", "/ansagen", "/telefone/1",
                "/eingehend"]:
        assert client.get(url).status_code == 200, url
    assert 'value="mon" checked' in client.get("/zeitplaene/1").text
    assert "Zeitplan: Bürozeiten" in client.get("/eingehend").text or "Bürozeiten" in client.get("/eingehend").text

    # Datei in Benutzung kann nicht gelöscht werden
    r = client.post("/audio/1/loeschen")
    assert "noch verwendet" in r.text


def db_count(client, table):
    return client.app.state.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_phone_server_setting(client):
    client.post("/einstellungen", data={"phone_server": "192.168.30.116"})
    r = client.post("/telefone/neu", data={"internal_number": "200", "name": "Z", "enabled": "on"})
    assert "<code>192.168.30.116</code>" in r.text


def test_voicemail_remove_failure_is_reported(client, monkeypatch):
    import homepbx.web as web

    class FakeAMI:
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def action(self, fields):
            return {"Response": "Success", "Message": "Message remove failed"}

    monkeypatch.setattr(web, "AMI", FakeAMI)
    d = client.cfg.voicemail_dir / "800" / "INBOX"
    d.mkdir(parents=True)
    (d / "msg0000.txt").write_text("[message]\norigtime=1\nduration=3\nmsg_id=1-1\n")
    client.post("/mailboxen/neu", data={"number": "800", "name": "X"})
    r = client.post("/mailboxen/1/nachricht/INBOX/msg0000/loeschen")
    assert "Löschen nicht möglich" in r.text


def test_icon_und_favicon(client):
    page = client.get("/").text
    assert 'rel="icon" href="/static/icon.svg"' in page
    assert 'rel="apple-touch-icon"' in page
    client.cookies.clear()
    for f in ("icon.svg", "favicon-32.png", "apple-touch-icon.png", "icon-512.png"):
        assert client.get(f"/static/{f}").status_code == 200


def test_leitungen_zeigt_nummern_mit_ziel_und_telefonen(client):
    r = client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Telekom",
                                             "auth_password": "streng-geheim", "numbers": "030 5550101"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/telefone/neu", data={"internal_number": "102", "name": "Büro", "outbound_number_id": "1",
                                            "ring_seconds": "30"}, follow_redirects=False)
    page = client.get("/leitungen").text
    assert "030 5550101" in page or "5550101" in page
    assert "tel.t-online.de" in page            # Server der Leitung
    assert "Bei Anruf" in page and "Auflegen" in page
    assert "102 Büro" in page                   # ruft mit dieser Nummer nach außen an
    assert "Asterisk ist gerade nicht erreichbar" in page


def test_fax_loeschen(client):
    fax_dir = client.cfg.fax_dir
    fax_dir.mkdir(parents=True, exist_ok=True)
    f = fax_dir / "fax-20261210-120000-1.2.pdf"
    f.write_bytes(b"%PDF-1.4")
    page = client.get("/fax").text
    assert "/fax/datei/fax-20261210-120000-1.2.pdf/loeschen" in page and "data-confirm" in page
    r = client.post("/fax/datei/fax-20261210-120000-1.2.pdf/loeschen", follow_redirects=False)
    assert r.status_code == 303 and "Fax%20gel" in r.headers["location"]
    assert not f.exists()
    # fremde oder fehlende Dateien: nicht gefunden, nichts gelöscht
    other = fax_dir / "geheim.pdf"
    other.write_bytes(b"x")
    assert client.post("/fax/datei/geheim.pdf/loeschen").status_code == 404
    assert client.post("/fax/datei/fax-gibtsnicht.pdf/loeschen").status_code == 404
    assert client.post("/fax/datei/..%2Fgeheim.pdf/loeschen").status_code == 404
    assert other.exists()


def test_ausgehend_zeigt_nummer_und_notruf_hinweis(client):
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Telekom",
                                         "auth_password": "streng-geheim", "numbers": "030 5550101"})
    client.post("/telefone/neu", data={"internal_number": "102", "name": "Büro", "outbound_number_id": "1",
                                        "ring_seconds": "30"})
    client.post("/telefone/neu", data={"internal_number": "103", "name": "Flur", "outbound_number_id": "",
                                        "ring_seconds": "30"})
    page = client.get("/ausgehend").text
    assert "102 Büro" in page and "nur intern" in page
    assert "nicht von 1 Telefon" in page            # 103 hat keine Nummer und kein Notruf-Ersatz
    client.post("/ausgehend/notruf", data={"number_id": "1"})
    assert "von allen Telefonen" in client.get("/ausgehend").text


def test_setup_help_per_device(client):
    kinds = [("yealink", "das Yealink-Telefon"), ("zoiper", "So richtest du Zoiper ein"),
             ("groundwire", "Generic SIP Account"), ("other", "Server / Domain / Registrar"),
             ("snom", "Identity 1"), ("fanvil", "Authentication Name"), ("grandstream", "Authenticate ID"),
             ("cisco_spa", "Use Auth ID"), ("gigaset", "Verbindungen"), ("yealink_dect", "Yealink-DECT-Basis"),
             ("fritzbox", "Eigene Rufnummern"), ("ata", "FXS"), ("phonerlite", "PhonerLite"),
             ("linphone", "SIP-Konto verwenden"), ("microsip", "Add Account")]
    for i, (kind, text) in enumerate(kinds):
        r = client.post("/telefone/neu", data={"internal_number": str(300 + i), "name": kind, "device_kind": kind, "ring_seconds": "30",
                                               "max_contacts": "1", "enabled": "on"}, follow_redirects=False)
        page = client.get(r.headers["location"]).text
        assert text in page and "<code>5060</code>" in page, kind
        assert "So richtest du das Gerät ein" not in page or kind == "other", kind
        assert "<code>%d</code>" % (300 + i) in page, kind


def test_device_kinds_listed_and_unknown_falls_back(client):
    page = client.get("/telefone/neu").text
    for kind in ("gigaset", "fritzbox", "phonerlite", "linphone", "microsip", "snom", "fanvil", "grandstream", "ata"):
        assert 'value="%s"' % kind in page
    r = client.post("/telefone/neu", data={"internal_number": "399", "name": "x", "device_kind": "gibtsnicht", "ring_seconds": "30",
                                           "max_contacts": "1", "enabled": "on"}, follow_redirects=False)
    assert "Anderes Gerät" in client.get("/telefone").text and r.status_code in (302, 303)


def test_phonebook_fetch_only_explained_for_yealink(client):
    page = client.get("/telefonbuch").text
    assert "nur für Yealink-Tischtelefone" in page


@pytest.fixture
def fake_asterisk(monkeypatch):
    """Erreichbares Asterisk: nimmt alle Befehle an und merkt sie sich (fail_on: Befehl -> Fehler)."""
    import homepbx.web as web
    from homepbx.ami import AMIError

    state = {"commands": [], "fail_on": set()}

    class FakeAMI:
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def command(self, cmd):
            state["commands"].append(cmd)
            if cmd in state["fail_on"]:
                raise AMIError("Fehler beim Laden")
            return ""

        def action(self, fields):
            return {"Response": "Success"}

    monkeypatch.setattr(web, "AMI", FakeAMI)
    return state
