"""SIP-Protokolle: Asterisk-Meldungen und SIP-Mitschnitt lesen.

Der Mitschnitt läuft über `pjsip set logger on`. Asterisk schreibt die SIP-Nachrichten
dann in die Logdatei homepbx-sip.log (Eintrag in logger.conf, siehe install-homepbx.sh).
HomePBX merkt sich beim Start die Dateigröße und zeigt nur, was danach kam.
Anmeldedaten (Digest-Antworten) werden vor der Anzeige geschwärzt.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

MAX_READ = 4 * 1024 * 1024  # höchstens so viel vom Dateiende lesen

PREFIX = re.compile(r"^\[(?P<time>[^\]]+)\]\s+(?P<level>[A-Z]+)\[[^\]]*\](?:\[[^\]]*\])?\s*(?P<src>[^:]*):?\s?(?P<text>.*)$")
SIP_HEAD = re.compile(r"<--- (?P<dir>Received|Transmitting) SIP (?P<kind>request|response) \((?P<bytes>\d+) bytes\) "
                      r"(?:from|to) (?P<peer>\S+) --->")
SECRET_PATTERNS = [
    (re.compile(r'(response=")[^"]*(")', re.I), r"\1***\2"),
    (re.compile(r"(response=)[^,\s\"]+", re.I), r"\1***"),
]
RELEVANT = re.compile(r"pjsip|registration|outbound_registration|chan_pjsip|res_pjsip|transport|"
                      r"Unable to|Failed to authenticate|No matching endpoint|Request '.*' from", re.I)


MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                       "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
LOG_TIME = re.compile(r"^(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2})\s+(?P<hms>\d{2}:\d{2}:\d{2})")


def de_time(stamp: str) -> str:
    """Asterisk-Zeitstempel ("Dec  9 15:16:51") deutsch anzeigen ("09.12. 15:16:51")."""
    m = LOG_TIME.match(stamp.strip())
    if not m or m["mon"] not in MONTHS:
        return stamp
    return f"{int(m['day']):02d}.{MONTHS[m['mon']]:02d}. {m['hms']}"


def mask(text: str) -> str:
    for rx, repl in SECRET_PATTERNS:
        text = rx.sub(repl, text)
    return text


def file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def read_from(path: Path, offset: int = 0) -> str:
    """Liest die Datei ab offset (höchstens die letzten MAX_READ Bytes)."""
    try:
        size = path.stat().st_size
        if offset > size:  # Datei wurde rotiert
            offset = 0
        start = max(offset, size - MAX_READ)
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    if start > offset and "\n" in text:  # angeschnittene erste Zeile weglassen
        text = text.split("\n", 1)[1]
    return text


def events(path: Path, query: str = "", level: str = "", only_sip: bool = True, limit: int = 300) -> list[dict]:
    """Letzte Meldungen aus dem Asterisk-Log, neueste zuerst."""
    out = []
    q = query.lower()
    for line in reversed(read_from(path).splitlines()):
        m = PREFIX.match(line)
        if not m:
            continue
        lvl = m["level"]
        if level and lvl != level:
            continue
        if only_sip and not RELEVANT.search(line):
            continue
        if q and q not in line.lower():
            continue
        out.append({"time": de_time(m["time"]), "level": lvl, "source": m["src"].strip(), "text": mask(m["text"])})
        if len(out) >= limit:
            break
    return out


def parse_trace(text: str) -> list[dict]:
    """Zerlegt den Mitschnitt in einzelne SIP-Nachrichten."""
    msgs: list[dict] = []
    cur = None
    for line in text.splitlines():
        m = PREFIX.match(line)
        if m:
            head = SIP_HEAD.search(m["text"])
            if head:
                cur = {"time": de_time(m["time"]), "dir": "→" if head["dir"] == "Transmitting" else "←",
                       "peer": head["peer"], "lines": []}
                msgs.append(cur)
            else:
                cur = None
            continue
        if cur is not None:
            cur["lines"].append(line.rstrip("\r"))
    for msg in msgs:
        while msg["lines"] and not msg["lines"][-1].strip():
            msg["lines"].pop()
        body = mask("\n".join(msg["lines"]))
        msg["text"] = body
        first = next((ln for ln in msg["lines"] if ln.strip()), "")
        msg["first"] = first
        msg["method"] = first.split(" ", 1)[0] if not first.startswith("SIP/") else ""
        msg["status"] = first.split(" ", 1)[1] if first.startswith("SIP/") else ""
        cseq = re.search(r"^CSeq:\s*\d+\s+(\S+)", body, re.M | re.I)
        msg["cseq"] = cseq.group(1) if cseq else msg["method"]
        cid = re.search(r"^(?:Call-ID|i):\s*(\S+)", body, re.M | re.I)
        msg["call_id"] = cid.group(1) if cid else ""
        del msg["lines"]
    return msgs


def filter_trace(msgs: list[dict], query: str = "", hide_options: bool = True) -> list[dict]:
    q = query.lower()
    out = []
    for m in msgs:
        if hide_options and m["cseq"].upper() == "OPTIONS":
            continue
        if q and q not in m["text"].lower() and q not in m["peer"].lower():
            continue
        out.append(m)
    return out


def trace_text(path: Path, offset: int) -> str:
    return mask(read_from(path, offset))


def ensure_readable(path: Path) -> bool:
    return os.access(path, os.R_OK)
