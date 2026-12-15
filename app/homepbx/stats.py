"""Statistik aus der Anrufliste (CDR, cdr-csv).

Asterisk schreibt je Gesprächsabschnitt eine Zeile. Zeilen mit demselben Anrufer-Kanal
gehören zu einem Anruf; daraus wird ermittelt: Richtung, eigene Rufnummer, Ergebnis.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

from .i18n import N_

TRUNK_EP = re.compile(r"^trunk(\d+)(?:-n(\d+))?$")


def endpoint(channel: str) -> str:
    """'PJSIP/trunk1-n3-0000001a' -> 'trunk1-n3'"""
    if not channel.startswith("PJSIP/"):
        return ""
    return channel[6:].rsplit("-", 1)[0]


def _parse_time(text: str, tz) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").astimezone().astimezone(tz)
    except ValueError:
        return None


def read_rows(path, tz) -> list[dict]:
    rows = []
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as fh:
            for r in csv.reader(fh):
                if len(r) < 15:
                    continue
                start = _parse_time(r[9], tz)
                if not start:
                    continue
                end = _parse_time(r[11], tz) or start
                try:
                    billsec = int(r[13] or 0)
                except ValueError:
                    billsec = 0
                rows.append({"src": r[1], "dst": r[2], "channel": r[5], "dstchannel": r[6], "lastapp": r[7],
                             "start": start, "end": end, "billsec": billsec, "disposition": r[14]})
    except OSError:
        pass
    return rows


def group_calls(rows: list[dict]) -> list[list[dict]]:
    """Zeilen zu Anrufen bündeln (Kanalnamen wiederholen sich nach einem Asterisk-Neustart)."""
    calls: list[list[dict]] = []
    open_by_channel: dict[str, list[dict]] = {}
    for r in rows:
        cur = open_by_channel.get(r["channel"])
        if cur and r["start"] <= max(x["end"] for x in cur) + timedelta(seconds=60):
            cur.append(r)
            continue
        cur = [r]
        open_by_channel[r["channel"]] = cur
        calls.append(cur)
    return calls


def classify(call: list[dict], phones: set[str]) -> dict | None:
    """Ein Anruf -> {direction, number_id, result, start, caller, billsec} oder None (Sterncode o. ä.)."""
    first = min(call, key=lambda r: r["start"])
    caller_ep = endpoint(first["channel"])
    m = TRUNK_EP.match(caller_ep)
    talk = [r for r in call if r["disposition"] == "ANSWERED" and r["dstchannel"]]
    billsec = max((r["billsec"] for r in talk), default=0)
    if m:
        if talk:
            result = N_("angenommen")
        elif any(r["lastapp"] == "VoiceMail" and r["disposition"] == "ANSWERED" for r in call):
            result = N_("Mailbox")
        elif any(r["lastapp"] == "ReceiveFAX" for r in call):
            result = N_("Fax")
        else:
            result = N_("verpasst")
        return {"direction": "in", "number_id": int(m.group(2)) if m.group(2) else None, "result": result,
                "start": first["start"], "caller": first["src"], "billsec": billsec}
    if caller_ep not in phones:
        return None
    for r in call:
        dm = TRUNK_EP.match(endpoint(r["dstchannel"]))
        if dm:
            answered = any(TRUNK_EP.match(endpoint(x["dstchannel"])) for x in talk)
            return {"direction": "out", "number_id": int(dm.group(2)) if dm.group(2) else None,
                    "result": N_("angenommen") if answered else N_("nicht erreicht"), "start": first["start"],
                    "caller": first["src"], "billsec": billsec, "dst": r["dst"]}
    if any(endpoint(r["dstchannel"]) in phones for r in call):
        return {"direction": "intern", "number_id": None, "result": N_("angenommen") if talk else N_("nicht erreicht"),
                "start": first["start"], "caller": first["src"], "billsec": billsec}
    return None


def summarize(rows: list[dict], phones: set[str], days: int, today: date) -> dict:
    since = today - timedelta(days=days - 1)
    calls = [c for c in (classify(g, phones) for g in group_calls(rows))
             if c and c["start"].date() >= since]
    per_day = {since + timedelta(days=i): defaultdict(int) for i in range(days)}
    per_number: dict = defaultdict(lambda: defaultdict(int))
    totals: dict = defaultdict(int)
    for c in calls:
        d = per_day.get(c["start"].date())
        if d is None:
            continue
        d[c["direction"]] += 1
        totals[c["direction"]] += 1
        totals["seconds"] += c["billsec"]
        if c["direction"] == "in":
            totals[c["result"]] += 1
            d[c["result"]] += 1
        if c["number_id"] is not None or c["direction"] != "intern":
            pn = per_number[c["number_id"]]
            pn[c["direction"]] += 1
            pn["seconds"] += c["billsec"]
            if c["direction"] == "in":
                pn[c["result"]] += 1
    day_list = [{"date": d, **v} for d, v in sorted(per_day.items(), reverse=True)]
    peak = max((v.get("in", 0) + v.get("out", 0) + v.get("intern", 0) for v in per_day.values()), default=0)
    missed = sorted((c for c in calls if c["direction"] == "in" and c["result"] == "verpasst"),
                    key=lambda c: c["start"], reverse=True)
    incoming = totals["in"]
    return {
        "totals": dict(totals),
        "answer_rate": round(100 * totals["angenommen"] / incoming) if incoming else None,
        "days": day_list, "peak": peak or 1,
        "per_number": {k: dict(v) for k, v in per_number.items()},
        "missed": missed[:25],
    }


def fmt_minutes(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    h, m = divmod(round(seconds / 60), 60)
    return f"{h} h {m} min" if h else f"{m} min"


def phone_calls(rows: list[dict], me: str, phones: set[str], limit: int = 50, since=None) -> list[dict]:
    """Anrufe, an denen das Telefon mit dem SIP-Namen `me` beteiligt war (neueste zuerst).

    since: nur Anrufe ab diesem Zeitpunkt (datetime) – ab wann das Telefon dem Benutzer gehört.

    Für „Mein Telefon“: Richtung aus Sicht dieses Telefons, die Gegenseite und ob
    dieses Telefon selbst abgenommen hat (bei Gruppen kann ein anderes Telefon abheben).
    """
    if since is not None:
        rows = [r for r in rows if r["start"] >= since]
    out = []
    for call in group_calls(rows):
        mine_out = any(endpoint(r["channel"]) == me for r in call)
        mine_in = any(endpoint(r["dstchannel"]) == me for r in call)
        if not (mine_out or mine_in):
            continue
        c = classify(call, phones)
        if not c:
            continue
        talk_here = any(r["disposition"] == "ANSWERED" and endpoint(r["dstchannel"]) == me for r in call)
        first = min(call, key=lambda r: r["start"])
        if c["direction"] == "in":
            label, other = N_("eingehend"), c["caller"]
            if talk_here:
                result = N_("angenommen")
            elif c["result"] == "angenommen":
                result = N_("anderes Telefon hat abgenommen")
            else:
                result = c["result"]
        elif c["direction"] == "out":
            label, other, result = N_("ausgehend"), c.get("dst", ""), c["result"]
        else:
            caller_is_me = endpoint(first["channel"]) == me
            label = N_("intern")
            other = first["dst"] if caller_is_me else first["src"]
            result = c["result"]
        out.append({"start": c["start"], "direction": label, "other": other, "result": result,
                    "billsec": c["billsec"]})
    out.sort(key=lambda c: c["start"], reverse=True)
    return out[:limit]
