from homepbx import live

from .test_web import client  # noqa: F401

CONCISE = "\n".join([
    # eingehend auf 5550101, verbunden mit 102
    "PJSIP/trunk1-n3-00000010!in-n3!s!4!Up!Dial!PJSIP/102,30!017112345!!!3!95!br-1",
    "PJSIP/102-00000011!from-ext-102!!1!Up!AppDial!(Outgoing Line)!102!!!3!94!br-1",
    # 100 ruft raus über 5550102
    "PJSIP/100-00000012!out-100!0301234!3!Up!Dial!PJSIP/0301234@trunk1-n4,120!100!!!3!20!br-2",
    "PJSIP/trunk1-n4-00000013!from-trunk!!1!Up!AppDial!(Outgoing Line)!0301234!!!3!19!br-2",
    # anonymer Anrufer im Sprachmenü
    "PJSIP/trunk1-n2-00000014!ivr-1!s!3!Up!Background!ivr!anonymous!!!3!7!",
    # klingelt gerade bei 101
    "PJSIP/trunk1-n1-00000015!ext-local!101!3!Ring!Dial!PJSIP/101,30!0400111!!!3!4!",
    "PJSIP/101-00000016!from-ext-101!!1!Ringing!AppDial!(Outgoing Line)!101!!!3!4!",
])

PHONES = {"100": {"internal_number": "100", "name": "Macbook"}, "101": {"internal_number": "101", "name": "iPhone"},
          "102": {"internal_number": "102", "name": "Büro"}}
NUMBERS = {1: {"e164": "030 5550104", "label": "Fax"}, 2: {"e164": "030 5550103", "label": "Büro"},
           3: {"e164": "030 5550101", "label": "Haupt"}, 4: {"e164": "030 5550102", "label": ""}}


def test_build_calls():
    calls = live.build_calls(live.parse_concise(CONCISE), PHONES, NUMBERS, {1: "Telekom"})
    assert len(calls) == 4
    inc = calls[0]
    assert inc["direction"] == "eingehend" and inc["phone"] == "102 Büro" and inc["partner"] == "017112345"
    assert inc["line"] == "030 5550101 · Haupt" and inc["duration_text"] == "1:35" and inc["state"] == "verbunden"
    out = calls[1]
    assert out["direction"] == "ausgehend" and out["phone"] == "100 Macbook" and out["partner"] == "0301234"
    ivr = calls[2]
    assert ivr["state"] == "im Sprachmenü" and ivr["partner"] == "unterdrückt"
    ring = calls[3]
    assert ring["state"] == "klingelt bei 101 iPhone"


def test_live_page_without_asterisk(client):
    page = client.get("/live").text
    assert "Aktive Gespräche" in page
    assert "aktive Gespräche" in client.get("/").text
