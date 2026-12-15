"""Anrufliste: aus den CDR-Zeilen (cdr-csv) ganze Anrufe machen, filtern, auswerten, als CSV ausgeben.

Asterisk schreibt je Gesprächsabschnitt eine Zeile; stats.group_calls bündelt sie zu einem Anruf,
stats.classify bestimmt Richtung und Ergebnis. Hier kommen Gegenseite, geklingelte Telefone,
Filter und die Auswertung „wer ruft wie oft an“ dazu. Die Verpasste-Anrufe-Mail (missed.py)
nutzt dieselben Anrufe.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date

from . import phonebook, stats
from .i18n import N_

DIRECTIONS = ("in", "out", "intern")
DIRECTION_LABEL = {"in": N_("eingehend"), "out": N_("ausgehend"), "intern": N_("intern"), "other": N_("sonstige")}
RESULT_OTHER = {"ANSWERED": N_("angenommen"), "NO ANSWER": N_("nicht erreicht"), "BUSY": N_("besetzt"),
                "FAILED": N_("fehlgeschlagen"), "CONGESTION": N_("Leitung belegt")}
MISSED = "verpasst"
CSV_HEADER = [N_("Zeit"), N_("Richtung"), N_("Nummer"), N_("Name"), N_("Meine Nummer"), N_("Telefon"), N_("Ergebnis"),
              N_("Dauer (s)")]


def digits(raw: str) -> str:
    """Nummer ohne Leerzeichen und Zeichen – für Vergleich und Suche."""
    return re.sub(r"[^0-9+]", "", raw or "")


def same_number(a: str, b: str, cc: str = "49", area: str = "") -> bool:
    """Gleiche Rufnummer in verschiedener Schreibweise (0171…, +49171…)? Leere (anonyme) sind nie gleich."""
    da, db_ = digits(a), digits(b)
    if len(da) < 3 or len(db_) < 3:
        return False
    return da == db_ or phonebook.to_e164(da, cc, area) == phonebook.to_e164(db_, cc, area)


def build(rows: list[dict], phones: set[str]) -> list[dict]:
    """Alle Anrufe, neueste zuerst. Jeder: key, start, end, direction, result, other, number_id, phones, billsec."""
    out = []
    for call in stats.group_calls(rows):
        first = min(call, key=lambda r: r["start"])
        end = max(r["end"] for r in call)
        rang = []
        for r in call:
            ep = stats.endpoint(r["dstchannel"])
            if ep in phones and ep not in rang:
                rang.append(ep)
        answered_by = next((stats.endpoint(r["dstchannel"]) for r in call
                            if r["disposition"] == "ANSWERED" and stats.endpoint(r["dstchannel"]) in phones), "")
        c = stats.classify(call, phones)
        key = f"{first['channel']}|{int(first['start'].timestamp())}"
        base = {"key": key, "start": first["start"], "end": end, "phones": rang, "answered_by": answered_by,
                "dst": first["dst"]}
        if c:
            direction = c["direction"]
            if direction == "in":
                other = first["src"]
            elif direction == "out":
                other = c.get("dst", "")
            else:
                own = stats.endpoint(first["channel"])
                other = first["dst"] if own in phones else first["src"]
            out.append({**base, "direction": direction, "result": c["result"], "other": other,
                        "number_id": c["number_id"], "billsec": c["billsec"],
                        "own_phone": stats.endpoint(first["channel"]) if direction != "in" else ""})
        else:
            disp = first["disposition"]
            out.append({**base, "direction": "other", "result": RESULT_OTHER.get(disp, disp),
                        "other": first["dst"] if len(digits(first["src"])) < 5 and len(digits(first["dst"])) > 4 else first["src"],
                        "number_id": None, "billsec": max((r["billsec"] for r in call), default=0),
                        "own_phone": ""})
    out.sort(key=lambda c: c["start"], reverse=True)
    return out


def is_missed(c: dict) -> bool:
    return c["direction"] == "in" and c["result"] == MISSED


def apply_filter(calls: list[dict], art: str = "", q: str = "", von: date | None = None, bis: date | None = None,
                 name_of=lambda num: None) -> list[dict]:
    """art: '' (alle), in, out, intern, verpasst. q: Teil einer Nummer oder eines Namens aus dem Telefonbuch."""
    q = (q or "").strip()
    qd = digits(q) if re.fullmatch(r"[0-9 +/()\-.]+", q) else ""
    out = []
    for c in calls:
        if art == "verpasst" and not is_missed(c):
            continue
        if art in DIRECTIONS and c["direction"] != art:
            continue
        day = c["start"].date()
        if (von and day < von) or (bis and day > bis):
            continue
        if q:
            num = c["other"] or ""
            if qd:
                nd = digits(num)
                if qd not in nd and not (qd.startswith("0") and qd[1:] in nd):
                    continue
            else:
                name = name_of(num) or ""
                if q.lower() not in name.lower() and q.lower() not in num.lower():
                    continue
        out.append(c)
    return out


def top_callers(calls: list[dict], limit: int = 10, name_of=lambda num: None, cc: str = "49", area: str = "") -> list[dict]:
    """Wer ruft am häufigsten an (nur eingehende Anrufe aus der Auswahl)."""
    groups: dict[str, dict] = {}
    for c in calls:
        if c["direction"] != "in":
            continue
        num = c["other"] or ""
        d = digits(num)
        k = (phonebook.to_e164(d, cc, area) if d.startswith("0") else d) if len(d) >= 3 else ""
        g = groups.setdefault(k, {"number": num if k else "", "count": 0, "missed": 0, "seconds": 0, "last": c["start"]})
        g["count"] += 1
        g["missed"] += 1 if is_missed(c) else 0
        g["seconds"] += c["billsec"]
    ranked = sorted(groups.values(), key=lambda g: (-g["count"], -g["missed"], -g["last"].timestamp()))
    for g in ranked:
        g["name"] = name_of(g["number"])
    return ranked[:limit]


def csv_cell(value: str) -> str:
    """Zelle gegen Formeln entschärfen; reine Rufnummern (Ziffern, +, Leerzeichen) bleiben unverändert."""
    value = str(value or "")
    return value if re.fullmatch(r"\+?[0-9 ]*", value) else phonebook.csv_text(value)


def to_csv(rows: list[list[str]], header: list[str] | None = None) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(header or CSV_HEADER)
    for r in rows:
        w.writerow([csv_cell(x) for x in r])
    return buf.getvalue()


def fmt_duration(seconds) -> str:
    """880 -> '14 min 40 s', 45 -> '45 s', 3700 -> '1 h 1 min'."""
    try:
        sec = int(seconds)
    except (TypeError, ValueError):
        return "0 s"
    if sec < 60:
        return f"{sec} s"
    h, rest = divmod(sec, 3600)
    m, s_ = divmod(rest, 60)
    if h:
        return f"{h} h {m} min"
    return f"{m} min {s_} s" if s_ else f"{m} min"
