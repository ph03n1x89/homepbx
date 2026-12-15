"""Telefonbuch: Kontakte mit Rufnummern.

- Namensanzeige: Für eingehende Anrufe erzeugt die Anlage eine kleine Dialplan-Datei
  (phonebook.conf). Ein Anruf schlägt dort die Nummer nach und setzt CALLERID(name).
- Abruf durch Telefone: Yealink-XML (Remote Phonebook), vCard für iPhone/Mac, CSV.
- Import: vCard (Export aus iPhone/Mac/Google) und CSV (eigener Export).

Rufnummern werden als E.164 (+49…) gespeichert.
"""
from __future__ import annotations

import csv
import io
import quopri
import re
from xml.sax.saxutils import escape

from .i18n import N_, _

KINDS = {"mobile": N_("Mobil"), "home": N_("Privat"), "work": N_("Geschäftlich"), "other": N_("Sonstige")}
CONTEXT = "homepbx-phonebook"
NAME_MAX = 40
MAX_IMPORT = 5 * 1024 * 1024
VCARD_TYPES = {"mobile": "CELL", "home": "HOME", "work": "WORK", "other": "VOICE"}


class ImportFehler(ValueError):
    pass


# ---------------------------------------------------------------- Rufnummern

def to_e164(raw: str, cc: str = "49", area: str = "") -> str:
    """Eingabe wie „0171 1234567“, „+49 171 …“, „0049…“ -> +49171…; leer, wenn keine Nummer."""
    n = re.sub(r"[^0-9+]", "", raw or "")
    n = n[:1] + n[1:].replace("+", "")
    if not n or n == "+":
        return ""
    if n.startswith("+"):
        return n
    if n.startswith("00"):
        return "+" + n[2:]
    if n.startswith("0"):
        return f"+{cc}{n[1:]}"
    return f"+{cc}{area}{n}" if area else n


def dialable(e164: str, cc: str = "49") -> str:
    """So wählt ein Telefon die Nummer über die Anlage: national 0…, Ausland 00…"""
    if not e164.startswith("+"):
        return e164
    if e164.startswith("+" + cc):
        return "0" + e164[len(cc) + 1:]
    return "00" + e164[1:]


def guess_kind(e164: str, cc: str = "49") -> str:
    """Deutsche Handynummern (015…, 016…, 017…) als „Mobil“ vorschlagen, sonst „Privat“."""
    return "mobile" if cc == "49" and e164.startswith(("+4915", "+4916", "+4917")) else "home"


def lookup_keys(e164: str, cc: str = "49") -> list[str]:
    """Alle Schreibweisen, in denen ein Anbieter die Nummer des Anrufers schicken kann."""
    if not e164.startswith("+") or len(e164) < 5:
        return [e164] if e164 else []
    rest = e164[1:]
    keys = [e164, "00" + rest, rest]
    if e164.startswith("+" + cc):
        keys.append("0" + e164[len(cc) + 1:])
    return list(dict.fromkeys(keys))


def caller_name(name: str) -> str:
    """Name so, dass er gefahrlos in CALLERID(name) im Dialplan steht."""
    text = re.sub(r'[\r\n\t;"\\<>\[\]{}()$|^`]', " ", name or "")
    text = re.sub(r"\s+", " ", text).strip()[:NAME_MAX].strip()
    return text


# ---------------------------------------------------------------- Datenbank

def contacts(conn, query: str = "") -> list[dict]:
    """Alle Kontakte mit ihren Nummern, nach Name sortiert. query sucht in Name, Firma und Nummer."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM contact ORDER BY name COLLATE NOCASE, id")]
    nums: dict[int, list[dict]] = {}
    for r in conn.execute("SELECT * FROM contact_number ORDER BY contact_id, position, id"):
        nums.setdefault(r["contact_id"], []).append(dict(r))
    for c in rows:
        c["numbers"] = nums.get(c["id"], [])
    q = (query or "").strip().lower()
    if q:
        qd = re.sub(r"[^0-9]", "", q)
        def hit(c):
            if q in c["name"].lower() or q in (c["company"] or "").lower():
                return True
            if len(qd) >= 3:
                return any(qd in re.sub(r"[^0-9]", "", n["e164"]) or qd in dialable(n["e164"]) for n in c["numbers"])
            return False
        rows = [c for c in rows if hit(c)]
    return rows


def name_map(conn, cc: str = "49") -> dict[str, str]:
    """Nummer (jede Schreibweise) -> Anzeigename. Bei doppelter Nummer gewinnt der erste Kontakt (alphabetisch)."""
    out: dict[str, str] = {}
    for c in contacts(conn):
        for n in c["numbers"]:
            for k in lookup_keys(n["e164"], cc):
                out.setdefault(k, c["name"])
    return out


def find_name(names: dict[str, str], raw: str, cc: str = "49", area: str = "") -> str | None:
    """Name zu einer Nummer aus der Anrufliste (beliebige Schreibweise)."""
    if not raw:
        return None
    n = re.sub(r"[^0-9+]", "", raw)
    if len(n) < 3:
        return None
    return names.get(n) or names.get(to_e164(n, cc, area))


def save(conn, contact_id: int | None, name: str, company: str, numbers: list[tuple[str, str]],
         cc: str = "49", area: str = "") -> int:
    """Kontakt anlegen oder ändern. numbers: [(art, eingabe), …]; leere Eingaben werden übersprungen."""
    name, company = name.strip(), (company or "").strip()
    if not name:
        raise ValueError(_("Bitte einen Namen angeben."))
    clean = []
    for kind, raw in numbers:
        if not (raw or "").strip():
            continue
        e164 = to_e164(raw, cc, area)
        if not e164.startswith("+") or not 6 <= len(e164) <= 17:
            raise ValueError(_("„%(text)s“ ist keine gültige Rufnummer.", text=raw.strip()))
        if e164 not in [e for _k, e in clean]:
            clean.append((kind if kind in KINDS else "other", e164))
    if not clean:
        raise ValueError(_("Bitte mindestens eine Rufnummer angeben."))
    if contact_id:
        conn.execute("UPDATE contact SET name = ?, company = ? WHERE id = ?", (name, company, contact_id))
        conn.execute("DELETE FROM contact_number WHERE contact_id = ?", (contact_id,))
    else:
        contact_id = conn.execute("INSERT INTO contact(name, company) VALUES (?, ?)", (name, company)).lastrowid
    conn.executemany("INSERT INTO contact_number(contact_id, kind, e164, position) VALUES (?,?,?,?)",
                     [(contact_id, k, e, i) for i, (k, e) in enumerate(clean)])
    return contact_id


def import_entries(conn, entries: list[dict], cc: str = "49", area: str = "") -> tuple[int, int]:
    """Einträge [{name, company, numbers: [(art, nummer)]}] übernehmen. -> (neu, übersprungen).

    Übersprungen wird, was keine gültige Nummer hat oder schon genauso im Telefonbuch steht
    (gleicher Name mit denselben Nummern). Ein zweiter Import derselben Datei legt also nichts doppelt an.
    """
    have = {(c["name"].lower(), frozenset(n["e164"] for n in c["numbers"])) for c in contacts(conn)}
    added = skipped = 0
    for e in entries:
        nums = [(k, to_e164(v, cc, area)) for k, v in e["numbers"]]
        key = (e["name"].strip().lower(), frozenset(n for _k, n in nums if n))
        if key in have:
            skipped += 1
            continue
        try:
            save(conn, None, e["name"], e.get("company", ""), e["numbers"], cc, area)
        except ValueError:
            skipped += 1
            continue
        have.add(key)
        added += 1
    return added, skipped


# ---------------------------------------------------------------- Dialplan

def generate_conf(contacts_: list[dict], cc: str = "49") -> str:
    """phonebook.conf: je Schreibweise einer Nummer eine Extension, die CALLERID(name) setzt.

    Die Extensions beginnen mit „c“, damit eine leere Anrufernummer nie etwas findet.
    """
    o = ["; Automatisch erzeugt von HomePBX (Telefonbuch fuer die Namensanzeige). Nicht von Hand aendern.\n",
         f"[{CONTEXT}]\n"]
    seen: set[str] = set()
    for c in sorted(contacts_, key=lambda c: (c["name"].lower(), c["id"])):
        name = caller_name(c["name"])
        if not name:
            continue
        for n in c["numbers"]:
            for k in lookup_keys(n["e164"], cc):
                if k in seen or not re.fullmatch(r"\+?[0-9]+", k):
                    continue
                seen.add(k)
                o.append(f"exten => c{k},1,Set(CALLERID(name)={name})\n same => n,Return()\n")
    return "".join(o)


# ---------------------------------------------------------------- Export

def yealink_xml(contacts_: list[dict], cc: str = "49") -> str:
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<YealinkIPPhoneDirectory>\n']
    for c in contacts_:
        name = c["name"] + (f" ({c['company']})" if c.get("company") else "")
        out.append(f"  <DirectoryEntry>\n    <Name>{escape(name)}</Name>\n")
        for n in c["numbers"]:
            label = escape(_(KINDS.get(n["kind"], N_("Sonstige"))), {'"': "&quot;"})
            out.append(f'    <Telephone label="{label}">{escape(dialable(n["e164"], cc))}</Telephone>\n')
        out.append("  </DirectoryEntry>\n")
    out.append("</YealinkIPPhoneDirectory>\n")
    return "".join(out)


def _vc(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def vcards(contacts_: list[dict]) -> str:
    out = []
    for c in contacts_:
        out += ["BEGIN:VCARD", "VERSION:3.0", f"FN:{_vc(c['name'])}", f"N:{_vc(c['name'])};;;;"]
        if c.get("company"):
            out.append(f"ORG:{_vc(c['company'])}")
        for n in c["numbers"]:
            out.append(f"TEL;TYPE={VCARD_TYPES.get(n['kind'], 'VOICE')}:{n['e164']}")
        out += [f"UID:homepbx-{c['id']}", "END:VCARD"]
    return "\r\n".join(out) + ("\r\n" if out else "")


CSV_HEADER = ["Name", "Firma", "Mobil", "Privat", "Geschäftlich", "Sonstige"]
CSV_KIND = {"Mobil": "mobile", "Privat": "home", "Geschäftlich": "work", "Sonstige": "other"}


# Zellen, die Excel/LibreOffice als Formel lesen würden (=SUMME(…), +…, -…, @…, Tab, Zeilenumbruch)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n")


def csv_text(value: str) -> str:
    """Textzelle (Name, Firma) für Tabellenprogramme entschärfen: führendes ' – wird als Text gelesen."""
    return "'" + value if value.startswith(_FORMULA_START) else value


def csv_untext(value: str) -> str:
    """Gegenstück beim Import: das vom Export vorangestellte ' wieder entfernen."""
    return value[1:] if value.startswith("'") and value[1:].startswith(_FORMULA_START) else value


def to_csv(contacts_: list[dict]) -> str:
    """Tabellen-Export. Namen und Firmen werden gegen Formeln entschärft, Nummern bleiben unverändert
    (geprüfte E.164-Nummern aus Ziffern und +). Verlustfrei austauschen: vCard-Export."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(CSV_HEADER)
    for c in contacts_:
        by_kind: dict[str, list[str]] = {}
        for n in c["numbers"]:
            by_kind.setdefault(n["kind"], []).append(n["e164"])
        w.writerow([csv_text(c["name"]), csv_text(c.get("company") or "")] +
                   [", ".join(by_kind.get(k, [])) for k in ("mobile", "home", "work", "other")])
    return buf.getvalue()


# ---------------------------------------------------------------- Import

def parse_csv(text: str) -> list[dict]:
    """CSV im Format des eigenen Exports (Trennzeichen ; oder ,). Mehrere Nummern je Spalte mit Komma."""
    sample = text[:2000]
    delim = ";" if sample.count(";") >= sample.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not rows:
        return []
    head = [h.strip().lstrip("\ufeff") for h in rows[0]]
    if "Name" not in head:
        raise ImportFehler(_("Die CSV-Datei braucht eine Kopfzeile mit der Spalte „Name“ "
                             "(wie beim Export: Name; Firma; Mobil; Privat; Geschäftlich; Sonstige)."))
    idx = {h: i for i, h in enumerate(head)}
    out = []
    for r in rows[1:]:
        get = lambda h: r[idx[h]].strip() if h in idx and idx[h] < len(r) else ""  # noqa: E731
        nums = [(CSV_KIND[h], part.strip()) for h in CSV_KIND for part in re.split(r"[,/]", get(h)) if part.strip()]
        if get("Name"):
            out.append({"name": csv_untext(get("Name")), "company": csv_untext(get("Firma")), "numbers": nums})
    return out


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif lines and lines[-1].endswith("=") and "QUOTED-PRINTABLE" in lines[-1].split(":", 1)[0].upper():
            lines[-1] = lines[-1][:-1] + raw   # weiche Zeilenumbrüche in vCard 2.1
        else:
            lines.append(raw)
    return lines


def _unescape(v: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _value(params: list[str], value: str) -> str:
    up = [p.upper() for p in params]
    if "ENCODING=QUOTED-PRINTABLE" in up or "QUOTED-PRINTABLE" in up:
        charset = next((p.split("=", 1)[1] for p in params if p.upper().startswith("CHARSET=")), "utf-8")
        try:
            value = quopri.decodestring(value.encode("ascii", "replace")).decode(charset, "replace")
        except LookupError:
            value = quopri.decodestring(value.encode("ascii", "replace")).decode("utf-8", "replace")
    return value


def _tel_kind(params: list[str]) -> str:
    types = set()
    for p in params:
        k, _sep, v = p.partition("=")
        vals = v if _sep else k
        types.update(t.strip().strip('"').upper() for t in vals.split(","))
    if "CELL" in types or "IPHONE" in types or "MOBILE" in types:
        return "mobile"
    if "WORK" in types:
        return "work"
    if "HOME" in types:
        return "home"
    return "other"


def parse_vcards(text: str) -> list[dict]:
    """vCard 2.1/3.0/4.0, wie iPhone, Mac-Kontakte, Google und Fritzbox sie exportieren."""
    out, cur = [], None
    for line in _unfold(text):
        if ":" not in line:
            continue
        left, value = line.split(":", 1)
        parts = left.split(";")
        prop = parts[0].split(".")[-1].upper()   # „item1.TEL“ -> TEL
        params = parts[1:]
        if prop == "BEGIN" and value.strip().upper() == "VCARD":
            cur = {"fn": "", "n": "", "org": "", "numbers": []}
        elif cur is None:
            continue
        elif prop == "END":
            name = cur["fn"] or cur["n"] or cur["org"]
            if name and cur["numbers"]:
                out.append({"name": name, "company": cur["org"] if cur["org"] != name else "",
                            "numbers": cur["numbers"]})
            cur = None
        elif prop == "FN":
            cur["fn"] = _unescape(_value(params, value)).strip()
        elif prop == "N":
            fields = [_unescape(f).strip() for f in re.split(r"(?<!\\);", _value(params, value))]
            last, first = (fields + ["", ""])[:2]
            cur["n"] = " ".join(x for x in (first, last) if x)
        elif prop == "ORG":
            cur["org"] = _unescape(re.split(r"(?<!\\);", _value(params, value))[0]).strip()
        elif prop == "TEL":
            num = value.strip()
            if num.lower().startswith("tel:"):
                num = num[4:]
            if re.sub(r"[^0-9]", "", num):
                cur["numbers"].append((_tel_kind(params), num))
    return out


def parse_upload(data: bytes, filename: str = "") -> list[dict]:
    """Datei aus dem Import-Formular -> Einträge. Erkennt vCard oder CSV am Inhalt."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")
    if "BEGIN:VCARD" in text.upper():
        return parse_vcards(text)
    if filename.lower().endswith((".vcf", ".vcard")):
        raise ImportFehler(_("In der Datei steht keine vCard."))
    return parse_csv(text)
