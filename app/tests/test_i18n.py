"""Mehrsprachigkeit: Sprachdateien vollständig, Sprachwahl, Seiten und Mails auf Englisch."""
import html
import re
from datetime import datetime

import pytest
import yaml

from homepbx import generator, i18n, linewatch, mailer

from .test_web import client  # noqa: F401 – Fixture


def test_catalogs_complete():
    """Jede Sprachdatei deckt alle Texte ab, ohne Überbleibsel, mit passenden Platzhaltern."""
    codes = [c for c, _n in i18n.available() if c != i18n.SOURCE]
    assert "en" in codes
    for code in codes:
        r = i18n.check(code)
        assert not r["missing"], f"{code}: fehlende Übersetzungen {r['missing'][:10]}"
        assert not r["unused"], f"{code}: überflüssige Einträge {r['unused'][:10]}"
        assert not r["wrong"], f"{code}: Platzhalter/Mehrzahl falsch {r['wrong'][:10]}"


def test_catalog_meta_and_html():
    data = yaml.safe_load((i18n.LOCALE_DIR / "en.yaml").read_text(encoding="utf-8"))
    meta = data["_meta"]
    assert meta["name"] == "English" and len(meta["weekdays"]) == 7
    for key in ("date", "datetime", "datetime_seconds", "day_month"):
        datetime(2026, 12, 10, 9, 5).strftime(meta[key])
    # HTML in Texten muss in der Übersetzung genauso vorkommen (Links, Hervorhebungen)
    for msgid, value in data.items():
        if msgid == "_meta":
            continue
        for v in value if isinstance(value, list) else [value]:
            assert re.findall(r"</?(\w+)", msgid) == re.findall(r"</?(\w+)", v), msgid
            assert msgid.count("%%") == v.count("%%"), msgid


def test_translate_fallback_and_plural():
    with i18n.use("en"):
        assert i18n._("Übersicht") == "Overview"
        assert i18n._("Gibt es nicht als Text") == "Gibt es nicht als Text"
        assert i18n._("Bitte über %(url)s aufrufen.", url="https://x") == "Please open via https://x."
        assert i18n.ngettext("%(num)s Minute", "%(num)s Minuten", 1) == "1 minute"
        assert i18n.ngettext("%(num)s Minute", "%(num)s Minuten", 5) == "5 minutes"
        assert i18n.fmt_date(datetime(2026, 12, 10, 9, 5)) == "2026-12-10 09:05"
    assert i18n._("Übersicht") == "Übersicht"
    assert i18n.fmt_date(datetime(2026, 12, 10, 9, 5)) == "10.12.2026 09:05"
    with i18n.use("xx"):  # unbekannte Sprache → Deutsch
        assert i18n.current() == "de"


def test_resolve_order():
    assert i18n.resolve("en", "de", "de", "de") == "en"          # eigene Wahl des Benutzers
    assert i18n.resolve("", "en", "de", "de") == "en"            # Cookie
    assert i18n.resolve("", "", "en", "de") == "en"              # Standard der Anlage
    assert i18n.resolve("", "", "auto", "en-US,en;q=0.9") == "en"  # Browser
    assert i18n.resolve("", "", "auto", "fr-FR,fr;q=0.9") == "de"  # unbekannt → Deutsch
    assert i18n.resolve("", "", "auto", None) == "de"


def test_language_switch(client):  # noqa: F811
    assert "Übersicht" in client.get("/").text
    r = client.post("/sprache/waehlen", data={"lang": "en", "next": "/telefone"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/telefone"
    page = client.get("/").text
    assert '<html lang="en">' in page and "Overview" in page and "Übersicht" not in page
    # Wahl hängt am Benutzer: auch ohne Cookie (anderes Gerät) bleibt es Englisch
    client.cookies.delete(i18n.COOKIE)
    assert "Overview" in client.get("/").text
    # zurück auf automatisch → Standard der Anlage (Deutsch)
    client.post("/sprache/waehlen", data={"lang": "auto", "next": "/"})
    assert "Übersicht" in client.get("/").text
    # keine Weiterleitung auf fremde Seiten
    r = client.post("/sprache/waehlen", data={"lang": "en", "next": "//evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_login_page_follows_browser(client):  # noqa: F811
    client.post("/abmelden")
    client.cookies.clear()
    page = client.get("/login", headers={"accept-language": "en-GB,en;q=0.8"}).text
    assert "Sign in" in page and "Anmelden" not in page


def test_default_language_setting(client):  # noqa: F811
    r = client.post("/einstellungen/sprache", data={"language": "en", "mail_language": "en"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Overview" in client.get("/").text
    r = client.post("/einstellungen/sprache", data={"language": "xx", "mail_language": "en"})
    assert "This language does not exist." in r.text


def _visible_text(page: str) -> list[str]:
    page = re.sub(r"(?s)<script.*?</script>|<style.*?</style>", "", page)
    attrs = re.findall(r'(?:placeholder|title|aria-label|data-confirm|alt)="([^"]*)"', page)
    lines = [ln.strip() for ln in html.unescape(re.sub(r"<[^>]+>", "\n", page)).split("\n")]
    return [ln for ln in lines + attrs if ln]


GERMAN = re.compile(r"[äöüÄÖÜß]|\b(und|oder|der|die|das|nicht|bitte|keine?|Telefon|Rufnummer|Anrufe?|Leitung|wird|für)\b")
# Daten aus der Anlage oder Eigennamen, die zu Recht deutsch bleiben
ALLOWED = ("Deutsch", "Meine Geräte", "Zugangsdaten", "Zugangsnummer", "Benutzername", "Firma; Mobil; Privat",
           "Fritzbox", "Telefónica")


def test_pages_have_no_german_left(client):  # noqa: F811
    client.post("/einstellungen/sprache", data={"language": "en", "mail_language": "en"})
    client.post("/leitungen/neu", data={"provider_template": "telekom", "name": "Telekom",
                                         "auth_password": "x-secret-12", "numbers": "030 5550104\n030 5550101"})
    client.post("/telefone/neu", data={"internal_number": "200", "name": "Desk", "device_kind": "yealink",
                                        "outbound_number_id": "1", "ring_seconds": "30", "max_contacts": "1",
                                        "enabled": "on"})
    client.post("/mailboxen/neu", data={"number": "300", "name": "Box", "pin": "1234", "email": "a@example.com"})
    seen, todo, problems = set(), ["/"], []
    while todo:
        url = todo.pop()
        if url in seen:
            continue
        seen.add(url)
        r = client.get(url)
        if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
            continue
        for line in _visible_text(r.text):
            if GERMAN.search(line) and not any(a in line for a in ALLOWED):
                problems.append(f"{url}: {line[:120]}")
        for href in re.findall(r'href="(/[^"#]*)"', r.text):
            if not href.startswith("/static") and not re.search(r"export|abruf|\.(wav|pdf|vcf|csv|txt)$", href):
                todo.append(href)
    assert len(seen) > 30
    assert not problems, "\n".join(problems[:30])


def test_mails_in_mail_language():
    snap = {"settings": {"mail_language": "en"}, "mailboxes": [], "mail": {"from": "pbx@example.com"}}
    conf = generator.generate_voicemail(snap)
    assert "emailsubject=New voice message from ${VM_CALLERID}" in conf
    assert "Your HomePBX\\n" in conf and "\n\n" not in conf.split("emailbody=")[1].split("\n[")[0]
    assert '"language": "en"' in generator.generate_mail_json(snap)
    de = generator.generate_voicemail({**snap, "settings": {}})
    assert "emailsubject=Neue Sprachnachricht von ${VM_CALLERID}" in de

    with i18n.use("en"):
        msg = mailer.fax_message({"from": "pbx@example.com"}, "a@example.com", "0301234", "", "2", None)
        assert msg["Subject"] == "Fax from 0301234 could not be received"
        item = {"kind": "line", "name": "030 5550104", "status": "Rejected", "down_since": 0}
        mail = linewatch.down_message("pbx@example.com", "a@example.com", [item], 600, lambda ts: "t")
        assert mail["Subject"] == "HomePBX: line 030 5550104 is unregistered"
        assert "rejected by the provider" in mail.get_content() and "10 minutes" in mail.get_content()


@pytest.mark.parametrize("lang,expected", [("de", "Neue Sprachnachricht"), ("en", "New voice message")])
def test_voicemail_subject(lang, expected):
    conf = generator.generate_voicemail({"settings": {"mail_language": lang}, "mailboxes": []})
    assert expected in conf
