"""Rückruf-Hinweis per Mail bei verpassten Anrufen.

Der Hintergrunddienst (web.py, alle 30 s) schaut in die Anrufliste. Ein verpasster Anruf
(eingehend, niemand hat abgenommen, weder Mailbox noch Fax) wird gemerkt und nach einer kurzen
Wartezeit zusammen mit weiteren in EINER Mail gemeldet. Nicht gemeldet wird: was gesperrt ist,
was schon zurückgerufen oder später doch angenommen wurde, was in der Ruhezeit passiert
(kommt danach gesammelt), und alles, was vor dem Einschalten lag.
"""
from __future__ import annotations

import json
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

from . import calls as callslib
from .i18n import _, ngettext

DEFAULT_DELAY = 2         # Minuten sammeln, bevor die Mail rausgeht
FINISH_AFTER = 90         # Sekunden nach dem letzten Gesprächsabschnitt gilt ein Anruf als beendet
MAX_AGE = 2 * 86400       # Wartende, die so alt sind, werden verworfen (z. B. Mailserver tagelang weg)
MAX_LISTED = 40
DONE_KEEP = 2000


def load_state(path: Path) -> dict:
    try:
        st = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        st = {}
    st.setdefault("since", None)
    st.setdefault("pending", [])
    st.setdefault("done", [])
    return st


def save_state(path: Path, st: dict) -> None:
    st["done"] = st["done"][-DONE_KEEP:]
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(path)


def collect(state: dict, calls: list[dict], now: float, *, handled, wanted) -> None:
    """Neue verpasste Anrufe in state['pending'] aufnehmen. calls: neueste zuerst.

    handled(call, later_calls) -> bool: schon zurückgerufen/später angenommen
    wanted(call) -> bool: Sperrliste, Telefon-Auswahl.
    """
    if state["since"] is None:
        state["since"] = now
    known = set(state["done"]) | {p["key"] for p in state["pending"]}
    for i, c in enumerate(calls):
        if c["key"] in known or c["start"].timestamp() < state["since"]:
            continue
        if now - c["end"].timestamp() < FINISH_AFTER:
            continue  # läuft vielleicht noch
        if not callslib.is_missed(c):
            state["done"].append(c["key"])
            continue
        if not wanted(c):
            state["done"].append(c["key"])
            continue
        state["pending"].append({"key": c["key"], "ts": c["start"].timestamp(), "end": c["end"].timestamp(),
                                 "other": c["other"] or "", "number_id": c["number_id"], "phones": c["phones"]})
    # Später erreicht oder zurückgerufen? (erst beim Versand zählt der Stand, daher bei jedem Durchlauf)
    keep = []
    for p in state["pending"]:
        if now - p["ts"] > MAX_AGE:
            state["done"].append(p["key"])
            continue
        later = [c for c in calls if c["start"].timestamp() > p["end"] and c["key"] != p["key"]]
        if handled(p, later):
            state["done"].append(p["key"])
            continue
        keep.append(p)
    state["pending"] = keep


def handled_by(p: dict, later: list[dict], cc: str = "49", area: str = "") -> bool:
    """Gleiche Nummer ruft später an und kommt durch, oder ein Telefon ruft sie an und erreicht sie."""
    if not p["other"]:
        return False
    for c in later:
        if not callslib.same_number(p["other"], c["other"], cc, area):
            continue
        if c["direction"] in ("in", "out") and c["result"] == "angenommen":
            return True
    return False


def due(state: dict, now: float, delay_minutes: int) -> bool:
    return bool(state["pending"]) and now - min(p["ts"] for p in state["pending"]) >= delay_minutes * 60


def _subject(items: list[dict]) -> str:
    if len(items) == 1:
        it = items[0]
        return _("HomePBX: Verpasster Anruf von %(who)s", who=it["name"] or it["num"] or _("unbekannt"))
    return _("HomePBX: %(n)s verpasste Anrufe", n=len(items))


def message(sender: str, to: str, items: list[dict], fmt_time) -> EmailMessage:
    """items (älteste zuerst): {"ts", "name", "num" (lesbar), "line" (angerufene Nummer), "phones" (Text)}."""
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(it["num"] or "?", []).append(it)
    blocks = []
    for who_items in sorted(groups.values(), key=lambda g: -max(i["ts"] for i in g))[:MAX_LISTED]:
        last = max(who_items, key=lambda i: i["ts"])
        head = last["name"] + " (" + last["num"] + ")" if last["name"] and last["num"] else (
            last["name"] or last["num"] or _("Anonymer Anrufer"))
        if len(who_items) > 1:
            head += " – " + _("%(n)s×", n=len(who_items))
        times = ", ".join(fmt_time(i["ts"]) for i in sorted(who_items, key=lambda i: i["ts"], reverse=True)[:5])
        more = len(who_items) - 5
        if more > 0:
            times += " " + ngettext("(+%(num)s weiterer)", "(+%(num)s weitere)", more)
        details = []
        if last["line"]:
            details.append(_("angerufen: %(line)s", line=last["line"]))
        if last["phones"]:
            details.append(_("geklingelt: %(phones)s", phones=last["phones"]))
        blocks.append(f"- {head}\n  {times}" + ("\n  " + "; ".join(details) if details else ""))
    rest = len(groups) - MAX_LISTED
    body = (_("Hallo,\n\nfolgende Anrufe hast du verpasst:") + "\n\n" + "\n".join(blocks) + "\n\n" +
            (ngettext("… und %(num)s weiterer Anrufer.", "… und %(num)s weitere Anrufer.", rest) + "\n\n" if rest > 0 else "") +
            _("Zum Zurückrufen: Die Anrufliste in der Oberfläche zeigt alle Anrufe mit Namen aus dem Telefonbuch.") +
            "\n\n" + _("Deine HomePBX") + "\n")
    msg = EmailMessage()
    msg["From"] = f"HomePBX <{sender}>"
    msg["To"] = to
    msg["Subject"] = _subject(items)
    msg.set_content(body)
    return msg
