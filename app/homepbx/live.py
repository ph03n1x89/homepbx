"""Laufende Gespräche aus `core show channels concise` zusammenbauen (nur anzeigen, nichts steuern)."""
from __future__ import annotations

import re

from .i18n import N_, _

FIELDS = ["channel", "context", "exten", "prio", "state", "app", "data", "callerid",
          "accountcode", "peeraccount", "amaflags", "duration", "bridge"]

APP_LABELS = {
    "Background": N_("im Sprachmenü"), "WaitExten": N_("im Sprachmenü"), "Read": N_("im Sprachmenü"),
    "VoiceMail": N_("spricht auf Mailbox"), "VoiceMailMain": N_("hört Mailbox ab"),
    "ReceiveFax": N_("Fax-Empfang"), "Playback": N_("hört Ansage"), "Echo": N_("Echo-Test"),
    "Pickup": N_("holt Anruf heran"),
}
TRUNK_RE = re.compile(r"^trunk(?P<trunk>\d+)(?:-n(?P<number>\d+))?$")


def parse_concise(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        parts = line.strip().split("!")
        if len(parts) < 12 or "/" not in parts[0]:
            continue
        ch = dict(zip(FIELDS, parts + [""] * (len(FIELDS) - len(parts))))
        try:
            ch["duration"] = int(ch["duration"] or 0)
        except ValueError:
            ch["duration"] = 0
        tech, _, rest = ch["channel"].partition("/")
        ch["endpoint"] = rest.rsplit("-", 1)[0] if tech == "PJSIP" else ""
        out.append(ch)
    return out


def fmt_duration(sec: int) -> str:
    h, rem = divmod(max(sec, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def build_calls(channels: list[dict], phones: dict[str, dict], numbers: dict[int, dict],
                trunk_names: dict[int, str]) -> list[dict]:
    """phones: sip_username -> {internal_number, name}; numbers: id -> {e164, label}."""

    def who(ch: dict) -> dict:
        ep = ch["endpoint"]
        if ep in phones:
            p = phones[ep]
            return {"kind": "phone", "label": f"{p['internal_number']} {p['name']}"}
        m = TRUNK_RE.match(ep)
        if m:
            n = numbers.get(int(m["number"])) if m["number"] else None
            line = (f"{n['e164']}" + (f" · {n['label']}" if n.get("label") else "")) if n \
                else trunk_names.get(int(m["trunk"]), ep)
            return {"kind": "trunk", "label": line}
        return {"kind": "other", "label": ep or ch["channel"]}

    def remote(ch: dict) -> str:
        cid = (ch.get("callerid") or "").strip()
        return cid if cid and cid.lower() != "anonymous" else _("unterdrückt")

    calls = []
    bridges: dict[str, list[dict]] = {}
    for ch in channels:
        if ch["bridge"]:
            bridges.setdefault(ch["bridge"], []).append(ch)

    for members in bridges.values():
        caller = next((c for c in members if c["app"] != "AppDial"), members[0])
        callee = next((c for c in members if c is not caller), None)
        a, b = who(caller), (who(callee) if callee else {"kind": "other", "label": "?"})
        if a["kind"] == "trunk":
            direction, phone, partner, line = _("eingehend"), b["label"], remote(caller), a["label"]
        elif b["kind"] == "trunk":
            direction, phone, partner, line = _("ausgehend"), a["label"], caller["exten"], b["label"]
        else:
            direction, phone, partner, line = _("intern"), a["label"], b["label"], ""
        calls.append({"direction": direction, "phone": phone, "partner": partner, "line": line,
                      "state": _("verbunden"), "connected": True, "duration": max(c["duration"] for c in members)})

    for ch in channels:
        if ch["bridge"] or ch["app"] == "AppDial":
            continue
        me = who(ch)
        if ch["app"] == "Dial":
            targets = []
            for target in ch["data"].split(",")[0].split("&"):
                ep = target.split("/", 1)[-1]
                ep = ep.split("@")[-1] if "@" in ep else ep
                targets.append(who({"endpoint": ep, "channel": target}))
            if me["kind"] == "trunk":
                if targets and all(t["kind"] == "trunk" for t in targets):  # Weiterleitung nach außen
                    state = _("wird weitergeleitet")
                else:
                    state = _("klingelt bei %(targets)s", targets=", ".join(t["label"] for t in targets))
            else:
                state = _("wählt")
        else:
            state = _(APP_LABELS[ch["app"]]) if ch["app"] in APP_LABELS else (ch["app"] or ch["state"])
        if me["kind"] == "trunk":
            direction, phone, partner, line = _("eingehend"), "", remote(ch), me["label"]
        elif me["kind"] == "phone":
            direction, phone, partner, line = (_("ausgehend") if ch["app"] == "Dial" else _("intern"),
                                               me["label"], ch["exten"], "")
        else:
            direction, phone, partner, line = "", me["label"], "", ""
        calls.append({"direction": direction, "phone": phone, "partner": partner, "line": line,
                      "state": state, "duration": ch["duration"]})

    calls.sort(key=lambda c: -c["duration"])
    for c in calls:
        c["duration_text"] = fmt_duration(c["duration"])
    return calls
