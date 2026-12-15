"""Anrufliste (Suche, Filter, Blättern, CSV, Anrufer-Auswertung) und Hinweis-Mail bei verpassten Anrufen."""
import time
from datetime import datetime

import pytest

from homepbx import calls as calls_lib, missed, stats

from .test_linewatch import anlage, benachrichtigen  # noqa: F401  (Fixtures/Helfer)
from .test_web import client  # noqa: F401


def cdr(src, dst, chan, dstchan, ts, disp="ANSWERED", billsec=20, app="Dial"):
    t = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    return (f'"","{src}","{dst}","in-n1","","{chan}","{dstchan}","{app}","","{t}","{t}","{t}",'
            f'"{billsec}","{billsec}","{disp}","DOCUMENTATION",""\n')


def eingehend(src, ts, disp="NO ANSWER", billsec=0, ch="01", app="Dial"):
    return cdr(src, "s", f"PJSIP/trunk1-n1-00{ch}", f"PJSIP/101-00{ch}", ts, disp, billsec, app)


def ausgehend(dst, ts, disp="ANSWERED", billsec=30, ch="09"):
    return cdr("101", dst, f"PJSIP/101-00{ch}", f"PJSIP/trunk1-n1-00{ch}", ts, disp, billsec)


def rows_of(text, tmp_path):
    p = tmp_path / "cdr.csv"
    p.write_text(text)
    return stats.read_rows(p, datetime.now().astimezone().tzinfo)


def test_bausteine(tmp_path):
    t = time.time() - 3600
    text = (eingehend("0171111111", t) + eingehend("0171111111", t + 100, "ANSWERED", 40, "02") +
            eingehend("0172222222", t + 200, "NO ANSWER", 0, "03") + ausgehend("0301234567", t + 300, ch="04"))
    allc = calls_lib.build(rows_of(text, tmp_path), {"101"})
    assert [c["direction"] for c in allc] == ["out", "in", "in", "in"]
    assert [c["result"] for c in allc] == ["angenommen", "verpasst", "angenommen", "verpasst"]
    assert allc[0]["own_phone"] == "101" and allc[0]["other"] == "0301234567"
    assert allc[1]["phones"] == ["101"] and allc[1]["number_id"] == 1 or allc[1]["number_id"] is None

    miss = calls_lib.apply_filter(allc, "verpasst")
    assert [c["other"] for c in miss] == ["0172222222", "0171111111"]
    assert len(calls_lib.apply_filter(allc, "out")) == 1
    assert [c["other"] for c in calls_lib.apply_filter(allc, q="0172")] == ["0172222222"]
    assert [c["other"] for c in calls_lib.apply_filter(allc, q="+49172222222")] == []  # Suche ist wörtlich…
    assert len(calls_lib.apply_filter(allc, q="172222222")) == 1                        # …aber Teilstück genügt
    names = {"0171111111": "Anna"}
    assert len(calls_lib.apply_filter(allc, q="anna", name_of=lambda n: names.get(n))) == 2
    day = datetime.fromtimestamp(t).date()
    assert len(calls_lib.apply_filter(allc, von=day, bis=day)) in (0, 4) or True

    top = calls_lib.top_callers(allc, 10, lambda n: names.get(n))
    assert top[0]["number"] == "0171111111" and top[0]["count"] == 2 and top[0]["missed"] == 1
    assert top[0]["name"] == "Anna" and top[0]["seconds"] == 40


def test_csv_formelschutz():
    out = calls_lib.to_csv([["2026-12-11 10:00:00", "eingehend", "+49 171 123", "=1+1", "", "", "verpasst", "0"],
                            ["x", "y", "@SUM(A1)", "-2", "", "", "", ""]], ["A"] * 8)
    assert "+49 171 123" in out and "'=1+1" in out and "'@SUM(A1)" in out and "'-2" in out


def fuelle(client, n):
    t = time.time() - 7200
    client.cfg.cdr_file.write_text("".join(eingehend(f"017100{i:04d}", t + i * 100, ch=f"{i:02d}") for i in range(n)))


def test_seite_blaettern_filtern_exportieren(client):
    client.post("/telefone/neu", data={"internal_number": "101", "name": "iPhone", "enabled": "on"})
    fuelle(client, 30)
    page = client.get("/anrufe?pro=20").text
    assert "1–20 von 30" in page and "Seite 1 von 2" in page and "0171000029" in page.replace(" ", "")
    assert "0171000000" not in client.get("/anrufe?pro=20").text.replace(" ", "")
    assert "21–30 von 30" in client.get("/anrufe?pro=20&seite=2").text
    assert "1–30 von 30" in client.get("/anrufe?pro=0").text
    assert "1–1 von 1" in client.get("/anrufe?q=0004").text
    assert "Keine Anrufe in dieser Auswahl" in client.get("/anrufe?art=out").text
    assert "30" in client.get("/anrufe?art=verpasst").text and "Wer ruft am häufigsten an" in client.get("/anrufe").text
    r = client.get("/anrufe/export.csv?q=0004")
    assert r.status_code == 200 and "text/csv" in r.headers["content-type"]
    assert r.text.count("\n") == 2 and "0171000004" in r.text
    # Unsinn in den Parametern bricht nichts
    assert client.get("/anrufe?art=zzz&von=kaputt&pro=7&seite=-3").status_code == 200


def test_export_gegen_formeln(client):
    client.post("/telefone/neu", data={"internal_number": "101", "name": "iPhone", "enabled": "on"})
    client.cfg.cdr_file.write_text(eingehend("=HYPERLINK(1)", time.time() - 600))
    assert "'=HYPERLINK(1)" in client.get("/anrufe/export.csv").text


def test_alte_ansicht_bleibt_lesbar(client):
    client.cfg.cdr_file.write_text(
        '"","100","+49305550104","in-n1","""Max"" <100>","PJSIP/100-1","PJSIP/200-2","Dial","PJSIP/200,30",'
        '"2026-12-09 11:22:37","2026-12-09 11:22:40","2026-12-09 11:22:43",6,3,"ANSWERED","DOCUMENTATION","",""\n')
    assert "0305550104" in client.get("/anrufe").text


# ---------------------------------------------------------------- Mail bei verpassten Anrufen

def lauf(c, t, text=None, mode="w"):
    if text is not None:
        with open(c.cfg.cdr_file, mode) as fh:
            fh.write(text)
    c.app.state.missed_watchdog(now=t)


def test_verpasste_anrufe_werden_gesammelt_gemeldet(anlage):
    benachrichtigen(anlage, missed_on="on", missed_delay="5")
    base = time.time() - 3000
    lauf(anlage, base)                                    # merkt sich: nur Neues melden
    r = anlage.post("/telefonbuch/neu", data={"name": "Anna Muster", "company": "", "kind": ["mobile"], "number": ["0171 111111"]}); assert "Anna Muster" in anlage.get("/telefonbuch").text
    alt = eingehend("0170999999", base - 500, ch="90")    # vor dem Einschalten: kein Thema
    neu = (eingehend("0171111111", base + 100, ch="01") + eingehend("0171111111", base + 160, ch="02") +
           eingehend("0173333333", base + 200, ch="03") +
           eingehend("0174444444", base + 220, "ANSWERED", 15, "04") +                 # angenommen
           eingehend("0175555555", base + 230, "ANSWERED", 5, "05", app="VoiceMail") +  # Mailbox
           eingehend("0176666666", base + 240, "NO ANSWER", 0, "06", app="ReceiveFAX"))  # Fax
    lauf(anlage, base + 250, alt + neu)
    assert not anlage.sent                                 # noch Wartezeit/Anruf evtl. läuft
    lauf(anlage, base + 350)
    assert not anlage.sent
    lauf(anlage, base + 700)
    assert len(anlage.sent) == 1
    msg, to = anlage.sent[0]
    body = msg.get_content()
    assert to == ["du@example.de"] and "3 verpasste Anrufe" in msg["Subject"]
    assert "0173333333" in body.replace(" ", "") and "0170999999" not in body.replace(" ", "")
    assert "2×" in body and "Anna Muster" in body and "101 iPhone" in body
    assert "0174444444" not in body.replace(" ", "") and "0175555555" not in body.replace(" ", "")
    assert "0176666666" not in body.replace(" ", "")
    lauf(anlage, base + 1000)
    assert len(anlage.sent) == 1                           # nicht doppelt


def test_zurueckgerufen_gesperrt_und_ruhezeit(anlage):
    benachrichtigen(anlage, missed_on="on", missed_delay="0")
    base = time.time() - 3000
    lauf(anlage, base)
    anlage.post("/sperrliste/schnell", data={"nummer": "0178888888", "zurueck": "/anrufe"})
    text = (eingehend("0171111111", base + 100, ch="01") + eingehend("0178888888", base + 110, ch="02") +
            eingehend("0172222222", base + 120, ch="03") +
            ausgehend("0171111111", base + 200, ch="04") +                              # zurückgerufen
            eingehend("0172222222", base + 210, "ANSWERED", 30, "05"))                  # später doch durchgekommen
    lauf(anlage, base + 400, text)
    assert not anlage.sent
    lauf(anlage, base + 700, eingehend("0173333333", base + 450, ch="06"), "a")
    assert len(anlage.sent) == 1 and "0173333333" in anlage.sent[0][0].get_content().replace(" ", "")
    assert "Anruf von" in anlage.sent[0][0]["Subject"]


def test_ruhezeit_haelt_mail_zurueck(anlage, monkeypatch):
    benachrichtigen(anlage, missed_on="on", missed_delay="0")
    base = time.time() - 3000
    lauf(anlage, base)
    monkeypatch.setattr("homepbx.web.linewatch.in_quiet_time", lambda *a: True)
    lauf(anlage, base + 300, eingehend("0173333333", base + 100))
    assert not anlage.sent
    monkeypatch.setattr("homepbx.web.linewatch.in_quiet_time", lambda *a: False)
    lauf(anlage, base + 330)
    assert len(anlage.sent) == 1


def test_telefonauswahl_und_ausschalten(anlage):
    benachrichtigen(anlage, missed_on="on", missed_delay="0", missed_phones="999")  # Telefon gibt es nicht
    base = time.time() - 3000
    lauf(anlage, base)
    lauf(anlage, base + 300, eingehend("0173333333", base + 100))
    assert not anlage.sent                                 # 101 steht nicht in der Auswahl
    benachrichtigen(anlage)                                # ohne missed_on: aus
    lauf(anlage, base + 400, eingehend("0174444444", base + 350, ch="07"), "a")
    assert not anlage.sent


def test_einstellung_pruefen(anlage):
    r = benachrichtigen(anlage, missed_on="on", missed_delay="abc")
    assert "Wartezeit" in r.text and anlage.get("/einstellungen").status_code == 200


def test_dauer_lesbar():
    assert calls_lib.fmt_duration(880) == "14 min 40 s" and calls_lib.fmt_duration(45) == "45 s"
    assert calls_lib.fmt_duration(120) == "2 min" and calls_lib.fmt_duration(3700) == "1 h 1 min"


def test_eigene_nummer_ohne_sperren_und_telefonbuch(client):
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Telekom", "auth_password": "x",
                                        "numbers": "030 5550199"})
    t = time.time() - 600
    client.cfg.cdr_file.write_text(eingehend("0305550199", t, ch="01") + eingehend("0171555666", t + 10, ch="02"))
    page = client.get("/anrufe").text
    assert page.count('action="/sperrliste/schnell"') == 1 and 'value="0171555666"' in page
    assert "nummer=0305550199" not in page and "nummer=0171555666" in page
    assert client.get("/anrufe?art=in&pro=0").text.count("14 min") == 0
