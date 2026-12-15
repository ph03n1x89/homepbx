"""Feldregeln für Einstellungen und Provider-Werte (Schutz vor eingeschleuster Asterisk-Konfiguration)."""
import copy

import pytest

from homepbx import cli, db, generator as g, validation as v
from homepbx.providers import load_templates

from .conftest import PROVIDERS
from .test_web import client  # noqa: F401


@pytest.mark.parametrize("value", ["tel.t-online.de", "192.168.30.116", "[2001:db8::1]", "2001:db8::1", "sip.example.de."])
def test_hosts_ok(value):
    assert v.is_host(value)


@pytest.mark.parametrize("value", ["", "a b", "x.de\nbind=0.0.0.0", "x.de;y", "[sec]", "-bad.de", "999.1.1.1", "x.de:5060"])
def test_hosts_bad(value):
    assert not v.is_host(value)


def test_host_port_and_proxy():
    assert v.is_host_port("sip.example.de:5070") and v.is_host_port("[2001:db8::1]:5060")
    assert not v.is_host_port("sip.example.de:99999") and not v.is_host_port("a:b:c")
    for ok in ("reg.sip-trunk.telekom.de", r"sip:reg.example.de\;lr", "sip:reg.example.de:5060", "sipgate.de"):
        assert v.is_outbound_proxy(ok)
    assert not v.is_outbound_proxy("sip:x.de\\;lr\n[evil]")


def test_all_shipped_provider_templates_are_valid():
    for tid, tpl in load_templates(PROVIDERS).items():
        sip = {k: val for k, val in tpl["sip"].items() if val not in (None, "")}
        assert v.sip_problems(sip, tid) == [], tid


def test_existing_typical_config_still_valid(snap):
    assert g.validate(snap) == []
    assert v.settings_problems(db.DEFAULT_SETTINGS) == []
    assert v.settings_problems({"external_address": "homelab.example.de", "phone_server": "192.168.30.116"}) == []


@pytest.mark.parametrize("key,value", [
    ("local_nets", "10.0.0.0/8,nonsense"),
    ("local_nets", "10.0.0.0/8\nexternal_media_address=1.2.3.4"),
    ("external_address", "x.de\n[evil]"),
    ("sip_port", "5060\nbind=0.0.0.0"),
    ("sip_port", "70000"),
    ("rtp_start", "abc"),
    ("rtp_end", "500"),
    ("area_code", "030"),
    ("country_code", "49;x"),
    ("phone_server", "192.168.30.116:5060"),
    ("tone_zone", "de\nx"),
    ("timezone", "Europe/Berlin)"),
    ("smtp_host", "mail.example.de\r\nX"),
    ("smtp_port", "x"),
])
def test_bad_settings_rejected(key, value):
    assert v.setting_problem(key, value, {"rtp_start": "10000", "rtp_end": "20000"})


def test_rtp_range_order():
    assert v.setting_problem("rtp_start", "20000", {"rtp_end": "10000"})
    assert v.setting_problem("rtp_end", "30000", {"rtp_start": "10000"}) is None


def test_generator_refuses_injection(snap):
    snap["settings"]["local_nets"] = "192.168.1.0/24\n[evil]"
    snap["trunks"][0]["sip"]["from_domain"] = "x.de\nmatch=0.0.0.0/0"
    snap["trunks"][0]["password"] = "pw\n[trunk1-identify]"
    snap["extensions"][0]["password"] = "pw\rx"
    errors = g.validate(snap)
    assert any("Heimnetze" in e for e in errors)
    assert any("From-Domain" in e for e in errors)
    assert any("Passwort" in e and "Leitung" in e for e in errors)
    assert any("Telefon 100" in e and "Passwort" in e for e in errors)
    with pytest.raises(g.GeneratorError):
        g.generate(snap)


@pytest.mark.parametrize("field,value", [
    ("auth_username", "user name"), ("auth_username", "user;x"), ("transport", "sctp"),
    ("codecs", ["alaw", "ulaw\nallow=all"]), ("dtmf_mode", "x"), ("identify_match", "1.2.3.4,a b"),
    ("registration_expiration", "abc"), ("from_user_format", "x"), ("outbound_proxy", "a b"),
])
def test_bad_sip_fields(snap, field, value):
    snap["trunks"][0]["sip"][field] = value
    assert g.validate(snap)


def test_password_with_semicolon_is_kept_not_cut(snap):
    snap["trunks"][0]["password"] = "ab;cd#ef"
    assert g.validate(snap) == []
    assert r"password=ab\;cd#ef" in g.generate_pjsip(snap)


def test_web_settings_reject_and_keep_old_value(client):  # noqa: F811
    r = client.post("/einstellungen", data={"local_nets": "10.0.0.0/8\n[x]", "sip_port": "5060"})
    assert "Nicht gespeichert" in r.text
    assert db.get_settings(client.app.state.conn)["local_nets"] == db.DEFAULT_SETTINGS["local_nets"]
    r = client.post("/einstellungen", data={"local_nets": "192.168.1.0/24", "rtp_start": "30000", "rtp_end": "31000"})
    assert "Gespeichert" in r.text
    assert db.get_settings(client.app.state.conn)["local_nets"] == "192.168.1.0/24"


def test_web_mail_settings_validated(client):  # noqa: F811
    r = client.post("/einstellungen/mail", data={"smtp_host": "mail.example.de", "smtp_port": "abc",
                                                 "smtp_from": "x@example.de"})
    assert "Nicht gespeichert" in r.text
    assert db.get_settings(client.app.state.conn)["smtp_host"] == ""


def test_web_trunk_validated(client):  # noqa: F811
    r = client.post("/leitungen/neu", data={"provider_template": "custom", "name": "x", "server": "evil.de\n[y]",
                                            "auth_username": "u", "auth_password": "p", "numbers": "030 5550101"})
    assert "ungültig" in r.text or "kein gültiger" in r.text
    assert not db.rows(client.app.state.conn, "SELECT * FROM trunk")
    r = client.post("/leitungen/neu", data={"provider_template": "custom", "name": "x", "server": "sip.example.de",
                                            "auth_username": "u x", "auth_password": "p", "numbers": "030 5550101"})
    assert "Anmeldename" in r.text
    r = client.post("/leitungen/neu", data={"provider_template": "telekom", "auth_password": "geheim;1",
                                            "numbers": "030 5550101"})
    assert "Leitung angelegt" in r.text


def test_cli_set_validates(client, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("HOMEPBX_DATA", str(client.cfg.data_dir))
    assert cli.main(["set", "sip_port", "5060\nbind=x"]) == 2
    assert "FEHLER" in capsys.readouterr().out
    assert cli.main(["set", "phone_server", "192.168.30.116"]) == 0


def test_restore_path_uses_same_check(snap):
    """Wiederherstellen ruft danach run_apply → generator.validate: kaputte Werte werden nicht geschrieben."""
    bad = copy.deepcopy(snap)
    bad["settings"]["external_address"] = "x\n[evil]"
    assert any("Externe Adresse" in e for e in g.validate(bad))
