"""Erreichbarkeit von Leitungen und Telefonen: Verlauf und Benachrichtigung.

Ein Hintergrund-Wächter prüft alle 30 Sekunden, ob die eingeschalteten Rufnummern beim
Anbieter angemeldet und die Telefone mit der Anlage verbunden sind.

- Jeder Wechsel (angemeldet ↔ abgemeldet, verbunden ↔ nicht verbunden) landet im Verlauf
  (eine JSON-Zeile je Wechsel, die neuesten paar tausend bleiben).
- Ist etwas länger als die eingestellte Zeit weg, geht eine E-Mail raus; kommt es wieder,
  folgt auf Wunsch eine Entwarnung. Kurze Aussetzer (Neustart, erneute Anmeldung) lösen so
  keine Mail aus. In der Ruhezeit bleiben Mails liegen und kommen danach, falls noch aktuell.

Der Zustand liegt in einer kleinen JSON-Datei im Datenverzeichnis, damit ein Neustart der
Oberfläche weder doppelte Warnungen noch eine verlorene Entwarnung verursacht.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import time as dtime
from email.message import EmailMessage
from pathlib import Path

from .i18n import N_, _, ngettext

LINE_OK = "Registered"
PHONE_OK = "Avail"
UNREACHABLE = "Asterisk nicht erreichbar"

STATUS_TEXT = {
    "Registered": N_("angemeldet"),
    "Unregistered": N_("nicht angemeldet"),
    "Rejected": N_("vom Anbieter abgelehnt (Zugangsdaten prüfen)"),
    "Stopped": N_("Anmeldung gestoppt"),
    "Avail": N_("verbunden"),
    "Unavail": N_("antwortet nicht"),
    "Unknown": N_("Zustand unbekannt"),
    "NonQual": N_("verbunden"),
    "nicht verbunden": N_("nicht verbunden"),
    UNREACHABLE: N_("Asterisk ist nicht erreichbar"),
}

DEFAULT_LINE_MINUTES = 5
DEFAULT_PHONE_MINUTES = 15
HISTORY_KEEP = 3000
_history_lock = threading.Lock()  # Wächter (Anhängen) und Löschen in der Oberfläche


def status_text(status: str) -> str:
    """Zustand in Alltagssprache (aktuelle Sprache). Die Schlüssel bleiben im Verlauf unverändert."""
    return _(STATUS_TEXT[status]) if status in STATUS_TEXT else status


def is_ok(item: dict) -> bool:
    if item["kind"] == "line":
        return item["status"] == LINE_OK
    return item["status"] in (PHONE_OK, "NonQual")


# ---------------------------------------------------------------- Zustand und Verlauf

def load_state(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {"alerts": {}, "last": {}}
    if not isinstance(data, dict):
        return {"alerts": {}, "last": {}}
    return {"alerts": data.get("alerts") or {}, "last": data.get("last") or {}}


def _atomic_write(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def save_state(path: Path, state: dict) -> None:
    _atomic_write(path, json.dumps(state))


def changes(items: list[dict], last: dict, now: float) -> tuple[dict, list[dict]]:
    """Neuer „letzter Stand“ und die Wechsel seit dem vorigen Durchlauf.

    Gewechselt hat nur, was vorher schon bekannt war und jetzt zwischen gut und schlecht
    wechselt (z. B. Unregistered → Rejected ist kein neuer Eintrag). Das erste Auftauchen zählt nicht.
    """
    new_last, out = {}, []
    for it in items:
        ok = is_ok(it)
        prev = last.get(it["id"])
        new_last[it["id"]] = {"ok": ok, "status": it["status"], "since": now}
        if prev is None:
            continue
        if prev.get("ok") == ok:
            new_last[it["id"]]["since"] = prev.get("since", now)
            continue
        out.append({"ts": now, "id": it["id"], "kind": it["kind"], "name": it["name"], "ok": ok,
                    "status": it["status"], "prev_since": prev.get("since")})
    return new_last, out


def append_history(path: Path, entries: list[dict]) -> None:
    if not entries:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _history_lock:
        with path.open("a") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        try:
            lines = path.read_text().splitlines()
        except OSError:
            return
        if len(lines) > HISTORY_KEEP + 500:
            _atomic_write(path, "\n".join(lines[-HISTORY_KEEP:]) + "\n")


def delete_history(path: Path, match) -> int:
    """Löscht alle Einträge, für die match(eintrag) wahr ist; gibt die Anzahl zurück."""
    path = Path(path)
    with _history_lock:
        try:
            lines = path.read_text().splitlines()
        except OSError:
            return 0
        keep, removed = [], 0
        for line in lines:
            try:
                hit = bool(match(json.loads(line)))
            except ValueError:
                hit = False
            if hit:
                removed += 1
            else:
                keep.append(line)
        if removed:
            _atomic_write(path, "\n".join(keep) + "\n" if keep else "")
        return removed


def read_history(path: Path, limit: int = 500) -> list[dict]:
    """Neueste zuerst."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- Benachrichtigung

def evaluate(items: list[dict], alerts: dict, now: float) -> tuple[dict, list[dict], list[dict]]:
    """Neuer Warn-Zustand, neu zu meldende Ausfälle, neu zu meldende Entwarnungen.

    items: nur, was beobachtet werden soll – [{"id", "kind", "name", "status", "threshold": Sekunden,
           "since": seit wann im jetzigen Zustand (optional, aus dem Verlauf)}].
    alerts: {"n3": {"down_since": 1700000000, "alerted": false, "status": "Rejected"}}
    Ein Ausfall wird gemeldet, sobald er threshold andauert; die Entwarnung nur, wenn vorher gewarnt wurde.
    """
    new: dict = {}
    down, up = [], []
    for it in items:
        old = alerts.get(it["id"]) or {}
        if is_ok(it):
            if old.get("alerted"):
                up.append({**it, "down_since": old.get("down_since", now)})
            continue
        entry = {"down_since": old.get("down_since", it.get("since", now)), "alerted": bool(old.get("alerted")),
                 "status": it["status"]}
        if not entry["alerted"] and now - entry["down_since"] >= it["threshold"]:
            down.append({**it, "down_since": entry["down_since"]})
        new[it["id"]] = entry
    # Gelöschte, ausgeschaltete oder nicht mehr beobachtete Einträge fallen still heraus
    return new, down, up


def defer_up(alerts: dict, items: list[dict]) -> None:
    """Entwarnung konnte nicht raus (Ruhezeit, Mailfehler): beim nächsten Durchlauf noch einmal."""
    for it in items:
        alerts[it["id"]] = {"down_since": it["down_since"], "alerted": True, "status": it["status"]}


def mark_alerted(alerts: dict, items: list[dict]) -> None:
    for it in items:
        if it["id"] in alerts:
            alerts[it["id"]]["alerted"] = True


def parse_hhmm(value: str) -> dtime | None:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (value or "").strip())
    return dtime(int(m.group(1)), int(m.group(2))) if m else None


def in_quiet_time(now_local: dtime, start: str, end: str) -> bool:
    a, b = parse_hhmm(start), parse_hhmm(end)
    if not a or not b or a == b:
        return False
    if a < b:
        return a <= now_local < b
    return now_local >= a or now_local < b  # über Mitternacht, z. B. 22:00–07:00


def duration(seconds: float) -> str:
    m = max(1, int(seconds // 60))
    if m < 60:
        return ngettext("%(num)s Minute", "%(num)s Minuten", m)
    h, m = divmod(m, 60)
    if h >= 48:
        return _("%(days)s Tage %(hours)s Std.", days=h // 24, hours=h % 24)
    return _("%(hours)s Std. %(minutes)s Min.", hours=h, minutes=m) if m else _("%(hours)s Std.", hours=h)


def _what(it: dict) -> str:
    if it["kind"] == "line":
        return _("Leitung %(name)s", name=it["name"])
    return _("Telefon %(name)s", name=it["name"])


def _subject(items: list[dict], down: bool) -> str:
    if len(items) == 1:
        it = items[0]
        if it["kind"] == "line":
            if down:
                return _("HomePBX: Leitung %(name)s ist abgemeldet", name=it["name"])
            return _("HomePBX: Leitung %(name)s ist wieder angemeldet", name=it["name"])
        if down:
            return _("HomePBX: Telefon %(name)s ist nicht erreichbar", name=it["name"])
        return _("HomePBX: Telefon %(name)s ist wieder erreichbar", name=it["name"])
    kinds = {it["kind"] for it in items}
    n = len(items)
    if kinds == {"line"}:
        return _("HomePBX: %(n)s Leitungen ausgefallen", n=n) if down else _("HomePBX: %(n)s Leitungen wieder da", n=n)
    if kinds == {"phone"}:
        return _("HomePBX: %(n)s Telefone ausgefallen", n=n) if down else _("HomePBX: %(n)s Telefone wieder da", n=n)
    if down:
        return _("HomePBX: %(n)s Leitungen/Telefone ausgefallen", n=n)
    return _("HomePBX: %(n)s Leitungen/Telefone wieder da", n=n)


def _message(sender: str, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"HomePBX <{sender}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    return msg


def down_message(sender: str, to: str, items: list[dict], now: float, fmt_time) -> EmailMessage:
    rows = "\n".join("- " + _("%(what)s: %(status)s, seit %(since)s (%(duration)s)", what=_what(it),
                                 status=status_text(it["status"]), since=fmt_time(it["down_since"]),
                                 duration=duration(now - it["down_since"])) for it in items)
    hints = []
    if any(it["kind"] == "line" for it in items):
        hints.append(_("Solange eine Leitung abgemeldet ist, kommen Anrufe auf dieser Nummer nicht an, und "
                       "ausgehende Anrufe darüber gehen nicht. Häufige Ursachen: Internet gestört, Störung beim "
                       "Anbieter, geändertes Passwort."))
    if any(it["kind"] == "phone" for it in items):
        hints.append(_("Ein nicht erreichbares Telefon klingelt bei Anrufen nicht. Häufige Ursachen: Telefon aus "
                       "oder ohne Netz, App beendet, WLAN gewechselt."))
    body = (_("Hallo,\n\nfolgendes ist gerade nicht erreichbar:") + "\n\n" + rows + "\n\n" + "\n\n".join(hints) +
            "\n\n" + _("Details zeigen „Leitungen & Nummern“, „Telefone“ und „Protokolle → Erreichbarkeit“ "
                         "in der Oberfläche.") + "\n\n" + _("Deine HomePBX") + "\n")
    return _message(sender, to, _subject(items, True), body)


def up_message(sender: str, to: str, items: list[dict], now: float, fmt_time) -> EmailMessage:
    rows = "\n".join("- " + _("%(what)s: wieder da nach %(duration)s (weg seit %(since)s)", what=_what(it),
                                 duration=duration(now - it["down_since"]), since=fmt_time(it["down_since"]))
                      for it in items)
    return _message(sender, to, _subject(items, False),
                    _("Hallo,\n\nEntwarnung:") + "\n\n" + rows + "\n\n" + _("Deine HomePBX") + "\n")
