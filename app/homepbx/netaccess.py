"""Zugriff auf die Oberfläche begrenzen: nur aus erlaubten Netzen, auf Wunsch nur per HTTPS.

Die Client-Adresse ist die, die uvicorn ermittelt. Hinter einem Reverse-Proxy aus
HOMEPBX_TRUSTED_PROXIES ist das die Adresse des Browsers (X-Forwarded-For), sonst die
Gegenstelle der Verbindung.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from . import i18n
from .i18n import _


def _scope_lang(scope) -> str:
    """Sprache für Abweisungen, bevor die Anmeldung gelesen ist: Cookie, sonst Browser."""
    headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers") or []}
    cookie = ""
    for part in headers.get("cookie", "").split(";"):
        name, _sep, value = part.strip().partition("=")
        if name == i18n.COOKIE:
            cookie = value
    return i18n.resolve(None, cookie, None, headers.get("accept-language"))

# Heimnetze nach RFC 1918, IPv6 ULA/Link-Local und der Rechner selbst
DEFAULT_NETS = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7,fe80::/10"
LOOPBACK = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]


class AccessConfigError(ValueError):
    pass


def parse_networks(text: str) -> list:
    nets = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            raise AccessConfigError(f"HOMEPBX_ALLOWED_NETS: „{part}“ ist kein gültiges Netz.") from None
    if not nets:
        raise AccessConfigError("HOMEPBX_ALLOWED_NETS ist leer.")
    return nets


def parse_trusted_proxies(text: str) -> list[str]:
    """Adressen der Reverse-Proxys, denen X-Forwarded-For/-Proto geglaubt wird (IPs oder Netze).

    „*“ (allen glauben) ist nicht erlaubt: Dann könnte jeder im Netz eine fremde Absenderadresse
    oder HTTPS vortäuschen und so die Netz- und HTTPS-Regeln umgehen.
    """
    out = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if part == "*":
            raise AccessConfigError("HOMEPBX_TRUSTED_PROXIES: „*“ ist nicht erlaubt, bitte die Adresse des Proxys eintragen.")
        try:
            out.append(str(ipaddress.ip_network(part, strict=False)) if "/" in part else str(ipaddress.ip_address(part)))
        except ValueError:
            raise AccessConfigError(f"HOMEPBX_TRUSTED_PROXIES: „{part}“ ist keine gültige Adresse.") from None
    return out or ["127.0.0.1"]


class BackendGuard:
    """Port der Oberfläche nur für den Proxy: Verbindungen von anderen Geräten werden abgewiesen.

    Prüft die echte Gegenstelle der TCP-Verbindung (vor der Auswertung der Proxy-Header). Erlaubt
    sind die Adressen aus HOMEPBX_TRUSTED_PROXIES und der Container selbst (Notzugang über die
    Konsole bzw. einen SSH-Tunnel). Welche Geräte die Oberfläche dann über den Proxy öffnen
    dürfen, regelt weiter HOMEPBX_ALLOWED_NETS.
    """

    def __init__(self, app, proxies: list[str]):
        self.app = app
        self.nets = [ipaddress.ip_network(p, strict=False) for p in proxies]

    def allowed(self, host: str | None) -> bool:
        try:
            ip = ipaddress.ip_address((host or "").split("%")[0])
        except ValueError:
            return False
        if ip.is_loopback or (getattr(ip, "ipv4_mapped", None) and ip.ipv4_mapped.is_loopback):
            return True
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return any(ip in n for n in self.nets if n.version == ip.version)

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and not self.allowed((scope.get("client") or (None,))[0]):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            with i18n.use(_scope_lang(scope)):
                body = _("Die Oberfläche ist nur über den Proxy erreichbar.").encode()
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def check_public_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.path or parts.query:
        raise AccessConfigError("HOMEPBX_PUBLIC_URL muss so aussehen: https://name.beispiel.de")
    return url


def _ip(host: str | None):
    try:
        return ipaddress.ip_address((host or "").split("%")[0])
    except ValueError:
        return None


def _in(ip, nets) -> bool:
    if ip is None:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in nets)


def access_state(settings: dict, env_require: bool, env_url: str) -> tuple[bool, str, str]:
    """(HTTPS-Pflicht an?, Adresse, Quelle) – Quelle 'env' (fest in /etc/default/homepbx) oder 'ui'."""
    if env_require:
        return True, env_url, "env"
    url = (settings.get("web_public_url") or "").strip().rstrip("/")
    return settings.get("web_https_only") == "1" and bool(url), url, "ui"


def same_origin(request: Request, url: str) -> bool:
    """Wird die Seite gerade genau über diese HTTPS-Adresse aufgerufen?"""
    parts = urlsplit(url)
    return (request.url.scheme == "https" and request.url.hostname == parts.hostname
            and (request.url.port or 443) == (parts.port or 443))


def install(app, allowed_nets: str | None, require_https: bool, public_url: str, settings=None) -> None:
    """allowed_nets None = keine Beschränkung (nur für Tests).

    require_https/public_url kommen aus der Umgebung und haben Vorrang. Sonst liest die
    Middleware bei jeder Anfrage die Einstellungen der Oberfläche (settings: Funktion -> dict).
    """
    nets = parse_networks(allowed_nets) if allowed_nets is not None else None
    public_url = check_public_url(public_url)
    if require_https and not public_url:
        raise AccessConfigError("HOMEPBX_REQUIRE_HTTPS=1 braucht HOMEPBX_PUBLIC_URL (z. B. https://pbx.beispiel.de).")

    @app.middleware("http")
    async def network_guard(request: Request, call_next):
        ip = _ip(request.client.host if request.client else None)
        if nets is not None and not _in(ip, nets):
            with i18n.use(_scope_lang(request.scope)):
                return PlainTextResponse(_("Zugriff nur aus dem Heimnetz erlaubt."), status_code=403)
        active, url, _unused = access_state(settings() if settings else {}, require_https, public_url)
        https = request.url.scheme == "https"
        if active and not https and not _in(ip, LOOPBACK):
            if request.method in ("GET", "HEAD"):
                target = url + request.url.path + (("?" + request.url.query) if request.url.query else "")
                return RedirectResponse(target, status_code=308)
            with i18n.use(_scope_lang(request.scope)):
                return PlainTextResponse(_("Bitte über %(url)s aufrufen.", url=url), status_code=403)
        response = await call_next(request)
        if active and https:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        response.headers.setdefault(
            "Content-Security-Policy",
            "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'")
        return response
