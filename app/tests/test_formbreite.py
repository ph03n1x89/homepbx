"""Einheitliche Formularbreite: eine Variable, kein Einzelwert je Seite."""
import re
from pathlib import Path

from .test_web import client  # noqa: F401

CSS = Path(__file__).resolve().parent.parent / "homepbx" / "static" / "style.css"


def test_form_width_is_one_variable():
    css = CSS.read_text()
    assert "--form-w:800px" in css
    assert re.search(r"form\.card, \.card\.form \{[^}]*max-width:var\(--form-w\)", css)
    assert "max-width:620px" not in css


def test_provider_page_groups_notes_and_form(client):  # noqa: F811
    html = client.get("/leitungen/neu").text
    assert 'class="form-page"' in html
    assert html.index('class="form-page"') < html.index('name="provider_template"')
