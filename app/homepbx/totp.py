"""Zwei-Faktor-Anmeldung mit Einmal-Codes aus einer App (TOTP, RFC 6238).

- Geheimnis: 20 Zufallsbytes (Base32), in der Datenbank mit dem Schlüssel der Anlage verschlüsselt.
- Codes: 6 Ziffern, 30 Sekunden, SHA-1 – das, was Authenticator-Apps standardmäßig erwarten.
  Erlaubt ist eine Abweichung von ±1 Zeitschritt (Uhren gehen nicht ganz gleich).
- Jeder Code gilt nur einmal: Der zuletzt benutzte Zeitschritt wird gespeichert.
- Notfall-Codes: 10 Stück, je einmal nutzbar, gespeichert nur als SHA-256-Hash.
- Der QR-Code wird auf der Anlage erzeugt (segno), kein externer Dienst.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import secrets
import struct
import time
from urllib.parse import quote

from .i18n import _

STEP = 30
DIGITS = 6
WINDOW = 1
RECOVERY_COUNT = 10
# ohne leicht verwechselbare Zeichen (0/O, 1/I/L)
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP)


def verify(secret: str, code: str, last_step: int = 0, now: float | None = None) -> int | None:
    """Zeitschritt des passenden Codes, oder None. Schon benutzte Zeitschritte zählen nicht."""
    code = "".join(c for c in (code or "") if c.isdigit())
    if len(code) != DIGITS or not secret:
        return None
    base = current_step(now)
    for step in range(base - WINDOW, base + WINDOW + 1):
        if step > last_step and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, account: str, issuer: str = "HomePBX") -> str:
    label = quote(f"{issuer}:{account}")
    return (f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def qr_svg(data: str) -> str:
    """QR-Code als SVG-Text (für die Einrichtungsseite)."""
    import segno

    buf = io.BytesIO()
    segno.make(data, error="m").save(buf, kind="svg", scale=5, border=2, xmldecl=False, svgns=True,
                                     title=_("QR-Code für die Authenticator-App"))
    return buf.getvalue().decode()


def group(secret: str) -> str:
    """Geheimnis zum Abtippen in Vierergruppen."""
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


# ---------------------------------------------------------------- Notfall-Codes

def _normalize(code: str) -> str:
    return "".join(c for c in (code or "").upper() if c.isalnum())


def _hash(code: str) -> str:
    return hashlib.sha256(_normalize(code).encode()).hexdigest()


def new_recovery_codes() -> tuple[list[str], str]:
    """(Codes zum Anzeigen, gespeicherter Wert mit den Hashes)."""
    codes = []
    for _ in range(RECOVERY_COUNT):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes, json.dumps([_hash(c) for c in codes])


def use_recovery_code(stored: str, code: str) -> str | None:
    """Neuer gespeicherter Wert ohne den benutzten Code, oder None, wenn der Code nicht passt."""
    if len(_normalize(code)) != 10:
        return None
    try:
        hashes = json.loads(stored or "[]")
    except ValueError:
        return None
    wanted = _hash(code)
    for h in hashes:
        if hmac.compare_digest(h, wanted):
            hashes.remove(h)
            return json.dumps(hashes)
    return None


def recovery_left(stored: str) -> int:
    try:
        return len(json.loads(stored or "[]"))
    except ValueError:
        return 0
