"""„Nicht stören“ und Umleitung je Telefon.

Der Zustand liegt in der Asterisk-Datenbank (AstDB), damit die Sterncodes am Telefon
sofort wirken, ohne dass Änderungen angewendet werden müssen. Die Oberfläche liest und
setzt ihn über die Manager-Schnittstelle.
"""
from __future__ import annotations

import re

from .generator import DB_CF, DB_DND, PREMIUM_PREFIXES
from .i18n import N_, _

# Sterncodes für die Übersichtsseite: (Code, Was passiert, Hinweis)
STAR_CODES = [
    (N_("Nicht stören"), [
        ("*76", N_("Nicht stören ein- oder ausschalten"), N_("Ein Piepton = an, zwei Pieptöne = aus.")),
        ("*78", N_("Nicht stören einschalten"), N_("Anrufe gehen direkt dorthin, wo sie sonst nach dem Klingeln landen (z. B. Mailbox), sonst besetzt.")),
        ("*79", N_("Nicht stören ausschalten"), ""),
    ]),
    (N_("Umleitung"), [
        (N_("*21 + Nummer"), N_("Alle Anrufe für dieses Telefon umleiten, z. B. *2101701234567"), N_("Auch *21*Nummer geht. Ziel: interne Nummer oder Rufnummer mit Vorwahl.")),
        (N_("*22 oder #21"), N_("Umleitung ausschalten"), N_("Zwei Pieptöne = aus.")),
    ]),
    (N_("Gespräche"), [
        (N_("**Nummer"), N_("Anruf heranholen, der bei einem anderen Telefon klingelt, z. B. **101"), N_("Auch per Besetztlampenfeld-Taste.")),
        ("##", N_("Während des Gesprächs: weiterverbinden ohne Rückfrage, dann Zielnummer wählen"), N_("Die Weiterleiten-Taste des Telefons geht genauso.")),
        ("*2", N_("Während des Gesprächs: weiterverbinden mit Rückfrage"), N_("Nach der Rückfrage auflegen = verbinden; *1 = abbrechen, *3 = zu dritt.")),
    ]),
    (N_("Mailbox und Test"), [
        ("*97", N_("Eigene Mailbox abhören"), N_("Nur bei Telefonen mit Mailbox.")),
        ("*98", N_("Beliebige Mailbox abhören (fragt nach Nummer und PIN)"), ""),
        ("*43", N_("Echo-Test: du hörst dich selbst"), N_("Gut zum Prüfen von Ton und Verzögerung.")),
    ]),
]


class StateError(Exception):
    pass


def parse_db(text: str, family: str) -> dict[str, str]:
    """Ausgabe von 'database show FAMILIE' -> {schlüssel: wert}."""
    out = {}
    for line in text.splitlines():
        m = re.match(rf"^/{re.escape(family)}/(\S+)\s*:\s*(.*?)\s*$", line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def read(ami_conn) -> tuple[dict[str, str], dict[str, str]]:
    """(Nicht stören, Umleitungen) je interner Nummer."""
    return (parse_db(ami_conn.command(f"database show {DB_DND}"), DB_DND),
            parse_db(ami_conn.command(f"database show {DB_CF}"), DB_CF))


def check_target(raw: str, ext: dict, internal_numbers: set[str]) -> str:
    """Prüft ein Umleitungsziel wie der Sterncode *21; gibt die Ziffern zurück oder wirft StateError."""
    t = re.sub(r"\D", "", raw or "")
    if not t:
        raise StateError(_("Bitte eine Zielnummer eingeben."))
    if t == ext["internal_number"]:
        raise StateError(_("Ein Telefon kann nicht auf sich selbst umleiten."))
    if t in internal_numbers:
        return t
    if not ext.get("outbound_number_id"):
        raise StateError(_("Dieses Telefon hat keine Rufnummer für ausgehende Anrufe, darum geht nur eine interne Umleitung."))
    if not t.startswith("0"):
        raise StateError(_("Externe Ziele bitte mit Vorwahl eingeben, z. B. 0170…"))
    if t.startswith("00") and not ext.get("allow_international"):
        raise StateError(_("Auslandsnummern sind für dieses Telefon gesperrt."))
    if any(t.startswith(p) for p in PREMIUM_PREFIXES) and not ext.get("allow_premium"):
        raise StateError(_("Sondernummern sind für dieses Telefon gesperrt."))
    return t


def set_dnd(ami_conn, internal: str, on: bool) -> None:
    if on:
        ami_conn.command(f"database put {DB_DND} {internal} 1")
    else:
        ami_conn.command(f"database del {DB_DND} {internal}")


def set_forward(ami_conn, internal: str, target: str | None) -> None:
    if target:
        ami_conn.command(f"database put {DB_CF} {internal} {target}")
    else:
        ami_conn.command(f"database del {DB_CF} {internal}")
