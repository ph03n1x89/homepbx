"""Provider-Vorlagen: laden, Formular, erzeugte Konfiguration."""
import copy

import pytest

from homepbx import generator as g
from homepbx.providers import load_templates, merged_sip

from .conftest import PROVIDERS
from .test_generator import sections
from .test_web import client  # noqa: F401

TPLS = load_templates(PROVIDERS)


def test_templates_load_and_sorted():
    ids = list(TPLS)
    assert ids[0] == "telekom" and ids[-1] == "custom"
    for tid in ("telekom-business", "vodafone", "1und1", "o2", "sipgate", "easybell", "placetel", "mnet"):
        assert tid in TPLS
        assert TPLS[tid]["status"] == "ungetestet"
        assert TPLS[tid]["sip"].get("transport", "udp") in ("udp", "tcp")
    for tid in ("telekom", "telekom-cloud-pbx", "dusnet"):
        assert TPLS[tid]["status"] == "getestet"
    assert TPLS["custom"]["status"] == "ungetestet"


def _trunk_snap(snap, tid, auth="", overrides=None):
    s = copy.deepcopy(snap)
    t = s["trunks"][0]
    t["provider_template"] = tid
    t["sip"] = merged_sip(TPLS[tid], overrides or {})
    t["auth_username"] = auth
    return s


@pytest.mark.parametrize("tid", [t for t in TPLS if t != "telekom"])
def test_every_template_generates(snap, tid):
    s = _trunk_snap(snap, tid, auth="user123", overrides={"server": "sip.example.test"})
    assert g.validate(s) == []
    pj = g.generate_pjsip(s)
    assert "[trunk1]" in pj and "type=registration" in pj and "username=user123" in pj


def test_1und1_username_from_number(snap):
    s = _trunk_snap(snap, "1und1")
    assert g.validate(s) == []
    pj = sections(g.generate_pjsip(s))
    assert "username=49305550101" in pj["trunk1-auth"][0]
    reg = [b for b in pj["trunk1"] if "type=registration" in b][0]
    assert "client_uri=sip:49305550101@sip.1und1.de" in reg


def test_telekom_business_proxy_and_users(snap):
    s = _trunk_snap(snap, "telekom-business", auth="551234567")
    pj = g.generate_pjsip(s)
    assert r"outbound_proxy=sip:reg.sip-trunk.telekom.de\;lr" in pj
    assert "client_uri=sip:+49305550101@sip-trunk.telekom.de" in pj
    assert "from_user=+49305550101" in pj and "match=reg.sip-trunk.telekom.de" in pj


def test_sipgate_inbound_to_sip_id(snap):
    s = _trunk_snap(snap, "sipgate", auth="1234567e0")
    ext = g.generate_extensions(s)
    assert "exten => 1234567e0,1,Goto(in-n1,s,1)" in ext


def test_missing_username_is_reported(snap):
    s = _trunk_snap(snap, "sipgate", auth="")
    assert any("Anmeldename fehlt" in e for e in g.validate(s))
    s = _trunk_snap(snap, "vodafone", auth="x")
    assert any("Server fehlt" in e for e in g.validate(s))


def test_forms_for_all_providers(client):
    page = client.get("/leitungen/neu").text
    assert "Vodafone" in page and "(ungetestet)" in page
    for tid in TPLS:
        r = client.get(f"/leitungen/neu?vorlage={tid}")
        assert r.status_code == 200, tid
    # Vodafone ohne Server wird abgelehnt
    r = client.post("/leitungen/neu", data={"provider_template": "vodafone", "name": "VF", "numbers": "0211 123"})
    assert "Server" in r.text
    r = client.post("/leitungen/neu", data={"provider_template": "vodafone", "name": "VF", "numbers": "0211 123",
                                             "server": "reg.example.test", "transport": "tcp",
                                             "auth_username": "0211123", "auth_password": "pw"},
                    follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    assert 'value="reg.example.test"' in page and 'value="0211123"' in page
    # Telekom-Formular fragt weiterhin nur Passwort und Rufnummern
    page = client.get("/leitungen/neu?vorlage=telekom").text
    assert 'name="server"' not in page and 'name="auth_username"' not in page


def test_overview_flow(client):
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "T", "auth_password": "x",
                                         "numbers": "030 5550101"})
    client.post("/telefone/neu", data={"internal_number": "102", "name": "Büro", "enabled": "on"})
    client.post("/eingehend/1", data={"target": "extension:1"})
    page = client.get("/").text
    assert "fl-row" in page and "102 Büro" in page and "klingelt" in page


def test_dusnet_template(snap):
    assert TPLS["dusnet"]["status"] == "getestet"
    s = _trunk_snap(snap, "dusnet", auth="0003055501234")
    assert g.validate(s) == []
    pj = g.generate_pjsip(s)
    assert "username=0003055501234" in pj and "sip.dus.net" in pj
    assert "transport=" in pj and "expiration=480" in pj


def test_cloud_pbx_template(snap):
    s = _trunk_snap(snap, "telekom-cloud-pbx", auth="01761234567@tel.t-online.de",
                    overrides={"transport": "tcp", "outbound_proxy": "a1b2c3d4.hpbx.deutschland-lan.de", "outbound_proxy_port": "5060",
                               "sip_user": "+49421555001@tel.t-online.de"})
    assert g.validate(s) == []
    pj = g.generate_pjsip(s)
    assert r"outbound_proxy=sip:a1b2c3d4.hpbx.deutschland-lan.de:5060\;lr" in pj
    assert "username=01761234567@tel.t-online.de" in pj          # Anmeldename mit Domain
    assert "client_uri=sip:+49421555001@tel.t-online.de" in pj   # SIP-Benutzer ohne doppelte Domain
    assert "@tel.t-online.de@" not in pj
    assert "from_user=+49421555001" in pj and "from_domain=tel.t-online.de" in pj   # Absender = SIP-Benutzer
    assert "match=tel.t-online.de,217.0.138.0/23" in pj
    assert "protocol=tls" not in pj and "media_encryption" not in pj   # ohne TLS kein TLS-Transport
    assert pj.count("type=registration") == 1
    ext = g.generate_extensions(s)
    assert "exten => +49305550101,1,Goto(in-n1,s,1)" in ext
    assert "exten => +49421555001,1,Goto(in-n1,s,1)" in ext     # Anruf an den SIP-Benutzer landet auf der Rufnummer


def test_cloud_pbx_without_sip_user_uses_number(snap):
    s = _trunk_snap(snap, "telekom-cloud-pbx", auth="x@tel.t-online.de",
                    overrides={"outbound_proxy": "p.example.test"})
    assert "client_uri=sip:+49305550101@tel.t-online.de" in g.generate_pjsip(s)


def test_proxy_port_and_sip_user_validated(snap):
    from homepbx import validation
    assert validation.sip_problems({"outbound_proxy_port": "70000"}, "x")
    assert validation.sip_problems({"outbound_proxy_port": "abc"}, "x")
    assert validation.sip_problems({"sip_user": "a b"}, "x")
    assert not validation.sip_problems({"outbound_proxy_port": "5060", "sip_user": "+49421@tel.t-online.de"}, "x")


def test_cloud_pbx_form_saves_new_fields(client):  # noqa: F811
    assert "Telekom Cloud PBX" in client.get("/leitungen/neu").text
    page = client.get("/leitungen/neu?vorlage=telekom-cloud-pbx").text
    assert 'name="sip_user"' in page and 'name="outbound_proxy_port"' in page


def test_cloud_pbx_tls(snap):
    s = _trunk_snap(snap, "telekom-cloud-pbx", auth="x@tel.t-online.de",
                    overrides={"outbound_proxy": "a1b2c3d4.hpbxsec.deutschland-lan.de"})
    assert g.validate(s) == []
    pj = g.generate_pjsip(s)
    sec = {k: "".join(v) for k, v in sections(pj).items()}
    assert "protocol=tls" in sec["transport-tls"] and "verify_server=yes" in sec["transport-tls"]
    assert "ca_list_file=/etc/ssl/certs/ca-certificates.crt" in sec["transport-tls"]
    assert "bind=0.0.0.0:5061" in sec["transport-tls"]
    assert r"outbound_proxy=sip:a1b2c3d4.hpbxsec.deutschland-lan.de\;transport=tls\;lr" in pj  # ohne Port: DNS-SRV
    assert pj.count("transport=transport-tls") == 2             # Registrierung und Endpunkt
    assert "media_encryption=sdes" in pj and "media_encryption_optimistic" not in pj   # Telekom: 488 bei RTP/AVP mit crypto
    assert r"contact=sip:tel.t-online.de\;transport=tls" in pj


def test_no_tls_transport_without_tls_trunk(snap):
    assert "transport-tls" not in g.generate_pjsip(snap)


def test_tls_transport_change_needs_restart():
    from homepbx import apply
    assert apply._transport_blocks("[transport-tls]\nprotocol=tls\n\n[x]\na=1\n") == "[transport-tls]\nprotocol=tls\n\n"


def test_cloud_pbx_default_proxy_matches_certificate(snap):
    s = _trunk_snap(snap, "telekom-cloud-pbx", auth="x@tel.t-online.de")
    pj = g.generate_pjsip(s)
    assert r"outbound_proxy=sip:hpbxsec.deutschland-lan.de\;transport=tls\;lr" in pj


def test_cloud_pbx_from_user_falls_back_to_number(snap):
    s = _trunk_snap(snap, "telekom-cloud-pbx", auth="x@tel.t-online.de")
    assert "from_user=+49305550101" in g.generate_pjsip(s)   # ohne SIP-Benutzer die Rufnummer
