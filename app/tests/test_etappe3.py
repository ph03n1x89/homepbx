"""Tests für Etappe 3: Mailboxen, Ansagen, Sprachmenüs, Zeitpläne, Fax, E-Mail."""
import json
import shutil
import sqlite3
import subprocess
from email.message import EmailMessage

import pytest

from homepbx import db, mailer, voicemail
from homepbx import generator as g


@pytest.fixture
def snap3(snap):
    snap["paths"] = {"sounds": "/snd", "fax": "/fax", "bin": "/bin/hp", "mail_config": "/etc/hp/mail.json"}
    snap["mail"] = {"host": "smtp.example.test", "port": "587", "security": "starttls", "user": "u",
                    "password": "mail-geheim", "from": "telefon@example.test"}
    snap["audio"] = [{"id": 1, "name": "Begrüßung", "filename": "audio-1", "duration": 4.0},
                     {"id": 2, "name": "Falsch", "filename": "audio-2", "duration": 1.0}]
    snap["mailboxes"] = [{"id": 1, "number": "800", "name": "Familie", "pin": "1234", "email": "a@example.test",
                          "attach": 1, "delete_after_mail": 0, "greeting_audio_id": 1}]
    snap["announcements"] = [{"id": 1, "name": "Urlaub", "audio_id": 1, "then_type": "voicemail", "then_id": 1}]
    snap["ivrs"] = [{"id": 1, "name": "Hauptmenü", "audio_id": 1, "invalid_audio_id": 2, "timeout": 5, "retries": 2,
                     "allow_direct_dial": 0, "timeout_type": "voicemail", "timeout_id": 1,
                     "options": [{"ivr_id": 1, "digit": "1", "target_type": "external", "target_id": 1},
                                 {"ivr_id": 1, "digit": "2", "target_type": "extension", "target_id": 2}]}]
    snap["time_plans"] = [{"id": 1, "name": "Bürozeiten", "mode": "auto", "open_type": "ivr", "open_id": 1,
                           "closed_type": "announcement", "closed_id": 1,
                           "rules": [{"id": 1, "plan_id": 1, "days": "mon&tue&wed&thu&fri", "start": "08:00", "end": "18:00"}]}]
    snap["fax_targets"] = [{"id": 1, "name": "Fax", "email": "fax@example.test"}]
    snap["settings"]["tone_zone"] = "de"
    snap["settings"]["timezone"] = "Europe/Berlin"
    snap["extensions"][0]["mailbox_id"] = 1
    snap["extensions"][0]["noanswer_type"] = "voicemail"
    snap["extensions"][0]["noanswer_id"] = 1
    snap["trunks"][0]["numbers"][0]["target_type"] = "time_plan"
    snap["trunks"][0]["numbers"][0]["target_id"] = 1
    snap["trunks"][0]["numbers"][3].update(enabled=1, target_type="fax", target_id=1)
    return snap


def test_validate_ok(snap3):
    assert g.validate(snap3) == []
    assert g.warnings(snap3) == []


def test_targets_routed(snap3):
    ext = g.generate_extensions(snap3)
    assert "exten => s,1,NoOp(Eingehend auf +49305550101" in ext
    assert "Goto(time-plans,t1,1)" in ext.split("[in-n1]")[1].split("[in-n2]")[0]
    assert "Goto(fax-in,f1,1)" in ext.split("[in-n4]")[1]


def test_extension_noanswer_and_mailbox(snap3):
    ext = g.generate_extensions(snap3)
    block = ext.split("exten => 100,1")[1].split("exten => 102")[0]
    assert "Dial(PJSIP/100,30,t${IF($[${EXISTS(${HPX_FROM_PHONE})}]?T)})" in block and "Goto(vm-boxes,m1,1)" in block
    assert "exten => *97,1,Answer()\n same => n,VoiceMailMain(800@homepbx)" in ext.split("[from-ext-100]")[1]
    assert "*97" not in ext.split("[from-ext-102]")[1].split("[out-102]")[0]
    pj = g.generate_pjsip(snap3)
    assert "mailboxes=800@homepbx" in pj.split("; Telefon 100")[1].split("; Telefon 102")[0]
    assert "tone_zone=de" in pj


def test_voicemail_context_plays_own_greeting_without_english_prompts(snap3):
    ext = g.generate_extensions(snap3)
    vm = ext.split("[vm-boxes]")[1].split("[announcements]")[0]
    assert "Playback(/snd/audio-1)" in vm
    assert "VoiceMail(800@homepbx,s)" in vm
    assert ",u)" not in vm and ",b)" not in vm


def test_ivr_context(snap3):
    ext = g.generate_extensions(snap3)
    ivr = ext.split("[ivr-1]")[1].split("; ---------- Zeitpläne")[0]
    assert "Background(/snd/audio-1)" in ivr
    assert "WaitExten(5)" in ivr
    assert "exten => 1,1,Goto(external-targets,x1,1)" in ivr
    assert "exten => 2,1,Goto(ext-local,102,1)" in ivr
    assert "Playback(/snd/audio-2)" in ivr
    assert "GotoIf($[${IVR_TRIES} > 2]?final,1)" in ivr
    assert "exten => final,1,Goto(vm-boxes,m1,1)" in ivr
    assert "include => ext-local" not in ivr


def test_ivr_direct_dial(snap3):
    snap3["ivrs"][0]["allow_direct_dial"] = 1
    assert "include => ext-local" in g.generate_extensions(snap3).split("[ivr-1]")[1].split("; ----------")[0]


def test_time_plan(snap3):
    tp = g.generate_extensions(snap3).split("[time-plans]")[1].split("; ---------- Fax")[0]
    assert "GotoIfTime(08:00-18:00,mon&tue&wed&thu&fri,*,*,Europe/Berlin?open)" in tp
    assert "same => n(closed),Goto(announcements,a1,1)" in tp
    assert "same => n(open),Goto(ivr-1,s,1)" in tp
    snap3["time_plans"][0]["mode"] = "closed"
    tp = g.generate_extensions(snap3).split("[time-plans]")[1]
    assert "GotoIfTime" not in tp.split("; ---------- Fax")[0] and "Goto(closed)" in tp


def test_fax_context_sanitizes_shell_args(snap3):
    fax = g.generate_extensions(snap3).split("[fax-in]")[1]
    assert "ReceiveFax(${FAXFILE},f)" in fax
    assert "Set(FAXMAIL=fax@example.test)" in fax
    assert "hangup_handler_push" in fax
    assert "'${FILTER(0-9+,${CALLERID(num)})}'" in fax
    assert "/bin/hp/homepbx-fax2mail" in fax


def test_voicemail_conf(snap3):
    vm = g.generate_voicemail(snap3)
    assert "mailcmd=/bin/hp/homepbx-sendmail -t" in vm
    assert "serveremail=telefon@example.test" in vm
    assert "[homepbx]\n800 => 1234,Familie,a@example.test,,tz=europa|attach=yes|delete=no" in vm
    assert "\\n" in vm.split("emailbody=")[1].split("\n")[0]


def test_mail_json(snap3):
    data = json.loads(g.generate_mail_json(snap3))
    assert data["host"] == "smtp.example.test" and data["password"] == "mail-geheim"


def test_validation_errors(snap3):
    snap3["ivrs"][0]["audio_id"] = None
    snap3["ivrs"][0]["options"].append({"ivr_id": 1, "digit": "#", "target_type": "hangup", "target_id": None})
    snap3["time_plans"][0]["rules"][0]["end"] = "07:00"
    snap3["mailboxes"][0]["pin"] = "12"
    snap3["fax_targets"][0]["email"] = "kaputt"
    snap3["announcements"][0]["audio_id"] = 99
    errors = "\n".join(g.validate(snap3))
    for text in ["keine Audiodatei für die Begrüßung", "Taste „#“", "Ende muss nach dem Beginn",
                 "PIN muss", "Fax „Fax“", "Ansage „Urlaub“: keine Audiodatei"]:
        assert text in errors


def test_loop_through_announcement_and_time_plan(snap3):
    snap3["announcements"][0].update(then_type="time_plan", then_id=1)
    snap3["time_plans"][0].update(open_type="announcement", open_id=1)
    errors = g.validate(snap3)
    assert any("im Kreis" in e and "Ansage" in e for e in errors)


def test_extension_ring_loop(snap3):
    snap3["extensions"][0].update(noanswer_type="extension", noanswer_id=2)
    snap3["extensions"][1].update(noanswer_type="extension", noanswer_id=1)
    assert any("im Kreis" in e for e in g.validate(snap3))


def test_warning_without_mailserver(snap3):
    snap3["mail"]["host"] = ""
    assert g.warnings(snap3)


# ---------------------------------------------------------------- Datenbank

def test_migration_adds_columns(tmp_path):
    path = tmp_path / "alt.sqlite3"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE extension (id INTEGER PRIMARY KEY, internal_number TEXT, name TEXT, "
                      "device_kind TEXT, sip_username TEXT, sip_password TEXT, outbound_number_id INTEGER, "
                      "allow_international INTEGER, allow_premium INTEGER, max_contacts INTEGER, "
                      "ring_seconds INTEGER, enabled INTEGER);"
                      "INSERT INTO extension VALUES (1,'200','Zoiper','zoiper','200','x',NULL,0,0,1,30,1);")
    old.commit()
    old.close()
    conn = db.connect(path)
    db.init(conn)
    e = db.row(conn, "SELECT * FROM extension")
    assert e["noanswer_type"] == "hangup" and e["mailbox_id"] is None
    assert db.row(conn, "SELECT value FROM meta WHERE key='schema_version'")["value"] == str(db.SCHEMA_VERSION)
    db.init(conn)  # zweimal ist harmlos


# ---------------------------------------------------------------- Mailbox-Dateien

def test_voicemail_listing(tmp_path):
    d = tmp_path / "800" / "INBOX"
    d.mkdir(parents=True)
    (d / "msg0000.txt").write_text("[message]\ncallerid=\"Mama\" <03012345>\norigtime=1765280000\n"
                                   "duration=12\nmsg_id=1765280000-00000001\n")
    (d / "msg0000.wav").write_bytes(b"RIFF")
    msgs = voicemail.list_messages(tmp_path, "800")
    assert msgs[0]["duration"] == 12 and msgs[0]["msg_id"] == "1765280000-00000001" and msgs[0]["has_audio"]
    assert voicemail.audio_file(tmp_path, "800", "INBOX", "msg0000")
    assert voicemail.audio_file(tmp_path, "800", "INBOX", "../../etc") is None
    assert voicemail.audio_file(tmp_path, "800", "Trash", "msg0000") is None


# ---------------------------------------------------------------- E-Mail

class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.calls = host, port, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        pass

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, pw):
        self.calls.append(("login", user))

    def send_message(self, msg, from_addr, to_addrs):
        FakeSMTP.sent.append((self, msg, from_addr, to_addrs))


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


MAILCFG = {"host": "smtp.example.test", "port": "587", "security": "starttls", "user": "u", "password": "p",
           "from": "telefon@example.test"}


def test_send_test_mail(fake_smtp):
    mailer.send_test(MAILCFG, "max@example.test")
    srv, msg, frm, to = fake_smtp.sent[0]
    assert to == ["max@example.test"] and frm == "telefon@example.test"
    assert "starttls" in srv.calls and ("login", "u") in srv.calls


def test_sendmail_replacement_reads_stdin(fake_smtp, tmp_path, monkeypatch):
    cfgfile = tmp_path / "mail.json"
    cfgfile.write_text(json.dumps(MAILCFG))
    monkeypatch.setenv("HOMEPBX_MAIL_CONFIG", str(cfgfile))
    msg = EmailMessage()
    msg["From"] = "asterisk@localhost"
    msg["To"] = "Familie <a@example.test>"
    msg["Subject"] = "Neue Sprachnachricht"
    msg.set_content("Hallo")
    import io

    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(msg.as_bytes())))
    assert mailer.sendmail_main(["-t"]) == 0
    _, sent, frm, to = fake_smtp.sent[0]
    assert to == ["a@example.test"] and "telefon@example.test" in sent["From"]


def test_sendmail_without_config_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOMEPBX_MAIL_CONFIG", str(tmp_path / "fehlt.json"))
    import io

    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"To: a@b.de\n\nx")))
    assert mailer.sendmail_main([]) == 1


def test_fax2mail_failure_notice(fake_smtp, tmp_path, monkeypatch):
    cfgfile = tmp_path / "mail.json"
    cfgfile.write_text(json.dumps(MAILCFG))
    monkeypatch.setenv("HOMEPBX_MAIL_CONFIG", str(cfgfile))
    assert mailer.fax2mail_main([str(tmp_path / "fehlt.tif"), "fax@example.test", "03012345", "FAILED", ""]) == 0
    _, msg, _, to = fake_smtp.sent[0]
    assert "konnte nicht empfangen werden" in msg["Subject"] and to == ["fax@example.test"]


# ---------------------------------------------------------------- Audio

@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg fehlt")
def test_audio_convert(tmp_path):
    from homepbx import audio

    src = tmp_path / "ton.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    str(src)], check=True)
    seconds = audio.convert(src, tmp_path / "out", "audio-1")
    assert 1.8 < seconds < 2.3
    assert (tmp_path / "out" / "audio-1.wav").exists() and (tmp_path / "out" / "audio-1.sln16").exists()
    bad = tmp_path / "kaputt.mp3"
    bad.write_bytes(b"keine audiodatei")
    with pytest.raises(audio.AudioError):
        audio.convert(bad, tmp_path / "out", "audio-2")
