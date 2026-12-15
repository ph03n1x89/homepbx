"""Telefonbuch: Kontakte, Namensanzeige, Abruf durch Telefone, Import/Export."""
import re

from homepbx import db, generator as g, phonebook as pb

from .test_web import client  # noqa: F401


# ---------------------------------------------------------------- Bausteine

def test_number_forms():
    assert pb.to_e164("0171 1234567") == "+491711234567"
    assert pb.to_e164("+49 (171) 123-4567") == "+491711234567"
    assert pb.to_e164("0043 1 234567") == "+431234567"
    assert pb.to_e164("5550101", "49", "30") == "+49305550101"
    assert pb.to_e164("") == ""
    assert pb.dialable("+491711234567") == "01711234567"
    assert pb.dialable("+431234567") == "00431234567"
    assert pb.lookup_keys("+49305550101") == ["+49305550101", "0049305550101", "49305550101", "0305550101"]
    assert pb.guess_kind("+491711234567") == "mobile" and pb.guess_kind("+49305550101") == "home"


def test_caller_name_is_safe_for_dialplan():
    assert pb.caller_name("Müller, Hans") == "Müller, Hans"  # Set() nimmt alles nach dem =, Komma ist ok
    assert pb.caller_name('Böse"; Hangup() [x] ${EVIL}') == "Böse Hangup x EVIL"
    assert pb.caller_name("a\nb") == "a b"
    assert len(pb.caller_name("x" * 100)) == pb.NAME_MAX


def test_generate_conf():
    contacts = [{"id": 1, "name": "Oma, Ilse", "numbers": [{"kind": "home", "e164": "+49305550199"}]},
                {"id": 2, "name": "Zweite", "numbers": [{"kind": "home", "e164": "+49305550199"},
                                                        {"kind": "mobile", "e164": "+431234567"}]}]
    conf = pb.generate_conf(contacts)
    assert conf.startswith("; Automatisch erzeugt")
    assert "[homepbx-phonebook]" in conf
    assert "exten => c0305550199,1,Set(CALLERID(name)=Oma, Ilse)" in conf
    assert "exten => c+49305550199,1," in conf and "exten => c0049305550199,1," in conf
    # doppelte Nummer: der erste Kontakt (alphabetisch) gewinnt, keine doppelte Extension
    assert conf.count("exten => c0305550199,") == 1
    assert "exten => c00431234567,1,Set(CALLERID(name)=Zweite)" in conf
    assert conf.count("Return()") == conf.count("exten =>")


def test_dialplan_looks_up_name(snap):
    snap["contacts"] = [{"id": 1, "name": "Oma", "numbers": [{"kind": "home", "e164": "+49305550199"}]}]
    snap["paths"] = {"phonebook": "/etc/asterisk/homepbx/phonebook.conf"}
    res = g.generate(snap)
    ext = res.files["extensions.conf"]
    block = ext.split("[in-n1]\n", 1)[1].split("\n\n", 1)[0]
    assert "Set(PBNUM=c${FILTER(0-9+,${CALLERID(num)})})" in block
    assert "GosubIf(${DIALPLAN_EXISTS(homepbx-phonebook,${PBNUM},1)}?homepbx-phonebook,${PBNUM},1)" in block
    # Nachschlagen vor den Anrufer-Regeln, damit auch die Regel-Ziele den Namen sehen
    assert block.index("GosubIf") < block.index("GotoIf")
    assert "\n#tryinclude /etc/asterisk/homepbx/phonebook.conf\n" in ext
    assert "c0305550199" in res.files["phonebook.conf"]
    # Weiterleitung nach draußen: Name aus dem Telefonbuch bleibt drinnen
    xt = ext.split("[external-targets]\n", 1)[1].split("\n\n", 1)[0]
    assert "Set(CALLERID(name)=)" in xt
    cf = ext.split("[cf-out-100]\n", 1)[1].split("\n\n", 1)[0]
    assert "Set(CALLERID(name)=)" in cf


def test_dialplan_without_contacts(snap):
    res = g.generate(snap)
    assert res.files["phonebook.conf"].strip().endswith("[homepbx-phonebook]")
    assert "#tryinclude homepbx/phonebook.conf" in res.files["extensions.conf"]


# ---------------------------------------------------------------- Import / Export

VCF = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Muster;Erika;;;\r\nFN:Erika Muster\r\nORG:Beispiel GmbH;\r\n"
    "TEL;type=CELL;type=VOICE;type=pref:+49 171 1234567\r\nitem1.TEL;type=HOME:030 5550199\r\n"
    "END:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:2.1\r\nN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:M=C3=BCller;J=C3=BCrgen\r\n"
    "TEL;WORK;VOICE:0221 999\r\n  88\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ohne Nummer\r\nEMAIL:x@example.org\r\nEND:VCARD\r\n"
)


def test_parse_vcards():
    entries = pb.parse_vcards(VCF)
    assert entries == [
        {"name": "Erika Muster", "company": "Beispiel GmbH",
         "numbers": [("mobile", "+49 171 1234567"), ("home", "030 5550199")]},
        {"name": "Jürgen Müller", "company": "", "numbers": [("work", "0221 999 88")]},
    ]


def test_csv_roundtrip():
    contacts = [{"id": 1, "name": "Erika", "company": "", "numbers": [
        {"kind": "mobile", "e164": "+491711234567"}, {"kind": "home", "e164": "+49305550199"},
        {"kind": "home", "e164": "+49305550198"}]}]
    text = pb.to_csv(contacts)
    assert text.splitlines()[0] == "Name;Firma;Mobil;Privat;Geschäftlich;Sonstige"
    back = pb.parse_csv(text)
    assert back == [{"name": "Erika", "company": "", "numbers": [
        ("mobile", "+491711234567"), ("home", "+49305550199"), ("home", "+49305550198")]}]
    assert "TEL;TYPE=CELL:+491711234567" in pb.vcards(contacts)


def test_yealink_xml_escapes():
    xml = pb.yealink_xml([{"id": 1, "name": "A & B <x>", "company": "", "numbers": [
        {"kind": "mobile", "e164": "+491711234567"}]}])
    assert "<Name>A &amp; B &lt;x&gt;</Name>" in xml
    assert '<Telephone label="Mobil">01711234567</Telephone>' in xml


# ---------------------------------------------------------------- Oberfläche

def _add(client, name, *nums, kinds=("mobile", "home", "work")):
    data = {"name": name, "company": "", "kind": list(kinds), "number": list(nums) + [""] * (3 - len(nums))}
    return client.post("/telefonbuch/neu", data=data)


def test_contact_crud_writes_phonebook_conf(client):
    r = _add(client, "Oma Ilse", "030 5550199")
    assert r.status_code == 200 and "Kontakt angelegt" in r.text
    # Asterisk läuft im Test nicht: Datei ist geschrieben, Hinweis auf „Anwenden“
    conf = (client.cfg.asterisk_dir / "phonebook.conf").read_text()
    assert "exten => c0305550199,1,Set(CALLERID(name)=Oma Ilse)" in conf
    assert "Änderungen anwenden" in r.text
    page = client.get("/telefonbuch").text
    assert "Oma Ilse" in page and "0305550199" in page
    assert client.get("/telefonbuch?q=55501").text.count("Oma Ilse") >= 1
    assert "Nichts gefunden" in client.get("/telefonbuch?q=Zzz").text

    cid = db.row(client.app.state.conn, "SELECT id FROM contact")["id"]
    r = client.post(f"/telefonbuch/{cid}", data={"name": "Oma", "company": "", "kind": ["mobile"],
                                                  "number": ["0171 1234567"]})
    assert "Gespeichert" in r.text
    conf = (client.cfg.asterisk_dir / "phonebook.conf").read_text()
    assert "c0305550199" not in conf and "exten => c01711234567,1,Set(CALLERID(name)=Oma)" in conf
    client.post(f"/telefonbuch/{cid}/loeschen")
    assert "exten" not in (client.cfg.asterisk_dir / "phonebook.conf").read_text()
    assert db.row(client.app.state.conn, "SELECT COUNT(*) AS n FROM contact_number")["n"] == 0


def test_contact_validation(client):
    r = _add(client, "Niemand")
    assert "mindestens eine Rufnummer" in r.text
    r = _add(client, "Kaputt", "12")
    assert "keine gültige Rufnummer" in r.text and 'value="Kaputt"' in r.text
    assert db.row(client.app.state.conn, "SELECT COUNT(*) AS n FROM contact")["n"] == 0


def test_new_contact_prefilled_from_call_list(client):
    page = client.get("/telefonbuch/neu?nummer=01711234567").text
    assert 'value="0171 1234567"' in page
    assert re.search(r'<option value="mobile"\s+selected>', page)


def test_import_vcf_and_skip_duplicates(client):
    files = {"file": ("kontakte.vcf", VCF.encode(), "text/vcard")}
    r = client.post("/telefonbuch/import", files=files)
    assert "2 Kontakte übernommen" in r.text
    r = client.post("/telefonbuch/import", files=files)
    assert "0 Kontakte übernommen" in r.text and "2 übersprungen" in r.text
    export = client.get("/telefonbuch/export.vcf")
    assert export.headers["content-type"].startswith("text/vcard") and "FN:Jürgen Müller" in export.text
    csv_text = client.get("/telefonbuch/export.csv").text
    assert "Erika Muster;Beispiel GmbH;+491711234567;+49305550199;;" in csv_text


def test_import_rejects_garbage(client):
    r = client.post("/telefonbuch/import", files={"file": ("x.csv", b"foo;bar\n1;2\n", "text/csv")})
    assert "Spalte „Name“" in r.text


def test_yealink_feed_needs_token(client):
    _add(client, "Oma Ilse", "030 5550199")
    page = client.get("/telefonbuch").text
    url = re.search(r'<code class="pb-url">([^<]+)</code>', page).group(1)
    path = url.split("://", 1)[1].split("/", 1)[1]
    client.post("/abmelden")
    r = client.get("/" + path)
    assert r.status_code == 200 and "<Name>Oma Ilse</Name>" in r.text and "05550199" in r.text
    assert client.get("/telefonbuch/abruf/falsch/yealink.xml").status_code == 404
    # ohne Anmeldung nichts anderes
    assert client.get("/telefonbuch", follow_redirects=False).status_code == 303


def test_new_token_invalidates_old(client):
    page = client.get("/telefonbuch").text
    old = re.search(r"/telefonbuch/abruf/([^/]+)/yealink.xml", page).group(1)
    client.post("/telefonbuch/abruf-adresse")
    assert client.get(f"/telefonbuch/abruf/{old}/yealink.xml").status_code == 404


def test_call_list_shows_names(client):
    _add(client, "Oma Ilse", "030 5550199")
    line = ('"","+49305550199","s","from-trunk","""+49305550199"" <+49305550199>","PJSIP/trunk1-n1-00000001",'
            '"PJSIP/100-00000002","Dial","PJSIP/100","2026-12-10 10:00:00","2026-12-10 10:00:05",'
            '"2026-12-10 10:01:00",60,55,"ANSWERED","DOCUMENTATION","1.1",""\n'
            '"","100","01709999999","from-ext-100","""Mac"" <100>","PJSIP/100-00000003",'
            '"PJSIP/trunk1-n1-00000004","Dial","x","2026-12-10 11:00:00","2026-12-10 11:00:05",'
            '"2026-12-10 11:01:00",60,55,"ANSWERED","DOCUMENTATION","1.2",""\n')
    client.cfg.cdr_file.write_text(line)
    page = client.get("/anrufe").text
    assert "Oma Ilse" in page
    assert "/telefonbuch/neu?nummer=01709999999" in page
    assert "Oma Ilse" in client.get("/").text


def test_csv_neutralises_formulas_and_keeps_numbers():
    evil = ["=HYPERLINK(\"http://x\";\"klick\")", "+SUMME(1;2)", "-2+3", "@cmd", "\tTab"]
    contacts = [{"id": i, "name": n, "company": n, "numbers": [{"kind": "mobile", "e164": "+447700900123"}]}
                for i, n in enumerate(evil)]
    contacts.append({"id": 9, "name": "Normal Name", "company": "'t Hooft", "numbers": [
        {"kind": "work", "e164": "+12025550123"}, {"kind": "work", "e164": "+493055501"}]})
    text = pb.to_csv(contacts)
    for line in text.splitlines()[1:]:
        cells = next(__import__("csv").reader([line], delimiter=";"))
        for cell in cells[:2]:
            assert not cell.startswith(("=", "+", "-", "@", "\t")), cell
    assert ";+447700900123;" in text and "+12025550123, +493055501" in text
    back = pb.parse_csv(text)
    assert [b["name"] for b in back[:4]] == evil[:4]          # Rückimport ohne das vorangestellte '
    assert back[-1]["company"] == "'t Hooft"                   # echtes Apostroph bleibt
    assert back[0]["numbers"] == [("mobile", "+447700900123")]
