"""Erzeugt die Asterisk-Konfiguration aus einem Schnappschuss der Datenbank.

Reine Funktionen: Eingabe ist ein dict (siehe snapshot.py), Ausgabe sind
Dateiinhalte. Kein Zugriff auf Datenbank, Dateisystem oder Asterisk.
Dadurch laesst sich alles mit Tests absichern.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .validation import escape_value, snapshot_problems
from . import blocklist, i18n, phonebook
from .i18n import N_, _

HEADER = (
    "; Automatisch erzeugt von HomePBX - nicht von Hand aendern.\n"
    "; Aenderungen bitte in der HomePBX-Oberflaeche vornehmen.\n\n"
)

# Zieltypen, die der Generator in dieser Version beherrscht.
SUPPORTED_TARGETS = {"extension", "ring_group", "external", "hangup",
                     "voicemail", "announcement", "ivr", "time_plan", "fax"}
TARGET_TABLES = {
    "extension": "extensions", "ring_group": "ring_groups", "external": "external_targets",
    "voicemail": "mailboxes", "announcement": "announcements", "ivr": "ivrs",
    "time_plan": "time_plans", "fax": "fax_targets",
}
TARGET_NAMES = {
    "extension": N_("Telefon"), "ring_group": N_("Gruppe"), "external": N_("Externes Ziel"),
    "voicemail": N_("Mailbox"), "announcement": N_("Ansage"), "ivr": N_("Sprachmenü"),
    "time_plan": N_("Zeitplan"), "fax": N_("Fax"),
}
VM_CONTEXT = "homepbx"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
IVR_DIGITS = set("0123456789*")
DEFAULT_PATHS = {
    "sounds": "/var/lib/asterisk/sounds/homepbx",
    "fax": "/var/spool/asterisk/fax",
    "bin": "/opt/homepbx/venv/bin",
    "mail_config": "/etc/asterisk/homepbx/mail.json",
}
CODECS = "g722,alaw,ulaw"


class GeneratorError(Exception):
    pass


@dataclass
class Result:
    files: dict[str, str]
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- Hilfen

def clean(text: str) -> str:
    """Zeichen entfernen, die in Asterisk-Konfigurationen stoeren."""
    return re.sub(r'[\r\n;"<>\[\]]', "", str(text or "")).strip()


def digits(number: str) -> str:
    return re.sub(r"[^0-9+*#]", "", number or "")


def national(e164: str, country_code: str) -> str:
    """+49305550104 -> 0305550104"""
    n = digits(e164)
    prefix = "+" + country_code
    if n.startswith(prefix):
        return "0" + n[len(prefix):]
    if n.startswith("00" + country_code):
        return "0" + n[len(country_code) + 2:]
    return n


def number_as(fmt: str, e164: str, country_code: str) -> str:
    """Rufnummer im Format, das ein Anbieter erwartet: e164 (+49…), intl (49…), national (0…)."""
    n = digits(e164)
    if fmt == "national":
        return national(n, country_code)
    if fmt == "intl":
        return n.lstrip("+")
    return n if n.startswith("+") else "+" + n.lstrip("0")


def proxy_uri(proxy, port=None, tls=False) -> str | None:
    """'reg.example.de' -> 'sip:reg.example.de\\;lr' (in pjsip.conf muss ; maskiert sein).
    Mit port (eigenes Feld) wird 'sip:reg.example.de:5061\\;lr' daraus, sofern der Proxy keinen Port enthält."""
    if not proxy:
        return None
    proxy = str(proxy).strip()
    if proxy.startswith("sip:"):
        return proxy
    if port and ":" not in proxy:
        proxy = f"{proxy}:{int(port)}"
    # TLS: ohne Port sucht Asterisk per DNS (SRV _sips._tcp) die Server und deren Port
    return f"sip:{proxy}\\;transport=tls\\;lr" if tls else f"sip:{proxy}\\;lr"


def proxy_host(proxy) -> str | None:
    """Nur der Rechnername des Outbound-Proxys (ohne sip:, Port und ;lr)."""
    if not proxy:
        return None
    v = str(proxy).strip()
    v = v[4:] if v.startswith("sip:") else v
    v = re.split(r"\\?;", v)[0]
    return v.rsplit(":", 1)[0] if re.search(r":\d+$", v) else v


def sip_user_local(value) -> str:
    """Benutzerteil eines SIP-Benutzernamens: '+49421…001@tel.t-online.de' -> '+49421…001'."""
    return str(value or "").strip().split("@", 1)[0]


def trunk_users(t: dict, country_code: str) -> dict:
    """Anmeldename, Registrierungs-, Contact- und From-Benutzer einer Leitung ohne Einzelanmeldung."""
    sip = t["sip"]
    first = next((n["e164"] for n in t["numbers"] if n["enabled"]), None)

    def fmt(key):
        f = sip.get(key)
        return number_as(f, first, country_code) if f and first else None

    auth = sip.get("auth_username") or t.get("auth_username") or fmt("auth_username_format") or ""
    # Eigener SIP-Benutzer (z. B. Telekom Cloud PBX): Anmeldename und SIP-Benutzer sind verschieden
    sip_user = sip_user_local(sip.get("sip_user"))
    client = sip_user or fmt("client_user_format") or auth
    # From-Benutzer „sip_user“: der SIP-Benutzer selbst (Telekom Cloud PBX lehnt die Rufnummer mit 403 ab);
    # ohne eingetragenen SIP-Benutzer wird die Rufnummer genommen
    if sip.get("from_user_format") == "sip_user":
        from_user = sip_user or (number_as("e164", first, country_code) if first else None)
    else:
        from_user = fmt("from_user_format")
    return {"auth": auth, "client": client, "contact": fmt("contact_user_format") or client,
            "from": from_user, "first": first, "sip_user": sip_user}


def number_endpoint(trunk: dict, number: dict) -> str:
    if trunk["sip"].get("register_per_number"):
        return f"trunk{trunk['id']}-n{number['id']}"
    return f"trunk{trunk['id']}"


def _index(snap: dict):
    numbers, trunk_of = {}, {}
    for t in snap["trunks"]:
        for n in t["numbers"]:
            numbers[n["id"]] = n
            trunk_of[n["id"]] = t
    return (
        numbers,
        trunk_of,
        {e["id"]: e for e in snap["extensions"]},
        {g["id"]: g for g in snap["ring_groups"]},
        {x["id"]: x for x in snap["external_targets"]},
    )


def _lookups(snap: dict) -> dict[str, dict]:
    return {kind: {o["id"]: o for o in snap.get(table, [])} for kind, table in TARGET_TABLES.items()}


def _paths(snap: dict) -> dict:
    return {**DEFAULT_PATHS, **snap.get("paths", {})}


def sound(snap: dict, audio_id) -> str | None:
    """Absoluter Pfad einer Ansage ohne Endung (so erwartet ihn Asterisk) oder None."""
    for a in snap.get("audio", []):
        if a["id"] == audio_id and a.get("filename"):
            return f"{_paths(snap)['sounds']}/{a['filename']}"
    return None


def _edges(snap: dict) -> dict[tuple, list[tuple]]:
    """Weiterleitungen ohne Zutun des Anrufers (fuer die Kreis-Pruefung)."""
    e: dict[tuple, list[tuple]] = {}
    for g in snap["ring_groups"]:
        e[("ring_group", g["id"])] = [(g["fallback_type"], g["fallback_id"])]
    for x in snap["extensions"]:
        e[("extension", x["id"])] = [(x.get("noanswer_type", "hangup"), x.get("noanswer_id"))]
    for a in snap.get("announcements", []):
        e[("announcement", a["id"])] = [(a["then_type"], a["then_id"])]
    for p in snap.get("time_plans", []):
        e[("time_plan", p["id"])] = [(p["open_type"], p["open_id"]), (p["closed_type"], p["closed_id"])]
    return e


TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


# ---------------------------------------------------------------- Pruefung

def validate(snap: dict) -> list[str]:
    """Liefert Fehlermeldungen in Alltagssprache; leer = alles in Ordnung."""
    # Feldregeln zuerst: nichts, was Asterisk-Konfiguration einschleusen könnte, darf durch
    errors: list[str] = snapshot_problems(snap)
    numbers, trunk_of, exts, groups, externals = _index(snap)
    lookup = _lookups(snap)
    audio_ids = {a["id"] for a in snap.get("audio", []) if a.get("filename")}

    def check(kind: str, tid, where: str):
        if kind not in SUPPORTED_TARGETS:
            errors.append(f"{where}: " + _("Ziel „%(kind)s“ gibt es in dieser Version noch nicht.", kind=kind))
        elif kind != "hangup" and tid not in lookup[kind]:
            errors.append(f"{where}: " + _("Das gewählte Ziel existiert nicht mehr."))

    for t in snap["trunks"]:
        for n in t["numbers"]:
            if n["enabled"]:
                check(n["target_type"], n["target_id"], _("Rufnummer %(number)s", number=n["e164"]))
        if t["enabled"]:
            if not t["sip"].get("server"):
                errors.append(_("Leitung „%(name)s“: Server fehlt.", name=t["name"]))
            if not trunk_users(t, snap["settings"].get("country_code", "49"))["auth"]:
                errors.append(_("Leitung „%(name)s“: Anmeldename fehlt.", name=t["name"]))
    for g in snap["ring_groups"]:
        if not g["members"]:
            errors.append(_("Gruppe „%(name)s“ hat keine Telefone.", name=g["name"]))
        check(g["fallback_type"], g["fallback_id"], _("Gruppe „%(name)s“ (wenn keiner abnimmt)", name=g["name"]))
    for r in snap["caller_rules"]:
        check(r["target_type"], r["target_id"], _("Regel für Anrufer „%(match)s“", match=r["match"]))
    for x in snap["external_targets"]:
        if x["via_number_id"] not in numbers:
            errors.append(_("Externes Ziel „%(name)s“: keine Rufnummer für die Weiterleitung gewählt.", name=x["name"]))
    for e in snap["extensions"]:
        where = _("Telefon %(number)s", number=e["internal_number"])
        if e["outbound_number_id"] and e["outbound_number_id"] not in numbers:
            errors.append(f"{where}: " + _("gewählte Rufnummer existiert nicht mehr."))
        check(e.get("noanswer_type", "hangup"), e.get("noanswer_id"), _("%(where)s (wenn keiner abnimmt)", where=where))
        if e.get("mailbox_id") and e["mailbox_id"] not in lookup["voicemail"]:
            errors.append(f"{where}: " + _("gewählte Mailbox existiert nicht mehr."))

    for m in snap.get("mailboxes", []):
        where = _("Mailbox %(number)s", number=m["number"])
        if not re.fullmatch(r"\d{2,6}", m["number"]):
            errors.append(f"{where}: " + _("Die Nummer darf nur aus 2 bis 6 Ziffern bestehen."))
        if m["pin"] and not re.fullmatch(r"\d{4,10}", m["pin"]):
            errors.append(f"{where}: " + _("Die PIN muss aus 4 bis 10 Ziffern bestehen."))
        if m["email"] and not EMAIL_RE.match(m["email"]):
            errors.append(f"{where}: " + _("Die E-Mail-Adresse sieht nicht gültig aus."))
    for a in snap.get("announcements", []):
        if a["audio_id"] not in audio_ids:
            errors.append(_("Ansage „%(name)s“: keine Audiodatei gewählt.", name=a["name"]))
        check(a["then_type"], a["then_id"], _("Ansage „%(name)s“ (danach)", name=a["name"]))
    for i in snap.get("ivrs", []):
        where = _("Sprachmenü „%(name)s“", name=i["name"])
        if i["audio_id"] not in audio_ids:
            errors.append(f"{where}: " + _("keine Audiodatei für die Begrüßung gewählt."))
        if i.get("invalid_audio_id") and i["invalid_audio_id"] not in audio_ids:
            errors.append(f"{where}: " + _("die Audiodatei für falsche Eingaben fehlt."))
        if not i["options"] and not i["allow_direct_dial"]:
            errors.append(f"{where}: " + _("Es ist noch keine Taste belegt."))
        for o in i["options"]:
            if o["digit"] not in IVR_DIGITS:
                errors.append(f"{where}: " + _("Taste „%(digit)s“ ist nicht erlaubt (nur 0–9 und *).", digit=o["digit"]))
            check(o["target_type"], o["target_id"], _("%(where)s, Taste %(digit)s", where=where, digit=o["digit"]))
        check(i["timeout_type"], i["timeout_id"], _("%(where)s (keine Eingabe)", where=where))
    for p in snap.get("time_plans", []):
        where = _("Zeitplan „%(name)s“", name=p["name"])
        if p["mode"] == "auto" and not p["rules"]:
            errors.append(f"{where}: " + _("Es sind noch keine Zeiten eingetragen."))
        for r in p["rules"]:
            days = [d for d in r["days"].split("&") if d]
            if not days or any(d not in DAYS for d in days):
                errors.append(f"{where}: " + _("Bitte mindestens einen Wochentag wählen."))
            if not (TIME_RE.match(r["start"]) and TIME_RE.match(r["end"])):
                errors.append(f"{where}: " + _("Uhrzeit bitte als HH:MM angeben."))
            elif r["start"] >= r["end"]:
                errors.append(f"{where}: " + _("%(start)s–%(end)s – das Ende muss nach dem Beginn liegen.",
                                                   start=r["start"], end=r["end"]))
        check(p["open_type"], p["open_id"], _("%(where)s (geöffnet)", where=where))
        check(p["closed_type"], p["closed_id"], _("%(where)s (geschlossen)", where=where))
    for f in snap.get("fax_targets", []):
        if not EMAIL_RE.match(f["email"] or ""):
            errors.append(_("Fax „%(name)s“: Die E-Mail-Adresse sieht nicht gültig aus.", name=f["name"]))

    # Weiterleitungen im Kreis (ohne dass der Anrufer etwas tut)
    edges = _edges(snap)
    reported = set()
    for node in edges:
        stack, path = [(node, iter(edges.get(node, [])))], [node]
        while stack:
            cur, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                path.pop()
                continue
            if nxt == node:
                key = frozenset(path)
                if key not in reported:
                    reported.add(key)
                    names = [_(TARGET_NAMES.get(k, k)) + " „" + str(lookup[k].get(i, {}).get("name", i)) + "“"
                             for k, i in path]
                    errors.append(_("Weiterleitung im Kreis: %(path)s.", path=" → ".join(names)))
                continue
            if nxt in edges and nxt not in path and len(path) < 50:
                stack.append((nxt, iter(edges[nxt])))
                path.append(nxt)

    internal = [e["internal_number"] for e in snap["extensions"]] + [
        g["internal_number"] for g in snap["ring_groups"] if g.get("internal_number")
    ]
    dupes = {n for n in internal if internal.count(n) > 1}
    for d in sorted(dupes):
        errors.append(_("Interne Nummer %(number)s ist doppelt vergeben.", number=d))
    return errors


def warnings(snap: dict) -> list[str]:
    """Hinweise, die das Anwenden nicht verhindern."""
    out = []
    mail_ok = bool(snap.get("mail", {}).get("host"))
    wants_mail = any(m["email"] for m in snap.get("mailboxes", [])) or bool(snap.get("fax_targets"))
    if wants_mail and not mail_ok:
        out.append(_("Für Mailbox- und Fax-Mails ist noch kein Mailserver eingetragen (Einstellungen → E-Mail)."))
    return out


# ---------------------------------------------------------------- pjsip.conf

def _section(name: str, lines: list[str]) -> str:
    return f"[{name}]\n" + "\n".join(lines) + "\n\n"


def generate_pjsip(snap: dict) -> str:
    s = snap["settings"]
    cc = s.get("country_code", "49")
    port = s.get("sip_port", "5060")
    nets = [n.strip() for n in s.get("local_nets", "").split(",") if n.strip()]
    ext_addr = s.get("external_address", "").strip()

    out = [HEADER]
    out.append(_section("global", ["type=global", "user_agent=HomePBX"]))
    for proto in ("udp", "tcp"):
        lines = [f"type=transport", f"protocol={proto}", f"bind=0.0.0.0:{port}"]
        lines += [f"local_net={n}" for n in nets]
        if ext_addr:
            lines += [f"external_media_address={ext_addr}", f"external_signaling_address={ext_addr}"]
        out.append(_section(f"transport-{proto}", lines))

    if any(t["enabled"] and t["sip"].get("transport") == "tls" for t in snap["trunks"]):
        # TLS nur, wenn eine Leitung es braucht; Zertifikate der Gegenstelle werden geprüft
        lines = ["type=transport", "protocol=tls", "bind=0.0.0.0:5061", "method=tlsv1_2",
                 "ca_list_file=/etc/ssl/certs/ca-certificates.crt", "verify_server=yes"]
        lines += [f"local_net={n}" for n in nets]
        if ext_addr:
            lines += [f"external_media_address={ext_addr}", f"external_signaling_address={ext_addr}"]
        out.append(_section("transport-tls", lines))

    out.append("; ---------- Leitungen ----------\n\n")
    for t in snap["trunks"]:
        if not t["enabled"]:
            continue
        sip = t["sip"]
        transport = f"transport-{sip.get('transport', 'udp')}"
        server = sip["server"]
        users = trunk_users(t, cc)
        auth_user = users["auth"]
        tls = sip.get("transport") == "tls"
        proxy = proxy_uri(sip.get("outbound_proxy"), sip.get("outbound_proxy_port"), tls)
        contact_uri = f"sip:{server}\\;transport=tls" if tls else f"sip:{server}"
        media_enc = sip.get("media_encryption", "sdes" if tls else "no")
        common_ep = [
            "type=endpoint", f"transport={transport}", "context=from-trunk",
            "disallow=all", f"allow={','.join(sip.get('codecs', CODECS.split(',')))}",
            f"direct_media={'yes' if sip.get('direct_media') else 'no'}",
            f"rewrite_contact={'yes' if sip.get('rewrite_contact', True) else 'no'}",
            f"rtp_symmetric={'yes' if sip.get('rtp_symmetric', True) else 'no'}",
            f"force_rport={'yes' if sip.get('force_rport', True) else 'no'}",
            f"dtmf_mode={sip.get('dtmf_mode', 'auto')}", "send_connected_line=no",
        ]
        # Hinter NAT ohne Portfreigabe lässt der Router Ton von außen erst durch, wenn die
        # Anlage selbst etwas gesendet hat. Bei Weiterleitungen (Leitung zu Leitung) sendet
        # sonst keine Seite zuerst und beide hören nichts. Keepalive öffnet den Weg sofort.
        if int(sip.get("rtp_keepalive", 1)) > 0:
            common_ep.append(f"rtp_keepalive={int(sip.get('rtp_keepalive', 1))}")
        if media_enc == "sdes":
            # Echtes SRTP (RTP/SAVP). Mit „optimistic“ bietet Asterisk RTP/AVP mit crypto-Zeile an;
            # die Telekom Cloud PBX lehnt das mit „488 security violation“ ab.
            common_ep.append("media_encryption=sdes")
            if sip.get("media_encryption_optimistic"):
                common_ep.append("media_encryption_optimistic=yes")
        if s.get("tone_zone"):
            common_ep.append(f"tone_zone={s['tone_zone']}")
        if proxy:
            common_ep.append(f"outbound_proxy={proxy}")

        def reg_lines(endpoint: str, auth: str, client_user: str, contact_user: str) -> list[str]:
            lines = [
                "type=registration", f"transport={transport}", f"outbound_auth={auth}",
                f"server_uri=sip:{server}", f"client_uri=sip:{client_user}@{server}",
                f"contact_user={contact_user}",
                f"expiration={sip.get('registration_expiration', 480)}",
                f"retry_interval={sip.get('retry_interval', 60)}",
                f"forbidden_retry_interval={sip.get('forbidden_retry_interval', 300)}",
                f"fatal_retry_interval={sip.get('fatal_retry_interval', 300)}",
                "max_retries=10000", "line=yes", f"endpoint={endpoint}",
            ]
            if proxy:
                lines.append(f"outbound_proxy={proxy}")
            return lines

        auth_name = f"trunk{t['id']}-auth"
        out.append(f"; Leitung: {clean(t['name'])}\n")
        out.append(_section(auth_name, [
            "type=auth", "auth_type=userpass", f"username={auth_user}", f"password={escape_value(t['password'])}",
        ]))

        if sip.get("register_per_number"):
            for n in t["numbers"]:
                if not n["enabled"]:
                    continue
                ep = number_endpoint(t, n)
                e164 = digits(n["e164"])
                nat = national(e164, cc)
                user = e164 if sip.get("username_format", "e164") == "e164" else nat
                contact = e164 if sip.get("contact_user_format", "e164") == "e164" else nat
                from_user = nat if sip.get("from_user_format") == "national" else e164
                out.append(f"; Rufnummer {n['e164']} {clean(n['label'])}\n")
                if n["register"]:
                    out.append(_section(ep, reg_lines(ep, auth_name, user, contact)))
                out.append(_section(ep, ["type=aor", f"contact={contact_uri}", "qualify_frequency=60"]))
                ep_lines = common_ep + [
                    f"outbound_auth={auth_name}", f"aors={ep}", f"from_user={from_user}",
                    f"from_domain={sip.get('from_domain', server)}",
                ]
                out.append(_section(ep, ep_lines))
        else:
            ep = f"trunk{t['id']}"
            out.append(_section(ep, reg_lines(ep, auth_name, users["client"], users["contact"])))
            out.append(_section(ep, ["type=aor", f"contact={contact_uri}", "qualify_frequency=60"]))
            ep_lines = common_ep + [f"outbound_auth={auth_name}", f"aors={ep}"]
            if users["from"]:
                ep_lines.append(f"from_user={users['from']}")
            if sip.get("from_domain"):
                ep_lines.append(f"from_domain={sip['from_domain']}")
            out.append(_section(ep, ep_lines))
            match = sip.get("identify_match")
            if not match:
                # Anrufe kommen oft vom Outbound-Proxy, nicht vom Registrar
                match = ",".join(dict.fromkeys([server, *([proxy_host(sip.get("outbound_proxy"))] if proxy else [])]))
            out.append(_section(f"{ep}-identify", ["type=identify", f"endpoint={ep}", f"match={match}"]))

    out.append("; ---------- Telefone ----------\n\n")
    boxes = {m["id"]: m for m in snap.get("mailboxes", [])}
    for e in snap["extensions"]:
        if not e["enabled"]:
            continue
        u = e["sip_username"]
        box = boxes.get(e.get("mailbox_id"))
        ep_lines = [
            "type=endpoint", f"context=from-ext-{u}", "disallow=all", f"allow={CODECS}",
            f"auth={u}-auth", f"aors={u}",
            f'callerid="{clean(e["name"])}" <{e["internal_number"]}>',
            "direct_media=no", "rewrite_contact=yes", "rtp_symmetric=yes", "force_rport=yes",
            "dtmf_mode=rfc4733",
            "allow_subscribe=yes", "subscribe_context=ext-local",  # Besetztlampenfeld (BLF)
            "allow_transfer=yes",  # Weiterverbinden/Rückfrage über die Telefontaste (SIP REFER)
            f"set_var=TRANSFER_CONTEXT=from-ext-{u}",  # Weiterverbinden per ## / *2 wählt wie das Telefon
            "set_var=HPX_FROM_PHONE=1",
        ]
        if s.get("tone_zone"):
            ep_lines.append(f"tone_zone={s['tone_zone']}")
        if box:
            ep_lines.append(f"mailboxes={box['number']}@{VM_CONTEXT}")
        out.append(f"; Telefon {e['internal_number']} {clean(e['name'])}\n")
        out.append(_section(u, ep_lines))
        out.append(_section(f"{u}-auth", [
            "type=auth", "auth_type=userpass", f"username={u}", f"password={escape_value(e['password'])}",
        ]))
        out.append(_section(u, [
            "type=aor", f"max_contacts={e['max_contacts']}", "remove_existing=yes", "qualify_frequency=60",
        ]))
    return "".join(out)


# ---------------------------------------------------------------- extensions.conf

PREMIUM_PATTERNS = ["_0900.", "_0137.", "_0138.", "_01805.", "_118XX", "_118XXX"]
PREMIUM_PREFIXES = ["0900", "0137", "0138", "01805"]

# Zustand von „Nicht stören“ und Umleitung liegt in der Asterisk-Datenbank (AstDB),
# damit Sterncodes ohne „Änderungen anwenden“ sofort wirken.
DB_DND = "HOMEPBX_DND"
DB_CF = "HOMEPBX_CF"

# Dial-Optionen: t = angerufenes Telefon darf per ## / *2 weiterverbinden;
# T zusätzlich nur, wenn der Anrufer selbst ein Telefon ist (nie für Anrufer von außen).
DIAL_OPTS = "t${IF($[${EXISTS(${HPX_FROM_PHONE})}]?T)}"
DIAL_OPTS_PHONE = "T"

BEEP_ON = "Playback(beep)"
BEEP_OFF = "Playback(beep&beep)"


def _blocked_patterns(e: dict) -> list[str]:
    """Gesperrte Wählmuster eines Telefons (Ausland, Sonderrufnummern) – für Wählen und Umleitung."""
    blocked = []
    if not e["allow_international"]:
        blocked.append("_00.")
    if not e["allow_premium"]:
        blocked.extend(PREMIUM_PATTERNS)
    return blocked


def _star_codes(e: dict, can_dial_out: bool) -> list[str]:
    """Sterncodes eines Telefons: Nicht stören (*76/*78/*79) und Umleitung (*21…/*22/#21)."""
    n = e["internal_number"]
    o = [
        f"exten => *76,1,Answer()\n same => n,GotoIf(${{DB_EXISTS({DB_DND}/{n})}}?off)\n",
        f" same => n,Set(DB({DB_DND}/{n})=1)\n same => n,{BEEP_ON}\n same => n,Hangup()\n",
        f" same => n(off),NoOp(${{DB_DELETE({DB_DND}/{n})}})\n same => n,{BEEP_OFF}\n same => n,Hangup()\n",
        f"exten => *78,1,Answer()\n same => n,Set(DB({DB_DND}/{n})=1)\n same => n,{BEEP_ON}\n same => n,Hangup()\n",
        f"exten => *79,1,Answer()\n same => n,NoOp(${{DB_DELETE({DB_DND}/{n})}})\n"
        f" same => n,{BEEP_OFF}\n same => n,Hangup()\n",
    ]
    for pat in ("_*21X.", "_*21*X."):
        o.append(f"exten => {pat},1,Answer()\n")
        o.append(" same => n,Set(T=${FILTER(0123456789,${EXTEN:3})})\n")
        o.append(f' same => n,GotoIf($["${{T}}" = "" | "${{T}}" = "{n}"]?bad)\n')
        o.append(" same => n,GotoIf(${DIALPLAN_EXISTS(cf-internal,${T},1)}?ok)\n")
        if can_dial_out:
            o.append(' same => n,GotoIf($["${T:0:1}" != "0"]?bad)\n')
            if not e["allow_international"]:
                o.append(' same => n,GotoIf($["${T:0:2}" = "00"]?bad)\n')
            if not e["allow_premium"]:
                cond = " | ".join(f'"${{T:0:{len(p)}}}" = "{p}"' for p in PREMIUM_PREFIXES)
                o.append(f" same => n,GotoIf($[{cond}]?bad)\n")
        else:
            o.append(" same => n,Goto(bad)\n")
        o.append(f" same => n(ok),Set(DB({DB_CF}/{n})=${{T}})\n same => n,{BEEP_ON}\n same => n,Hangup()\n")
        o.append(" same => n(bad),Playback(ss-noservice)\n same => n,Hangup()\n")
    for code in ("*22", "#21"):
        o.append(f"exten => {code},1,Answer()\n same => n,NoOp(${{DB_DELETE({DB_CF}/{n})}})\n"
                 f" same => n,{BEEP_OFF}\n same => n,Hangup()\n")
    return o


def generate_extensions(snap: dict) -> str:
    s = snap["settings"]
    cc = s.get("country_code", "49")
    numbers, trunk_of, exts, groups, externals = _index(snap)
    lookup = _lookups(snap)

    def goto(kind: str, tid) -> str:
        if kind == "extension":
            return f"Goto(ext-local,{exts[tid]['internal_number']},1)"
        if kind == "ring_group":
            return f"Goto(ring-groups,g{tid},1)"
        if kind == "external":
            return f"Goto(external-targets,x{tid},1)"
        if kind == "voicemail":
            return f"Goto(vm-boxes,m{tid},1)"
        if kind == "announcement":
            return f"Goto(announcements,a{tid},1)"
        if kind == "ivr":
            return f"Goto(ivr-{tid},s,1)"
        if kind == "time_plan":
            return f"Goto(time-plans,t{tid},1)"
        if kind == "fax":
            return f"Goto(fax-in,f{tid},1)"
        if kind == "hangup":
            return "Hangup()"
        raise GeneratorError(f"Zieltyp {kind} wird nicht unterstuetzt")

    def dial_out(number_id: int) -> list[str]:
        n = numbers[number_id]
        ep = number_endpoint(trunk_of[number_id], n)
        return [
            f" same => n,Set(CALLERID(num)={national(n['e164'], cc)})",
            f" same => n,Dial(PJSIP/${{EXTEN}}@{ep},120,{DIAL_OPTS_PHONE})",
            " same => n,Hangup()",
        ]

    o = [HEADER, "[general]\nstatic=yes\nwriteprotect=yes\n\n"]

    # --- eingehend
    o.append("; ---------- Eingehende Anrufe ----------\n[from-trunk]\n")
    for t in snap["trunks"]:
        for n in t["numbers"]:
            if not n["enabled"]:
                continue
            e164 = digits(n["e164"])
            for form in dict.fromkeys([e164, e164.lstrip("+"), national(e164, cc)]):
                o.append(f"exten => {form},1,Goto(in-n{n['id']},s,1)\n")
    # Anbieter, die Anrufe an den Anmeldenamen schicken (z. B. sipgate: SIP-ID), auf die erste Rufnummer leiten
    for t in snap["trunks"]:
        if t["sip"].get("register_per_number") or not t["enabled"]:
            continue
        users = trunk_users(t, cc)
        first = next((n for n in t["numbers"] if n["enabled"]), None)
        known = {f for n in t["numbers"] for f in (digits(n["e164"]), digits(n["e164"]).lstrip("+"),
                                                   national(digits(n["e164"]), cc))}
        sent = set()
        for u in (users["contact"], users["sip_user"]):
            if first and u and u not in known and u not in sent and re.fullmatch(r"[A-Za-z0-9+]+", u):
                sent.add(u)
                o.append(f"exten => {u},1,Goto(in-n{first['id']},s,1)\n")
    o.append("exten => _X.,1,NoOp(Unbekannte Rufnummer ${EXTEN})\n same => n,Hangup()\n")
    o.append("exten => _+X.,1,NoOp(Unbekannte Rufnummer ${EXTEN})\n same => n,Hangup()\n\n")

    rules = sorted(snap["caller_rules"], key=lambda r: (r["position"], r["id"]))
    for t in snap["trunks"]:
        for n in t["numbers"]:
            if not n["enabled"]:
                continue
            o.append(f"[in-n{n['id']}]\n")
            o.append(f"exten => s,1,NoOp(Eingehend auf {n['e164']} {clean(n['label'])} von ${{CALLERID(num)}})\n")
            # Telefonbuch: Name des Anrufers anzeigen (phonebook.conf, ohne Treffer bleibt alles, wie es ist)
            o.append(" same => n,Set(PBNUM=c${FILTER(0-9+,${CALLERID(num)})})\n")
            o.append(f" same => n,GosubIf(${{DIALPLAN_EXISTS({phonebook.CONTEXT},${{PBNUM}},1)}}"
                     f"?{phonebook.CONTEXT},${{PBNUM}},1)\n")
            # Sperrliste (blocklist.conf): vor den Anrufer-Regeln. Nicht bei Nummern, die zum Fax führen –
            # ein Fax von einem anonymen oder gesperrten Absender soll nie verloren gehen.
            if n["target_type"] != "fax":
                o.append(" same => n,Set(BLOCKID=)\n")
                o.append(" same => n,Set(BLNUM=b${FILTER(0-9+,${CALLERID(num)})})\n")
                o.append(f" same => n,GosubIf(${{DIALPLAN_EXISTS({blocklist.CONTEXT},${{BLNUM}},1)}}"
                         f"?{blocklist.CONTEXT},${{BLNUM}},1)\n")
                o.append(f' same => n,GotoIf($["${{BLOCKID}}" != ""]?{blocklist.HANDLER},sperre${{BLOCKID}},1)\n')
            mine = [r for r in rules if r["number_id"] in (None, n["id"])]
            for r in mine:
                if r["match"] == "anonymous":
                    cond = '$["${CALLERID(num)}" = "" | "${TOLOWER(${CALLERID(num)})}" = "anonymous"]'
                else:
                    p = digits(r["match"])
                    cond = f'$["${{CALLERID(num):0:{len(p)}}}" = "{p}"]'
                o.append(f" same => n,GotoIf({cond}?r{r['id']},1)\n")
            o.append(f" same => n,{goto(n['target_type'], n['target_id'])}\n")
            for r in mine:
                o.append(f"exten => r{r['id']},1,{goto(r['target_type'], r['target_id'])}\n")
            o.append("\n")

    # --- intern
    o.append("; ---------- Intern ----------\n[ext-local]\n")
    for e in snap["extensions"]:
        if not e["enabled"]:
            continue
        n = e["internal_number"]
        noanswer = goto(e.get("noanswer_type", "hangup"), e.get("noanswer_id"))
        can_forward = e["outbound_number_id"] in numbers
        o.append(f"exten => {n},hint,PJSIP/{e['sip_username']}\n")
        o.append(f"exten => {n},1,NoOp(Telefon {clean(e['name'])})\n")
        o.append(f" same => n,GotoIf(${{DB_EXISTS({DB_DND}/{n})}}?dnd)\n")
        o.append(f" same => n,GotoIf(${{DB_EXISTS({DB_CF}/{n})}}?cf)\n")
        o.append(f" same => n(ring),Set(__PICKUPMARK={n})\n")
        o.append(f" same => n,Dial(PJSIP/{e['sip_username']},{e['ring_seconds']},{DIAL_OPTS})\n")
        o.append(f" same => n,{noanswer}\n")
        # Nicht stören: gleich weiter wie bei „nicht angenommen“, sonst besetzt
        o.append(" same => n(dnd),NoOp(Nicht stören)\n")
        o.append(f" same => n,{noanswer if e.get('noanswer_type', 'hangup') != 'hangup' else 'Busy(10)'}\n")
        # Umleitung: Ziel steht in der AstDB (per *21 gesetzt)
        o.append(f" same => n(cf),Set(CFTARGET=${{DB({DB_CF}/{n})}})\n")
        o.append(f" same => n,GotoIf(${{DIALPLAN_EXISTS(cf-internal,${{CFTARGET}},1)}}?cf-internal,${{CFTARGET}},1)\n")
        if can_forward:
            # Ob das Ziel erlaubt ist, entscheidet der Kontext cf-out-… mit den *aktuellen* Rechten des
            # Telefons. Eine früher gespeicherte, inzwischen gesperrte Umleitung greift nicht mehr.
            o.append(f" same => n,GotoIf(${{DIALPLAN_EXISTS(cf-out-{e['sip_username']},${{CFTARGET}},1)}}"
                     f"?cf-out-{e['sip_username']},${{CFTARGET}},1)\n")
        # Ziel nicht (mehr) erlaubt oder keine Rufnummer: Umleitung ignorieren, Telefon klingelt normal
        o.append(" same => n,NoOp(Umleitung nach ${CFTARGET} nicht erlaubt - klingelt normal)\n")
        o.append(" same => n,Goto(ring)\n")
    for g in snap["ring_groups"]:
        if g.get("internal_number"):
            o.append(f"exten => {g['internal_number']},1,Goto(ring-groups,g{g['id']},1)\n")
    # Heranholen: ** + interne Nummer (so wählt das Yealink beim Druck auf eine klingelnde BLF-Taste)
    o.append("exten => _**X.,1,Pickup(${EXTEN:2}@PICKUPMARK)\n same => n,Hangup()\n")
    o.append("exten => *43,1,Answer()\n same => n,Echo()\n same => n,Hangup()\n\n")

    # --- Umleitung: interne Ziele klingeln direkt (ohne erneute Umleitung, also keine Schleifen)
    o.append("; ---------- Umleitungen ----------\n[cf-internal]\n")
    for e in snap["extensions"]:
        if e["enabled"]:
            o.append(f"exten => {e['internal_number']},1,NoOp(Umleitung auf Telefon {clean(e['name'])})\n")
            o.append(f" same => n,Dial(PJSIP/{e['sip_username']},{e['ring_seconds']},{DIAL_OPTS})\n")
            o.append(" same => n,Hangup()\n")
    o.append("\n")
    for e in snap["extensions"]:
        if not e["enabled"] or e["outbound_number_id"] not in numbers:
            continue
        nr = numbers[e["outbound_number_id"]]
        ep = number_endpoint(trunk_of[nr["id"]], nr)
        o.append(f"[cf-out-{e['sip_username']}]\n")
        # Sperren bei jeder ausgeführten Umleitung prüfen (gleiche Regeln wie beim Wählen)
        for pat in _blocked_patterns(e):
            o.append(f"exten => {pat},1,NoOp(Umleitung nach ${{EXTEN}} gesperrt)\n")
            o.append(f" same => n,Goto(ext-local,{e['internal_number']},ring)\n")
        o.append(f"exten => _0X.,1,NoOp(Umleitung von {e['internal_number']} nach ${{EXTEN}})\n")
        o.append(f" same => n,Set(CALLERID(num)={national(nr['e164'], cc)})\n")
        o.append(" same => n,Set(CALLERID(name)=)\n")
        o.append(f" same => n,Dial(PJSIP/${{EXTEN}}@{ep},60)\n")
        o.append(" same => n,Hangup()\n\n")

    o.append("[ring-groups]\n")
    for g in snap["ring_groups"]:
        members = [exts[m] for m in g["members"] if m in exts and exts[m]["enabled"]]
        o.append(f"exten => g{g['id']},1,NoOp(Gruppe {clean(g['name'])})\n")
        if members:
            if g["strategy"] == "sequential":
                for i, m in enumerate(members):
                    o.append(f" same => n,GotoIf(${{DB_EXISTS({DB_DND}/{m['internal_number']})}}?skip{i})\n")
                    o.append(f" same => n,Dial(PJSIP/{m['sip_username']},{g['ring_seconds']},{DIAL_OPTS})\n")
                    o.append(f" same => n(skip{i}),NoOp()\n")
            else:
                o.append(" same => n,Set(TARGETS=)\n")
                for m in members:
                    o.append(f" same => n,ExecIf($[!${{DB_EXISTS({DB_DND}/{m['internal_number']})}}]"
                             f"?Set(TARGETS=${{TARGETS}}&PJSIP/{m['sip_username']}))\n")
                o.append(' same => n,GotoIf($["${TARGETS}" = ""]?nobody)\n')
                o.append(f' same => n,Dial(${{TARGETS:1}},{g["ring_seconds"]},{DIAL_OPTS})\n')
                o.append(" same => n(nobody),NoOp()\n")
        o.append(f" same => n,{goto(g['fallback_type'], g['fallback_id'])}\n")
    o.append("\n[external-targets]\n")
    for x in snap["external_targets"]:
        if x["via_number_id"] not in numbers:
            continue
        n = numbers[x["via_number_id"]]
        ep = number_endpoint(trunk_of[n["id"]], n)
        dest = national(digits(x["number"]), cc)
        o.append(f"exten => x{x['id']},1,NoOp(Weiterleitung {clean(x['name'])})\n")
        o.append(f" same => n,Set(CALLERID(num)={national(n['e164'], cc)})\n")
        o.append(" same => n,Set(CALLERID(name)=)\n")
        o.append(f" same => n,Dial(PJSIP/{dest}@{ep},60)\n")
        o.append(" same => n,Hangup()\n")
    o.append("\n")

    o.extend(_feature_contexts(snap, goto))

    # --- ausgehend je Telefon
    o.append("; ---------- Ausgehende Anrufe je Telefon ----------\n")
    emergency = s.get("emergency_number_id", "")
    for e in snap["extensions"]:
        if not e["enabled"]:
            continue
        u = e["sip_username"]
        out_id = e["outbound_number_id"] if e["outbound_number_id"] in numbers else None
        emerg_id = int(emergency) if emergency.isdigit() and int(emergency) in numbers else out_id
        o.append(f"[from-ext-{u}]\n")
        box = lookup["voicemail"].get(e.get("mailbox_id"))
        if box:
            o.append(f"exten => *97,1,Answer()\n same => n,VoiceMailMain({box['number']}@{VM_CONTEXT})\n"
                     " same => n,Hangup()\n")
        o.append("exten => *98,1,Answer()\n same => n,VoiceMailMain(@" + VM_CONTEXT + ")\n same => n,Hangup()\n")
        o.extend(_star_codes(e, out_id is not None))
        o.append(f"include => ext-local\ninclude => out-{u}\n\n[out-{u}]\n")
        if emerg_id:
            for nr in ("110", "112"):
                o.append(f"exten => {nr},1,NoOp(Notruf)\n")
                o.extend(line + "\n" for line in dial_out(emerg_id))
        if not out_id:
            o.append("exten => _X.,1,NoOp(Telefon hat keine Rufnummer fuer ausgehende Anrufe)\n")
            o.append(" same => n,Playback(ss-noservice)\n same => n,Hangup()\n\n")
            continue
        for pat in _blocked_patterns(e):
            o.append(f"exten => {pat},1,NoOp(Gesperrt)\n same => n,Playback(ss-noservice)\n same => n,Hangup()\n")
        allowed = ["_0[1-9].", "_[1-9]XXX."]
        if e["allow_international"]:
            allowed.insert(0, "_00.")
        for pat in allowed:
            o.append(f"exten => {pat},1,NoOp(Ausgehend ${{EXTEN}})\n")
            o.extend(line + "\n" for line in dial_out(out_id))
        # Nummern im internationalen Format (+49…, z. B. aus dem Telefonbuch einer App) auf die übliche
        # Wahl zurückführen; Sperren für Ausland und Sonderrufnummern greifen danach wie bei der Wahl mit 0.
        o.append(f"exten => _+{cc}X.,1,NoOp(Ausgehend ${{EXTEN}} im internationalen Format)\n"
                 f" same => n,Goto(out-{u},0${{EXTEN:{len(cc) + 1}}},1)\n")
        o.append("exten => _+X.,1,NoOp(Ausgehend ${EXTEN} im internationalen Format)\n"
                 f" same => n,Goto(out-{u},00${{EXTEN:1}},1)\n")
        o.append("\n")
    # Telefonbuch für die Namensanzeige: eigene Datei, damit neue Kontakte ohne „Änderungen anwenden“ wirken
    o.append(f"#tryinclude {snap.get('paths', {}).get('phonebook') or 'homepbx/phonebook.conf'}\n")
    # Sperrliste: ebenso eigene Datei, Änderungen wirken sofort
    o.append(f"#tryinclude {snap.get('paths', {}).get('blocklist') or 'homepbx/blocklist.conf'}\n")
    return "".join(o)


def _feature_contexts(snap: dict, goto) -> list[str]:
    """Mailboxen, Ansagen, Sprachmenüs, Zeitpläne und Fax."""
    paths = _paths(snap)
    tz = clean(snap["settings"].get("timezone", "Europe/Berlin"))
    o: list[str] = []

    o.append("; ---------- Mailboxen ----------\n[vm-boxes]\n")
    for m in snap.get("mailboxes", []):
        o.append(f"exten => m{m['id']},1,NoOp(Mailbox {m['number']} {clean(m['name'])})\n")
        o.append(" same => n,Answer()\n same => n,Wait(0.5)\n")
        greeting = sound(snap, m.get("greeting_audio_id"))
        if greeting:
            o.append(f" same => n,Playback({greeting})\n")
        # Option s: keine (englischen) Standardansagen, nur der Piepton
        o.append(f" same => n,VoiceMail({m['number']}@{VM_CONTEXT},s)\n same => n,Hangup()\n")
    o.append("\n")

    o.append("; ---------- Ansagen ----------\n[announcements]\n")
    for a in snap.get("announcements", []):
        o.append(f"exten => a{a['id']},1,NoOp(Ansage {clean(a['name'])})\n")
        o.append(" same => n,Answer()\n same => n,Wait(0.5)\n")
        path = sound(snap, a["audio_id"])
        if path:
            o.append(f" same => n,Playback({path})\n")
        o.append(f" same => n,{goto(a['then_type'], a['then_id'])}\n")
    o.append("\n")

    o.append("; ---------- Sprachmenüs ----------\n")
    for i in snap.get("ivrs", []):
        greeting = sound(snap, i["audio_id"])
        invalid = sound(snap, i.get("invalid_audio_id"))
        timeout = max(1, min(30, int(i["timeout"] or 5)))
        retries = max(0, min(5, int(i["retries"] or 0)))
        o.append(f"[ivr-{i['id']}]\n")
        o.append(f"exten => s,1,NoOp(Sprachmenü {clean(i['name'])})\n")
        o.append(" same => n,Answer()\n same => n,Wait(0.5)\n same => n,Set(IVR_TRIES=0)\n")
        o.append(" same => n,Set(TIMEOUT(digit)=3)\n")
        o.append(f" same => n(menu),Background({greeting})\n" if greeting else " same => n(menu),NoOp()\n")
        o.append(f" same => n,WaitExten({timeout})\n")
        for opt in i["options"]:
            o.append(f"exten => {opt['digit']},1,{goto(opt['target_type'], opt['target_id'])}\n")
        o.append("exten => i,1,NoOp(Falsche Eingabe)\n")
        if invalid:
            o.append(f" same => n,Playback({invalid})\n")
        o.append(" same => n,Goto(retry,1)\n")
        o.append("exten => t,1,Goto(retry,1)\n")
        o.append("exten => retry,1,Set(IVR_TRIES=$[${IVR_TRIES} + 1])\n")
        o.append(f" same => n,GotoIf($[${{IVR_TRIES}} > {retries}]?final,1)\n")
        o.append(" same => n,Goto(s,menu)\n")
        o.append(f"exten => final,1,{goto(i['timeout_type'], i['timeout_id'])}\n")
        if i["allow_direct_dial"]:
            o.append("include => ext-local\n")
        o.append("\n")

    o.append("; ---------- Zeitpläne ----------\n[time-plans]\n")
    for p in snap.get("time_plans", []):
        o.append(f"exten => t{p['id']},1,NoOp(Zeitplan {clean(p['name'])})\n")
        if p["mode"] == "open":
            o.append(" same => n,Goto(open)\n")
        elif p["mode"] == "closed":
            o.append(" same => n,Goto(closed)\n")
        else:
            for r in p["rules"]:
                o.append(f" same => n,GotoIfTime({r['start']}-{r['end']},{r['days']},*,*,{tz}?open)\n")
        o.append(f" same => n(closed),{goto(p['closed_type'], p['closed_id'])}\n")
        o.append(f" same => n(open),{goto(p['open_type'], p['open_id'])}\n")
    o.append("\n")

    o.append("; ---------- Fax ----------\n[fax-in]\n")
    for f in snap.get("fax_targets", []):
        email = clean(f["email"]).replace("'", "").replace(",", "")
        o.append(f"exten => f{f['id']},1,NoOp(Fax {clean(f['name'])})\n")
        o.append(" same => n,Answer()\n")
        o.append(f" same => n,Set(FAXFILE={paths['fax']}/fax-${{STRFTIME(${{EPOCH}},,%Y%m%d-%H%M%S)}}-${{UNIQUEID}}.tif)\n")
        o.append(f" same => n,Set(FAXMAIL={email})\n")
        o.append(" same => n,Set(CHANNEL(hangup_handler_push)=fax-in,done,1)\n")
        o.append(" same => n,ReceiveFax(${FAXFILE},f)\n same => n,Hangup()\n")
    o.append("exten => done,1,NoOp(Fax fertig: ${FAXOPT(status)})\n")
    o.append(f" same => n,System({paths['bin']}/homepbx-fax2mail '${{FAXFILE}}' '${{FAXMAIL}}' "
             "'${FILTER(0-9+,${CALLERID(num)})}' '${FILTER(A-Z_,${FAXOPT(status)})}' '${FILTER(0-9,${FAXOPT(pages)})}')\n")
    o.append(" same => n,Return()\n\n")
    return o


def generate_voicemail(snap: dict) -> str:
    """voicemail.conf; die Mail-Texte in der Sprache aus der Einstellung mail_language."""
    with i18n.use(snap.get("settings", {}).get("mail_language", i18n.SOURCE)):
        return _generate_voicemail(snap)


VM_BODY = N_("Hallo ${VM_NAME},\n\nin deiner Mailbox ${VM_MAILBOX} ist eine neue Nachricht "
            "(${VM_DUR} lang) von ${VM_CALLERID}, eingegangen am ${VM_DATE}.\n\n"
            "Die Aufnahme hängt an dieser E-Mail.\n\nDeine HomePBX\n")


def _vm_line(text: str) -> str:
    """Übersetzten Text für eine Zeile in voicemail.conf: Zeilenumbrüche als \\n."""
    return clean(_(text).replace("\n", "\x00")).replace("\x00", "\\n")


def _generate_voicemail(snap: dict) -> str:
    paths = _paths(snap)
    sender = clean(snap.get("mail", {}).get("from", "")) or "homepbx@localhost"
    out = [HEADER, "[general]\n",
           "format=wav\n",
           f"serveremail={sender}\n",
           "fromstring=HomePBX\n",
           "attach=yes\n",
           "maxmsg=100\nmaxsecs=300\nminsecs=2\n",
           "maxlogins=3\nskipms=3000\nreview=no\noperator=no\nnextaftercmd=yes\n",
           f"mailcmd={paths['bin']}/homepbx-sendmail -t\n",
           "charset=UTF-8\n",
           f"emaildateformat={_vm_line(N_('%d.%m.%Y um %H:%M Uhr'))}\n",
           f"emailsubject={_vm_line(N_('Neue Sprachnachricht von ${VM_CALLERID}'))}\n",
           f"emailbody={_vm_line(VM_BODY)}\n",
           "\n[zonemessages]\neuropa=Europe/Berlin|'vm-received' Q 'digits/at' HM\n\n",
           f"[{VM_CONTEXT}]\n"]
    for m in snap.get("mailboxes", []):
        opts = ["tz=europa", f"attach={'yes' if m['attach'] else 'no'}",
                f"delete={'yes' if m['delete_after_mail'] and m['email'] else 'no'}"]
        out.append(f"{m['number']} => {m['pin'] or '0000'},{clean(m['name']).replace(',', ' ')},"
                   f"{clean(m['email'])},,{'|'.join(opts)}\n")
    return "".join(out)


def generate_mail_json(snap: dict) -> str:
    import json

    m = snap.get("mail", {})
    data = {k: m.get(k, "") for k in ("host", "port", "security", "user", "password", "from")}
    data["language"] = snap.get("settings", {}).get("mail_language", i18n.SOURCE)  # für Fax-Mails
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def generate_rtp(snap: dict) -> str:
    s = snap["settings"]
    return HEADER + f"[general]\nrtpstart={s.get('rtp_start', '10000')}\nrtpend={s.get('rtp_end', '20000')}\n"


def generate_features(snap: dict) -> str:
    """Weiterverbinden per Tastencode: ## blind, *2 mit Rückfrage (Abbruch *1)."""
    return HEADER + (
        "[general]\n"
        "transferdigittimeout=3\n"
        "atxfernoanswertimeout=20\n"
        "atxferdropcall=no\n"
        "atxferabort=*1\n"
        "atxfercomplete=*2\n"
        "atxferthreeway=*3\n"
        "atxferswap=*4\n\n"
        "[featuremap]\n"
        "blindxfer=##\n"
        "atxfer=*2\n"
    )


def blocklist_conf(snap: dict) -> str:
    s = snap["settings"]
    mid = s.get("block_mailbox_id", "")
    mailbox_id = int(mid) if mid.isdigit() and any(m["id"] == int(mid) for m in snap.get("mailboxes", [])) else None
    aid = s.get("block_audio_id", "")
    audio = sound(snap, int(aid)) if aid.isdigit() else None
    return blocklist.generate_conf(snap.get("blocked", []), s.get("country_code", "49"), mailbox_id, audio)


def generate(snap: dict) -> Result:
    errors = validate(snap)
    if errors:
        raise GeneratorError("\n".join(errors))
    return Result(files={
        "pjsip.conf": generate_pjsip(snap),
        "extensions.conf": generate_extensions(snap),
        "rtp.conf": generate_rtp(snap),
        "voicemail.conf": generate_voicemail(snap),
        "features.conf": generate_features(snap),
        "mail.json": generate_mail_json(snap),
        "phonebook.conf": phonebook.generate_conf(snap.get("contacts", []), snap["settings"].get("country_code", "49")),
        "blocklist.conf": blocklist_conf(snap),
    }, warnings=warnings(snap))
