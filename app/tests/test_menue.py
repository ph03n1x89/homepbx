"""Seitenmenü: Reihenfolge, eingeklappte Gruppen mit Auto-Öffnen, Reiter auf zusammengehörigen Seiten."""
import re

from .test_web import client  # noqa: F401


def _folds(html: str) -> dict[str, bool]:
    return {m.group(2): "open" in m.group(1) for m in re.finditer(r'<details class="nav-fold"([^>]*)>\s*<summary>([^<]+)</summary>', html)}


def _nav(html: str) -> list[str]:
    nav = html.split('<nav aria-label', 1)[1].split("</nav>", 1)[0]
    return re.findall(r'<a href="([^"]+)"', nav)


def test_menu_is_short_and_folds_closed(client):  # noqa: F811
    html = client.get("/").text
    assert _folds(html) == {"Bausteine": False, "Diagnose": False, "System": False}
    links = _nav(html)
    assert len(links) == 21 and links[:3] == ["/", "/anrufe", "/telefonbuch"]
    for gone in ("/live", "/statistik", "/sperrliste"):
        assert gone not in links  # stehen als Reiter in den Eltern-Seiten


def test_folds_open_on_their_pages(client):  # noqa: F811
    assert _folds(client.get("/zeitplaene").text) == {"Bausteine": True, "Diagnose": False, "System": False}
    assert _folds(client.get("/ansagen").text)["Bausteine"]
    assert _folds(client.get("/protokolle/sip").text) == {"Bausteine": False, "Diagnose": True, "System": False}
    assert _folds(client.get("/sterncodes").text)["Diagnose"]


def test_tabs_and_parent_highlight(client):  # noqa: F811
    for path, parent in (("/live", "/anrufe"), ("/statistik", "/anrufe"), ("/anrufe", "/anrufe"),
                         ("/sperrliste", "/telefonbuch"), ("/sperrliste/neu", "/telefonbuch")):
        html = client.get(path).text
        assert f'<a href="{parent}" class="on" aria-current="page">' in html, path
    for path in ("/live", "/statistik", "/anrufe", "/telefonbuch", "/sperrliste"):
        html = client.get(path).text
        assert 'class="tabs"' in html
        assert html.count('class="on" aria-current="page"') == 2, path  # Menü + Reiter


def test_menu_english(client):  # noqa: F811
    client.cookies.set("homepbx_lang", "en")
    html = client.get("/live").text
    assert "Building blocks" in html and "Diagnostics" in html and "Switch section" in html
    assert "Active calls" in html and "Appearance & language" in html


def test_system_fold_opens_on_system_pages(client):  # noqa: F811
    for path in ("/einstellungen", "/benutzer", "/updates", "/sicherung"):
        assert _folds(client.get(path).text)["System"], path
