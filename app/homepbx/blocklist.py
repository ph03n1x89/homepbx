"""Sperrliste: unerwünschte Anrufer abweisen.

Ein Eintrag sperrt eine Rufnummer, alle Nummern mit einem Anfang (z. B. 0900) oder anonyme Anrufer.
Je Eintrag wählbar, was der Anrufer erlebt: „Kein Anschluss“ (Ansage), „Besetzt“ oder still auf eine Mailbox.

Wie beim Telefonbuch steht die Liste in einer eigenen Dialplan-Datei (blocklist.conf), die die Anlage
bei jeder Änderung neu schreibt und per „dialplan reload“ lädt – ohne „Änderungen anwenden“.
Ein eingehender Anruf schlägt dort seine Nummer nach; bei einem Treffer zählt Asterisk den Treffer
in der AstDB (Familie HOMEPBX_BLOCK) und führt die Aktion aus. Rufnummern, die zum Fax führen, prüft
die Anlage nicht (damit ein Fax von einem anonymen Absender nie verloren geht).
"""
from __future__ import annotations

import re

from .i18n import N_, _
from .phonebook import caller_name, dialable, lookup_keys, to_e164

CONTEXT = "homepbx-blocklist"     # Nachschlagen: setzt BLOCKID
HANDLER = "homepbx-blocked"       # Aktion je Eintrag: exten sperre<ID>
DB_FAMILY = "HOMEPBX_BLOCK"       # Zähler: hits-<ID>, last-<ID> (Unix-Zeit)

KINDS = {"number": N_("Rufnummer"), "prefix": N_("Nummern, die beginnen mit"), "anonymous": N_("Anonyme Anrufer")}
ACTIONS = {"ansage": N_("„Kein Anschluss“"), "besetzt": N_("Besetzt"), "mailbox": N_("Still auf die Mailbox")}
ACTION_HINTS = {
    "ansage": N_("Der Anrufer hört, dass es die Nummer nicht gibt. Werbe-Wählautomaten streichen sie dann oft."),
    "besetzt": N_("Der Anrufer hört das Besetztzeichen."),
    "mailbox": N_("Kein Telefon klingelt, der Anrufer landet auf der Mailbox für gesperrte Anrufer."),
}
DEFAULT_ACTION = "ansage"
NOTE_MAX = 80
# Sondertöne „Kein Anschluss“ (Special Information Tone): Wählautomaten erkennen sie als ungültige Nummer
SIT_TONES = "950/330,1400/330,1800/330,0/1000"


# ---------------------------------------------------------------- Nummern

def normalize(kind: str, raw: str, cc: str = "49", area: str = "") -> str:
    """Eingabe -> gespeicherter Wert (+49… bzw. Anfang +49900). Wirft ValueError mit Klartext."""
    if kind == "anonymous":
        return ""
    text = (raw or "").strip()
    if kind == "number":
        e164 = to_e164(text, cc, area)
        if not e164.startswith("+") or not 6 <= len(e164) <= 17:
            raise ValueError(_("„%(text)s“ ist keine gültige Rufnummer.", text=text) if text
                             else _("Bitte eine Rufnummer angeben."))
        return e164
    if kind == "prefix":
        n = re.sub(r"[^0-9+]", "", text)
        if not n.startswith(("0", "+")):
            raise ValueError(_("Bitte den Anfang mit 0 oder + angeben, z. B. 0900 oder +44.") if n
                             else _("Bitte angeben, womit die Nummern beginnen (z. B. 0900)."))
        e164 = to_e164(n, cc)     # ohne Ortsvorwahl: „0900“ ist ein Anfang, keine Ortsnummer
        if not e164.startswith("+") or not 2 <= len(e164) <= 16:
            raise ValueError(_("„%(text)s“ ist kein gültiger Nummernanfang.", text=text))
        return e164
    raise ValueError(_("Unbekannte Art."))


def prefix_keys(e164: str, cc: str = "49") -> list[str]:
    """Schreibweisen eines Nummernanfangs, wie Anbieter die Anrufernummer schicken (+49…, 0049…, 0…)."""
    rest = e164[1:]
    keys = [e164, "00" + rest]
    if len(rest) >= 4:            # ganz ohne Vorwahlzeichen nur bei längeren Anfängen, sonst trifft es zu viel
        keys.append(rest)
    if e164.startswith("+" + cc):
        keys.append("0" + e164[len(cc) + 1:])
    return list(dict.fromkeys(keys))


def label(entry: dict, pretty=lambda x: x, cc: str = "49") -> str:
    if entry["kind"] == "anonymous":
        return _("Anonyme Anrufer")
    if entry["kind"] == "prefix":
        return _("beginnt mit %(prefix)s", prefix=dialable(entry["value"], cc))
    return pretty(entry["value"])


# ---------------------------------------------------------------- Datenbank

def entries(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM blocked ORDER BY kind = 'anonymous' DESC, value, id")]


def save(conn, entry_id: int | None, kind: str, raw: str, action: str, note: str,
         cc: str = "49", area: str = "") -> int:
    if kind not in KINDS:
        raise ValueError(_("Bitte auswählen, was gesperrt werden soll."))
    if action not in ACTIONS:
        raise ValueError(_("Bitte auswählen, was gesperrte Anrufer erleben."))
    value = normalize(kind, raw, cc, area)
    note = re.sub(r"\s+", " ", note or "").strip()[:NOTE_MAX]
    other = conn.execute("SELECT id FROM blocked WHERE kind = ? AND value = ? AND id IS NOT ?",
                         (kind, value, entry_id)).fetchone()
    if other:
        raise ValueError(_("Anonyme Anrufer sind schon gesperrt.") if kind == "anonymous"
                         else _("Diese Nummer steht schon auf der Sperrliste."))
    if entry_id:
        conn.execute("UPDATE blocked SET kind = ?, value = ?, action = ?, note = ? WHERE id = ?",
                     (kind, value, action, note, entry_id))
        return entry_id
    return conn.execute("INSERT INTO blocked(kind, value, action, note) VALUES (?, ?, ?, ?)",
                        (kind, value, action, note)).lastrowid


def find(entries_: list[dict], raw: str, cc: str = "49", area: str = "") -> dict | None:
    """Welcher Eintrag greift bei dieser Anrufernummer (wie im Dialplan: genaue Nummer vor Anfang)?"""
    n = re.sub(r"[^0-9+]", "", raw or "")
    if not n:
        return next((e for e in entries_ if e["kind"] == "anonymous"), None)
    e164 = to_e164(n, cc, area) if n.startswith(("0", "+")) else n
    exact = next((e for e in entries_ if e["kind"] == "number" and e["value"] == e164), None)
    if exact:
        return exact
    prefixes = [e for e in entries_ if e["kind"] == "prefix" and e164.startswith(e["value"]) and e164 != e["value"]]
    return max(prefixes, key=lambda e: len(e["value"]), default=None)


def parse_hits(text: str) -> dict[int, dict]:
    """Ausgabe von „database show HOMEPBX_BLOCK“ -> {id: {"hits": n, "last": epoch}}."""
    out: dict[int, dict] = {}
    for m in re.finditer(rf"^/{DB_FAMILY}/(hits|last)-(\d+)\s*:\s*(\d+)", text, re.M):
        out.setdefault(int(m.group(2)), {"hits": 0, "last": 0})[m.group(1)] = int(m.group(3))
    return out


# ---------------------------------------------------------------- Dialplan

def _safe_path(path: str | None) -> str | None:
    return path if path and re.fullmatch(r"[A-Za-z0-9_./-]+", path) else None


def generate_conf(entries_: list[dict], cc: str = "49", mailbox_id: int | None = None,
                  audio_path: str | None = None) -> str:
    """blocklist.conf: Nachschlagen (setzt BLOCKID) und je Eintrag die Aktion.

    Extensions beginnen mit „b“; anonyme Anrufer (leere oder nicht numerische Nummer) treffen genau „b“.
    Bei Anfängen ist es ein Muster (_b+49900.): eine genaue Nummer gewinnt vor einem Anfang,
    ein längerer Anfang vor einem kürzeren – so entscheidet Asterisk von selbst.
    """
    audio_path = _safe_path(audio_path)
    o = ["; Automatisch erzeugt von HomePBX (Sperrliste). Nicht von Hand aendern.\n", f"[{CONTEXT}]\n"]
    seen: set[str] = set()
    for e in entries_:
        if e["kind"] == "anonymous":
            keys = ["b"]
        elif e["kind"] == "number":
            keys = [f"b{k}" for k in lookup_keys(e["value"], cc)]
        else:
            keys = [f"_b{k}." for k in prefix_keys(e["value"], cc)]
        for k in keys:
            if k in seen or not re.fullmatch(r"_?b\+?[0-9]*\.?", k):
                continue
            seen.add(k)
            o.append(f"exten => {k},1,Set(BLOCKID={e['id']})\n same => n,Return()\n")
    o.append(f"\n[{HANDLER}]\n")
    for e in entries_:
        i = e["id"]
        o.append(f"exten => sperre{i},1,NoOp(Gesperrt: {caller_name(e.get('note') or '') or e['kind']} "
                 f"${{CALLERID(num)}})\n")
        o.append(f" same => n,Set(BLHITS=${{IF(${{DB_EXISTS({DB_FAMILY}/hits-{i})}}?${{DB_RESULT}}:0)}})\n")
        o.append(f" same => n,Set(DB({DB_FAMILY}/hits-{i})=$[${{BLHITS}} + 1])\n")
        o.append(f" same => n,Set(DB({DB_FAMILY}/last-{i})=${{EPOCH}})\n")
        action = e["action"]
        if action == "mailbox" and mailbox_id:
            o.append(f" same => n,GotoIf(${{DIALPLAN_EXISTS(vm-boxes,m{mailbox_id},1)}}?vm-boxes,m{mailbox_id},1)\n")
            action = "besetzt"    # Mailbox gibt es nicht mehr: lieber besetzt als klingeln
        elif action == "mailbox":
            action = "besetzt"
        if action == "ansage" and audio_path:
            o.append(" same => n,Answer()\n same => n,Wait(0.5)\n")
            o.append(f" same => n,Playback({audio_path})\n same => n,Hangup()\n")
        elif action == "ansage":
            # Ohne Annehmen (kostet den Anrufer nichts): Sondertöne, dann „Nummer nicht vergeben“ (Cause 1) –
            # viele Netze spielen daraufhin selbst „Kein Anschluss unter dieser Nummer“
            o.append(f" same => n,Progress()\n same => n,Playtones({SIT_TONES})\n same => n,Wait(3)\n")
            o.append(" same => n,StopPlaytones()\n same => n,Hangup(1)\n")
        else:
            o.append(" same => n,Busy(5)\n same => n,Hangup(17)\n")
    return "".join(o)
