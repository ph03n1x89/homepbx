from homepbx.ami import parse_contacts, parse_registrations

REGS = """
 <Registration/ServerURI..............................>  <Auth....................>  <Status.......>
==========================================================================================

 trunk1-n1/sip:tel.t-online.de                           trunk1-auth                 Registered        (exp. 433s)
 trunk1-n2/sip:tel.t-online.de                           trunk1-auth                 Rejected

Objects found: 2
"""

CONTACTS = """
  Contact:  <Aor/ContactUri..........................> <Hash....> <Status> <RTT(ms)..>
==========================================================================================

  Contact:  200/sip:200@192.168.20.85:52341;ob              4c1a2b3c4d Avail        12.345
  Contact:  trunk1-n1/sip:tel.t-online.de                 9f8e7d6c5b NonQual       nan

Objects found: 2
"""


def test_parse_registrations():
    assert parse_registrations(REGS) == {"trunk1-n1": "Registered", "trunk1-n2": "Rejected"}


def test_parse_contacts():
    c = parse_contacts(CONTACTS)
    assert c["200"] == "Avail"
    assert c["trunk1-n1"] == "NonQual"
