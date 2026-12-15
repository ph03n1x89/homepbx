from datetime import time as dtime

import pytest

from homepbx import linewatch

from .test_web import client  # noqa: F401  (Fixture)

MIN5 = 300


def line(status, id="n1"):
    return {"id": id, "kind": "line", "name": "030 5550104 (Fax)", "status": status, "threshold": MIN5}


def phone(status, id="p1"):
    return {"id": id, "kind": "phone", "name": "101 iPhone", "status": status, "threshold": MIN5}


def test_kurzer_aussetzer_meldet_nichts():
    st, down, up = linewatch.evaluate([line("Unregistered")], {}, 1000)
    assert not down and not up and st["n1"]["down_since"] == 1000
    st, down, up = linewatch.evaluate([line("Registered")], st, 1100)
    assert not down and not up and st == {}


def test_ausfall_einmal_melden_dann_entwarnung():
    st, down, _ = linewatch.evaluate([line("Rejected")], {}, 1000)
    st, down, _ = linewatch.evaluate([line("Rejected")], st, 1300)
    assert [d["id"] for d in down] == ["n1"] and down[0]["down_since"] == 1000
    linewatch.mark_alerted(st, down)
    st, down, up = linewatch.evaluate([line("Rejected")], st, 1600)
    assert not down and not up
    st, down, up = linewatch.evaluate([line("Registered")], st, 2000)
    assert [u["id"] for u in up] == ["n1"] and st == {}


def test_entwarnung_aufgeschoben_kommt_spaeter():
    st = {"n1": {"down_since": 1000, "alerted": True, "status": "Rejected"}}
    st, _, up = linewatch.evaluate([line("Registered")], st, 2000)
    linewatch.defer_up(st, up)
    st, _, up = linewatch.evaluate([line("Registered")], st, 2030)
    assert [u["id"] for u in up] == ["n1"] and up[0]["down_since"] == 1000


def test_geloeschte_nummer_faellt_heraus():
    st, _, _ = linewatch.evaluate([line("Rejected")], {}, 1000)
    st, down, up = linewatch.evaluate([], st, 2000)
    assert st == {} and not down and not up


def test_wechsel_fuer_verlauf():
    last, ch = linewatch.changes([line("Registered"), phone("Avail")], {}, 1000)
    assert ch == []  # erstes Auftauchen zählt nicht
    last, ch = linewatch.changes([line("Rejected"), phone("Avail")], last, 1030)
    assert [(c["id"], c["ok"], c["prev_since"]) for c in ch] == [("n1", False, 1000)]
    last, ch = linewatch.changes([line("Unregistered"), phone("nicht verbunden")], last, 1060)
    assert [(c["id"], c["ok"]) for c in ch] == [("p1", False)]  # Rejected → Unregistered ist kein Wechsel
    last, ch = linewatch.changes([line("Registered"), phone("NonQual")], last, 1090)
    assert {(c["id"], c["ok"], c["prev_since"]) for c in ch} == {("n1", True, 1030), ("p1", True, 1060)}


def test_verlauf_datei(tmp_path):
    f = tmp_path / "v.jsonl"
    linewatch.append_history(f, [{"ts": 1, "id": "n1"}, {"ts": 2, "id": "n1"}])
    assert [e["ts"] for e in linewatch.read_history(f)] == [2, 1]


def test_ruhezeit():
    assert linewatch.in_quiet_time(dtime(23, 0), "22:00", "07:00")
    assert linewatch.in_quiet_time(dtime(6, 59), "22:00", "07:00")
    assert not linewatch.in_quiet_time(dtime(7, 0), "22:00", "07:00")
    assert linewatch.in_quiet_time(dtime(13, 0), "12:00", "14:00")
    assert not linewatch.in_quiet_time(dtime(13, 0), "", "")


def test_mailtexte():
    fmt = lambda ts: "10.12. 21:00"  # noqa: E731
    m = linewatch.down_message("pbx@example.de", "du@example.de", [{**line("Rejected"), "down_since": 0}], 600, fmt)
    assert m["Subject"] == "HomePBX: Leitung 030 5550104 (Fax) ist abgemeldet"
    assert "vom Anbieter abgelehnt" in m.get_content() and "10 Minuten" in m.get_content()
    m = linewatch.down_message("pbx@example.de", "du@example.de", [{**phone("Unavail"), "down_since": 0}], 600, fmt)
    assert m["Subject"] == "HomePBX: Telefon 101 iPhone ist nicht erreichbar" and "klingelt" in m.get_content()
    m = linewatch.up_message("pbx@example.de", "du@example.de",
                             [{**line("Registered", "n1"), "down_since": 0}, {**phone("Avail"), "down_since": 0}],
                             4000, fmt)
    assert m["Subject"] == "HomePBX: 2 Leitungen/Telefone wieder da" and "1 Std. 6 Min." in m.get_content()


@pytest.fixture
def anlage(client, monkeypatch):  # noqa: F811
    import homepbx.web as web

    ast = {"regs": "", "contacts": ""}

    class FakeAMI:
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def command(self, cli):
            return ast["regs"] if cli == "pjsip show registrations" else ast["contacts"]

    sent = []
    monkeypatch.setattr(web, "AMI", FakeAMI)
    monkeypatch.setattr(web.mailer, "send", lambda cfg, msg, to: sent.append((msg, to)))
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Telekom",
                                         "auth_password": "streng-geheim", "numbers": "030 5550101"})
    client.post("/telefone/neu", data={"internal_number": "101", "name": "iPhone", "enabled": "on",
                                        "ring_seconds": "30"})
    client.post("/einstellungen/mail", data={"smtp_host": "smtp.example.de", "smtp_port": "587",
                                              "smtp_user": "pbx@example.de", "smtp_from": "pbx@example.de"})
    client.ast, client.sent = ast, sent
    client.ast["contacts"] = contact("Avail")
    return client


def reg(status):
    return f" trunk1-n1/sip:tel.t-online.de   trunk1-auth   {status}   (exp. 400s)"


def contact(status):
    return f"  Contact:  101/sip:101@192.168.20.5:5060;ob   abcdef {status}   12.3"


def benachrichtigen(c, **extra):
    data = {"alert_email": "du@example.de", "alert_line_down": "on", "alert_line_minutes": "5",
            "alert_line_up": "on", "alert_phone_minutes": "10", "alert_phone_up": "on", **extra}
    return c.post("/einstellungen/benachrichtigungen", data=data)


def test_ohne_adresse_nur_verlauf(anlage):
    wd = anlage.app.state.line_watchdog
    anlage.ast["regs"] = reg("Registered")
    wd(now=1000)
    anlage.ast["regs"] = reg("Rejected")
    wd(now=1030)
    wd(now=5000)
    assert anlage.sent == []
    page = anlage.get("/protokolle/erreichbarkeit").text
    assert "Leitung 030 5550101" in page or "5550101" in page
    assert "vom Anbieter abgelehnt" in page and "Gerade nicht erreichbar" in page


def test_warnung_und_entwarnung(anlage):
    assert "Benachrichtigungen gespeichert" in benachrichtigen(anlage).text
    wd = anlage.app.state.line_watchdog
    anlage.ast["regs"] = reg("Rejected")
    wd(now=1000)
    wd(now=1200)
    assert anlage.sent == []
    wd(now=1301)
    assert len(anlage.sent) == 1
    msg, to = anlage.sent[0]
    assert to == ["du@example.de"] and "abgemeldet" in msg["Subject"]
    assert "Mail verschickt" in anlage.get("/protokolle/erreichbarkeit").text
    wd(now=2000)
    assert len(anlage.sent) == 1
    anlage.ast["regs"] = reg("Registered")
    wd(now=2100)
    assert len(anlage.sent) == 2 and "wieder angemeldet" in anlage.sent[1][0]["Subject"]
    wd(now=2200)
    assert len(anlage.sent) == 2


def test_ohne_entwarnung(anlage):
    benachrichtigen(anlage, alert_line_up="")
    wd = anlage.app.state.line_watchdog
    anlage.ast["regs"] = reg("Rejected")
    wd(now=1000)
    wd(now=1400)
    anlage.ast["regs"] = reg("Registered")
    wd(now=1500)
    assert len(anlage.sent) == 1


def test_telefon_nur_wenn_ausgewaehlt(anlage):
    benachrichtigen(anlage)
    wd = anlage.app.state.line_watchdog
    anlage.ast["regs"] = reg("Registered")
    anlage.ast["contacts"] = ""
    wd(now=1000)
    wd(now=5000)
    assert anlage.sent == []
    benachrichtigen(anlage, alert_phones="1")
    wd(now=5030)
    assert len(anlage.sent) == 1 and anlage.sent[0][0]["Subject"] == "HomePBX: Telefon 101 iPhone ist nicht erreichbar"


def test_ruhezeit_verschiebt(anlage, monkeypatch):
    import homepbx.web as web

    benachrichtigen(anlage, alert_quiet_from="00:00", alert_quiet_to="23:59")
    wd = anlage.app.state.line_watchdog
    anlage.ast["regs"] = reg("Rejected")
    wd(now=1000)
    wd(now=1400)
    assert anlage.sent == []
    monkeypatch.setattr(web.linewatch, "in_quiet_time", lambda *a: False)
    wd(now=1430)
    assert len(anlage.sent) == 1


def test_asterisk_weg_zaehlt_als_ausfall(anlage, monkeypatch):
    import homepbx.web as web

    class Weg:
        def __init__(self, *a):
            raise OSError("Verbindung abgelehnt")

    benachrichtigen(anlage, alert_line_minutes="1")
    monkeypatch.setattr(web, "AMI", Weg)
    anlage.app.state.line_watchdog(now=1000)
    anlage.app.state.line_watchdog(now=1060)
    assert len(anlage.sent) == 1 and "Asterisk ist nicht erreichbar" in anlage.sent[0][0].get_content()


def test_einstellungen_pruefen(client):  # noqa: F811
    r = client.post("/einstellungen/benachrichtigungen", data={"alert_line_down": "on", "alert_email": ""})
    assert "Bitte eine E-Mail-Adresse" in r.text
    r = benachrichtigen(client, alert_line_minutes="0")
    assert "Minuten von 1 bis 1440" in r.text
    r = benachrichtigen(client, alert_quiet_from="22:00")
    assert "Beginn und Ende" in r.text
    r = benachrichtigen(client, alert_quiet_from="22:00", alert_quiet_to="07:00")
    assert "Mailserver" in r.text
    page = client.get("/einstellungen").text
    assert 'value="du@example.de"' in page and 'value="22:00"' in page


def _verlauf(anlage, n=7):
    wd = anlage.app.state.line_watchdog
    for i in range(n):  # abwechselnd weg / wieder da: je ein Wechsel
        anlage.ast["regs"] = reg("Rejected" if i % 2 == 0 else "Registered")
        wd(now=1000 + i * 100)


def test_erreichbarkeit_blaettern_und_filter(anlage):
    _verlauf(anlage)
    anlage.ast["contacts"] = ""
    page = anlage.get("/protokolle/erreichbarkeit?pro=20").text
    assert "von 6" in page and "Weiter" not in page
    # Blättern: 100 ist erlaubt, 5 fällt auf 50 zurück; Seite wird begrenzt
    assert "von 6" in anlage.get("/protokolle/erreichbarkeit?pro=5&seite=99").text
    assert "Keine Wechsel in dieser Ansicht" in anlage.get("/protokolle/erreichbarkeit?art=phone").text
    assert "Keine Wechsel in dieser Ansicht" not in anlage.get("/protokolle/erreichbarkeit?art=line").text
    # unbekannte Leitung wird ignoriert
    assert "von 6" in anlage.get("/protokolle/erreichbarkeit?wer=gibtsnicht").text


def test_erreichbarkeit_loeschen(anlage):
    _verlauf(anlage)
    import re
    page = anlage.get("/protokolle/erreichbarkeit").text
    ts = re.search(r'name="ts" value="([^"]+)"', page).group(1)
    r = anlage.post("/protokolle/erreichbarkeit/loeschen", data={"was": "eintrag", "ts": ts, "id": "n1"})
    assert "von 5" in anlage.get("/protokolle/erreichbarkeit").text
    wer = re.search(r'name="wer"[^>]*>\s*<option[^>]*>[^<]*</option>\s*<option value="([^"]+)"', page).group(1)
    # nur die gefilterte Ansicht: Telefon-Filter löscht nichts an Leitungen
    anlage.post("/protokolle/erreichbarkeit/loeschen", data={"was": "ansicht", "art": "phone"})
    assert "von 5" in anlage.get("/protokolle/erreichbarkeit").text
    anlage.post("/protokolle/erreichbarkeit/loeschen", data={"was": "ansicht", "art": "line", "wer": wer})
    assert "Noch keine Wechsel" in anlage.get("/protokolle/erreichbarkeit").text


def test_erreichbarkeit_seiten(anlage):
    _verlauf(anlage, 26)  # 25 Wechsel
    p1 = anlage.get("/protokolle/erreichbarkeit?pro=20").text
    assert "1–20 von 25" in p1 and "Weiter" in p1 and "Zurück" not in p1
    p2 = anlage.get("/protokolle/erreichbarkeit?pro=20&seite=2").text
    assert "21–25 von 25" in p2 and "Zurück" in p2 and "Weiter" not in p2
    assert "1–25 von 25" in anlage.get("/protokolle/erreichbarkeit?pro=0").text
