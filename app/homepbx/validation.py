"""Feldbezogene Prüfung von Einstellungen und Leitungs-/Provider-Werten.

Alles, was in Asterisk-Konfigurationsdateien landet, wird hier geprüft, bevor es geschrieben
wird. Ein Zeilenumbruch, ein `;` (Kommentar) oder eine `[` (neuer Abschnitt) in einem Feld
könnte sonst zusätzliche Asterisk-Einstellungen einschleusen.

Dieselben Funktionen nutzen die Oberfläche (beim Speichern), die Kommandozeile (`homepbx set`)
und der Generator (vor jedem Anwenden, also auch nach dem Wiederherstellen einer Sicherung).
Rückgabe immer: Liste von Fehlermeldungen in Alltagssprache, leer = in Ordnung.
"""
from __future__ import annotations

import ipaddress
import re

from .i18n import N_, _

# Hostname nach RFC 1123 (Labels aus Buchstaben, Ziffern, Bindestrich), IPv4 oder [IPv6]
_LABEL = r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
_HOSTNAME_RE = re.compile(rf"^{_LABEL}(\.{_LABEL})*\.?$")
_PORT_RE = re.compile(r"^\d{1,5}$")
# SIP-Benutzer (Anmeldename, SIP-ID): keine Leer-, Steuer- oder Konfig-Sonderzeichen
_SIP_USER_RE = re.compile(r"^[A-Za-z0-9._~+\-!$&'()*=:@%]{1,128}$")
_EMAIL_RE = re.compile(r"^[^@\s,;<>\[\]\"]+@[^@\s,;<>\[\]\"]+\.[^@\s,;<>\[\]\"]+$")
_NUMBER_RE = re.compile(r"^\+?\d{3,20}$")
_CODEC_RE = re.compile(r"^[a-z0-9_]{2,20}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

DTMF_MODES = {"auto", "auto_info", "rfc4733", "inband", "info"}
NUMBER_FORMATS = {"e164", "intl", "national"}
TRANSPORTS = {"udp", "tcp", "tls"}
INT_SIP_FIELDS = {
    "registration_expiration": (60, 86400), "retry_interval": (1, 86400),
    "forbidden_retry_interval": (0, 86400), "fatal_retry_interval": (0, 86400),
    "qualify_frequency": (0, 86400), "rtp_keepalive": (0, 300),
}
HOST_SIP_FIELDS = {"server": N_("Server"), "from_domain": "From-Domain"}
FORMAT_SIP_FIELDS = ("username_format", "contact_user_format", "from_user_format",
                     "client_user_format", "auth_username_format")


# ---------------------------------------------------------------- Bausteine

def is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def is_host(value: str) -> bool:
    """Hostname, IPv4 oder IPv6 (auch in eckigen Klammern), ohne Port."""
    v = str(value or "")
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
        return ":" in v and is_ip(v)
    if is_ip(v):
        return True
    return len(v) <= 253 and bool(_HOSTNAME_RE.match(v)) and not v.replace(".", "").isdigit()


def is_host_port(value: str) -> bool:
    """host oder host:port (IPv6 nur als [::1]:5060)."""
    v = str(value or "")
    if v.startswith("[") and "]:" in v:
        host, port = v.rsplit(":", 1)
        return is_host(host) and _valid_port(port)
    if v.count(":") == 1:
        host, port = v.split(":")
        return is_host(host) and _valid_port(port)
    return is_host(v)


def _valid_port(port: str) -> bool:
    return bool(_PORT_RE.match(port)) and 1 <= int(port) <= 65535


def _int_in(value, lo: int, hi: int) -> bool:
    try:
        return lo <= int(str(value).strip()) <= hi and str(value).strip().lstrip("-").isdigit()
    except (TypeError, ValueError):
        return False


def is_network(value: str) -> bool:
    try:
        ipaddress.ip_network(value, strict=False)
        return True
    except ValueError:
        return False


def is_outbound_proxy(value: str) -> bool:
    """reg.example.de, reg.example.de:5060 oder sip:reg.example.de[:port][\\;lr]."""
    v = str(value or "")
    if v.startswith("sip:"):
        v = v[4:]
        for suffix in ("\\;lr", ";lr"):
            if v.endswith(suffix):
                v = v[: -len(suffix)]
                break
    return is_host_port(v)


def sip_user_ok(value: str) -> bool:
    return bool(_SIP_USER_RE.match(str(value or "")))


def secret_problem(value: str, what: str) -> str | None:
    """Passwörter: alles erlaubt außer Steuerzeichen (Zeilenumbruch würde eine neue Konfig-Zeile beginnen)."""
    if _CONTROL.search(str(value or "")):
        return _("%(field)s: enthält unzulässige Steuerzeichen (z. B. Zeilenumbruch).", field=_(what))
    return None


def escape_value(value: str) -> str:
    """Wert für Asterisk-Konfiguration: `;` würde sonst als Kommentar gelesen (Asterisk liest `\\;` als `;`)."""
    return str(value).replace(";", "\\;")


# ---------------------------------------------------------------- Einstellungen

def setting_problem(key: str, value: str, settings: dict | None = None) -> str | None:
    """Eine Einstellung prüfen. settings = übrige Einstellungen (für Abhängigkeiten wie RTP-Bereich)."""
    v = str(value if value is not None else "").strip()
    s = settings or {}
    if key in ("language", "mail_language"):
        from . import i18n
        if not (i18n.is_available(value) or (key == "language" and value == "auto")):
            return _("Diese Sprache gibt es nicht.")
        return None
    if key == "country_code":
        return None if re.fullmatch(r"[1-9]\d{0,2}", v) else _("Ländervorwahl: 1 bis 3 Ziffern, z. B. 49.")
    if key == "area_code":
        return None if re.fullmatch(r"([1-9]\d{0,5})?", v) else _("Eigene Vorwahl: nur Ziffern, ohne führende 0, z. B. 30.")
    if key == "local_nets":
        bad = [n for n in (x.strip() for x in v.split(",")) if n and not is_network(n)]
        return _("Heimnetze: „%(net)s“ ist kein gültiges Netz (z. B. 192.168.1.0/24).", net=bad[0]) if bad else None
    if key in ("external_address", "phone_server"):
        label = _("Externe Adresse") if key == "external_address" else _("Adresse der Anlage für die Telefone")
        return None if v == "" or is_host(v) else _("%(field)s: bitte einen Namen oder eine IP-Adresse ohne Port angeben.", field=label)
    if key == "web_https_only":
        if v not in ("0", "1"):
            return _("Nur HTTPS: 0 (aus) oder 1 (an).")
        if v == "1" and not (s.get("web_public_url") or "").strip():
            return _("Nur HTTPS braucht die HTTPS-Adresse der Oberfläche.")
        return None
    if key == "web_public_url":
        from .netaccess import AccessConfigError, check_public_url
        try:
            check_public_url(v)
        except AccessConfigError:
            return _("HTTPS-Adresse: bitte so angeben: https://pbx.example.org (ohne Pfad).")
        return None
    if key == "sip_port":
        return None if _valid_port(v) else _("SIP-Port: Zahl von 1 bis 65535.")
    if key in ("rtp_start", "rtp_end"):
        if not _int_in(v, 1024, 65535):
            return _("RTP-Ports: Zahl von 1024 bis 65535.")
        start = v if key == "rtp_start" else str(s.get("rtp_start", "10000"))
        end = v if key == "rtp_end" else str(s.get("rtp_end", "20000"))
        if _int_in(start, 1024, 65535) and _int_in(end, 1024, 65535) and int(start) >= int(end):
            return _("RTP-Ports: der Anfang muss kleiner als das Ende sein.")
        return None
    if key == "tone_zone":
        return None if re.fullmatch(r"([a-z]{2})?", v) else _("Tonzone: zwei Kleinbuchstaben, z. B. de.")
    if key == "timezone":
        return None if re.fullmatch(r"[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*", v) else _("Zeitzone: z. B. Europe/Berlin.")
    if key == "emergency_number_id":
        return None if re.fullmatch(r"\d*", v) else _("Notruf-Rufnummer ungültig.")
    if key == "smtp_host":
        return None if v == "" or is_host(v) else _("Mailserver: bitte einen Namen oder eine IP-Adresse ohne Port angeben.")
    if key == "smtp_port":
        return None if v == "" or _valid_port(v) else _("Mailserver-Port: Zahl von 1 bis 65535.")
    if key == "smtp_from":
        return None if v == "" or _EMAIL_RE.match(v) else _("Absender: die E-Mail-Adresse sieht nicht gültig aus.")
    if key == "smtp_user":
        return None if not _CONTROL.search(v) else _("Mail-Benutzername: enthält unzulässige Zeichen.")
    if key == "alert_email":
        return None if v == "" or _EMAIL_RE.match(v) else _("Benachrichtigung an: die E-Mail-Adresse sieht nicht gültig aus.")
    if key in ("alert_line_minutes", "alert_phone_minutes"):
        return None if _int_in(v, 1, 1440) else _("Benachrichtigen nach: Minuten von 1 bis 1440.")
    if key == "missed_delay":
        return None if _int_in(v, 0, 120) else _("Verpasste Anrufe: Wartezeit in Minuten von 0 bis 120.")
    if key == "missed_on":
        return None if v in ("0", "1") else _("Verpasste Anrufe: 0 (aus) oder 1 (an).")
    if key in ("alert_phones", "missed_phones"):
        return None if re.fullmatch(r"(\d+(,\d+)*)?", v) else _("Benachrichtigungen: Telefone als Liste von IDs.")
    if key in ("alert_line_down", "alert_line_up", "alert_phone_up"):
        return None if v in ("0", "1") else _("Benachrichtigungen: 0 (aus) oder 1 (an).")
    if key in ("alert_quiet_from", "alert_quiet_to"):
        if v and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v):
            return _("Ruhezeit: Uhrzeit wie 22:00.")
        if bool(s.get("alert_quiet_from")) != bool(s.get("alert_quiet_to")) and key == "alert_quiet_to":
            return _("Ruhezeit: bitte Beginn und Ende angeben oder beides leer lassen.")
        return None
    return None


def settings_problems(settings: dict) -> list[str]:
    out = []
    for key, value in settings.items():
        p = setting_problem(key, value, settings)
        if p and p not in out:
            out.append(p)
    return out


# ---------------------------------------------------------------- Leitungen

def sip_problems(sip: dict, where: str) -> list[str]:
    """SIP-Werte einer Leitung (Vorlage + Abweichungen) prüfen."""
    out = []
    for key, label in HOST_SIP_FIELDS.items():
        v = sip.get(key)
        if v not in (None, "") and not is_host_port(str(v)):
            out.append(f"{where}: " + _("%(field)s „%(value)s“ ist kein gültiger Name bzw. keine gültige Adresse.", field=_(label), value=v))
    if sip.get("outbound_proxy") not in (None, "") and not is_outbound_proxy(str(sip["outbound_proxy"])):
        out.append(f"{where}: " + _("Outbound-Proxy „%(value)s“ ist ungültig.", value=sip["outbound_proxy"]))
    if sip.get("outbound_proxy_port") not in (None, ""):
        try:
            ok = 1 <= int(str(sip["outbound_proxy_port"]).strip()) <= 65535
        except ValueError:
            ok = False
        if not ok:
            out.append(f"{where}: " + _("Der Port des Outbound-Proxys muss eine Zahl von 1 bis 65535 sein."))
    if sip.get("media_encryption", "no") not in ("no", "sdes"):
        out.append(f"{where}: " + _("Medienverschlüsselung muss „no“ oder „sdes“ sein."))
    if sip.get("sip_user") not in (None, "") and not _SIP_USER_RE.match(str(sip["sip_user"])):
        out.append(f"{where}: " + _("Der SIP-Benutzer enthält unzulässige Zeichen."))
    if sip.get("identify_match") not in (None, ""):
        for m in str(sip["identify_match"]).split(","):
            m = m.strip()
            if not (is_network(m) or is_host(m)):
                out.append(f"{where}: " + _("Absender-Adresse „%(value)s“ ist kein Name, keine IP und kein Netz.", value=m))
    if sip.get("transport", "udp") not in TRANSPORTS:
        out.append(f"{where}: " + _("Transport %(value)s wird nicht unterstützt (nur UDP, TCP oder TLS).", value=sip.get("transport")))
    if sip.get("auth_username") not in (None, "") and not _SIP_USER_RE.match(str(sip["auth_username"])):
        out.append(f"{where}: " + _("Der Anmeldename enthält unzulässige Zeichen."))
    codecs = sip.get("codecs")
    if codecs is not None:
        if not isinstance(codecs, (list, tuple)) or not codecs or not all(_CODEC_RE.match(str(c)) for c in codecs):
            out.append(f"{where}: " + _("Codec-Liste ist ungültig."))
    if sip.get("dtmf_mode", "auto") not in DTMF_MODES:
        out.append(f"{where}: " + _("DTMF-Modus „%(value)s“ ist unbekannt.", value=sip.get("dtmf_mode")))
    for key in FORMAT_SIP_FIELDS:
        allowed = NUMBER_FORMATS | {"sip_user"} if key == "from_user_format" else NUMBER_FORMATS
        if sip.get(key) not in (None, "") and sip[key] not in allowed:
            out.append(f"{where}: " + _("%(field)s „%(value)s“ ist unbekannt (e164, intl oder national).", field=key, value=sip[key]))
    for key, (lo, hi) in INT_SIP_FIELDS.items():
        if sip.get(key) not in (None, "") and not _int_in(sip[key], lo, hi):
            out.append(f"{where}: " + _("%(field)s muss eine Zahl von %(lo)s bis %(hi)s sein.", field=key, lo=lo, hi=hi))
    return out


def trunk_problems(trunk: dict) -> list[str]:
    """Eine Leitung, wie sie im Schnappschuss steht (sip = zusammengeführt, password = Klartext)."""
    where = _("Leitung „%(name)s“", name=trunk.get("name", trunk.get("id")))
    out = sip_problems(trunk.get("sip", {}), where)
    if trunk.get("auth_username") and not _SIP_USER_RE.match(str(trunk["auth_username"])):
        out.append(f"{where}: " + _("Der Anmeldename enthält unzulässige Zeichen."))
    p = secret_problem(trunk.get("password", ""), f"{where}, {_('Passwort')}")
    if p:
        out.append(p)
    for n in trunk.get("numbers", []):
        if not _NUMBER_RE.match(str(n.get("e164", ""))):
            out.append(f"{where}: " + _("Rufnummer „%(value)s“ ist ungültig.", value=n.get("e164")))
    return out


def extension_problems(e: dict) -> list[str]:
    where = _("Telefon %(num)s", num=e.get("internal_number"))
    out = []
    if not re.fullmatch(r"\d{1,10}", str(e.get("internal_number", ""))):
        out.append(f"{where}: " + _("Die interne Nummer darf nur aus Ziffern bestehen."))
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", str(e.get("sip_username", ""))):
        out.append(f"{where}: " + _("Der SIP-Benutzername enthält unzulässige Zeichen."))
    p = secret_problem(e.get("password", ""), f"{where}, {_('Passwort')}")
    if p:
        out.append(p)
    return out


def snapshot_problems(snap: dict) -> list[str]:
    """Alles, was in die Asterisk-Konfiguration geschrieben wird."""
    out = settings_problems(snap.get("settings", {}))
    for t in snap.get("trunks", []):
        out += trunk_problems(t)
    for e in snap.get("extensions", []):
        out += extension_problems(e)
    for g in snap.get("ring_groups", []):
        if g.get("internal_number") and not re.fullmatch(r"\d{1,10}", str(g["internal_number"])):
            out.append(_("Gruppe „%(name)s“", name=g.get("name")) + ": " + _("Die interne Nummer darf nur aus Ziffern bestehen."))
    for x in snap.get("external_targets", []):
        if not _NUMBER_RE.match(re.sub(r"[^0-9+]", "", str(x.get("number", "")))):
            out.append(_("Externes Ziel „%(name)s“", name=x.get("name")) + ": " + _("Die Rufnummer ist ungültig."))
    return out
