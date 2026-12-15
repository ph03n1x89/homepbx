import re

import pytest

from homepbx import generator as g


def sections(conf: str) -> dict[str, list[str]]:
    """[name] -> Liste der Abschnitts-Bloecke (ein Name kann mehrfach vorkommen)."""
    out: dict[str, list[str]] = {}
    for m in re.finditer(r"^\[([^\]]+)\]\n(.*?)(?=^\[|\Z)", conf, re.S | re.M):
        out.setdefault(m.group(1), []).append(m.group(2))
    return out


def test_national():
    assert g.national("+49305550104", "49") == "0305550104"
    assert g.national("0049305550104", "49") == "0305550104"
    assert g.national("0305550104", "49") == "0305550104"


def test_validate_ok(snap):
    assert g.validate(snap) == []


def test_pjsip_telekom_per_number_matches_freepbx(snap):
    conf = g.generate_pjsip(snap)
    secs = sections(conf)
    # Je aktiver Rufnummer: registration, aor, endpoint unter demselben Namen
    assert len(secs["trunk1-n1"]) == 3
    reg = next(b for b in secs["trunk1-n1"] if "type=registration" in b)
    assert "client_uri=sip:+49305550101@tel.t-online.de" in reg
    assert "contact_user=+49305550101" in reg
    assert "transport=transport-tcp" in reg
    assert "expiration=480" in reg
    assert "line=yes" in reg and "endpoint=trunk1-n1" in reg
    ep = next(b for b in secs["trunk1-n1"] if "type=endpoint" in b)
    assert "from_user=0305550101" in ep
    assert "rtp_keepalive=1" in ep
    assert "from_domain=tel.t-online.de" in ep
    assert "allow=g722,alaw,ulaw" in ep
    auth = secs["trunk1-auth"][0]
    assert "username=anonymous@t-online.de" in auth
    # deaktivierte Nummer erzeugt nichts
    assert "trunk1-n4" not in secs
    assert "outbound_proxy" not in conf


def test_pjsip_transports(snap):
    secs = sections(g.generate_pjsip(snap))
    tcp = secs["transport-tcp"][0]
    assert "bind=0.0.0.0:5060" in tcp
    assert "local_net=192.168.20.0/24" in tcp
    assert "external_signaling_address=example.dyndns.test" in tcp


def test_pjsip_extensions(snap):
    secs = sections(g.generate_pjsip(snap))
    ep = next(b for b in secs["100"] if "type=endpoint" in b)
    assert "context=from-ext-100" in ep
    assert 'callerid="Macbook" <100>' in ep
    aor = next(b for b in secs["103"] if "type=aor" in b)
    assert "max_contacts=2" in aor
    assert "password=pw100" in secs["100-auth"][0]


def test_incoming_routing(snap):
    conf = g.generate_extensions(snap)
    secs = sections(conf)
    ft = secs["from-trunk"][0]
    assert "exten => +49305550101,1,Goto(in-n1,s,1)" in ft
    assert "exten => 0305550101,1,Goto(in-n1,s,1)" in ft
    assert "in-n4" not in conf  # deaktiviert
    in1 = secs["in-n1"][0]
    # anonyme Anrufer zuerst, dann das Ziel der Nummer
    assert in1.index("anonymous") < in1.index("Goto(ring-groups,g1,1)")
    assert "exten => r1,1,Hangup()" in in1
    assert "Goto(external-targets,x1,1)" in secs["in-n2"][0]
    assert "Goto(ext-local,102,1)" in secs["in-n3"][0]


def test_ring_group_and_fallback(snap):
    secs = sections(g.generate_extensions(snap))
    rg = secs["ring-groups"][0]
    assert "Set(TARGETS=${TARGETS}&PJSIP/100)" in rg and "Dial(${TARGETS:1},20," in rg
    assert "Goto(ext-local,102,1)" in rg
    assert "exten => 600,1,Goto(ring-groups,g1,1)" in secs["ext-local"][0]


def test_sequential_group(snap):
    snap["ring_groups"][0]["strategy"] = "sequential"
    rg = sections(g.generate_extensions(snap))["ring-groups"][0]
    assert rg.index("Dial(PJSIP/100,20,") < rg.index("Dial(PJSIP/102,20,")


def test_external_target_uses_via_number(snap):
    x = sections(g.generate_extensions(snap))["external-targets"][0]
    assert "Set(CALLERID(num)=0305550102)" in x
    assert "Dial(PJSIP/01700000000@trunk1-n2,60)" in x


def test_outbound_permissions(snap):
    secs = sections(g.generate_extensions(snap))
    o100 = secs["out-100"][0]
    # Ausland gesperrt, Inland ueber eigene Nummer
    assert re.search(r"exten => _00\.,1,NoOp\(Gesperrt\)", o100)
    assert "Dial(PJSIP/${EXTEN}@trunk1-n1,120,T)" in o100
    assert "Set(CALLERID(num)=0305550101)" in o100
    assert "_0900." in o100
    o102 = secs["out-102"][0]
    assert "exten => _00.,1,NoOp(Ausgehend ${EXTEN})" in o102
    assert "Dial(PJSIP/${EXTEN}@trunk1-n3,120,T)" in o102
    # Notruf immer moeglich
    assert "exten => 112,1" in o100
    # Telefon ohne Rufnummer: nichts geht raus
    o103 = secs["out-103"][0]
    assert "ss-noservice" in o103 and "Dial(" not in o103
    # interne Nummern zuerst
    f100 = secs["from-ext-100"][0]
    assert f100.index("include => ext-local") < f100.index("include => out-100")


def test_emergency_number_setting(snap):
    snap["settings"]["emergency_number_id"] = "3"
    o100 = sections(g.generate_extensions(snap))["out-100"][0]
    block = o100.split("exten => 110,1")[1].split("exten => 112")[0]
    assert "@trunk1-n3" in block


def test_unsupported_target_rejected(snap):
    snap["trunks"][0]["numbers"][0]["target_type"] = "zauberei"
    with pytest.raises(g.GeneratorError, match="gibt es in dieser Version noch nicht"):
        g.generate(snap)


def test_missing_target_rejected(snap):
    snap["trunks"][0]["numbers"][2]["target_id"] = 99
    assert any("existiert nicht mehr" in e for e in g.validate(snap))


def test_group_loop_detected(snap):
    snap["ring_groups"].append({"id": 2, "name": "B", "internal_number": None, "strategy": "all",
                                "ring_seconds": 10, "fallback_type": "ring_group", "fallback_id": 1,
                                "members": [1]})
    snap["ring_groups"][0]["fallback_type"] = "ring_group"
    snap["ring_groups"][0]["fallback_id"] = 2
    assert any("im Kreis" in e for e in g.validate(snap))


def test_duplicate_internal_number(snap):
    snap["ring_groups"][0]["internal_number"] = "100"
    assert any("doppelt" in e for e in g.validate(snap))


def test_names_are_sanitized(snap):
    snap["extensions"][0]["name"] = 'Bad"Name;[x]'
    conf = g.generate_pjsip(snap)
    assert 'callerid="BadNamex" <100>' in conf


def test_custom_provider_single_registration(snap):
    snap["trunks"].append({
        "id": 2, "name": "Sipgate", "provider_template": "custom", "enabled": 1,
        "auth_username": "1234567e0", "password": "x",
        "sip": {"server": "sipgate.de", "transport": "udp", "register_per_number": False},
        "numbers": [{"id": 9, "trunk_id": 2, "e164": "+49301234567", "label": "", "register": 1,
                     "target_type": "extension", "target_id": 1, "enabled": 1}],
    })
    secs = sections(g.generate_pjsip(snap))
    assert any("type=registration" in b for b in secs["trunk2"])
    assert "match=sipgate.de" in secs["trunk2-identify"][0]
    ext = g.generate_extensions(snap)
    assert "exten => +49301234567,1,Goto(in-n9,s,1)" in ext


def test_generate_returns_all_files(snap):
    res = g.generate(snap)
    assert set(res.files) == {"pjsip.conf", "extensions.conf", "rtp.conf", "voicemail.conf", "features.conf", "mail.json", "phonebook.conf", "blocklist.conf"}
    assert "rtpstart=30000" in res.files["rtp.conf"]
    for name, text in res.files.items():
        if name.endswith(".json"):
            continue
        assert text.startswith("; Automatisch erzeugt")


def test_blf_hints_and_pickup(snap):
    ext = g.generate_extensions(snap)
    e = snap["extensions"][0]
    assert f"exten => {e['internal_number']},hint,PJSIP/{e['sip_username']}" in ext
    assert f"Set(__PICKUPMARK={e['internal_number']})" in ext
    assert "exten => _**X.,1,Pickup(${EXTEN:2}@PICKUPMARK)" in ext
    pj = g.generate_pjsip(snap)
    assert "subscribe_context=ext-local" in pj


def test_dnd_and_forwarding(snap):
    ext = g.generate_extensions(snap)
    secs = sections(ext)
    local = secs["ext-local"][0]
    block = local.split("exten => 100,1")[1].split("exten => 102,")[0]
    assert "GotoIf(${DB_EXISTS(HOMEPBX_DND/100)}?dnd)" in block
    assert "GotoIf(${DB_EXISTS(HOMEPBX_CF/100)}?cf)" in block
    assert block.index("?dnd)") < block.index("Dial(PJSIP/100")
    assert "GotoIf(${DIALPLAN_EXISTS(cf-out-100,${CFTARGET},1)}?cf-out-100,${CFTARGET},1)" in block
    # nicht erlaubtes Ziel: Umleitung ignorieren, normal klingeln
    assert block.rstrip().endswith("same => n,Goto(ring)")
    assert "same => n(ring),Set(__PICKUPMARK=100)" in block
    # interne Umleitung klingelt direkt, externe geht über die eigene Rufnummer raus
    assert "Dial(PJSIP/102," in secs["cf-internal"][0]
    cf = secs["cf-out-100"][0]
    assert "Set(CALLERID(num)=0305550101)" in cf and "Dial(PJSIP/${EXTEN}@trunk1-n1,60)" in cf
    # Sterncodes im Kontext des Telefons
    fe = secs["from-ext-100"][0]
    for code in ("exten => *76,", "exten => *78,", "exten => *79,", "exten => _*21X.,", "exten => _*21*X.,",
                 "exten => *22,", "exten => #21,"):
        assert code in fe
    assert "Set(DB(HOMEPBX_CF/100)=${T})" in fe
    # Ausland gesperrt -> 00 als Umleitungsziel abgelehnt
    assert '"${T:0:2}" = "00"]?bad' in fe
    # Gruppen lassen Telefone mit Nicht stören aus
    assert "DB_EXISTS(HOMEPBX_DND/100)" in secs["ring-groups"][0]


def test_transfer_settings(snap):
    pj = g.generate_pjsip(snap)
    assert "set_var=TRANSFER_CONTEXT=from-ext-100" in pj and "allow_transfer=yes" in pj
    feat = g.generate_features(snap)
    assert "blindxfer=##" in feat and "atxfer=*2" in feat
    # Anrufer von außen bekommen kein T (könnten sonst selbst weiterverbinden)
    ext = g.generate_extensions(snap)
    assert "?T)}" in ext
    for line in ext.splitlines():
        if "Dial(" in line and "@trunk" in line and "cf-out" not in line:
            assert not line.rstrip(")").endswith(",t")


def _cf_out(snap, sip_username):
    return sections(g.generate_extensions(snap))[f"cf-out-{sip_username}"][0]


def test_forward_checks_international_and_premium_at_call_time(snap):
    """Telefon 100: Ausland und Sonderrufnummern gesperrt – auch für bereits gespeicherte Umleitungen."""
    cf = _cf_out(snap, "100")
    for pat in ["_00."] + g.PREMIUM_PATTERNS:
        assert f"exten => {pat},1,NoOp(Umleitung nach ${{EXTEN}} gesperrt)" in cf
    assert cf.count("Goto(ext-local,100,ring)") == 1 + len(g.PREMIUM_PATTERNS)
    # Inland bleibt erlaubt
    assert "exten => _0X.,1,NoOp(Umleitung von 100" in cf


def test_forward_rules_follow_permission_change(snap):
    """Rechte ändern + anwenden genügt: die AstDB-Umleitung bleibt, die Sperre gilt sofort."""
    cf = _cf_out(snap, "102")  # 102 darf ins Ausland
    assert "exten => _00.," not in cf
    assert "exten => _0900.," in cf
    snap["extensions"][1]["allow_international"] = 0
    snap["extensions"][1]["allow_premium"] = 1
    cf = _cf_out(snap, "102")
    assert "exten => _00.,1,NoOp(Umleitung nach ${EXTEN} gesperrt)" in cf
    assert "_0900." not in cf


def test_forward_without_outbound_number_rings_normally(snap):
    ext = g.generate_extensions(snap)
    block = sections(ext)["ext-local"][0].split("exten => 103,1")[1].split("exten => ")[0]
    assert "cf-out-103" not in block
    assert block.rstrip().endswith("same => n,Goto(ring)")
    assert "cf-out-103" not in sections(ext)


def test_internal_forward_and_emergency_unchanged(snap):
    secs = sections(g.generate_extensions(snap))
    assert "Dial(PJSIP/102," in secs["cf-internal"][0]
    out = secs["out-100"][0]
    assert "exten => 110,1,NoOp(Notruf)" in out and "exten => 112,1,NoOp(Notruf)" in out


def test_plus_numbers_are_mapped_to_normal_dialing(snap):
    ext = g.generate_extensions(snap)
    assert "exten => _+49X.,1,NoOp" in ext and "Goto(out-100,0${EXTEN:3},1)" in ext
    assert "exten => _+X.,1,NoOp" in ext and "Goto(out-100,00${EXTEN:1},1)" in ext
