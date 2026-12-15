"""Sperrliste: Nummern, Vorwahlen und anonyme Anrufer abweisen."""
import pytest

from homepbx import blocklist as bl, db, generator as g

from .test_web import client  # noqa: F401


# ---------------------------------------------------------------- Bausteine

def test_normalize():
    assert bl.normalize("number", "0171 1234567") == "+491711234567"
    assert bl.normalize("number", "5550199", "49", "30") == "+49305550199"
    assert bl.normalize("prefix", "0900") == "+49900"          # Anfang: ohne Ortsvorwahl
    assert bl.normalize("prefix", "+44") == "+44"
    assert bl.normalize("prefix", "0044 20") == "+4420"
    assert bl.normalize("anonymous", "egal") == ""
    with pytest.raises(ValueError):
        bl.normalize("number", "12")
    with pytest.raises(ValueError):
        bl.normalize("prefix", "900")                          # ohne 0/+ mehrdeutig
    with pytest.raises(ValueError):
        bl.normalize("prefix", "")


def test_prefix_keys():
    assert bl.prefix_keys("+49900") == ["+49900", "0049900", "49900", "0900"]
    assert bl.prefix_keys("+44") == ["+44", "0044"]            # kurz: keine Form ohne Vorwahlzeichen


ENTRIES = [
    {"id": 1, "kind": "number", "value": "+491711234567", "action": "ansage", "note": "Werbung"},
    {"id": 2, "kind": "prefix", "value": "+49900", "action": "besetzt", "note": ""},
    {"id": 3, "kind": "prefix", "value": "+4990012", "action": "mailbox", "note": ""},
    {"id": 4, "kind": "anonymous", "value": "", "action": "mailbox", "note": ""},
]


def test_find_like_dialplan():
    assert bl.find(ENTRIES, "01711234567")["id"] == 1
    assert bl.find(ENTRIES, "+491711234567")["id"] == 1
    assert bl.find(ENTRIES, "09005555")["id"] == 2
    assert bl.find(ENTRIES, "0900123456")["id"] == 3           # längerer Anfang gewinnt
    assert bl.find(ENTRIES, "anonymous")["id"] == 4
    assert bl.find(ENTRIES, "")["id"] == 4
    assert bl.find(ENTRIES, "01711234568") is None
    assert bl.find(ENTRIES[:3], "anonymous") is None


def test_label():
    assert bl.label(ENTRIES[1]) == "beginnt mit 0900"
    assert bl.label({"kind": "prefix", "value": "+44"}) == "beginnt mit 0044"
    assert bl.label(ENTRIES[3]) == "Anonyme Anrufer"


def test_generate_conf():
    conf = bl.generate_conf(ENTRIES, "49", mailbox_id=7, audio_path=None)
    assert conf.startswith("; Automatisch erzeugt")
    assert "[homepbx-blocklist]" in conf and "[homepbx-blocked]" in conf
    for key in ("b+491711234567", "b01711234567", "b00491711234567", "b491711234567"):
        assert f"exten => {key},1,Set(BLOCKID=1)" in conf
    assert "exten => _b0900.,1,Set(BLOCKID=2)" in conf
    assert "exten => _b+4990012.,1,Set(BLOCKID=3)" in conf
    assert "exten => b,1,Set(BLOCKID=4)" in conf               # anonym: leere Nummer
    # Zähler in der AstDB, Aktion je Eintrag
    assert "Set(DB(HOMEPBX_BLOCK/hits-1)=$[${BLHITS} + 1])" in conf
    assert "Set(DB(HOMEPBX_BLOCK/last-1)=${EPOCH})" in conf
    one = conf.split("exten => sperre1,", 1)[1].split("exten => sperre2,", 1)[0]
    assert "Progress()" in one and "Hangup(1)" in one and "Answer()" not in one
    two = conf.split("exten => sperre2,", 1)[1].split("exten => sperre3,", 1)[0]
    assert "Busy(5)" in two
    four = conf.split("exten => sperre4,", 1)[1]
    assert "GotoIf(${DIALPLAN_EXISTS(vm-boxes,m7,1)}?vm-boxes,m7,1)" in four and "Busy(5)" in four


def test_generate_conf_mailbox_missing_and_own_audio():
    conf = bl.generate_conf(ENTRIES, "49", mailbox_id=None, audio_path="/var/lib/asterisk/sounds/homepbx/audio-3")
    four = conf.split("exten => sperre4,", 1)[1]
    assert "vm-boxes" not in four and "Busy(5)" in four       # keine Mailbox gewählt: besetzt
    one = conf.split("exten => sperre1,", 1)[1].split("exten => sperre2,", 1)[0]
    assert "Answer()" in one and "Playback(/var/lib/asterisk/sounds/homepbx/audio-3)" in one
    # unsicherer Pfad wird nicht übernommen
    bad = bl.generate_conf(ENTRIES, "49", audio_path="/tmp/x)\nexten => evil")
    assert "evil" not in bad


def test_note_cannot_break_dialplan():
    conf = bl.generate_conf([{"id": 9, "kind": "number", "value": "+491711234567", "action": "besetzt",
                              "note": 'x)\nexten => s,1,Dial(PJSIP/evil)'}])
    assert "\nexten => s," not in conf


def test_parse_hits():
    text = ("/HOMEPBX_BLOCK/hits-1                             : 3\n"
            "/HOMEPBX_BLOCK/last-1                             : 1765400000\n"
            "/HOMEPBX_BLOCK/hits-12                            : 1\n"
            "/HOMEPBX_DND/100                                  : 1\n"
            "3 results found.")
    assert bl.parse_hits(text) == {1: {"hits": 3, "last": 1765400000}, 12: {"hits": 1, "last": 0}}


# ---------------------------------------------------------------- Dialplan

def test_dialplan_checks_blocklist_before_rules(snap):
    snap["paths"] = {"blocklist": "/etc/asterisk/homepbx/blocklist.conf"}
    snap["blocked"] = ENTRIES
    snap["mailboxes"] = []
    res = g.generate(snap)
    ext = res.files["extensions.conf"]
    block = ext.split("[in-n1]\n", 1)[1].split("\n\n", 1)[0]
    assert "Set(BLNUM=b${FILTER(0-9+,${CALLERID(num)})})" in block
    assert "GosubIf(${DIALPLAN_EXISTS(homepbx-blocklist,${BLNUM},1)}?homepbx-blocklist,${BLNUM},1)" in block
    assert 'GotoIf($["${BLOCKID}" != ""]?homepbx-blocked,sperre${BLOCKID},1)' in block
    # nach dem Telefonbuch, vor den Anrufer-Regeln (anonym -> Mailbox)
    assert block.index("homepbx-phonebook") < block.index("BLNUM") < block.index("GotoIf($[\"${CALLERID(num)}\"")
    assert "\n#tryinclude /etc/asterisk/homepbx/blocklist.conf\n" in ext
    assert "exten => _b0900.," in res.files["blocklist.conf"]
    # Mailbox aus den Einstellungen, die es nicht gibt: besetzt statt toter Sprung
    snap["settings"]["block_mailbox_id"] = "99"
    assert "vm-boxes,m99" not in g.generate(snap).files["blocklist.conf"]


def test_fax_number_not_checked(snap):
    snap["fax_targets"] = [{"id": 1, "name": "Fax", "email": "fax@example.test"}]
    snap["trunks"][0]["numbers"][2].update(target_type="fax", target_id=1)
    ext = g.generate(snap).files["extensions.conf"]
    fax = ext.split("[in-n3]\n", 1)[1].split("\n\n", 1)[0]
    assert "BLNUM" not in fax and "homepbx-phonebook" in fax
    assert "BLNUM" in ext.split("[in-n1]\n", 1)[1].split("\n\n", 1)[0]


# ---------------------------------------------------------------- Oberfläche

CDR = ('"","+491711234567","s","from-trunk","""+491711234567"" <+491711234567>","PJSIP/trunk1-n1-00000001",'
       '"PJSIP/100-00000002","Dial","PJSIP/100","2026-12-10 10:00:00","2026-12-10 10:00:05",'
       '"2026-12-10 10:01:00",60,55,"ANSWERED","DOCUMENTATION","1.1",""\n'
       '"","100","01709999999","from-ext-100","""Mac"" <100>","PJSIP/100-00000003",'
       '"PJSIP/trunk1-n1-00000004","Dial","x","2026-12-10 11:00:00","2026-12-10 11:00:05",'
       '"2026-12-10 11:01:00",60,55,"ANSWERED","DOCUMENTATION","1.2",""\n')


def test_block_from_call_list(client):
    client.cfg.cdr_file.write_text(CDR)
    page = client.get("/anrufe").text
    assert 'action="/sperrliste/schnell"' in page and 'value="+491711234567"' in page
    assert page.count('action="/sperrliste/schnell"') == 1      # nur der Anrufer, nicht das Ziel eines eigenen Anrufs
    r = client.post("/sperrliste/schnell", data={"nummer": "+491711234567", "zurueck": "/anrufe"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/anrufe?msg=")
    conf = (client.cfg.asterisk_dir / "blocklist.conf").read_text()
    assert "exten => b+491711234567,1,Set(BLOCKID=1)" in conf
    page = client.get("/anrufe").text
    assert "gesperrt" in page and 'action="/sperrliste/schnell"' not in page
    assert "gesperrt" in client.get("/").text
    # doppelt sperren: Hinweis statt zweitem Eintrag
    r = client.post("/sperrliste/schnell", data={"nummer": "0171 1234567", "zurueck": "/evil"}, follow_redirects=False)
    assert r.headers["location"].startswith("/sperrliste?msg=")   # fremdes Ziel -> Sperrliste
    assert client.app.state.conn.execute("SELECT COUNT(*) FROM blocked").fetchone()[0] == 1


def test_blocklist_crud(client):
    page = client.get("/sperrliste").text
    assert "Noch nichts gesperrt" in page
    for url in ("/sperrliste/neu", "/sperrliste/neu?art=prefix", "/sperrliste/neu?art=anonymous"):
        assert client.get(url).status_code == 200
    r = client.post("/sperrliste/neu", data={"kind": "prefix", "value": "0900", "action": "besetzt", "note": "Mehrwert"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/sperrliste/neu", data={"kind": "number", "value": "12", "action": "ansage"})
    assert "keine gültige Rufnummer" in r.text
    client.post("/sperrliste/neu", data={"kind": "anonymous", "value": "", "action": "mailbox"})
    r = client.post("/sperrliste/neu", data={"kind": "anonymous", "value": "", "action": "ansage"})
    assert "schon gesperrt" in r.text
    page = client.get("/sperrliste").text
    assert "beginnt mit 0900" in page and "Mehrwert" in page and "Anonyme Anrufer" in page
    assert "Anonyme Anrufer sperren</a>" not in page
    conn = client.app.state.conn
    pid = conn.execute("SELECT id FROM blocked WHERE kind = 'prefix'").fetchone()[0]
    assert 'value="0900"' in client.get(f"/sperrliste/{pid}").text
    client.post(f"/sperrliste/{pid}", data={"kind": "prefix", "value": "0137", "action": "ansage", "note": ""})
    conf = (client.cfg.asterisk_dir / "blocklist.conf").read_text()
    assert "_b0137." in conf and "_b0900." not in conf
    client.post(f"/sperrliste/{pid}/loeschen")
    conf = (client.cfg.asterisk_dir / "blocklist.conf").read_text()
    assert "_b0137." not in conf and "exten => b,1," in conf
    assert client.get("/sperrliste/999").status_code == 404


def test_blocklist_settings(client):
    conn = client.app.state.conn
    mid = conn.execute("INSERT INTO mailbox(number, name, pin) VALUES ('999', 'Anonym', '1234')").lastrowid
    aid = conn.execute("INSERT INTO audio(name, filename, duration) VALUES ('Weg', 'audio-1', 3)").lastrowid
    conn.commit()
    client.post("/sperrliste/neu", data={"kind": "anonymous", "value": "", "action": "mailbox"})
    client.post("/sperrliste/neu", data={"kind": "number", "value": "0171 1234567", "action": "ansage"})
    client.post("/sperrliste/einstellungen", data={"block_mailbox_id": str(mid), "block_audio_id": str(aid)})
    st = db.get_settings(conn)
    assert st["block_mailbox_id"] == str(mid) and st["block_audio_id"] == str(aid)
    conf = (client.cfg.asterisk_dir / "blocklist.conf").read_text()
    assert f"vm-boxes,m{mid},1" in conf and "audio-1)" in conf
    # Audiodatei in Benutzung: nicht löschbar
    r = client.post(f"/audio/{aid}/loeschen", follow_redirects=False)
    assert "Sperrliste" in r.headers["location"] or "Sperrliste" in client.get(r.headers["location"]).text
    # ungültige Werte -> leer
    client.post("/sperrliste/einstellungen", data={"block_mailbox_id": "777", "block_audio_id": "x"})
    st = db.get_settings(conn)
    assert st["block_mailbox_id"] == "" and st["block_audio_id"] == ""
