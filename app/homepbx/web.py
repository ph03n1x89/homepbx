"""Web-Oberflaeche von HomePBX (FastAPI, serverseitig gerenderte Seiten)."""
from __future__ import annotations

import csv
import hmac
import json
import logging
import os
import re
import secrets
import socket
import time
from collections import deque
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import apply as applymod
from . import audio as audiomod
from . import auth
from . import backup, blocklist, db, missed, generator, i18n, validation, linewatch, live, mailer, netaccess, phonebook, phonestate, siplog, snapshot, stats, updates, voicemail
from . import calls as calls_lib
from .i18n import N_, _
from .ami import AMI, AMIError, parse_contacts, parse_registrations
from .config import Config, from_env
from .crypto import Vault, generate_password, generate_pin
from .providers import load_templates, merged_sip, overrides_from_form

HERE = Path(__file__).parent

TARGET_LABELS = {
    "extension": N_("Telefon"),
    "ring_group": N_("Gruppe"),
    "external": N_("Externes Ziel"),
    "voicemail": N_("Mailbox"),
    "announcement": N_("Ansage"),
    "ivr": N_("Sprachmenü"),
    "time_plan": N_("Zeitplan"),
    "fax": N_("Fax"),
    "hangup": N_("Auflegen"),
}
TARGET_TABLE = {
    "extension": "extension", "ring_group": "ring_group", "external": "external_target",
    "voicemail": "mailbox", "announcement": "announcement", "ivr": "ivr", "time_plan": "time_plan",
    "fax": "fax_target",
}
DAY_LABELS = {"mon": "Mo", "tue": "Di", "wed": "Mi", "thu": "Do", "fri": "Fr", "sat": "Sa", "sun": "So"}
DAYS = list(DAY_LABELS)


def day_labels() -> dict[str, str]:
    """Wochentage kurz in der aktuellen Sprache (mon -> Mo bzw. Mon)."""
    return {d: i18n.weekday(i) for i, d in enumerate(DAYS)}
IVR_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "*"]
DEVICE_KINDS = {
    "yealink": N_("Yealink-Telefon"),
    "snom": N_("Snom-Telefon"),
    "fanvil": N_("Fanvil-Telefon"),
    "grandstream": N_("Grandstream-Telefon (GXP/GRP)"),
    "cisco_spa": N_("Cisco SPA / Linksys"),
    "gigaset": N_("Gigaset (Maxwell, N-Serie, DECT-Basis)"),
    "yealink_dect": N_("Yealink DECT (W-Serie)"),
    "fritzbox": N_("FRITZ!Box / FRITZ!Fon"),
    "ata": N_("Analogadapter (ATA)"),
    "zoiper": N_("Zoiper (Softphone)"),
    "groundwire": N_("Groundwire (Smartphone)"),
    "phonerlite": N_("PhonerLite (Windows)"),
    "linphone": N_("Linphone (Computer, Android, iPhone)"),
    "microsip": N_("MicroSIP (Windows)"),
    "other": N_("Anderes Gerät"),
}
# Gruppen für die Auswahlliste; „other“ steht danach einzeln
DEVICE_GROUPS = [
    (N_("Tischtelefone"), ["yealink", "snom", "fanvil", "grandstream", "cisco_spa"]),
    (N_("DECT und FRITZ!Box"), ["gigaset", "yealink_dect", "fritzbox"]),
    (N_("Analogtelefon und Fax"), ["ata"]),
    (N_("Apps und Programme"), ["zoiper", "groundwire", "phonerlite", "linphone", "microsip"]),
]


# ---------------------------------------------------------------- Hilfen

def to_e164(raw: str, cc: str, area: str) -> str:
    n = re.sub(r"[^0-9+]", "", raw or "")
    if not n:
        return ""
    if n.startswith("+"):
        return n
    if n.startswith("00"):
        return "+" + n[2:]
    if n.startswith("0"):
        return f"+{cc}{n[1:]}"
    return f"+{cc}{area}{n}" if area else n


MOBILE_PREFIXES = ("15", "16", "17")


def pretty(e164: str, cc: str = "49", area: str = "") -> str:
    """Rufnummer lesbar: +49305550101 -> 030 5550101 (eigene Vorwahl bzw. Handy-Vorwahl abgetrennt)."""
    if not e164 or not e164.startswith("+" + cc):
        return e164
    rest = e164[len(cc) + 1:]
    if area and rest.startswith(area) and len(rest) > len(area) + 2:
        return f"0{area} {rest[len(area):]}"
    if cc == "49" and rest.startswith(MOBILE_PREFIXES) and len(rest) > 6:
        return f"0{rest[:3]} {rest[3:]}"
    return "0" + rest


def parse_target(value: str) -> tuple[str, int | None]:
    kind, _, tid = (value or "hangup:").partition(":")
    if kind not in TARGET_LABELS:
        raise HTTPException(400, _("Unbekanntes Ziel"))
    return kind, (int(tid) if tid.isdigit() else None)


# Gespeicherte Stände auf der Anlage (komplette Sicherungen im Datenverzeichnis)
STATE_APPLIED = "angewendet"
STATE_BEFORE_RESTORE = "vor-wiederherstellung"
KEEP_APPLIED = 10
STATE_KINDS = {STATE_APPLIED: N_("Nach „Änderungen anwenden“"), STATE_BEFORE_RESTORE: N_("Vor einer Wiederherstellung")}
STATE_NAME = re.compile(r"^([a-z-]+)-(\d{8}-\d{6})(?:-(\d+))?\.tar\.gz$")


def redirect(url: str, msg: str | None = None) -> RedirectResponse:
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
    return RedirectResponse(url, status_code=303)


def tr(labels: dict) -> dict:
    """Werte einer Tabelle mit N_()-Texten in die aktuelle Sprache übersetzen."""
    return {k: _(v) for k, v in labels.items()}


def checkbox(value: str | None) -> int:
    return 1 if value in ("on", "1", "true", "yes") else 0


# ---------------------------------------------------------------- App

def own_address() -> str:
    """IP-Adresse, unter der die Anlage im Heimnetz erreichbar ist (Schnittstelle der Standardroute).
    Es wird nichts gesendet: connect() auf UDP waehlt nur die Quelladresse aus."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            addr = s.getsockname()[0]
            return "" if addr.startswith("127.") or addr == "0.0.0.0" else addr
    except OSError:
        return ""


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or from_env()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(cfg.db_file)
    db.init(conn)
    vault = Vault(cfg.key_file)
    templates_dir = cfg.providers_dir

    app = FastAPI(title="HomePBX", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        # Browser fragen das Symbol oft ohne Verweis aus der Seite ab, auch vor der Anmeldung
        return FileResponse(HERE / "static" / "favicon-32.png", media_type="image/png",
                            headers={"Cache-Control": "public, max-age=86400"})

    @app.exception_handler(RequestValidationError)
    async def form_incomplete(request: Request, exc: RequestValidationError):
        # Fehlt in einem Formular ein Pflichtfeld, zurück zur Seite mit verständlicher Meldung
        # statt der rohen Fehlerseite (422).
        msg = _("Eingabe unvollständig: Bitte alle Pflichtfelder ausfüllen.")
        if request.method == "POST":
            # nur der Pfad der vorigen Seite wird verwendet, nie eine fremde Adresse
            back = urlsplit(request.headers.get("referer", ""))
            if back.path.startswith("/") and not back.path.startswith("//"):
                query = urlencode([(k, v) for k, v in parse_qsl(back.query) if k != "msg"])
                return redirect(back.path + ("?" + query if query else ""), msg)
        return PlainTextResponse(msg, status_code=400)
    tpl = Jinja2Templates(directory=HERE / "templates")
    i18n.install_jinja(tpl.env)
    tpl.env.filters["pretty"] = lambda e164: pretty(e164, area=db.get_settings(conn).get("area_code", ""))
    app.state.conn, app.state.cfg, app.state.vault = conn, cfg, vault

    def providers() -> dict:
        return load_templates(templates_dir)

    def ami() -> AMI:
        return AMI(cfg.ami_host, cfg.ami_port, cfg.ami_user, cfg.ami_secret())

    def all_numbers() -> list[dict]:
        return db.rows(conn, "SELECT n.*, t.name AS trunk_name FROM number n JOIN trunk t ON t.id = n.trunk_id ORDER BY n.e164")

    def target_options() -> list[dict]:
        opts = [{"group": _("Telefone"), "value": f"extension:{e['id']}", "label": f"{e['internal_number']} {e['name']}"}
                for e in db.rows(conn, "SELECT * FROM extension ORDER BY internal_number")]
        opts += [{"group": _("Gruppen"), "value": f"ring_group:{g['id']}", "label": g["name"]}
                 for g in db.rows(conn, "SELECT * FROM ring_group ORDER BY name")]
        opts += [{"group": _("Externe Ziele"), "value": f"external:{x['id']}", "label": x["name"]}
                 for x in db.rows(conn, "SELECT * FROM external_target ORDER BY name")]
        opts += [{"group": _("Mailboxen"), "value": f"voicemail:{m['id']}", "label": f"{m['number']} {m['name']}"}
                 for m in db.rows(conn, "SELECT * FROM mailbox ORDER BY number")]
        opts += [{"group": _("Sprachmenüs"), "value": f"ivr:{i['id']}", "label": i["name"]}
                 for i in db.rows(conn, "SELECT * FROM ivr ORDER BY name")]
        opts += [{"group": _("Zeitpläne"), "value": f"time_plan:{t['id']}", "label": t["name"]}
                 for t in db.rows(conn, "SELECT * FROM time_plan ORDER BY name")]
        opts += [{"group": _("Ansagen"), "value": f"announcement:{a['id']}", "label": a["name"]}
                 for a in db.rows(conn, "SELECT * FROM announcement ORDER BY name")]
        opts += [{"group": _("Fax"), "value": f"fax:{f['id']}", "label": f"{f['name']} ({f['email']})"}
                 for f in db.rows(conn, "SELECT * FROM fax_target ORDER BY name")]
        opts.append({"group": _("Sonstiges"), "value": "hangup:", "label": _("Auflegen")})
        return opts

    def target_label(kind: str, tid) -> str:
        table = TARGET_TABLE.get(kind)
        if not table:
            return _(TARGET_LABELS.get(kind, kind))
        r = db.row(conn, f"SELECT * FROM {table} WHERE id = ?", (tid,))
        if not r:
            return _("(gelöscht)")
        if kind == "extension":
            name = f"{r['internal_number']} {r['name']}"
        elif kind == "voicemail":
            name = f"{r['number']} {r['name']}"
        else:
            name = r["name"]
        return f"{_(TARGET_LABELS[kind])}: {name}"

    def route(kind: str, tid, depth: int = 0) -> str:
        """Beschreibt in einer Zeile, was mit einem Anruf passiert, z. B. „Telefon 200 (30 s) → Mailbox 800“."""
        if depth > 4:
            return "…"
        if kind == "extension":
            e = db.row(conn, "SELECT * FROM extension WHERE id = ?", (tid,))
            if not e:
                return _("(gelöscht)")
            text = _("Telefon %(num)s %(name)s (%(sec)s s)", num=e["internal_number"], name=e["name"], sec=e["ring_seconds"])
            if e["noanswer_type"] != "hangup":
                text += " → " + route(e["noanswer_type"], e["noanswer_id"], depth + 1)
            return text
        if kind == "ring_group":
            g = db.row(conn, "SELECT * FROM ring_group WHERE id = ?", (tid,))
            if not g:
                return _("(gelöscht)")
            text = _("Gruppe %(name)s (%(sec)s s)", name=g["name"], sec=g["ring_seconds"])
            if g["fallback_type"] != "hangup":
                text += " → " + route(g["fallback_type"], g["fallback_id"], depth + 1)
            return text
        if kind == "announcement":
            a = db.row(conn, "SELECT * FROM announcement WHERE id = ?", (tid,))
            if not a:
                return _("(gelöscht)")
            return _("Ansage %(name)s", name=a["name"]) + " → " + route(a["then_type"], a["then_id"], depth + 1)
        if kind == "time_plan":
            p = db.row(conn, "SELECT * FROM time_plan WHERE id = ?", (tid,))
            if not p:
                return _("(gelöscht)")
            return _("Zeitplan %(name)s: in der Zeit %(open)s, sonst %(closed)s", name=p["name"],
                     open=route(p["open_type"], p["open_id"], depth + 1),
                     closed=route(p["closed_type"], p["closed_id"], depth + 1))
        return target_label(kind, tid)

    STRATEGY = {"all": N_("alle gleichzeitig"), "sequential": N_("nacheinander")}
    MODE = {"open": N_("fest auf „in der Zeit“"), "closed": N_("fest auf „außerhalb“")}

    def _days(days: str) -> str:
        order = DAYS
        labels = day_labels()
        ds = [d for d in order if d in (days or "").split("&")]
        if len(ds) > 2 and order.index(ds[-1]) - order.index(ds[0]) == len(ds) - 1:
            return f"{labels[ds[0]]}–{labels[ds[-1]]}"
        return ", ".join(labels[d] for d in ds)

    def flow(kind: str, tid, state: dict | None = None, depth: int = 0, seen: frozenset = frozenset()) -> list[dict]:
        """Ablauf eines Anrufs als Kette von Schritten (mit Verzweigungen) für die Übersicht."""
        state = state or {}
        if (kind, tid) in seen:
            return [{"icon": "↺", "kind": _("zurück zu"), "title": target_label(kind, tid), "loop": True}]
        if depth > 5:
            return [{"icon": "…", "kind": "", "title": _("weiter …")}]
        seen = seen | {(kind, tid)}

        def nxt(k, i):
            return flow(k, i, state, depth + 1, seen) if k and k != "hangup" else []

        if kind == "extension":
            e = db.row(conn, "SELECT * FROM extension WHERE id = ?", (tid,))
            if not e:
                return [{"icon": "⚠️", "kind": _("Telefon"), "title": _("(gelöscht)"), "warn": True}]
            step = {"icon": "📞", "kind": _("Telefon"), "title": f"{e['internal_number']} {e['name']}",
                    "detail": _("klingelt %(sec)s s", sec=e["ring_seconds"]), "href": f"/telefone/{e['id']}"}
            if not e["enabled"]:
                step.update(detail=_("abgeschaltet"), warn=True)
            if e["internal_number"] in state.get("dnd", {}):
                step.update(detail=_("Nicht stören ist an"), warn=True)
            cf = state.get("cf", {}).get(e["internal_number"])
            if cf:
                step.update(detail=_("umgeleitet nach %(target)s", target=cf), warn=True)
            return [step] + nxt(e["noanswer_type"], e["noanswer_id"])
        if kind == "ring_group":
            g = db.row(conn, "SELECT * FROM ring_group WHERE id = ?", (tid,))
            if not g:
                return [{"icon": "⚠️", "kind": _("Gruppe"), "title": _("(gelöscht)"), "warn": True}]
            members = [r["internal_number"] for r in db.rows(
                conn, "SELECT e.internal_number FROM ring_group_member m JOIN extension e ON e.id = m.extension_id "
                      "WHERE m.ring_group_id = ? ORDER BY m.position, e.internal_number", (tid,))]
            return [{"icon": "👥", "kind": _("Gruppe"), "title": g["name"],
                     "detail": f"{', '.join(members) or _('keine Telefone')} · {_(STRATEGY.get(g['strategy'], ''))} · {g['ring_seconds']} s",
                     "href": f"/gruppen/{tid}"}] + nxt(g["fallback_type"], g["fallback_id"])
        if kind == "external":
            x = db.row(conn, "SELECT * FROM external_target WHERE id = ?", (tid,))
            if not x:
                return [{"icon": "⚠️", "kind": _("Weiterleitung"), "title": _("(gelöscht)"), "warn": True}]
            return [{"icon": "↗️", "kind": _("Weiterleitung"), "title": x["name"], "detail": x["number"],
                     "href": f"/externe-ziele/{tid}"}]
        if kind == "voicemail":
            m = db.row(conn, "SELECT * FROM mailbox WHERE id = ?", (tid,))
            if not m:
                return [{"icon": "⚠️", "kind": _("Mailbox"), "title": _("(gelöscht)"), "warn": True}]
            return [{"icon": "📭", "kind": _("Mailbox"), "title": f"{m['number']} {m['name']}",
                     "detail": _("Nachricht per E-Mail") if m["email"] else "", "href": f"/mailboxen/{tid}"}]
        if kind == "announcement":
            a = db.row(conn, "SELECT * FROM announcement WHERE id = ?", (tid,))
            if not a:
                return [{"icon": "⚠️", "kind": _("Ansage"), "title": _("(gelöscht)"), "warn": True}]
            return [{"icon": "🔊", "kind": _("Ansage"), "title": a["name"], "href": f"/ansagen/{tid}"}] + nxt(a["then_type"], a["then_id"])
        if kind == "ivr":
            i = db.row(conn, "SELECT * FROM ivr WHERE id = ?", (tid,))
            if not i:
                return [{"icon": "⚠️", "kind": _("Sprachmenü"), "title": _("(gelöscht)"), "warn": True}]
            branches = [{"label": o["digit"], "steps": flow(o["target_type"], o["target_id"], state, depth + 1, seen)}
                        for o in db.rows(conn, "SELECT * FROM ivr_option WHERE ivr_id = ? ORDER BY digit", (tid,))]
            branches.append({"label": _("keine Eingabe"), "steps": flow(i["timeout_type"], i["timeout_id"], state, depth + 1, seen)})
            return [{"icon": "☰", "kind": _("Sprachmenü"), "title": i["name"], "href": f"/sprachmenues/{tid}",
                     "detail": _("wartet %(n)s s auf eine Taste", n=i["timeout"]), "branches": branches}]
        if kind == "time_plan":
            t = db.row(conn, "SELECT * FROM time_plan WHERE id = ?", (tid,))
            if not t:
                return [{"icon": "⚠️", "kind": _("Zeitplan"), "title": _("(gelöscht)"), "warn": True}]
            rules = db.rows(conn, "SELECT * FROM time_rule WHERE plan_id = ? ORDER BY id", (tid,))
            detail = _(MODE[t["mode"]]) if t["mode"] in MODE else "; ".join(f"{_days(r['days'])} {r['start']}–{r['end']}" for r in rules)
            return [{"icon": "🕐", "kind": _("Zeitplan"), "title": t["name"], "detail": detail, "href": f"/zeitplaene/{tid}",
                     "warn": t["mode"] in MODE,
                     "branches": [{"label": _("in der Zeit"), "steps": flow(t["open_type"], t["open_id"], state, depth + 1, seen)},
                                  {"label": _("sonst"), "steps": flow(t["closed_type"], t["closed_id"], state, depth + 1, seen)}]}]
        if kind == "fax":
            f = db.row(conn, "SELECT * FROM fax_target WHERE id = ?", (tid,))
            if not f:
                return [{"icon": "⚠️", "kind": _("Fax"), "title": _("(gelöscht)"), "warn": True}]
            return [{"icon": "📠", "kind": _("Fax"), "title": f["name"], "detail": _("als PDF per E-Mail"), "href": f"/fax/{tid}"}]
        return [{"icon": "✖", "kind": "", "title": _("Auflegen")}]

    def number_flows(numbers: list[dict], state: dict) -> None:
        """Hängt an jede Rufnummer ihren Ablauf und die Sonderregeln für bestimmte Anrufer."""
        rules = db.rows(conn, "SELECT * FROM caller_rule ORDER BY position, id")
        for n in numbers:
            n["flow"] = flow(n["target_type"], n["target_id"], state) if n["enabled"] else []
            n["rules"] = [{"label": _("anonym") if r["match"] == "anonymous" else _("beginnt mit %(prefix)s", prefix=r["match"]),
                           "steps": flow(r["target_type"], r["target_id"], state)}
                          for r in rules if r["number_id"] in (None, n["id"])]

    def phone_server(request: Request) -> str:
        """SIP-Server fuer die Telefone: Einstellung, sonst automatisch erkannte eigene Adresse."""
        return db.get_settings(conn).get("phone_server") or own_address() or request.url.hostname

    def render(request: Request, name: str, **ctx) -> HTMLResponse:
        settings = db.get_settings(conn)
        cc, area = settings.get("country_code") or "49", settings.get("area_code", "")
        names: dict = {}

        def contact_name(num: str) -> str | None:
            """Name aus dem Telefonbuch zu einer Nummer der Anrufliste (wird je Seite einmal geladen)."""
            if "map" not in names:
                names["map"] = phonebook.name_map(conn, cc)
            return phonebook.find_name(names["map"], num, cc, area)

        def blocked_entry(num: str) -> dict | None:
            """Eintrag der Sperrliste, der bei dieser Anrufernummer greift (je Seite einmal geladen)."""
            if "blocked" not in names:
                names["blocked"] = blocklist.entries(conn)
            return blocklist.find(names["blocked"], num, cc, area) if num else None

        def is_own_number(num: str) -> bool:
            """Eine der eigenen Rufnummern (Leitungen)? Die sperrt man nicht und trägt man nicht ins Telefonbuch ein."""
            if "own" not in names:
                names["own"] = [r["e164"] for r in db.rows(conn, "SELECT e164 FROM number")]
            return any(calls_lib.same_number(num, own, cc, area) for own in names["own"])

        user = getattr(request.state, "user", None)
        if user and user.get("language") and i18n.is_available(user["language"]):
            lang_choice = user["language"]
        elif i18n.is_available(request.cookies.get(i18n.COOKIE)):
            lang_choice = request.cookies.get(i18n.COOKIE)
        else:
            lang_choice = "auto"
        query = urlencode([(k, v) for k, v in request.query_params.multi_items() if k != "msg"])
        ctx.setdefault("next_url", request.url.path + ("?" + query if query else ""))
        ctx.update(
            lang_choice=lang_choice,
            blocked_entry=blocked_entry,
            is_own_number=is_own_number,
            contact_name=contact_name,
            request=request,
            pending=settings.get("pending_changes") == "1",
            msg=request.query_params.get("msg"),
            target_label=target_label,
            route=route,
            user=getattr(request.state, "user", None),
            device_kinds={k: _(v) for k, v in DEVICE_KINDS.items()},
            device_groups=[(_(g), [(k, _(DEVICE_KINDS[k])) for k in ks]) for g, ks in DEVICE_GROUPS],
            day_labels=day_labels(),
        )
        return tpl.TemplateResponse(request, name, ctx)

    def set_language(request: Request, user: dict | None) -> None:
        """Sprache dieser Anfrage: eigene Wahl des Benutzers, Cookie, Standard der Anlage, Browser."""
        i18n.set_current(i18n.resolve(user.get("language") if user else None,
                                      request.cookies.get(i18n.COOKIE),
                                      db.get_settings(conn).get("language"),
                                      request.headers.get("accept-language")))

    auth.install(app, conn, render, cfg.setup_key_file, vault, set_language=set_language)

    @app.post("/sprache/waehlen")
    def choose_language(request: Request, lang: str = Form("auto"), next: str = Form("/")):
        """Sprache umschalten (Seitenleiste, Anmeldeseite). Angemeldete Benutzer behalten die Wahl
        auch auf anderen Geräten; der Cookie gilt für diesen Browser, auch vor der Anmeldung."""
        code = lang if i18n.is_available(lang) else ""
        user = auth.session_user(conn, request.cookies.get(auth.COOKIE))
        if user:
            conn.execute("UPDATE app_user SET language = ? WHERE id = ?", (code, user["id"]))
            conn.commit()
        target = next if next.startswith("/") and next[1:2] not in ("/", "\\") else "/"
        resp = RedirectResponse(target, status_code=303)
        if code:
            resp.set_cookie(i18n.COOKIE, code, max_age=400 * 86400, samesite="lax", path="/",
                            secure=auth._is_https(request))
        else:
            resp.delete_cookie(i18n.COOKIE, path="/")
        return resp

    def changed() -> None:
        db.mark_pending(conn, True)

    # ------------------------------------------------------------ Uebersicht
    def local_tz():
        try:
            return ZoneInfo(db.get_settings(conn).get("timezone") or "Europe/Berlin")
        except Exception:
            return None

    def fmt_epoch(epoch: float, kind: str = "datetime") -> str:
        """Unix-Zeit als Datum/Uhrzeit im Format der aktuellen Sprache (kind wie i18n.fmt_date)."""
        return i18n.fmt_date(datetime.fromtimestamp(epoch, local_tz()), kind) if epoch else ""

    RESULTS = {"ANSWERED": N_("angenommen"), "NO ANSWER": N_("nicht angenommen"), "BUSY": N_("besetzt"),
               "FAILED": N_("fehlgeschlagen"), "CONGESTION": N_("Leitung belegt")}

    TARGET_KINDS = {"m": ("mailbox", N_("Mailbox")), "g": ("ring_group", N_("Gruppe")),
                    "x": ("external_target", N_("Weiterleitung")), "a": ("announcement", N_("Ansage")),
                    "t": ("time_plan", N_("Zeitplan")), "f": ("fax_target", N_("Fax"))}

    def target_names() -> dict[str, str]:
        """Interne Zielnamen aus dem Dialplan (m1, g2 …) in lesbare Namen übersetzen."""
        names = {}
        for prefix, (table, label) in TARGET_KINDS.items():
            try:
                for r in db.rows(conn, f"SELECT * FROM {table}"):
                    extra = r.get("number") or r.get("internal_number") or ""
                    names[f"{prefix}{r['id']}"] = " ".join(x for x in (_(label), str(extra), r.get("name") or "") if x)
            except Exception:
                continue
        return names

    def read_calls(limit: int = 200) -> list[dict]:
        entries = []
        tz = local_tz()
        names = target_names()
        try:
            with open(cfg.cdr_file, newline="", encoding="utf-8", errors="replace") as fh:
                last = deque(csv.reader(fh), maxlen=limit)
        except OSError:
            return entries
        for r in reversed(last):
            if len(r) < 15:
                continue
            # cdr-csv: accountcode,src,dst,dcontext,clid,channel,dstchannel,lastapp,lastdata,start,answer,end,
            #          duration,billsec,disposition,...  Zeiten in der Systemzeit des Containers
            try:
                start = datetime.strptime(r[9], "%Y-%m-%d %H:%M:%S").astimezone().astimezone(tz)
            except ValueError:
                start = None
            entries.append({"src": r[1], "dst": names.get(r[2], _("Sprachmenü") if r[2] == "s" else r[2]), "context": r[3], "clid": r[4],
                            "start": i18n.fmt_date(start) if start else r[9],
                            "date": start.date() if start else None,
                            "billsec": r[13], "disposition": r[14], "result": _(RESULTS.get(r[14], r[14]))})
        return entries

    @app.get("/statistik", response_class=HTMLResponse)
    def statistics(request: Request, tage: int = 30):
        days = tage if tage in (7, 30, 90, 365) else 30
        tz = local_tz()
        phones = {r["sip_username"] for r in db.rows(conn, "SELECT sip_username FROM extension")}
        data = stats.summarize(stats.read_rows(cfg.cdr_file, tz), phones, days, datetime.now(tz).date())
        nums = {n["id"]: n for n in all_numbers()}
        per_number = sorted(
            ({"label": (pretty(nums[k]["e164"]) + (f" {nums[k]['label']}" if nums[k]["label"] else "")) if k in nums
              else _("unbekannt"), **v} for k, v in data["per_number"].items()),
            key=lambda x: x["label"])
        return render(request, "statistics.html", s=data, days=days, per_number=per_number,
                      fmt_minutes=stats.fmt_minutes, numbers=nums)

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request):
        regs, contacts, ami_error = {}, {}, None
        try:
            with ami() as a:
                regs = parse_registrations(a.command("pjsip show registrations"))
                contacts = parse_contacts(a.command("pjsip show contacts"))
        except (OSError, AMIError) as exc:
            ami_error = str(exc)
        tpls = providers()
        numbers = []
        for t in db.rows(conn, "SELECT * FROM trunk ORDER BY id"):
            per_number = merged_sip(tpls.get(t["provider_template"], {}), json.loads(t["overrides"] or "{}")).get("register_per_number")
            for n in db.rows(conn, "SELECT * FROM number WHERE trunk_id = ? ORDER BY e164", (t["id"],)):
                key = f"trunk{t['id']}-n{n['id']}" if per_number else f"trunk{t['id']}"
                n["enabled"] = n["enabled"] and t["enabled"]
                n["status"] = regs.get(key, N_("unbekannt")) if n["enabled"] else N_("aus")
                numbers.append(n)
        exts = db.rows(conn, "SELECT * FROM extension ORDER BY internal_number")
        for e in exts:
            e["status"] = contacts.get(e["sip_username"], N_("nicht verbunden"))
        dnd, cf, _unused = phone_states() if not ami_error else ({}, {}, None)
        number_flows(numbers, {"dnd": dnd, "cf": cf})
        vm_new = sum(1 for b in db.rows(conn, "SELECT number FROM mailbox")
                     for m in voicemail.list_messages(cfg.voicemail_dir, b["number"]) if m["folder"] == "INBOX")
        calls_all = read_calls(500)
        live_calls, _unused = active_calls() if not ami_error else ([], None)
        today = datetime.now(local_tz()).date()
        active = [n for n in numbers if n["enabled"]]
        stats = {
            "numbers_total": len(active),
            "numbers_ok": sum(1 for n in active if n["status"] == "Registered"),
            "phones_total": sum(1 for e in exts if e["enabled"]),
            "phones_ok": sum(1 for e in exts if e["enabled"] and e["status"] == "Avail"),
            "vm_new": vm_new,
            "live": len(live_calls),
            "calls_today": sum(1 for c in calls_all if c["date"] == today),
        }
        return render(request, "overview.html", numbers=numbers, extensions=exts, ami_error=ami_error,
                      stats=stats, recent=calls_all[:5], updates=update_summary())

    def run_apply():
        """Konfiguration erzeugen, schreiben, Asterisk neu laden. -> (Fehler, Ergebnis)"""
        snap = snapshot.build(conn, providers(), vault, cfg.paths())
        errors = generator.validate(snap)
        if errors:
            return errors, None
        res = generator.generate(snap)
        result = applymod.write_files(res.files, cfg.asterisk_dir, cfg.backup_dir)
        if result.changed:
            applymod.reload_asterisk(ami(), result)
            try:
                result.saved_state = backup.save_local(backup.create(conn, cfg.key_file, cfg.sounds_dir),
                                                       restore_dir, STATE_APPLIED, keep=KEEP_APPLIED).name
            except OSError as exc:
                result.messages.append(_("Der Stand konnte nicht gespeichert werden: %(error)s", error=exc))
        if result.reloaded or not result.changed:
            db.mark_pending(conn, False)
        result.messages.extend(res.warnings)
        return [], result

    @app.post("/anwenden")
    def apply_changes(request: Request):
        errors, result = run_apply()
        return render(request, "apply.html", errors=errors, result=result)

    # ------------------------------------------------------------ Sicherung
    restore_dir = cfg.data_dir / "sicherungen"

    def local_states() -> list[dict]:
        out = []
        files = restore_dir.glob("*.tar.gz") if restore_dir.is_dir() else []
        for f in files:
            m = STATE_NAME.match(f.name)
            if not m:
                continue
            when = datetime.strptime(m.group(2), "%Y%m%d-%H%M%S")
            out.append({"name": f.name, "kind": _(STATE_KINDS.get(m.group(1), m.group(1))), "when": when,
                        "time": i18n.fmt_date(when, "datetime_seconds"), "size": f.stat().st_size})
        return sorted(out, key=lambda x: (x["when"], int(STATE_NAME.match(x["name"]).group(3) or 1)), reverse=True)

    def local_state_path(name: str) -> Path:
        path = restore_dir / name
        if not backup.SAFE_NAME.match(name) or not STATE_NAME.match(name) or not path.is_file():
            raise HTTPException(404)
        return path

    @app.get("/sicherung", response_class=HTMLResponse)
    def backup_page(request: Request):
        states = local_states()
        return render(request, "backup.html", states=states, local=[s["name"] for s in states],
                      keep_applied=KEEP_APPLIED,
                      min_password=backup.MIN_PASSWORD)

    @app.post("/sicherung/stand/{name}/zurueck", response_class=HTMLResponse)
    def backup_state_restore(request: Request, name: str):
        path = local_state_path(name)
        return restore_and_apply(request, path.read_bytes(), "", from_state=True)

    @app.post("/sicherung/stand/{name}/loeschen")
    def backup_state_delete(name: str):
        path = local_state_path(name)
        path.unlink(missing_ok=True)
        return redirect("/sicherung", _("Stand gelöscht."))

    @app.post("/sicherung/herunterladen")
    async def backup_download(request: Request):
        form = await request.form()
        pw, pw2 = form.get("password") or "", form.get("password2") or ""
        problem = backup.password_problem(pw, pw2)
        if problem:
            return redirect("/sicherung", problem)
        data = backup.create(conn, cfg.key_file, cfg.sounds_dir, pw)
        stamp = datetime.now(local_tz()).strftime("%Y%m%d-%H%M")
        return encrypted_download(data, f"homepbx-sicherung-{stamp}")

    def encrypted_download(data: bytes, stem: str) -> Response:
        if not backup.is_encrypted(data):
            raise HTTPException(500, _("Sicherung ist nicht verschlüsselt"))
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{stem}-verschluesselt.hpx"',
                                 "Cache-Control": "no-store"})

    async def read_upload(file: UploadFile) -> bytes | None:
        data = await file.read(backup.MAX_SIZE + 1)
        return data if data and len(data) <= backup.MAX_SIZE else None

    @app.post("/sicherung/pruefen", response_class=HTMLResponse)
    async def backup_check(request: Request, file: UploadFile = File(...)):
        form = await request.form()
        data = await read_upload(file)
        if data is None:
            return redirect("/sicherung", _("Keine oder zu große Datei."))
        try:
            info = backup.inspect(data, form.get("password") or "")
        except backup.BackupError as exc:
            return redirect("/sicherung", _("Prüfung fehlgeschlagen: %(error)s", error=exc))
        msg = _("Sicherung ist in Ordnung: vom %(created)s, %(numbers)s Rufnummern, %(phones)s Telefone, "
                "%(mailboxes)s Mailboxen, %(ivrs)s Sprachmenüs, %(sounds)s Audiodateien. Es wurde nichts verändert.",
                created=backup_time(info["created"]), numbers=info["number"], phones=info["extension"],
                mailboxes=info["mailbox"], ivrs=info["ivr"], sounds=info["sounds"])
        if not info["encrypted"]:
            msg += " " + _("Achtung: Diese Datei ist nicht verschlüsselt. Bitte neu mit Passwort herunterladen und die alte löschen.")
        return redirect("/sicherung", msg)

    def restore_check(candidate) -> list[str]:
        """Konfiguration aus der Sicherung probeweise erzeugen, bevor sie den laufenden Stand ersetzt."""
        try:
            snap = snapshot.build(candidate, providers(), vault, cfg.paths())
            problems = generator.validate(snap)
            if not problems:
                generator.generate(snap)
            return problems
        except Exception as exc:  # noqa: BLE001 – jede Ausnahme heißt: nicht einspielen
            return [_("Interner Fehler beim Erzeugen (%(error)s).", error=f"{type(exc).__name__}: {exc}")]

    @app.post("/sicherung/wiederherstellen", response_class=HTMLResponse)
    async def backup_restore(request: Request, file: UploadFile = File(...)):
        form = await request.form()
        if form.get("confirm") != "on":
            return redirect("/sicherung", _("Bitte bestätigen, dass der aktuelle Stand ersetzt wird."))
        data = await read_upload(file)
        if data is None:
            return redirect("/sicherung", _("Keine oder zu große Datei."))
        return restore_and_apply(request, data, form.get("password") or "")

    def backup_time(created: str) -> str:
        """Zeitstempel aus einer Sicherung (2026-12-10T14:24:17+0100) im Format der aktuellen Sprache."""
        try:
            return i18n.fmt_date(datetime.strptime(created[:16], "%Y-%m-%dT%H:%M"))
        except (TypeError, ValueError):
            return (created or "")[:16].replace("T", " ")

    def restore_and_apply(request: Request, data: bytes, password: str, from_state: bool = False):
        try:
            backup.inspect(data, password)
            before = backup.save_local(backup.create(conn, cfg.key_file, cfg.sounds_dir), restore_dir,
                                       STATE_BEFORE_RESTORE)
            done: dict = {}

            def activate():
                """Konfiguration des neuen Stands schreiben und laden – alles oder nichts."""
                snap = snapshot.build(conn, providers(), vault, cfg.paths())
                problems = generator.validate(snap)
                if problems:
                    raise RuntimeError(" ".join(problems[:5]))
                gen = generator.generate(snap)
                res = applymod.write_files(gen.files, cfg.asterisk_dir, cfg.backup_dir)  # räumt bei Fehler selbst auf
                if res.changed:
                    try:
                        applymod.reload_strict(ami(), res)
                    except Exception as exc:
                        applymod.rollback_files(res, cfg.asterisk_dir)
                        try:  # Asterisk wieder auf die alten Dateien
                            applymod.reload_strict(ami(), res)
                        except Exception:  # noqa: BLE001 – dann hat Asterisk den neuen Stand nie geladen
                            pass
                        raise RuntimeError(_("Asterisk hat die neue Konfiguration nicht geladen: %(error)s", error=exc)) from exc
                    res.messages.append(_("Asterisk hat die neue Konfiguration geladen."))
                    if res.lines_changed:
                        res.messages.append(_("Die Anmeldung der Leitungen hat sich geändert. Telefone und Leitungen "
                                              "übernehmen das erst nach einem Neustart von Asterisk."))
                    elif res.restart_needed:
                        res.messages.append(_("Netzwerk-Einstellungen (Transports) haben sich geändert. "
                                              "Dafür ist ein Neustart von Asterisk nötig."))
                else:
                    res.messages.append(_("Keine Änderungen an der Konfiguration."))
                res.messages.extend(gen.warnings)
                done["result"] = res

            info = backup.restore(data, password, conn, vault, cfg.sounds_dir, check=restore_check,
                                  activate=activate)
        except backup.BackupError as exc:
            text = str(exc)
            if not getattr(exc, "old_state_active", False):
                text += " " + _("Der bisherige Stand ist unverändert.")
            return redirect("/sicherung", text)
        result = done["result"]
        db.mark_pending(conn, False)
        if result.changed:
            try:
                result.saved_state = backup.save_local(backup.create(conn, cfg.key_file, cfg.sounds_dir),
                                                       restore_dir, STATE_APPLIED, keep=KEEP_APPLIED).name
            except OSError as exc:
                result.messages.append(_("Der Stand konnte nicht gespeichert werden: %(error)s", error=exc))
        msg = _("%(what)s vom %(created)s wiederhergestellt (%(sounds)s Audiodateien). Der vorherige Stand liegt in %(file)s.",
                what=_("Stand") if from_state else _("Sicherung"), created=backup_time(info["created"]),
                sounds=info["sounds"], file=before.name)
        if not info["encrypted"]:
            msg += " " + _("Die eingespielte Datei war nicht verschlüsselt: bitte löschen und künftig mit Passwort sichern.")
        for note in reversed(info.get("notes", [])):
            result.messages.insert(0, note)
        result.messages.insert(0, msg)
        return render(request, "apply.html", errors=[], result=result)

    @app.post("/sicherung/datei")
    async def backup_local_file(request: Request):
        """Automatische Sicherung nur verschlüsselt herausgeben."""
        form = await request.form()
        name = form.get("name") or ""
        path = restore_dir / name
        if not backup.SAFE_NAME.match(name) or not name.endswith(".tar.gz") or not path.is_file():
            raise HTTPException(404)
        pw, pw2 = form.get("password") or "", form.get("password2") or ""
        problem = backup.password_problem(pw, pw2)
        if problem:
            return redirect("/sicherung", problem)
        data = path.read_bytes()
        if not backup.is_encrypted(data):
            data = backup.encrypt(data, pw)
        return encrypted_download(data, name[: -len(".tar.gz")])

    @app.post("/neustart")
    def restart():
        try:
            msg = applymod.restart_asterisk(ami())
        except (OSError, AMIError) as exc:
            msg = _("Neustart nicht möglich: %(error)s", error=exc)
        return redirect("/", msg)

    # ------------------------------------------------------------ Leitungen
    def trunk_form_problems(sip: dict, auth_username: str | None, password: str | None) -> list[str]:
        problems = validation.sip_problems(sip, N_("Leitung"))
        if auth_username and not validation.sip_user_ok(auth_username.strip()):
            problems.append(_("Der Anmeldename enthält unzulässige Zeichen."))
        p = validation.secret_problem(password or "", N_("Passwort"))
        if p:
            problems.append(p)
        return problems

    @app.get("/leitungen", response_class=HTMLResponse)
    def trunks_list(request: Request):
        regs, ami_error = {}, None
        try:
            with ami() as a:
                regs = parse_registrations(a.command("pjsip show registrations"))
        except (OSError, AMIError) as exc:
            ami_error = str(exc)
        tpls = providers()
        phones = db.rows(conn, "SELECT id, internal_number, name, outbound_number_id FROM extension ORDER BY internal_number")
        trunks = db.rows(conn, "SELECT * FROM trunk ORDER BY id")
        for t in trunks:
            tpl = tpls.get(t["provider_template"], {})
            sip = merged_sip(tpl, json.loads(t["overrides"] or "{}"))
            per_number = sip.get("register_per_number")
            t["provider_name"] = tpl.get("name", t["provider_template"])
            t["server"] = sip.get("server") or ""
            t["transport"] = (sip.get("transport") or "").upper()
            t["numbers"] = db.rows(conn, "SELECT * FROM number WHERE trunk_id = ? ORDER BY e164", (t["id"],))
            for n in t["numbers"]:
                key = f"trunk{t['id']}-n{n['id']}" if per_number else f"trunk{t['id']}"
                n["enabled"] = n["enabled"] and t["enabled"]
                n["status"] = (regs.get(key, N_("unbekannt")) if not ami_error else N_("unbekannt")) if n["enabled"] else N_("aus")
                n["target"] = flow(n["target_type"], n["target_id"])[0] if n["target_type"] else None
                n["phones"] = [e for e in phones if e["outbound_number_id"] == n["id"]]
            active = [n for n in t["numbers"] if n["enabled"]]
            t["active"] = len(active)
            t["registered"] = sum(1 for n in active if n["status"] == "Registered")
        return render(request, "trunks.html", trunks=trunks, ami_error=ami_error)

    @app.get("/leitungen/neu", response_class=HTMLResponse)
    def trunk_new(request: Request, vorlage: str = "telekom"):
        tpls = providers()
        if vorlage not in tpls:
            vorlage = next(iter(tpls), "custom")
        return render(request, "trunk_form.html", trunk=None, numbers=[], providers=tpls,
                      template_id=vorlage, template=tpls.get(vorlage, {}), overrides={})

    @app.post("/leitungen/neu")
    async def trunk_create(request: Request):
        form = await request.form()
        tid = form.get("provider_template", "custom")
        tpls = providers()
        if tid not in tpls:
            raise HTTPException(400, _("Unbekannte Vorlage"))
        name = (form.get("name") or tpls[tid].get("name", tid)).strip()
        overrides = overrides_from_form(tpls[tid], form)
        if not merged_sip(tpls[tid], overrides).get("server"):
            return redirect(f"/leitungen/neu?vorlage={tid}", _("Bitte den Server (Registrar) eintragen."))
        problems = trunk_form_problems(merged_sip(tpls[tid], overrides), form.get("auth_username"),
                                       form.get("auth_password"))
        if problems:
            return redirect(f"/leitungen/neu?vorlage={tid}", " ".join(problems))
        cur = conn.execute(
            "INSERT INTO trunk(name, provider_template, auth_username, auth_password, overrides) VALUES (?,?,?,?,?)",
            (name, tid, (form.get("auth_username") or "").strip(),
             vault.encrypt(form.get("auth_password") or ""), json.dumps(overrides)),
        )
        trunk_id = cur.lastrowid
        s = db.get_settings(conn)
        for line in (form.get("numbers") or "").splitlines():
            e164 = to_e164(line, s["country_code"], s["area_code"])
            if e164:
                conn.execute("INSERT OR IGNORE INTO number(trunk_id, e164) VALUES (?, ?)", (trunk_id, e164))
        conn.commit()
        changed()
        return redirect(f"/leitungen/{trunk_id}", _("Leitung angelegt."))

    @app.get("/leitungen/{trunk_id}", response_class=HTMLResponse)
    def trunk_edit(request: Request, trunk_id: int):
        t = db.row(conn, "SELECT * FROM trunk WHERE id = ?", (trunk_id,))
        if not t:
            raise HTTPException(404)
        tpls = providers()
        numbers = db.rows(conn, "SELECT * FROM number WHERE trunk_id = ? ORDER BY e164", (trunk_id,))
        return render(request, "trunk_form.html", trunk=t, numbers=numbers, providers=tpls,
                      template_id=t["provider_template"], template=tpls.get(t["provider_template"], {}),
                      overrides=json.loads(t["overrides"] or "{}"))

    @app.post("/leitungen/{trunk_id}")
    async def trunk_update(request: Request, trunk_id: int):
        form = await request.form()
        t = db.row(conn, "SELECT * FROM trunk WHERE id = ?", (trunk_id,))
        if not t:
            raise HTTPException(404)
        tpl = providers().get(t["provider_template"], {})
        overrides = overrides_from_form(tpl, form)
        if not merged_sip(tpl, overrides).get("server"):
            return redirect(f"/leitungen/{trunk_id}", _("Bitte den Server (Registrar) eintragen."))
        asks_user = any(f.get("key") == "auth_username" for f in tpl.get("ask", []))
        pw = form.get("auth_password") or ""
        problems = trunk_form_problems(merged_sip(tpl, overrides),
                                       form.get("auth_username") if asks_user else None, pw)
        if problems:
            return redirect(f"/leitungen/{trunk_id}", _("Nicht gespeichert.") + " " + " ".join(problems))
        conn.execute(
            "UPDATE trunk SET name = ?, enabled = ?, auth_username = ?, overrides = ?, "
            "auth_password = CASE WHEN ? = '' THEN auth_password ELSE ? END WHERE id = ?",
            ((form.get("name") or t["name"]).strip(), checkbox(form.get("enabled")),
             (form.get("auth_username") or "").strip() if asks_user else t["auth_username"],
             json.dumps(overrides),
             pw, vault.encrypt(pw), trunk_id),
        )
        conn.commit()
        changed()
        return redirect(f"/leitungen/{trunk_id}", _("Gespeichert."))

    @app.post("/leitungen/{trunk_id}/loeschen")
    def trunk_delete(trunk_id: int):
        conn.execute("DELETE FROM trunk WHERE id = ?", (trunk_id,))
        conn.commit()
        changed()
        return redirect("/leitungen", _("Leitung gelöscht."))

    @app.post("/leitungen/{trunk_id}/nummern")
    def number_add(trunk_id: int, e164: str = Form(...), label: str = Form("")):
        s = db.get_settings(conn)
        n = to_e164(e164, s["country_code"], s["area_code"])
        if not n:
            return redirect(f"/leitungen/{trunk_id}", _("Bitte eine Rufnummer eingeben."))
        try:
            conn.execute("INSERT INTO number(trunk_id, e164, label) VALUES (?,?,?)", (trunk_id, n, label.strip()))
            conn.commit()
        except Exception:
            return redirect(f"/leitungen/{trunk_id}", _("Diese Rufnummer gibt es schon."))
        changed()
        return redirect(f"/leitungen/{trunk_id}", _("Rufnummer hinzugefügt."))

    @app.post("/nummern/{number_id}")
    def number_update(number_id: int, label: str = Form(""), enabled: str | None = Form(None)):
        n = db.row(conn, "SELECT * FROM number WHERE id = ?", (number_id,))
        if not n:
            raise HTTPException(404)
        conn.execute("UPDATE number SET label = ?, enabled = ? WHERE id = ?", (label.strip(), checkbox(enabled), number_id))
        conn.commit()
        changed()
        return redirect(f"/leitungen/{n['trunk_id']}", _("Gespeichert."))

    @app.post("/nummern/{number_id}/loeschen")
    def number_delete(number_id: int):
        n = db.row(conn, "SELECT * FROM number WHERE id = ?", (number_id,))
        if not n:
            raise HTTPException(404)
        conn.execute("DELETE FROM number WHERE id = ?", (number_id,))
        conn.commit()
        changed()
        return redirect(f"/leitungen/{n['trunk_id']}", _("Rufnummer entfernt."))

    # ------------------------------------------------------------ Telefone
    def phone_states() -> tuple[dict, dict, str | None]:
        try:
            with ami() as a:
                dnd, cf = phonestate.read(a)
            return dnd, cf, None
        except (OSError, AMIError) as exc:
            return {}, {}, str(exc)

    @app.get("/telefone", response_class=HTMLResponse)
    def phones(request: Request):
        exts = db.rows(conn, "SELECT e.*, n.e164 AS out_e164, n.label AS out_label FROM extension e "
                             "LEFT JOIN number n ON n.id = e.outbound_number_id ORDER BY internal_number")
        dnd, cf, _unused = phone_states()
        contacts, ami_error = {}, None
        try:
            with ami() as a:
                contacts = parse_contacts(a.command("pjsip show contacts"))
        except (OSError, AMIError) as exc:
            ami_error = str(exc)
        for e in exts:
            e["dnd"], e["cf"] = e["internal_number"] in dnd, cf.get(e["internal_number"])
            e["status"] = contacts.get(e["sip_username"], N_("nicht verbunden")) if not ami_error else N_("unbekannt")
        return render(request, "phones.html", extensions=exts, ami_error=ami_error)

    # ------------------------------------------------------------ Sterncodes, Nicht stören, Umleitung
    @app.get("/sterncodes", response_class=HTMLResponse)
    def star_codes(request: Request):
        exts = db.rows(conn, "SELECT * FROM extension WHERE enabled = 1 ORDER BY internal_number")
        dnd, cf, err = phone_states()
        for e in exts:
            e["dnd"], e["cf"] = e["internal_number"] in dnd, cf.get(e["internal_number"])
        codes = [(_(group), [(_(code), _(what), _(hint) if hint else hint) for code, what, hint in items])
                 for group, items in phonestate.STAR_CODES]
        return render(request, "star_codes.html", codes=codes, extensions=exts, ami_error=err)

    def change_dnd(e: dict, form) -> str:
        """„Nicht stören“ eines Telefons schalten; gibt die Meldung für die Oberfläche zurück."""
        on = form.get("on") == "1"
        try:
            with ami() as a:
                phonestate.set_dnd(a, e["internal_number"], on)
        except (OSError, AMIError) as exc:
            return _("Asterisk nicht erreichbar: %(error)s", error=exc)
        if on:
            return _("Nicht stören für %(num)s an.", num=e["internal_number"])
        return _("Nicht stören für %(num)s aus.", num=e["internal_number"])

    def change_forward(e: dict, form) -> str:
        """Umleitung eines Telefons setzen oder löschen – mit denselben Sperren wie der Sterncode *21."""
        target = None
        if form.get("off") != "1":
            internal = {r["internal_number"] for r in db.rows(conn, "SELECT internal_number FROM extension WHERE enabled = 1")}
            try:
                target = phonestate.check_target(form.get("target") or "", e, internal)
            except phonestate.StateError as exc:
                return str(exc)
        try:
            with ami() as a:
                phonestate.set_forward(a, e["internal_number"], target)
        except (OSError, AMIError) as exc:
            return _("Asterisk nicht erreichbar: %(error)s", error=exc)
        if target:
            return _("Umleitung für %(num)s nach %(target)s an.", num=e["internal_number"], target=target)
        return _("Umleitung für %(num)s aus.", num=e["internal_number"])

    @app.post("/sterncodes/{ext_id}/nicht-stoeren")
    async def star_dnd(request: Request, ext_id: int):
        e = db.row(conn, "SELECT * FROM extension WHERE id = ?", (ext_id,))
        if not e:
            raise HTTPException(404)
        return redirect("/sterncodes", change_dnd(e, await request.form()))

    @app.post("/sterncodes/{ext_id}/umleitung")
    async def star_forward(request: Request, ext_id: int):
        e = db.row(conn, "SELECT * FROM extension WHERE id = ?", (ext_id,))
        if not e:
            raise HTTPException(404)
        return redirect("/sterncodes", change_forward(e, await request.form()))

    # ------------------------------------------------------------ Mein Telefon (Rolle „Benutzer“)
    def my_phone(request: Request) -> dict | None:
        """Das Telefon des angemeldeten Benutzers – nur über seinen eigenen Zugang, nie über eine Nummer aus der Anfrage."""
        ext_id = request.state.user.get("extension_id")
        return db.row(conn, "SELECT * FROM extension WHERE id = ?", (ext_id,)) if ext_id else None

    def my_mailbox(e: dict | None) -> dict | None:
        if not e or not e.get("mailbox_id"):
            return None
        return db.row(conn, "SELECT * FROM mailbox WHERE id = ?", (e["mailbox_id"],))

    @app.get("/mein-telefon", response_class=HTMLResponse)
    def my_phone_page(request: Request):
        e = my_phone(request)
        if not e:
            return render(request, "my_phone.html", ext=None)
        dnd, cf, err = phone_states()
        box = my_mailbox(e)
        msgs = voicemail.list_messages(cfg.voicemail_dir, box["number"], local_tz()) if box else []
        tz = local_tz()
        phones = {r["sip_username"] for r in db.rows(conn, "SELECT sip_username FROM extension")}
        since = datetime.fromtimestamp(request.state.user.get("extension_since") or 0, tz)
        calls = stats.phone_calls(stats.read_rows(cfg.cdr_file, tz), e["sip_username"], phones, 50, since=since)
        return render(request, "my_phone.html", ext=e, dnd=e["internal_number"] in dnd,
                      cf=cf.get(e["internal_number"]), ami_error=err, box=box, messages=msgs, calls=calls,
                      out_number=db.row(conn, "SELECT * FROM number WHERE id = ?", (e["outbound_number_id"],))
                      if e["outbound_number_id"] else None)

    @app.post("/mein-telefon/nicht-stoeren")
    async def my_dnd(request: Request):
        e = my_phone(request)
        if not e:
            return redirect("/mein-telefon", _("Dir ist kein Telefon zugeordnet."))
        return redirect("/mein-telefon", change_dnd(e, await request.form()))

    @app.post("/mein-telefon/umleitung")
    async def my_forward(request: Request):
        e = my_phone(request)
        if not e:
            return redirect("/mein-telefon", _("Dir ist kein Telefon zugeordnet."))
        return redirect("/mein-telefon", change_forward(e, await request.form()))

    @app.get("/mein-telefon/nachricht/{folder}/{name}")
    def my_message_audio(request: Request, folder: str, name: str):
        box = my_mailbox(my_phone(request))
        path = voicemail.audio_file(cfg.voicemail_dir, box["number"], folder, name) if box else None
        if not path:
            raise HTTPException(404)
        return FileResponse(path, media_type="audio/wav")

    @app.post("/mein-telefon/nachricht/{folder}/{name}/loeschen")
    def my_message_delete(request: Request, folder: str, name: str):
        box = my_mailbox(my_phone(request))
        if not box:
            raise HTTPException(404)
        return redirect("/mein-telefon", delete_message(box, folder, name))

    @app.get("/telefone/neu", response_class=HTMLResponse)
    def phone_new(request: Request):
        used = {r["internal_number"] for r in db.rows(conn, "SELECT internal_number FROM extension")}
        suggestion = next(str(i) for i in range(100, 1000) if str(i) not in used)
        return render(request, "phone_form.html", ext=None, numbers=all_numbers(), suggestion=suggestion,
                      password=None, server=phone_server(request), targets=target_options(),
                      mailboxes=db.rows(conn, "SELECT * FROM mailbox ORDER BY number"))

    def _new_mailbox_for(internal: str, name: str) -> int:
        """Legt eine Mailbox für ein Telefon an (Nummer = interne Nummer, sonst nächste freie 8xx)."""
        used = {r["number"] for r in db.rows(conn, "SELECT number FROM mailbox")}
        number = internal if internal and internal not in used else \
            next(str(i) for i in range(800, 10000) if str(i) not in used)
        return conn.execute("INSERT INTO mailbox(number, name, pin) VALUES (?,?,?)",
                            (number, name, vault.encrypt(generate_pin()))).lastrowid

    def _phone_values(form, internal: str = "") -> dict:
        out_id = form.get("outbound_number_id") or ""
        name = (form.get("name") or "").strip() or _("Telefon")
        mb = form.get("mailbox_id") or ""
        mailbox_id = int(mb) if mb.isdigit() else None
        if mb == "new":
            mailbox_id = _new_mailbox_for(internal, name)
        mode = form.get("noanswer_mode")
        if mode == "mailbox":
            if not mailbox_id:
                mailbox_id = _new_mailbox_for(internal, name)
            na_kind, na_id = "voicemail", mailbox_id
        elif mode == "hangup":
            na_kind, na_id = "hangup", None
        else:  # "other" oder ältere Formulare ohne Auswahl
            na_kind, na_id = parse_target(form.get("noanswer") or "hangup:")
        return {
            "noanswer_type": na_kind,
            "noanswer_id": na_id,
            "mailbox_id": mailbox_id,
            "name": (form.get("name") or "").strip() or _("Telefon"),
            "device_kind": form.get("device_kind") if form.get("device_kind") in DEVICE_KINDS else "other",
            "outbound_number_id": int(out_id) if out_id.isdigit() else None,
            "allow_international": checkbox(form.get("allow_international")),
            "allow_premium": checkbox(form.get("allow_premium")),
            "max_contacts": max(1, min(5, int(form.get("max_contacts") or 1))),
            "ring_seconds": max(5, min(120, int(form.get("ring_seconds") or 30))),
            "enabled": checkbox(form.get("enabled", "on")),
        }

    @app.post("/telefone/neu")
    async def phone_create(request: Request):
        form = await request.form()
        num = re.sub(r"\D", "", form.get("internal_number") or "")
        if not (2 <= len(num) <= 5):
            return redirect("/telefone/neu", _("Interne Nummer: 2 bis 5 Ziffern."))
        if db.row(conn, "SELECT 1 FROM extension WHERE internal_number = ?", (num,)) or \
           db.row(conn, "SELECT 1 FROM ring_group WHERE internal_number = ?", (num,)):
            return redirect("/telefone/neu", _("Die interne Nummer %(num)s ist schon vergeben.", num=num))
        v = _phone_values(form, num)
        cur = conn.execute(
            "INSERT INTO extension(internal_number, name, device_kind, sip_username, sip_password, outbound_number_id, "
            "allow_international, allow_premium, max_contacts, ring_seconds, enabled, noanswer_type, noanswer_id, "
            "mailbox_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (num, v["name"], v["device_kind"], num, vault.encrypt(generate_password()), v["outbound_number_id"],
             v["allow_international"], v["allow_premium"], v["max_contacts"], v["ring_seconds"], v["enabled"],
             v["noanswer_type"], v["noanswer_id"], v["mailbox_id"]),
        )
        conn.commit()
        changed()
        return redirect(f"/telefone/{cur.lastrowid}", _("Telefon angelegt. Zugangsdaten siehe unten."))

    @app.get("/telefone/{ext_id}", response_class=HTMLResponse)
    def phone_edit(request: Request, ext_id: int):
        e = db.row(conn, "SELECT * FROM extension WHERE id = ?", (ext_id,))
        if not e:
            raise HTTPException(404)
        return render(request, "phone_form.html", ext=e, numbers=all_numbers(), suggestion=None,
                      password=vault.decrypt(e["sip_password"]), server=phone_server(request),
                      port=db.get_settings(conn).get("sip_port") or "5060",
                      targets=target_options(), mailboxes=db.rows(conn, "SELECT * FROM mailbox ORDER BY number"))

    @app.post("/telefone/{ext_id}")
    async def phone_update(request: Request, ext_id: int):
        form = await request.form()
        e = db.row(conn, "SELECT * FROM extension WHERE id = ?", (ext_id,))
        if not e:
            raise HTTPException(404)
        v = _phone_values(form, e["internal_number"])
        conn.execute(
            "UPDATE extension SET name=?, device_kind=?, outbound_number_id=?, allow_international=?, allow_premium=?, "
            "max_contacts=?, ring_seconds=?, enabled=?, noanswer_type=?, noanswer_id=?, mailbox_id=? WHERE id=?",
            (v["name"], v["device_kind"], v["outbound_number_id"], v["allow_international"], v["allow_premium"],
             v["max_contacts"], v["ring_seconds"], v["enabled"], v["noanswer_type"], v["noanswer_id"],
             v["mailbox_id"], ext_id),
        )
        conn.commit()
        changed()
        return redirect(f"/telefone/{ext_id}", _("Gespeichert."))

    @app.post("/telefone/{ext_id}/passwort")
    def phone_new_password(ext_id: int):
        conn.execute("UPDATE extension SET sip_password = ? WHERE id = ?", (vault.encrypt(generate_password()), ext_id))
        conn.commit()
        changed()
        return redirect(f"/telefone/{ext_id}", _("Neues Passwort erzeugt. Bitte im Telefon eintragen und Änderungen anwenden."))

    @app.post("/telefone/{ext_id}/loeschen")
    def phone_delete(ext_id: int):
        conn.execute("DELETE FROM extension WHERE id = ?", (ext_id,))
        conn.commit()
        changed()
        return redirect("/telefone", _("Telefon gelöscht."))

    # ------------------------------------------------------------ Gruppen
    @app.get("/gruppen", response_class=HTMLResponse)
    def groups(request: Request):
        gs = db.rows(conn, "SELECT * FROM ring_group ORDER BY name")
        for g in gs:
            g["members"] = db.rows(conn, "SELECT e.* FROM ring_group_member m JOIN extension e ON e.id = m.extension_id "
                                         "WHERE m.ring_group_id = ? ORDER BY m.position", (g["id"],))
        return render(request, "groups.html", groups=gs)

    def _group_form(request: Request, g: dict | None):
        members = set()
        if g:
            members = {r["extension_id"] for r in db.rows(conn, "SELECT extension_id FROM ring_group_member WHERE ring_group_id = ?", (g["id"],))}
        return render(request, "group_form.html", group=g, members=members,
                      extensions=db.rows(conn, "SELECT * FROM extension ORDER BY internal_number"),
                      targets=target_options())

    @app.get("/gruppen/neu", response_class=HTMLResponse)
    def group_new(request: Request):
        return _group_form(request, None)

    @app.get("/gruppen/{group_id}", response_class=HTMLResponse)
    def group_edit(request: Request, group_id: int):
        g = db.row(conn, "SELECT * FROM ring_group WHERE id = ?", (group_id,))
        if not g:
            raise HTTPException(404)
        return _group_form(request, g)

    async def _save_group(request: Request, group_id: int | None):
        form = await request.form()
        kind, tid = parse_target(form.get("fallback") or "hangup:")
        internal = re.sub(r"\D", "", form.get("internal_number") or "") or None
        values = ((form.get("name") or _("Gruppe")).strip(), internal,
                  "sequential" if form.get("strategy") == "sequential" else "all",
                  max(5, min(120, int(form.get("ring_seconds") or 30))), kind, tid)
        try:
            if group_id is None:
                group_id = conn.execute(
                    "INSERT INTO ring_group(name, internal_number, strategy, ring_seconds, fallback_type, fallback_id) "
                    "VALUES (?,?,?,?,?,?)", values).lastrowid
            else:
                conn.execute("UPDATE ring_group SET name=?, internal_number=?, strategy=?, ring_seconds=?, "
                             "fallback_type=?, fallback_id=? WHERE id=?", values + (group_id,))
        except Exception:
            conn.rollback()
            return redirect("/gruppen", _("Die interne Nummer ist schon vergeben."))
        conn.execute("DELETE FROM ring_group_member WHERE ring_group_id = ?", (group_id,))
        for pos, ext_id in enumerate(form.getlist("members")):
            conn.execute("INSERT INTO ring_group_member(ring_group_id, extension_id, position) VALUES (?,?,?)",
                         (group_id, int(ext_id), pos))
        conn.commit()
        changed()
        return redirect(f"/gruppen/{group_id}", _("Gespeichert."))

    @app.post("/gruppen/neu")
    async def group_create(request: Request):
        return await _save_group(request, None)

    @app.post("/gruppen/{group_id}")
    async def group_update(request: Request, group_id: int):
        return await _save_group(request, group_id)

    @app.post("/gruppen/{group_id}/loeschen")
    def group_delete(group_id: int):
        conn.execute("DELETE FROM ring_group WHERE id = ?", (group_id,))
        conn.commit()
        changed()
        return redirect("/gruppen", _("Gruppe gelöscht."))

    # ------------------------------------------------------------ Externe Ziele
    @app.get("/externe-ziele", response_class=HTMLResponse)
    def externals(request: Request):
        xs = db.rows(conn, "SELECT x.*, n.e164 AS via_e164, n.label AS via_label FROM external_target x LEFT JOIN number n ON n.id = x.via_number_id ORDER BY x.name")
        return render(request, "externals.html", externals=xs, numbers=all_numbers())

    @app.get("/externe-ziele/neu", response_class=HTMLResponse)
    def external_new(request: Request):
        return render(request, "external_form.html", x=None, numbers=all_numbers())

    @app.get("/externe-ziele/{xid}", response_class=HTMLResponse)
    def external_edit(request: Request, xid: int):
        x = db.row(conn, "SELECT * FROM external_target WHERE id = ?", (xid,))
        if not x:
            raise HTTPException(404)
        return render(request, "external_form.html", x=x, numbers=all_numbers())

    @app.post("/externe-ziele")
    def external_create(name: str = Form(...), number: str = Form(...), via_number_id: str = Form("")):
        conn.execute("INSERT INTO external_target(name, number, via_number_id) VALUES (?,?,?)",
                     (name.strip(), number.strip(), int(via_number_id) if via_number_id.isdigit() else None))
        conn.commit()
        changed()
        return redirect("/externe-ziele", _("Externes Ziel angelegt. Jetzt kannst du es als Ziel auswählen."))

    @app.post("/externe-ziele/{xid}")
    def external_update(xid: int, name: str = Form(...), number: str = Form(...), via_number_id: str = Form("")):
        conn.execute("UPDATE external_target SET name=?, number=?, via_number_id=? WHERE id=?",
                     (name.strip(), number.strip(), int(via_number_id) if via_number_id.isdigit() else None, xid))
        conn.commit()
        changed()
        return redirect("/externe-ziele", _("Gespeichert."))

    @app.post("/externe-ziele/{xid}/loeschen")
    def external_delete(xid: int):
        conn.execute("DELETE FROM external_target WHERE id = ?", (xid,))
        conn.commit()
        changed()
        return redirect("/externe-ziele", _("Externes Ziel gelöscht."))

    # ------------------------------------------------------------ Eingehend
    @app.get("/eingehend", response_class=HTMLResponse)
    def incoming(request: Request):
        rules = db.rows(conn, "SELECT r.*, n.e164 FROM caller_rule r LEFT JOIN number n ON n.id = r.number_id ORDER BY r.position, r.id")
        return render(request, "incoming.html", numbers=all_numbers(), rules=rules, targets=target_options())

    @app.post("/eingehend/{number_id}")
    def incoming_set(number_id: int, target: str = Form(...)):
        kind, tid = parse_target(target)
        conn.execute("UPDATE number SET target_type = ?, target_id = ? WHERE id = ?", (kind, tid, number_id))
        conn.commit()
        changed()
        return redirect("/eingehend", _("Gespeichert."))

    @app.post("/regeln")
    def rule_create(match: str = Form(...), prefix: str = Form(""), number_id: str = Form(""), target: str = Form(...)):
        kind, tid = parse_target(target)
        m = "anonymous" if match == "anonymous" else re.sub(r"[^0-9+]", "", prefix)
        if not m:
            return redirect("/eingehend", _("Bitte eine Vorwahl oder Nummer für die Regel angeben."))
        pos = (db.row(conn, "SELECT COALESCE(MAX(position), 0) + 1 AS p FROM caller_rule") or {"p": 1})["p"]
        conn.execute("INSERT INTO caller_rule(match, number_id, target_type, target_id, position) VALUES (?,?,?,?,?)",
                     (m, int(number_id) if number_id.isdigit() else None, kind, tid, pos))
        conn.commit()
        changed()
        return redirect("/eingehend", _("Regel angelegt."))

    @app.post("/regeln/{rule_id}/loeschen")
    def rule_delete(rule_id: int):
        conn.execute("DELETE FROM caller_rule WHERE id = ?", (rule_id,))
        conn.commit()
        changed()
        return redirect("/eingehend", _("Regel gelöscht."))

    # ------------------------------------------------------------ Ausgehend
    @app.get("/ausgehend", response_class=HTMLResponse)
    def outgoing(request: Request):
        exts = db.rows(conn, "SELECT e.*, n.e164 AS out_e164, n.label AS out_label FROM extension e "
                            "LEFT JOIN number n ON n.id = e.outbound_number_id ORDER BY internal_number")
        return render(request, "outgoing.html", extensions=exts, numbers=all_numbers(), settings=db.get_settings(conn))

    @app.post("/ausgehend/notruf")
    def emergency(number_id: str = Form("")):
        db.set_setting(conn, "emergency_number_id", number_id if number_id.isdigit() else "")
        changed()
        return redirect("/ausgehend", _("Gespeichert."))

    # ------------------------------------------------------------ Telefonbuch
    def cc_area() -> tuple[str, str]:
        st = db.get_settings(conn)
        return st.get("country_code") or "49", st.get("area_code", "")

    def phonebook_changed() -> str:
        """phonebook.conf neu schreiben und den Dialplan neu laden – Namen gelten sofort.

        Nur der Dialplan wird neu geladen (wie beim Anwenden von extensions.conf): Leitungen und
        Telefone bleiben unberührt, offene Änderungen anderer Seiten bleiben offen.
        Gibt einen Zusatz für die Meldung zurück (leer, wenn alles geklappt hat).
        """
        text = phonebook.generate_conf(phonebook.contacts(conn), cc_area()[0])
        return dialplan_file_changed("phonebook.conf", text, "phonebook")

    def dialplan_file_changed(filename: str, text: str, kind: str) -> str:
        """Eine eigene Dialplan-Datei (Telefonbuch, Sperrliste) schreiben und nur den Dialplan neu laden."""
        path = cfg.asterisk_dir / filename
        try:
            if path.exists() and path.read_text() == text:
                return ""
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{filename}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except OSError:
            changed()
            if kind == "phonebook":
                return " " + _("Die Namensanzeige gilt nach „Änderungen anwenden“.")
            return " " + _("Die Sperre gilt nach „Änderungen anwenden“.")
        try:
            with ami() as a:
                a.command("dialplan reload")
        except (OSError, AMIError):
            changed()
            if kind == "phonebook":
                return " " + _("Asterisk ist gerade nicht erreichbar, die Namensanzeige gilt nach „Änderungen anwenden“.")
            return " " + _("Asterisk ist gerade nicht erreichbar, die Sperre gilt nach „Änderungen anwenden“.")
        return ""

    def phonebook_token() -> str:
        token = db.get_settings(conn).get("phonebook_token", "")
        if not token:
            token = secrets.token_urlsafe(24)
            db.set_setting(conn, "phonebook_token", token)
        return token

    def phonebook_base(request: Request) -> str:
        """Adresse, unter der die Telefone das Telefonbuch abrufen."""
        active, url, _ = netaccess.access_state(db.get_settings(conn), cfg.require_https, cfg.public_url)
        if active and url:
            return url
        return str(request.base_url).rstrip("/")

    def contact_form_numbers(form) -> list[tuple[str, str]]:
        kinds, values = form.getlist("kind"), form.getlist("number")
        return list(zip(kinds, values))

    @app.get("/telefonbuch", response_class=HTMLResponse)
    def phonebook_page(request: Request, q: str = ""):
        token = phonebook_token()
        base = phonebook_base(request)
        total = (db.row(conn, "SELECT COUNT(*) AS n FROM contact") or {"n": 0})["n"]
        return render(request, "phonebook.html", contacts=phonebook.contacts(conn, q), q=q, total=total,
                      kinds=tr(phonebook.KINDS), yealink_url=f"{base}/telefonbuch/abruf/{token}/yealink.xml",
                      dialable=lambda e: phonebook.dialable(e, cc_area()[0]))

    @app.get("/telefonbuch/neu", response_class=HTMLResponse)
    def contact_new(request: Request, nummer: str = ""):
        cc, area = cc_area()
        e164 = phonebook.to_e164(nummer, cc, area)
        nums = [{"kind": phonebook.guess_kind(e164, cc), "e164": e164}] if e164 else []
        return render(request, "contact_form.html", c=None, numbers=nums, kinds=tr(phonebook.KINDS))

    @app.post("/telefonbuch/neu")
    async def contact_create(request: Request):
        form = await request.form()
        cc, area = cc_area()
        try:
            phonebook.save(conn, None, form.get("name", ""), form.get("company", ""), contact_form_numbers(form), cc, area)
        except ValueError as exc:
            conn.rollback()
            nums = [{"kind": k, "e164": v} for k, v in contact_form_numbers(form) if v.strip()]
            return render(request, "contact_form.html", c={"id": None, "name": form.get("name", ""),
                          "company": form.get("company", "")}, numbers=nums, kinds=tr(phonebook.KINDS), error=str(exc))
        conn.commit()
        return redirect("/telefonbuch", _("Kontakt angelegt.") + phonebook_changed())

    @app.get("/telefonbuch/export.csv")
    def phonebook_csv():
        return Response("﻿" + phonebook.to_csv(phonebook.contacts(conn)), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="telefonbuch.csv"', "Cache-Control": "no-store"})

    @app.get("/telefonbuch/export.vcf")
    def phonebook_vcf():
        return Response(phonebook.vcards(phonebook.contacts(conn)), media_type="text/vcard; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="telefonbuch.vcf"', "Cache-Control": "no-store"})

    @app.post("/telefonbuch/import")
    async def phonebook_import(file: UploadFile = File(...)):
        data = await file.read(phonebook.MAX_IMPORT + 1)
        if not data:
            return redirect("/telefonbuch", _("Bitte eine Datei auswählen."))
        if len(data) > phonebook.MAX_IMPORT:
            return redirect("/telefonbuch", _("Die Datei ist zu groß (höchstens 5 MB)."))
        try:
            entries = phonebook.parse_upload(data, file.filename or "")
        except phonebook.ImportFehler as exc:
            return redirect("/telefonbuch", str(exc))
        if not entries:
            return redirect("/telefonbuch", _("In der Datei wurden keine Kontakte mit Rufnummer gefunden."))
        cc, area = cc_area()
        added, skipped = phonebook.import_entries(conn, entries, cc, area)
        conn.commit()
        msg = i18n.ngettext("%(num)s Kontakt übernommen.", "%(num)s Kontakte übernommen.", added)
        if skipped:
            msg += " " + _("%(n)s übersprungen (schon vorhanden oder ohne gültige Nummer).", n=skipped)
        return redirect("/telefonbuch", msg + (phonebook_changed() if added else ""))

    @app.post("/telefonbuch/abruf-adresse")
    def phonebook_new_token():
        db.set_setting(conn, "phonebook_token", secrets.token_urlsafe(24))
        return redirect("/telefonbuch", _("Neue Abruf-Adresse erzeugt. Die alte gilt nicht mehr – bitte in den Telefonen eintragen."))

    @app.get("/telefonbuch/abruf/{token}/yealink.xml")
    def phonebook_yealink(token: str):
        """Abruf durch die Telefone ohne Anmeldung; der geheime Teil der Adresse ersetzt das Passwort."""
        expected = db.get_settings(conn).get("phonebook_token", "")
        if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            raise HTTPException(404)
        return Response(phonebook.yealink_xml(phonebook.contacts(conn), cc_area()[0]),
                        media_type="application/xml; charset=utf-8", headers={"Cache-Control": "no-store"})

    @app.get("/telefonbuch/{contact_id}", response_class=HTMLResponse)
    def contact_edit(request: Request, contact_id: int):
        c = db.row(conn, "SELECT * FROM contact WHERE id = ?", (contact_id,))
        if not c:
            raise HTTPException(404)
        nums = db.rows(conn, "SELECT * FROM contact_number WHERE contact_id = ? ORDER BY position, id", (contact_id,))
        return render(request, "contact_form.html", c=c, numbers=nums, kinds=tr(phonebook.KINDS))

    @app.post("/telefonbuch/{contact_id}")
    async def contact_update(request: Request, contact_id: int):
        if not db.row(conn, "SELECT id FROM contact WHERE id = ?", (contact_id,)):
            raise HTTPException(404)
        form = await request.form()
        cc, area = cc_area()
        try:
            phonebook.save(conn, contact_id, form.get("name", ""), form.get("company", ""), contact_form_numbers(form), cc, area)
        except ValueError as exc:
            conn.rollback()
            nums = [{"kind": k, "e164": v} for k, v in contact_form_numbers(form) if v.strip()]
            return render(request, "contact_form.html", c={"id": contact_id, "name": form.get("name", ""),
                          "company": form.get("company", "")}, numbers=nums, kinds=tr(phonebook.KINDS), error=str(exc))
        conn.commit()
        return redirect("/telefonbuch", _("Gespeichert.") + phonebook_changed())

    @app.post("/telefonbuch/{contact_id}/loeschen")
    def contact_delete(contact_id: int):
        conn.execute("DELETE FROM contact WHERE id = ?", (contact_id,))
        conn.commit()
        return redirect("/telefonbuch", _("Kontakt gelöscht.") + phonebook_changed())

    # ------------------------------------------------------------ Sperrliste
    def blocklist_changed() -> str:
        """blocklist.conf neu schreiben und den Dialplan neu laden – die Sperre wirkt sofort."""
        st = db.get_settings(conn)
        mailbox_id = st.get("block_mailbox_id", "")
        mailbox_id = int(mailbox_id) if mailbox_id.isdigit() and db.row(
            conn, "SELECT id FROM mailbox WHERE id = ?", (int(mailbox_id),)) else None
        audio_path = None
        aid = st.get("block_audio_id", "")
        a = db.row(conn, "SELECT * FROM audio WHERE id = ?", (int(aid),)) if aid.isdigit() else None
        if a and a["filename"]:
            audio_path = str(cfg.sounds_dir / a["filename"])
        text = blocklist.generate_conf(blocklist.entries(conn), cc_area()[0], mailbox_id, audio_path)
        return dialplan_file_changed("blocklist.conf", text, "blocklist")

    def blocklist_hits() -> dict[int, dict] | None:
        """Trefferzähler aus der AstDB (None, wenn Asterisk nicht erreichbar ist)."""
        try:
            with ami() as a:
                return blocklist.parse_hits(a.command(f"database show {blocklist.DB_FAMILY}"))
        except (OSError, AMIError):
            return None

    def blocklist_back(value: str) -> str:
        return value if value in ("/anrufe", "/") else "/sperrliste"

    @app.get("/sperrliste", response_class=HTMLResponse)
    def blocklist_page(request: Request):
        entries = blocklist.entries(conn)
        hits = blocklist_hits()
        for e in entries:
            h = (hits or {}).get(e["id"], {})
            e["hits"] = h.get("hits", 0) if hits is not None else None
            e["last"] = fmt_epoch(h.get("last", 0)) if h.get("last") else ""
        st = db.get_settings(conn)
        return render(request, "blocklist.html", entries=entries, actions=tr(blocklist.ACTIONS),
                      hints=tr(blocklist.ACTION_HINTS), kinds=tr(blocklist.KINDS),
                      label=lambda e: blocklist.label(e, tpl.env.filters["pretty"], cc_area()[0]),
                      mailboxes=db.rows(conn, "SELECT * FROM mailbox ORDER BY number"),
                      files=audio_rows(), block_mailbox_id=st.get("block_mailbox_id", ""),
                      block_audio_id=st.get("block_audio_id", ""), hits_ok=hits is not None,
                      anonymous=next((e for e in entries if e["kind"] == "anonymous"), None))

    @app.get("/sperrliste/neu", response_class=HTMLResponse)
    def blocked_new(request: Request, nummer: str = "", art: str = "number"):
        kind = art if art in blocklist.KINDS else "number"
        return render(request, "blocked_form.html", e={"kind": kind, "value": nummer, "action": blocklist.DEFAULT_ACTION,
                                                       "note": ""}, **blocked_form_ctx())

    def blocked_form_ctx() -> dict:
        st = db.get_settings(conn)
        return {"kinds": tr(blocklist.KINDS), "actions": tr(blocklist.ACTIONS), "hints": tr(blocklist.ACTION_HINTS),
                "mailbox_set": st.get("block_mailbox_id", "").isdigit()}

    def blocked_save(request: Request, entry_id: int | None, form) -> Response:
        cc, area = cc_area()
        kind, raw = form.get("kind", ""), form.get("value", "")
        try:
            blocklist.save(conn, entry_id, kind, raw, form.get("action", ""), form.get("note", ""), cc, area)
        except ValueError as exc:
            conn.rollback()
            return render(request, "blocked_form.html", error=str(exc),
                          e={"id": entry_id, "kind": kind, "value": raw, "action": form.get("action", ""),
                             "note": form.get("note", "")}, **blocked_form_ctx())
        conn.commit()
        return redirect("/sperrliste", (_("Gespeichert.") if entry_id else _("Gesperrt.")) + blocklist_changed())

    @app.post("/sperrliste/neu")
    async def blocked_create(request: Request):
        return blocked_save(request, None, await request.form())

    @app.post("/sperrliste/schnell")
    def blocked_quick(nummer: str = Form(""), zurueck: str = Form("")):
        """„Sperren“ aus der Anrufliste: ein Klick, Aktion „Kein Anschluss“, später änderbar."""
        cc, area = cc_area()
        back = blocklist_back(zurueck)
        try:
            blocklist.save(conn, None, "number", nummer, blocklist.DEFAULT_ACTION, _("aus der Anrufliste"), cc, area)
        except ValueError as exc:
            conn.rollback()
            return redirect(back, str(exc))
        conn.commit()
        shown = tpl.env.filters["pretty"](blocklist.normalize("number", nummer, cc, area))
        return redirect(back, _("%(num)s ist gesperrt (Anrufer hört „Kein Anschluss“, ändern unter Sperrliste).", num=shown)
                        + blocklist_changed())

    @app.post("/sperrliste/einstellungen")
    def blocked_settings(block_mailbox_id: str = Form(""), block_audio_id: str = Form("")):
        mid = block_mailbox_id if block_mailbox_id.isdigit() and db.row(
            conn, "SELECT id FROM mailbox WHERE id = ?", (int(block_mailbox_id),)) else ""
        aid = block_audio_id if block_audio_id.isdigit() and db.row(
            conn, "SELECT id FROM audio WHERE id = ?", (int(block_audio_id),)) else ""
        db.set_setting(conn, "block_mailbox_id", mid)
        db.set_setting(conn, "block_audio_id", aid)
        return redirect("/sperrliste", _("Gespeichert.") + blocklist_changed())

    @app.get("/sperrliste/{entry_id}", response_class=HTMLResponse)
    def blocked_edit(request: Request, entry_id: int):
        e = db.row(conn, "SELECT * FROM blocked WHERE id = ?", (entry_id,))
        if not e:
            raise HTTPException(404)
        if e["kind"] == "number":
            e["value"] = tpl.env.filters["pretty"](e["value"])
        elif e["kind"] == "prefix":
            e["value"] = phonebook.dialable(e["value"], cc_area()[0])
        return render(request, "blocked_form.html", e=e, **blocked_form_ctx())

    @app.post("/sperrliste/{entry_id}")
    async def blocked_update(request: Request, entry_id: int):
        if not db.row(conn, "SELECT id FROM blocked WHERE id = ?", (entry_id,)):
            raise HTTPException(404)
        return blocked_save(request, entry_id, await request.form())

    @app.post("/sperrliste/{entry_id}/loeschen")
    def blocked_delete(entry_id: int):
        conn.execute("DELETE FROM blocked WHERE id = ?", (entry_id,))
        conn.commit()
        msg = _("Sperre aufgehoben.") + blocklist_changed()
        try:
            with ami() as a:
                for key in (f"hits-{entry_id}", f"last-{entry_id}"):
                    a.command(f"database del {blocklist.DB_FAMILY} {key}")
        except (OSError, AMIError):
            pass
        return redirect("/sperrliste", msg)

    # ------------------------------------------------------------ Anrufe
    CALL_ARTS = ("", "in", "out", "intern", "verpasst")

    def parse_day(text: str):
        try:
            return datetime.strptime((text or "").strip(), "%Y-%m-%d").date()
        except ValueError:
            return None

    def call_url(path: str = "/anrufe", art: str = "", q: str = "", von: str = "", bis: str = "",
                 pro: int = 50, seite: int = 1) -> str:
        qs = {k: v for k, v in (("art", art), ("q", q), ("von", von), ("bis", bis),
                                ("pro", pro if pro != 50 else ""), ("seite", seite if seite > 1 else "")) if v != ""}
        return path + ("?" + urlencode(qs) if qs else "")

    def call_selection(art: str, q: str, von: str, bis: str):
        """Anrufe aus der CDR-Datei nach Auswahl; liefert (Auswahl, Telefonbuch-Namen, Einstellungen)."""
        settings = db.get_settings(conn)
        cc, area = settings.get("country_code") or "49", settings.get("area_code", "")
        art = art if art in CALL_ARTS else ""
        exts = {e["sip_username"]: e for e in db.rows(conn, "SELECT * FROM extension")}
        everything = calls_lib.build(stats.read_rows(cfg.cdr_file, local_tz()), set(exts))
        names = phonebook.name_map(conn, cc)
        name_of = lambda num: phonebook.find_name(names, num, cc, area)  # noqa: E731
        chosen = calls_lib.apply_filter(everything, art, q, parse_day(von), parse_day(bis), name_of)
        return chosen, name_of, exts, art, cc, area

    def call_row(c: dict, exts: dict, nums: dict, name_of, cc: str, area: str, targets: dict) -> dict:
        def phone(sip: str) -> str:
            e = exts.get(sip)
            return f"{e['internal_number']} {e['name']}".strip() if e else sip

        line = number_label(nums.get(c["number_id"]), cc, area)
        if c["direction"] == "in":
            who = phone(c["answered_by"]) if c["answered_by"] else ", ".join(phone(x) for x in c["phones"])
        else:
            who = phone(c["own_phone"]) if c["own_phone"] else ""
        target = targets.get(c["dst"], _("Sprachmenü") if c["dst"] == "s" else "")
        if c["direction"] == "other" and not target:
            target = c["dst"]
        who = who or (target if c["direction"] in ("in", "other") else "")
        return {**c, "name": name_of(c["other"]) or "", "line": line, "who": who,
                "label": _(calls_lib.DIRECTION_LABEL[c["direction"]]), "result_text": _(c["result"])}

    @app.get("/anrufe", response_class=HTMLResponse)
    def calls(request: Request, art: str = "", q: str = "", von: str = "", bis: str = "", pro: int = 50,
              seite: int = 1):
        chosen, name_of, exts, art, cc, area = call_selection(art, q, von, bis)
        nums = {n["id"]: n for n in db.rows(conn, "SELECT * FROM number")}
        pro = pro if pro in PAGE_SIZES else 50
        total = len(chosen)
        pages = max(1, -(-total // pro)) if pro else 1
        seite = min(max(1, seite), pages)
        start = (seite - 1) * pro if pro else 0
        shown = chosen[start:start + pro] if pro else chosen
        targets = target_names()
        rows = [call_row(c, exts, nums, name_of, cc, area, targets) for c in shown]
        for r in rows:
            r["time"] = i18n.fmt_date(r["start"])
        top = calls_lib.top_callers(chosen, 10, name_of, cc, area)
        for t in top:
            t["last_text"] = i18n.fmt_date(t["last"])
        incoming = [c for c in chosen if c["direction"] == "in"]
        summary = {"total": total, "in": len(incoming), "missed": sum(1 for c in incoming if calls_lib.is_missed(c)),
                   "seconds": sum(c["billsec"] for c in chosen)}
        return render(request, "calls.html", calls=rows, art=art, q=q.strip(), von=von if parse_day(von) else "",
                      bis=bis if parse_day(bis) else "", pro=pro, seite=seite, pages=pages, total=total,
                      first=start + 1 if total else 0, last=start + len(rows), sizes=PAGE_SIZES, url=call_url,
                      top=top, summary=summary, fmt_minutes=stats.fmt_minutes, fmt_duration=calls_lib.fmt_duration,
                      filtered=bool(art or q.strip() or parse_day(von) or parse_day(bis)))

    @app.get("/anrufe/export.csv")
    def calls_export(art: str = "", q: str = "", von: str = "", bis: str = ""):
        chosen, name_of, exts, art, cc, area = call_selection(art, q, von, bis)
        nums = {n["id"]: n for n in db.rows(conn, "SELECT * FROM number")}
        out = []
        targets = target_names()
        for c in chosen:
            r = call_row(c, exts, nums, name_of, cc, area, targets)
            out.append([c["start"].strftime("%Y-%m-%d %H:%M:%S"), r["label"], c["other"] or "", r["name"], r["line"],
                        r["who"], r["result_text"], str(c["billsec"])])
        header = [_(h) for h in calls_lib.CSV_HEADER]
        return Response("\ufeff" + calls_lib.to_csv(out, header), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="anrufe.csv"', "Cache-Control": "no-store"})

    # ------------------------------------------------------------ Audiodateien und Ansagen
    def audio_rows() -> list[dict]:
        return db.rows(conn, "SELECT * FROM audio ORDER BY name")

    def audio_usage(audio_id: int) -> list[str]:
        uses = []
        for r in db.rows(conn, "SELECT name FROM announcement WHERE audio_id = ?", (audio_id,)):
            uses.append(_("Ansage „%(name)s“", name=r["name"]))
        for r in db.rows(conn, "SELECT name FROM ivr WHERE audio_id = ? OR invalid_audio_id = ?", (audio_id, audio_id)):
            uses.append(_("Sprachmenü „%(name)s“", name=r["name"]))
        for r in db.rows(conn, "SELECT number FROM mailbox WHERE greeting_audio_id = ?", (audio_id,)):
            uses.append(_("Mailbox %(n)s", n=r["number"]))
        if db.get_settings(conn).get("block_audio_id") == str(audio_id):
            uses.append(_("Sperrliste"))
        return uses

    @app.get("/ansagen", response_class=HTMLResponse)
    def announcements(request: Request):
        anns = db.rows(conn, "SELECT a.*, f.name AS audio_name FROM announcement a "
                             "LEFT JOIN audio f ON f.id = a.audio_id ORDER BY a.name")
        files = audio_rows()
        for f in files:
            f["uses"] = audio_usage(f["id"])
        return render(request, "announcements.html", files=files, announcements=anns, targets=target_options())

    @app.post("/audio")
    async def audio_upload(name: str = Form(""), file: UploadFile = File(...)):
        data = await file.read(audiomod.MAX_UPLOAD + 1)
        if not data:
            return redirect("/ansagen", _("Bitte eine Audiodatei auswählen."))
        if len(data) > audiomod.MAX_UPLOAD:
            return redirect("/ansagen", _("Die Datei ist zu groß (höchstens 20 MB)."))
        label = name.strip() or Path(file.filename or "Ansage").stem
        aid = conn.execute("INSERT INTO audio(name) VALUES (?)", (label,)).lastrowid
        stem = f"audio-{aid}"
        suffix = Path(file.filename or "").suffix[:8]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / f"upload{suffix}"
            src.write_bytes(data)
            try:
                seconds = audiomod.convert(src, cfg.sounds_dir, stem)
            except audiomod.AudioError as exc:
                conn.rollback()
                return redirect("/ansagen", str(exc))
        conn.execute("UPDATE audio SET filename = ?, duration = ? WHERE id = ?", (stem, seconds, aid))
        conn.commit()
        return redirect("/ansagen", _("„%(name)s“ hochgeladen (%(sec)s Sekunden).", name=label, sec=f"{seconds:.0f}"))

    @app.get("/audio/{audio_id}/anhoeren")
    def audio_listen(audio_id: int):
        a = db.row(conn, "SELECT * FROM audio WHERE id = ?", (audio_id,))
        path = cfg.sounds_dir / f"{a['filename']}.wav" if a and a["filename"] else None
        if not path or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="audio/wav")

    @app.post("/audio/{audio_id}/loeschen")
    def audio_delete(audio_id: int):
        a = db.row(conn, "SELECT * FROM audio WHERE id = ?", (audio_id,))
        if not a:
            raise HTTPException(404)
        uses = audio_usage(audio_id)
        if uses:
            return redirect("/ansagen", _("Die Datei wird noch verwendet: ") + ", ".join(uses) + ".")
        audiomod.remove(cfg.sounds_dir, a["filename"])
        conn.execute("DELETE FROM audio WHERE id = ?", (audio_id,))
        conn.commit()
        return redirect("/ansagen", _("Audiodatei gelöscht."))

    def _int_or_none(value) -> int | None:
        return int(value) if str(value or "").isdigit() else None

    @app.get("/ansagen/neu", response_class=HTMLResponse)
    def announcement_new(request: Request):
        return render(request, "announcement_form.html", a=None, files=audio_rows(), targets=target_options())

    @app.get("/ansagen/{ann_id}", response_class=HTMLResponse)
    def announcement_edit(request: Request, ann_id: int):
        a = db.row(conn, "SELECT * FROM announcement WHERE id = ?", (ann_id,))
        if not a:
            raise HTTPException(404)
        return render(request, "announcement_form.html", a=a, files=audio_rows(), targets=target_options())

    @app.post("/ansagen")
    def announcement_create(name: str = Form(...), audio_id: str = Form(""), then: str = Form("hangup:")):
        kind, tid = parse_target(then)
        conn.execute("INSERT INTO announcement(name, audio_id, then_type, then_id) VALUES (?,?,?,?)",
                     (name.strip() or _("Ansage"), _int_or_none(audio_id), kind, tid))
        conn.commit()
        changed()
        return redirect("/ansagen", _("Ansage angelegt."))

    @app.post("/ansagen/{ann_id}")
    def announcement_update(ann_id: int, name: str = Form(...), audio_id: str = Form(""), then: str = Form("hangup:")):
        kind, tid = parse_target(then)
        conn.execute("UPDATE announcement SET name=?, audio_id=?, then_type=?, then_id=? WHERE id=?",
                     (name.strip() or "Ansage", _int_or_none(audio_id), kind, tid, ann_id))
        conn.commit()
        changed()
        return redirect("/ansagen", _("Gespeichert."))

    @app.post("/ansagen/{ann_id}/loeschen")
    def announcement_delete(ann_id: int):
        conn.execute("DELETE FROM announcement WHERE id = ?", (ann_id,))
        conn.commit()
        changed()
        return redirect("/ansagen", _("Ansage gelöscht."))

    # ------------------------------------------------------------ Mailboxen
    @app.get("/mailboxen", response_class=HTMLResponse)
    def mailboxes(request: Request):
        boxes = db.rows(conn, "SELECT * FROM mailbox ORDER BY number")
        for b in boxes:
            msgs = voicemail.list_messages(cfg.voicemail_dir, b["number"])
            b["new"] = sum(1 for m in msgs if m["folder"] == "INBOX")
            b["total"] = len(msgs)
            b["phones"] = db.rows(conn, "SELECT internal_number, name FROM extension WHERE mailbox_id = ?", (b["id"],))
        return render(request, "mailboxes.html", boxes=boxes)

    def _mailbox_form(request: Request, box: dict | None):
        msgs = voicemail.list_messages(cfg.voicemail_dir, box["number"], local_tz()) if box else []
        used = {r["number"] for r in db.rows(conn, "SELECT number FROM mailbox")}
        suggestion = next((str(i) for i in range(800, 900) if str(i) not in used), "")
        return render(request, "mailbox_form.html", box=box, files=audio_rows(), messages=msgs,
                      suggestion=suggestion, pin=vault.decrypt(box["pin"]) if box else "",
                      mail_ok=bool(db.get_settings(conn).get("smtp_host")))

    @app.get("/mailboxen/neu", response_class=HTMLResponse)
    def mailbox_new(request: Request):
        return _mailbox_form(request, None)

    @app.get("/mailboxen/{box_id}", response_class=HTMLResponse)
    def mailbox_edit(request: Request, box_id: int):
        b = db.row(conn, "SELECT * FROM mailbox WHERE id = ?", (box_id,))
        if not b:
            raise HTTPException(404)
        return _mailbox_form(request, b)

    async def _save_mailbox(request: Request, box_id: int | None):
        form = await request.form()
        number = re.sub(r"\D", "", form.get("number") or "")
        pin = re.sub(r"\D", "", form.get("pin") or "")
        back = f"/mailboxen/{box_id}" if box_id else "/mailboxen/neu"
        if not (2 <= len(number) <= 6):
            return redirect(back, _("Mailbox-Nummer: 2 bis 6 Ziffern."))
        if pin and not (4 <= len(pin) <= 10):
            return redirect(back, _("PIN: 4 bis 10 Ziffern."))
        email = (form.get("email") or "").strip()
        if email and not generator.EMAIL_RE.match(email):
            return redirect(back, _("Die E-Mail-Adresse sieht nicht gültig aus."))
        values = [number, (form.get("name") or _("Mailbox")).strip(), email, checkbox(form.get("attach")),
                  checkbox(form.get("delete_after_mail")), _int_or_none(form.get("greeting_audio_id"))]
        try:
            if box_id is None:
                box_id = conn.execute(
                    "INSERT INTO mailbox(number, name, email, attach, delete_after_mail, greeting_audio_id, pin) "
                    "VALUES (?,?,?,?,?,?,?)", values + [vault.encrypt(pin or generate_pin())]).lastrowid
            else:
                conn.execute("UPDATE mailbox SET number=?, name=?, email=?, attach=?, delete_after_mail=?, "
                             "greeting_audio_id=? WHERE id=?", values + [box_id])
                if pin:
                    conn.execute("UPDATE mailbox SET pin = ? WHERE id = ?", (vault.encrypt(pin), box_id))
        except Exception:
            conn.rollback()
            return redirect(back, _("Die Mailbox-Nummer %(num)s ist schon vergeben.", num=number))
        conn.commit()
        changed()
        return redirect(f"/mailboxen/{box_id}", _("Gespeichert."))

    @app.post("/mailboxen/neu")
    async def mailbox_create(request: Request):
        return await _save_mailbox(request, None)

    @app.post("/mailboxen/{box_id}")
    async def mailbox_update(request: Request, box_id: int):
        return await _save_mailbox(request, box_id)

    @app.post("/mailboxen/{box_id}/loeschen")
    def mailbox_delete(box_id: int):
        conn.execute("DELETE FROM mailbox WHERE id = ?", (box_id,))
        conn.commit()
        changed()
        return redirect("/mailboxen", _("Mailbox gelöscht. Vorhandene Nachrichten bleiben auf dem Server liegen."))

    @app.get("/mailboxen/{box_id}/nachricht/{folder}/{name}")
    def mailbox_message_audio(box_id: int, folder: str, name: str):
        b = db.row(conn, "SELECT * FROM mailbox WHERE id = ?", (box_id,))
        path = voicemail.audio_file(cfg.voicemail_dir, b["number"], folder, name) if b else None
        if not path:
            raise HTTPException(404)
        return FileResponse(path, media_type="audio/wav")

    def delete_message(box: dict, folder: str, name: str) -> str:
        """Eine Mailbox-Nachricht über Asterisk löschen; gibt die Meldung zurück."""
        msg = next((m for m in voicemail.list_messages(cfg.voicemail_dir, box["number"])
                    if m["folder"] == folder and m["name"] == name), None)
        if not msg or not msg["msg_id"]:
            return _("Nachricht nicht gefunden.")
        try:
            with ami() as a:
                resp = a.action({"Action": "VoicemailRemove", "Context": generator.VM_CONTEXT,
                                 "Mailbox": box["number"], "Folder": folder, "ID": msg["msg_id"]})
            # Asterisk meldet auch Fehlschläge als "Success" und schreibt den Fehler in "Message"
            if "fail" in resp.get("Message", "").lower():
                raise AMIError(resp["Message"])
        except (OSError, AMIError) as exc:
            return _("Löschen nicht möglich: %(error)s", error=exc)
        return _("Nachricht gelöscht.")

    @app.post("/mailboxen/{box_id}/nachricht/{folder}/{name}/loeschen")
    def mailbox_message_delete(box_id: int, folder: str, name: str):
        b = db.row(conn, "SELECT * FROM mailbox WHERE id = ?", (box_id,))
        if not b:
            raise HTTPException(404)
        return redirect(f"/mailboxen/{box_id}", delete_message(b, folder, name))

    # ------------------------------------------------------------ Sprachmenüs
    @app.get("/sprachmenues", response_class=HTMLResponse)
    def ivrs(request: Request):
        items = db.rows(conn, "SELECT * FROM ivr ORDER BY name")
        for i in items:
            i["options"] = db.rows(conn, "SELECT * FROM ivr_option WHERE ivr_id = ? ORDER BY digit", (i["id"],))
        return render(request, "ivrs.html", ivrs=items)

    def _ivr_form(request: Request, ivr: dict | None):
        options = {}
        if ivr:
            options = {o["digit"]: o for o in db.rows(conn, "SELECT * FROM ivr_option WHERE ivr_id = ?", (ivr["id"],))}
        return render(request, "ivr_form.html", ivr=ivr, options=options, keys=IVR_KEYS, files=audio_rows(),
                      targets=[{"group": _("Keine Auswahl"), "value": "", "label": _("– nicht belegt –")}] + target_options())

    @app.get("/sprachmenues/neu", response_class=HTMLResponse)
    def ivr_new(request: Request):
        return _ivr_form(request, None)

    @app.get("/sprachmenues/{ivr_id}", response_class=HTMLResponse)
    def ivr_edit(request: Request, ivr_id: int):
        i = db.row(conn, "SELECT * FROM ivr WHERE id = ?", (ivr_id,))
        if not i:
            raise HTTPException(404)
        return _ivr_form(request, i)

    async def _save_ivr(request: Request, ivr_id: int | None):
        form = await request.form()
        t_kind, t_id = parse_target(form.get("timeout_target") or "hangup:")
        values = [(form.get("name") or _("Sprachmenü")).strip(), _int_or_none(form.get("audio_id")),
                  _int_or_none(form.get("invalid_audio_id")),
                  max(1, min(30, int(form.get("timeout") or 5))), max(0, min(5, int(form.get("retries") or 2))),
                  checkbox(form.get("allow_direct_dial")), t_kind, t_id]
        cols = "name, audio_id, invalid_audio_id, timeout, retries, allow_direct_dial, timeout_type, timeout_id"
        if ivr_id is None:
            ivr_id = conn.execute(f"INSERT INTO ivr({cols}) VALUES (?,?,?,?,?,?,?,?)", values).lastrowid
        else:
            sets = ", ".join(f"{c.strip()}=?" for c in cols.split(","))
            conn.execute(f"UPDATE ivr SET {sets} WHERE id=?", values + [ivr_id])
        conn.execute("DELETE FROM ivr_option WHERE ivr_id = ?", (ivr_id,))
        for key in IVR_KEYS:
            value = form.get(f"key_{key}") or ""
            if value:
                kind, tid = parse_target(value)
                conn.execute("INSERT INTO ivr_option(ivr_id, digit, target_type, target_id) VALUES (?,?,?,?)",
                             (ivr_id, key, kind, tid))
        conn.commit()
        changed()
        return redirect(f"/sprachmenues/{ivr_id}", _("Gespeichert."))

    @app.post("/sprachmenues/neu")
    async def ivr_create(request: Request):
        return await _save_ivr(request, None)

    @app.post("/sprachmenues/{ivr_id}")
    async def ivr_update(request: Request, ivr_id: int):
        return await _save_ivr(request, ivr_id)

    @app.post("/sprachmenues/{ivr_id}/loeschen")
    def ivr_delete(ivr_id: int):
        conn.execute("DELETE FROM ivr WHERE id = ?", (ivr_id,))
        conn.commit()
        changed()
        return redirect("/sprachmenues", _("Sprachmenü gelöscht."))

    # ------------------------------------------------------------ Zeitpläne
    @app.get("/zeitplaene", response_class=HTMLResponse)
    def time_plans(request: Request):
        plans = db.rows(conn, "SELECT * FROM time_plan ORDER BY name")
        for p in plans:
            p["rules"] = db.rows(conn, "SELECT * FROM time_rule WHERE plan_id = ? ORDER BY id", (p["id"],))
        return render(request, "time_plans.html", plans=plans)

    def _plan_form(request: Request, plan: dict | None):
        rules = db.rows(conn, "SELECT * FROM time_rule WHERE plan_id = ? ORDER BY id", (plan["id"],)) if plan else \
            [{"days": "mon&tue&wed&thu&fri", "start": "08:00", "end": "18:00"}]
        rules = rules + [{"days": "", "start": "", "end": ""}] * 2
        return render(request, "time_plan_form.html", plan=plan, rules=rules, targets=target_options())

    @app.get("/zeitplaene/neu", response_class=HTMLResponse)
    def plan_new(request: Request):
        return _plan_form(request, None)

    @app.get("/zeitplaene/{plan_id}", response_class=HTMLResponse)
    def plan_edit(request: Request, plan_id: int):
        p = db.row(conn, "SELECT * FROM time_plan WHERE id = ?", (plan_id,))
        if not p:
            raise HTTPException(404)
        return _plan_form(request, p)

    async def _save_plan(request: Request, plan_id: int | None):
        form = await request.form()
        o_kind, o_id = parse_target(form.get("open_target") or "hangup:")
        c_kind, c_id = parse_target(form.get("closed_target") or "hangup:")
        mode = form.get("mode") if form.get("mode") in ("auto", "open", "closed") else "auto"
        values = [(form.get("name") or _("Zeitplan")).strip(), mode, o_kind, o_id, c_kind, c_id]
        if plan_id is None:
            plan_id = conn.execute("INSERT INTO time_plan(name, mode, open_type, open_id, closed_type, closed_id) "
                                   "VALUES (?,?,?,?,?,?)", values).lastrowid
        else:
            conn.execute("UPDATE time_plan SET name=?, mode=?, open_type=?, open_id=?, closed_type=?, closed_id=? "
                         "WHERE id=?", values + [plan_id])
        conn.execute("DELETE FROM time_rule WHERE plan_id = ?", (plan_id,))
        i = 0
        while f"start_{i}" in form:
            days = [d for d in DAY_LABELS if d in form.getlist(f"days_{i}")]
            start, end = (form.get(f"start_{i}") or "").strip(), (form.get(f"end_{i}") or "").strip()
            if days and start and end:
                conn.execute("INSERT INTO time_rule(plan_id, days, start, end) VALUES (?,?,?,?)",
                             (plan_id, "&".join(days), start, end))
            i += 1
        conn.commit()
        changed()
        return redirect(f"/zeitplaene/{plan_id}", _("Gespeichert."))

    @app.post("/zeitplaene/neu")
    async def plan_create(request: Request):
        return await _save_plan(request, None)

    @app.post("/zeitplaene/{plan_id}")
    async def plan_update(request: Request, plan_id: int):
        return await _save_plan(request, plan_id)

    @app.post("/zeitplaene/{plan_id}/modus")
    def plan_mode(plan_id: int, mode: str = Form(...)):
        if mode not in ("auto", "open", "closed"):
            raise HTTPException(400)
        conn.execute("UPDATE time_plan SET mode = ? WHERE id = ?", (mode, plan_id))
        conn.commit()
        changed()
        return redirect("/zeitplaene", _("Umgeschaltet. Bitte noch „Änderungen anwenden“."))

    @app.post("/zeitplaene/{plan_id}/loeschen")
    def plan_delete(plan_id: int):
        conn.execute("DELETE FROM time_plan WHERE id = ?", (plan_id,))
        conn.commit()
        changed()
        return redirect("/zeitplaene", _("Zeitplan gelöscht."))

    # ------------------------------------------------------------ Fax
    @app.get("/fax", response_class=HTMLResponse)
    def fax(request: Request):
        received = []
        try:
            for p in sorted(cfg.fax_dir.glob("fax-*.pdf"), reverse=True)[:100]:
                received.append({"name": p.name, "size": p.stat().st_size, "time": fmt_epoch(p.stat().st_mtime)})
        except OSError:
            pass
        return render(request, "fax.html", targets=db.rows(conn, "SELECT * FROM fax_target ORDER BY name"),
                      received=received, mail_ok=bool(db.get_settings(conn).get("smtp_host")))

    @app.get("/fax/neu", response_class=HTMLResponse)
    def fax_new(request: Request):
        return render(request, "fax_form.html", f=None)

    @app.get("/fax/{fax_id}", response_class=HTMLResponse)
    def fax_edit(request: Request, fax_id: int):
        f = db.row(conn, "SELECT * FROM fax_target WHERE id = ?", (fax_id,))
        if not f:
            raise HTTPException(404)
        return render(request, "fax_form.html", f=f)

    @app.post("/fax")
    def fax_create(name: str = Form(...), email: str = Form(...)):
        if not generator.EMAIL_RE.match(email.strip()):
            return redirect("/fax", _("Die E-Mail-Adresse sieht nicht gültig aus."))
        conn.execute("INSERT INTO fax_target(name, email) VALUES (?,?)", (name.strip() or _("Fax"), email.strip()))
        conn.commit()
        changed()
        return redirect("/fax", _("Fax-Ziel angelegt. Jetzt unter „Eingehende Anrufe“ einer Rufnummer zuordnen."))

    @app.post("/fax/{fax_id}")
    def fax_update(fax_id: int, name: str = Form(...), email: str = Form(...)):
        if not generator.EMAIL_RE.match(email.strip()):
            return redirect("/fax", _("Die E-Mail-Adresse sieht nicht gültig aus."))
        conn.execute("UPDATE fax_target SET name=?, email=? WHERE id=?", (name.strip() or "Fax", email.strip(), fax_id))
        conn.commit()
        changed()
        return redirect("/fax", _("Gespeichert."))

    @app.post("/fax/{fax_id}/loeschen")
    def fax_delete(fax_id: int):
        conn.execute("DELETE FROM fax_target WHERE id = ?", (fax_id,))
        conn.commit()
        changed()
        return redirect("/fax", _("Fax-Ziel gelöscht."))

    def fax_path(name: str) -> Path:
        """Pfad eines empfangenen Faxes; nur Dateinamen, die HomePBX selbst vergibt."""
        if not re.fullmatch(r"fax-[0-9A-Za-z.\-]+\.pdf", name):
            raise HTTPException(404)
        path = cfg.fax_dir / name
        if not path.is_file():
            raise HTTPException(404)
        return path

    @app.get("/fax/datei/{name}")
    def fax_file(name: str):
        return FileResponse(fax_path(name), media_type="application/pdf", filename=name)

    @app.post("/fax/datei/{name}/loeschen")
    def fax_file_delete(name: str):
        path = fax_path(name)
        try:
            path.unlink()
        except OSError as exc:
            return redirect("/fax", _("Löschen nicht möglich: %(error)s", error=exc.strerror or exc))
        return redirect("/fax", _("Fax gelöscht."))

    # ------------------------------------------------------------ SIP-Log
    TRACE_MINUTES = 10

    def trace_state() -> dict:
        st = db.get_settings(conn)
        until = int(st.get("sip_trace_until") or 0)
        return {"until": until, "offset": int(st.get("sip_trace_offset") or 0),
                "active": until > time.time(), "minutes_left": max(0, int((until - time.time()) // 60) + 1)}

    def trace_stop(reason: str = "") -> str | None:
        db.set_setting(conn, "sip_trace_until", "0")
        try:
            with ami() as a:
                a.command("pjsip set logger off")
        except (OSError, AMIError) as exc:
            return _("Mitschnitt konnte nicht gestoppt werden: %(error)s", error=exc)
        return None

    def trace_watchdog() -> None:
        st = trace_state()
        if st["until"] and not st["active"]:
            trace_stop()

    # ------------------------------------------------------------ Erreichbarkeit: Verlauf und Warnung
    linewatch_file = Path(cfg.data_dir or ".") / "linewatch.json"
    history_file = Path(cfg.data_dir or ".") / "erreichbarkeit.jsonl"

    def reachability() -> list[dict]:
        """Anmeldestatus aller eingeschalteten Rufnummern und Telefone."""
        try:
            with ami() as a:
                regs = parse_registrations(a.command("pjsip show registrations"))
                contacts = parse_contacts(a.command("pjsip show contacts"))
        except (OSError, AMIError):
            regs = contacts = None
        tpls = providers()
        area = db.get_settings(conn).get("area_code", "")
        items = []
        for t in db.rows(conn, "SELECT * FROM trunk WHERE enabled = 1 ORDER BY id"):
            per_number = merged_sip(tpls.get(t["provider_template"], {}),
                                    json.loads(t["overrides"] or "{}")).get("register_per_number")
            for n in db.rows(conn, "SELECT * FROM number WHERE trunk_id = ? AND enabled = 1 ORDER BY e164", (t["id"],)):
                if per_number and not n["register"]:
                    continue
                key = f"trunk{t['id']}-n{n['id']}" if per_number else f"trunk{t['id']}"
                if regs is None:
                    status = linewatch.UNREACHABLE
                elif key in regs:
                    status = regs[key]
                else:
                    continue  # noch nicht angewendet o. Ä. – kein Ausfall
                name = pretty(n["e164"], area=area) + (f" ({n['label']})" if n["label"] else "")
                items.append({"id": f"n{n['id']}", "kind": "line", "ref": n["id"], "name": name, "status": status})
        for e in db.rows(conn, "SELECT * FROM extension WHERE enabled = 1 ORDER BY internal_number"):
            status = linewatch.UNREACHABLE if contacts is None else contacts.get(e["sip_username"], N_("nicht verbunden"))
            items.append({"id": f"p{e['id']}", "kind": "phone", "ref": e["id"],
                          "name": f"{e['internal_number']} {e['name']}".strip(), "status": status})
        return items

    def alert_settings(s: dict | None = None) -> dict:
        s = s or db.get_settings(conn)

        def minutes(key, default):
            try:
                return max(1, int(s.get(key) or default))
            except ValueError:
                return default

        return {"email": (s.get("alert_email") or "").strip(),
                "line_down": s.get("alert_line_down", "1") == "1", "line_up": s.get("alert_line_up", "1") == "1",
                "line_minutes": minutes("alert_line_minutes", linewatch.DEFAULT_LINE_MINUTES),
                "phones": {int(x) for x in (s.get("alert_phones") or "").split(",") if x.strip().isdigit()},
                "phone_up": s.get("alert_phone_up", "1") == "1",
                "phone_minutes": minutes("alert_phone_minutes", linewatch.DEFAULT_PHONE_MINUTES),
                "quiet_from": s.get("alert_quiet_from", ""), "quiet_to": s.get("alert_quiet_to", ""),
                "missed_on": s.get("missed_on", "1") == "1",
                "missed_delay": int(s["missed_delay"]) if str(s.get("missed_delay", "")).isdigit() else missed.DEFAULT_DELAY,
                "missed_phones": {int(x) for x in (s.get("missed_phones") or "").split(",") if x.strip().isdigit()}}

    def line_watchdog(now: float | None = None) -> None:
        now = time.time() if now is None else now
        items = reachability()
        state = linewatch.load_state(linewatch_file)
        state["last"], changed_items = linewatch.changes(items, state["last"], now)
        linewatch.append_history(history_file, changed_items)

        al = alert_settings()
        watched = []
        if al["email"]:
            for it in ({**i, "since": state["last"][i["id"]]["since"]} for i in items):
                if it["kind"] == "line" and al["line_down"]:
                    watched.append({**it, "threshold": al["line_minutes"] * 60})
                elif it["kind"] == "phone" and it["ref"] in al["phones"]:
                    watched.append({**it, "threshold": al["phone_minutes"] * 60})
        alerts, down, up = linewatch.evaluate(watched, state["alerts"], now)
        up = [it for it in up if (al["line_up"] if it["kind"] == "line" else al["phone_up"])]

        tz = local_tz()
        mail = _mail_config()
        sender = mail.get("from") or mail.get("user")
        quiet = linewatch.in_quiet_time(datetime.fromtimestamp(now, tz).time(), al["quiet_from"], al["quiet_to"])
        fmt = lambda ts: i18n.fmt_date(datetime.fromtimestamp(ts, tz))  # noqa: E731
        mail_lang = db.get_settings(conn).get("mail_language", i18n.SOURCE)
        for batch, build in ((down, linewatch.down_message), (up, linewatch.up_message)):
            if not batch:
                continue
            sent = False
            if not quiet and mail["host"] and sender:
                try:
                    with i18n.use(mail_lang):
                        message = build(sender, al["email"], batch, now, fmt)
                    mailer.send(mail, message, [al["email"]])
                    sent = True
                except mailer.MailError as exc:
                    print(f"Benachrichtigung nicht verschickt: {exc}", flush=True)
            if batch is down and sent:
                linewatch.mark_alerted(alerts, batch)
            elif batch is up and not sent:
                linewatch.defer_up(alerts, batch)  # nach der Ruhezeit bzw. beim nächsten Versuch
        state["alerts"] = alerts
        linewatch.save_state(linewatch_file, state)

    # ------------------------------------------------------------ Verpasste Anrufe per Mail
    missed_file = Path(cfg.data_dir or ".") / "missedcalls.json"

    def number_label(n: dict | None, cc: str, area: str) -> str:
        if not n:
            return ""
        return pretty(n["e164"], cc, area) + (f" ({n['label']})" if n["label"] else "")

    def missed_watchdog(now: float | None = None) -> None:
        now = time.time() if now is None else now
        s = db.get_settings(conn)
        al = alert_settings(s)
        if not (al["missed_on"] and al["email"]):
            return
        cc, area = s.get("country_code") or "49", s.get("area_code", "")
        tz = local_tz()
        exts = db.rows(conn, "SELECT * FROM extension")
        by_sip = {e["sip_username"]: e for e in exts}
        rows = stats.read_rows(cfg.cdr_file, tz)
        all_calls = calls_lib.build(rows, set(by_sip))
        blocked = blocklist.entries(conn)
        want_sip = {e["sip_username"] for e in exts if e["id"] in al["missed_phones"]}

        def wanted(c: dict) -> bool:
            if blocklist.find(blocked, c["other"] or "", cc, area):
                return False
            return not al["missed_phones"] or bool(want_sip & set(c["phones"]))

        st = missed.load_state(missed_file)
        before = json.dumps(st, sort_keys=True)
        missed.collect(st, all_calls, now, wanted=wanted,
                       handled=lambda p, later: missed.handled_by(p, later, cc, area))
        quiet = linewatch.in_quiet_time(datetime.fromtimestamp(now, tz).time(), al["quiet_from"], al["quiet_to"])
        mail = _mail_config()
        sender = mail.get("from") or mail.get("user")
        if missed.due(st, now, al["missed_delay"]) and not quiet and mail["host"] and sender:
            names = phonebook.name_map(conn, cc)
            nums = {n["id"]: n for n in db.rows(conn, "SELECT * FROM number")}
            items = []
            for p in sorted(st["pending"], key=lambda p: p["ts"]):
                items.append({"ts": p["ts"], "name": phonebook.find_name(names, p["other"], cc, area) or "",
                              "num": pretty(p["other"], cc, area) if p["other"] else "",
                              "line": number_label(nums.get(p["number_id"]), cc, area),
                              "phones": ", ".join(f"{by_sip[x]['internal_number']} {by_sip[x]['name']}".strip()
                                                  for x in p["phones"] if x in by_sip)})
            fmt = lambda ts: i18n.fmt_date(datetime.fromtimestamp(ts, tz))  # noqa: E731
            try:
                with i18n.use(s.get("mail_language", i18n.SOURCE)):
                    message = missed.message(sender, al["email"], items, fmt)
                mailer.send(mail, message, [al["email"]])
                st["done"] += [p["key"] for p in st["pending"]]
                st["pending"] = []
            except mailer.MailError as exc:
                print(f"Hinweis auf verpasste Anrufe nicht verschickt: {exc}", flush=True)
        if json.dumps(st, sort_keys=True) != before or not missed_file.exists():
            missed.save_state(missed_file, st)

    app.state.missed_watchdog = missed_watchdog  # für Tests

    def watch_overview() -> list[dict]:
        """Was gerade nicht erreichbar ist (laut letztem Durchlauf des Wächters)."""
        state = linewatch.load_state(linewatch_file)
        out = []
        for it in reachability():
            last = state["last"].get(it["id"])
            if last and not last.get("ok"):
                a = state["alerts"].get(it["id"]) or {}
                out.append({**it, "status": linewatch.status_text(it["status"]), "since": fmt_epoch(last["since"]),
                            "alerted": a.get("alerted") and not linewatch.is_ok(it)})
        return out

    PAGE_SIZES = (20, 50, 100, 0)  # 0 = alle

    def reach_filter(art: str, wer: str):
        """Auswahl der Ansicht als Funktion für einen Eintrag (Art Leitung/Telefon, einzelne Leitung/Gerät)."""
        art = art if art in ("line", "phone") else ""
        return art, wer, lambda e: (not art or e.get("kind") == art) and (not wer or e.get("id") == wer)

    def reach_url(art: str = "", wer: str = "", pro: int = 50, seite: int = 1) -> str:
        q = {k: v for k, v in (("art", art), ("wer", wer), ("pro", pro if pro != 50 else ""),
                               ("seite", seite if seite > 1 else "")) if v != ""}
        return "/protokolle/erreichbarkeit" + ("?" + urlencode(q) if q else "")

    @app.get("/protokolle/erreichbarkeit", response_class=HTMLResponse)
    def reachability_log(request: Request, art: str = "", wer: str = "", pro: int = 50, seite: int = 1):
        everything = linewatch.read_history(history_file, linewatch.HISTORY_KEEP + 500)
        art, wer, match = reach_filter(art, wer)
        # Auswahl „einzelne Leitung/Gerät“: alle, die je im Verlauf vorkamen (neuester Name), nach Art gefiltert
        things: dict[str, dict] = {}
        for e in everything:
            if not art or e["kind"] == art:
                things.setdefault(e["id"], {"id": e["id"], "kind": e["kind"], "name": e["name"]})
        if wer and wer not in things:
            wer = ""
            match = reach_filter(art, "")[2]
        entries = [e for e in everything if match(e)]
        pro = pro if pro in PAGE_SIZES else 50
        total = len(entries)
        pages = max(1, -(-total // pro)) if pro else 1
        seite = min(max(1, seite), pages)
        start = (seite - 1) * pro if pro else 0
        entries = entries[start:start + pro] if pro else entries
        for e in entries:
            e["time"] = fmt_epoch(e["ts"])
            e["status_text"] = linewatch.status_text(e["status"])
            e["before"] = linewatch.duration(e["ts"] - e["prev_since"]) if e.get("prev_since") else ""
        return render(request, "reachability.html", entries=entries, art=art, wer=wer, pro=pro, seite=seite,
                      pages=pages, total=total, first=start + 1 if total else 0, last=start + len(entries),
                      things=sorted(things.values(), key=lambda t: (t["kind"], t["name"])),
                      sizes=PAGE_SIZES, url=reach_url, now=watch_overview())

    @app.post("/protokolle/erreichbarkeit/loeschen")
    async def reachability_delete(request: Request):
        form = await request.form()
        art, wer, match = reach_filter(form.get("art", ""), form.get("wer", ""))
        try:
            pro = int(form.get("pro") or 50)
        except ValueError:
            pro = 50
        pro = pro if pro in PAGE_SIZES else 50
        if form.get("was") == "eintrag":
            try:
                ts = float(form.get("ts", ""))
            except ValueError:
                raise HTTPException(400)
            ident = form.get("id", "")
            removed = linewatch.delete_history(history_file, lambda e: e.get("ts") == ts and e.get("id") == ident)
        else:
            removed = linewatch.delete_history(history_file, match)
        try:
            seite = int(form.get("seite") or 1)
        except ValueError:
            seite = 1
        msg = i18n.ngettext("%(num)s Eintrag gelöscht.", "%(num)s Einträge gelöscht.", removed)
        return redirect(reach_url(art, wer, pro, seite), msg)

    app.state.line_watchdog = line_watchdog  # für Tests

    def _watchdog_loop():  # pragma: no cover - Hintergrund
        while True:
            time.sleep(30)
            for job in (trace_watchdog, line_watchdog, missed_watchdog):
                try:
                    job()
                except Exception as exc:
                    print(f"Hintergrundprüfung {job.__name__}: {exc}", flush=True)

    if cfg.data_dir and not getattr(app.state, "watchdog", None):
        import threading

        app.state.watchdog = threading.Thread(target=_watchdog_loop, daemon=True)
        app.state.watchdog.start()

    @app.get("/protokolle/sip", response_class=HTMLResponse)
    def sip_log(request: Request, q: str = "", level: str = "", alle: str = "", ansicht: str = "ereignisse",
                optionen: str = ""):
        trace_watchdog()
        st = trace_state()
        msgs, evts = [], []
        if ansicht == "mitschnitt":
            all_msgs = siplog.parse_trace(siplog.read_from(cfg.sip_trace_log, st["offset"]))
            msgs = list(reversed(siplog.filter_trace(all_msgs, q, hide_options=not optionen)))[:500]
        else:
            evts = siplog.events(cfg.asterisk_log, q, level if level in ("ERROR", "WARNING", "NOTICE") else "",
                                 only_sip=not alle)
        return render(request, "sip_log.html", trace=st, msgs=msgs, events=evts, q=q, level=level, alle=alle,
                      ansicht=ansicht, optionen=optionen,
                      log_ok=siplog.ensure_readable(cfg.asterisk_log),
                      trace_ok=siplog.ensure_readable(cfg.sip_trace_log), minutes=TRACE_MINUTES)

    @app.post("/protokolle/sip/start")
    def sip_trace_start():
        offset = siplog.file_size(cfg.sip_trace_log)
        try:
            with ami() as a:
                a.command("pjsip set logger on")
        except (OSError, AMIError) as exc:
            return redirect("/protokolle/sip?ansicht=mitschnitt", _("Mitschnitt konnte nicht starten: %(error)s", error=exc))
        db.set_setting(conn, "sip_trace_offset", str(offset))
        db.set_setting(conn, "sip_trace_until", str(int(time.time()) + TRACE_MINUTES * 60))
        return redirect("/protokolle/sip?ansicht=mitschnitt",
                        _("Mitschnitt läuft %(n)s Minuten. Jetzt anrufen oder das Telefon neu anmelden.", n=TRACE_MINUTES))

    @app.post("/protokolle/sip/stopp")
    def sip_trace_stop():
        err = trace_stop()
        return redirect("/protokolle/sip?ansicht=mitschnitt", err or _("Mitschnitt beendet."))

    @app.get("/protokolle/sip/mitschnitt.txt")
    def sip_trace_download():
        text = siplog.trace_text(cfg.sip_trace_log, trace_state()["offset"])
        return PlainTextResponse(text, headers={"Content-Disposition": 'attachment; filename="sip-mitschnitt.txt"'})

    # ------------------------------------------------------------ E-Mail
    def _mail_config() -> dict:
        s = db.get_settings(conn)
        return {"host": s.get("smtp_host", ""), "port": s.get("smtp_port", "587"),
                "security": s.get("smtp_security", "starttls"), "user": s.get("smtp_user", ""),
                "password": vault.decrypt(s.get("smtp_password", "")), "from": s.get("smtp_from", "")}

    @app.post("/einstellungen/mail")
    async def mail_save(request: Request):
        form = await request.form()
        values = {k: (form.get(k) or "").strip() for k in ("smtp_host", "smtp_port", "smtp_user", "smtp_from")}
        problems = [p for k, v in values.items() for p in [validation.setting_problem(k, v)] if p]
        if problems:
            return redirect("/einstellungen", _("Nicht gespeichert.") + " " + " ".join(problems))
        for key, value in values.items():
            db.set_setting(conn, key, value)
        sec = form.get("smtp_security")
        db.set_setting(conn, "smtp_security", sec if sec in ("starttls", "ssl", "none") else "starttls")
        pw = form.get("smtp_password") or ""
        if pw:
            db.set_setting(conn, "smtp_password", vault.encrypt(pw))
        if checkbox(form.get("smtp_password_clear")):
            db.set_setting(conn, "smtp_password", "")
        changed()
        return redirect("/einstellungen", _("E-Mail-Einstellungen gespeichert."))

    @app.post("/einstellungen/mail/test")
    def mail_test(to: str = Form(...)):
        cfg_mail = _mail_config()
        if not cfg_mail["host"]:
            return redirect("/einstellungen", _("Bitte zuerst einen Mailserver eintragen und speichern."))
        try:
            mailer.send_test(cfg_mail, to.strip(), language=db.get_settings(conn).get("mail_language"))
        except mailer.MailError as exc:
            return redirect("/einstellungen", str(exc))
        return redirect("/einstellungen", _("Test-E-Mail an %(to)s verschickt.", to=to.strip()))

    @app.post("/einstellungen/sprache")
    def language_save(language: str = Form("auto"), mail_language: str = Form(i18n.SOURCE)):
        """Standardsprache der Oberfläche und Sprache der Mails (Mailbox, Fax, Benachrichtigungen)."""
        if language != "auto" and not i18n.is_available(language):
            return redirect("/einstellungen", _("Diese Sprache gibt es nicht."))
        if not i18n.is_available(mail_language):
            return redirect("/einstellungen", _("Diese Sprache gibt es nicht."))
        old = db.get_settings(conn)
        db.set_setting(conn, "language", language)
        db.set_setting(conn, "mail_language", mail_language)
        if old.get("mail_language", i18n.SOURCE) != mail_language:
            changed()  # Mailbox- und Fax-Mails stehen in der Asterisk-Konfiguration
            return redirect("/einstellungen", _("Sprache gespeichert. Für Mailbox- und Fax-Mails bitte „Änderungen anwenden“."))
        return redirect("/einstellungen", _("Sprache gespeichert."))

    @app.post("/einstellungen/benachrichtigungen")
    async def alerts_save(request: Request):
        form = await request.form()
        email = (form.get("alert_email") or "").strip()
        values = {
            "alert_email": email,
            "alert_line_down": "1" if checkbox(form.get("alert_line_down")) else "0",
            "alert_line_up": "1" if checkbox(form.get("alert_line_up")) else "0",
            "alert_line_minutes": (form.get("alert_line_minutes") or "").strip() or str(linewatch.DEFAULT_LINE_MINUTES),
            "alert_phones": ",".join(str(int(x)) for x in form.getlist("alert_phones") if str(x).isdigit()),
            "alert_phone_up": "1" if checkbox(form.get("alert_phone_up")) else "0",
            "alert_phone_minutes": (form.get("alert_phone_minutes") or "").strip() or str(linewatch.DEFAULT_PHONE_MINUTES),
            "alert_quiet_from": (form.get("alert_quiet_from") or "").strip(),
            "alert_quiet_to": (form.get("alert_quiet_to") or "").strip(),
            "missed_on": "1" if checkbox(form.get("missed_on")) else "0",
            "missed_delay": (form.get("missed_delay") or "").strip() or str(missed.DEFAULT_DELAY),
            "missed_phones": ",".join(str(int(x)) for x in form.getlist("missed_phones") if str(x).isdigit()),
        }
        problems = [p for k, v in values.items() for p in [validation.setting_problem(k, v, values)] if p]
        wants = values["alert_line_down"] == "1" or values["alert_phones"] or values["missed_on"] == "1"
        if wants and not email:
            problems.append(_("Bitte eine E-Mail-Adresse eintragen, an die die Benachrichtigungen gehen."))
        if problems:
            return redirect("/einstellungen", _("Nicht gespeichert.") + " " + " ".join(dict.fromkeys(problems)))
        was_active = (lambda a: a["missed_on"] and a["email"])(alert_settings())
        for k, v in values.items():
            db.set_setting(conn, k, v)
        if not was_active and values["missed_on"] == "1" and email:
            missed_file.unlink(missing_ok=True)  # neu eingeschaltet: nur Anrufe ab jetzt melden
        if email and wants and not _mail_config()["host"]:
            return redirect("/einstellungen", _("Gespeichert. Damit die Benachrichtigungen ankommen, bitte unten noch den Mailserver eintragen."))
        return redirect("/einstellungen", _("Benachrichtigungen gespeichert.") if email and wants
                        else _("Gespeichert. Es werden keine Benachrichtigungen verschickt."))

    # ------------------------------------------------------------ Einstellungen
    def update_summary() -> dict | None:
        info = updates.load(cfg.updates_file)
        if not info:
            return None
        pk = info.get("packages", [])
        info["count"] = len(pk)
        info["security_count"] = sum(1 for p in pk if p.get("security"))
        info["asterisk_newer"] = updates.newer(info.get("asterisk_installed", ""), info.get("asterisk_latest", ""))
        info["checked"] = fmt_epoch(info.get("checked_at", 0))
        info["stale"] = time.time() - info.get("checked_at", 0) > 3 * 86400
        info["pending_request"] = cfg.updates_request.exists()
        return info

    def active_calls() -> tuple[list[dict], str | None]:
        try:
            with ami() as a:
                chans = live.parse_concise(a.command("core show channels concise"))
        except (OSError, AMIError) as exc:
            return [], str(exc)
        phones = {e["sip_username"]: e for e in db.rows(conn, "SELECT * FROM extension")}
        numbers = {n["id"]: n for n in db.rows(conn, "SELECT * FROM number")}
        trunks = {t["id"]: t["name"] for t in db.rows(conn, "SELECT * FROM trunk")}
        for n in numbers.values():
            n["e164"] = pretty(n["e164"])
        return live.build_calls(chans, phones, numbers, trunks), None

    @app.get("/live", response_class=HTMLResponse)
    def live_page(request: Request):
        calls, err = active_calls()
        return render(request, "live.html", calls=calls, ami_error=err)

    @app.get("/updates", response_class=HTMLResponse)
    def updates_page(request: Request):
        return render(request, "updates.html", info=update_summary(), pending_request=cfg.updates_request.exists())

    @app.post("/updates/pruefen")
    def updates_check(request: Request):
        try:
            updates.request_check(cfg.updates_request)
            msg = _("Prüfung angestoßen. Das dauert meist unter einer Minute, danach Seite neu laden.")
        except OSError as exc:
            msg = _("Prüfung konnte nicht angestoßen werden: %(error)s", error=exc)
        return RedirectResponse(f"/updates?msg={quote(msg)}", status_code=303)

    @app.get("/einstellungen", response_class=HTMLResponse)
    def settings_page(request: Request):
        settings = db.get_settings(conn)
        active, url, source = netaccess.access_state(settings, cfg.require_https, cfg.public_url)
        current = f"{request.url.scheme}://{request.url.netloc}" if request.url.scheme == "https" else ""
        return render(request, "settings.html", settings=settings, has_smtp_password=bool(settings.get("smtp_password")),
                      detected_address=own_address(), alerts=alert_settings(settings),
                      phones=db.rows(conn, "SELECT id, internal_number, name FROM extension WHERE enabled = 1 ORDER BY internal_number"),
                      access={"active": active, "url": url or settings.get("web_public_url") or current,
                              "source": source, "current_https": current,
                              "here": bool(url) and netaccess.same_origin(request, url)})

    @app.post("/einstellungen/zugriff")
    async def access_save(request: Request):
        """HTTPS-Pflicht schalten – einschalten nur, wenn die Seite gerade über genau diese Adresse läuft."""
        if cfg.require_https:
            return redirect("/einstellungen", _("Nur HTTPS ist fest in /etc/default/homepbx eingestellt und kann hier nicht geändert werden."))
        form = await request.form()
        url = (form.get("web_public_url") or "").strip().rstrip("/")
        on = "1" if checkbox(form.get("web_https_only")) else "0"
        new = {**db.get_settings(conn), "web_public_url": url, "web_https_only": on}
        problems = [p for k in ("web_public_url", "web_https_only") for p in [validation.setting_problem(k, new[k], new)] if p]
        if problems:
            return redirect("/einstellungen", _("Nicht gespeichert.") + " " + " ".join(dict.fromkeys(problems)))
        if on == "1" and not netaccess.same_origin(request, url):
            return redirect("/einstellungen", _("Nicht eingeschaltet: Bitte die Oberfläche zuerst über %(url)s öffnen "
                                                "und dort einschalten. So ist sicher, dass du dich nicht aussperrst.", url=url))
        db.set_setting(conn, "web_public_url", url)
        db.set_setting(conn, "web_https_only", on)
        return redirect("/einstellungen", _("Gespeichert. Die Oberfläche ist jetzt nur noch per HTTPS erreichbar.")
                        if on == "1" else _("Gespeichert."))

    @app.post("/einstellungen")
    async def settings_save(request: Request):
        form = await request.form()
        keys = ("area_code", "local_nets", "external_address", "sip_port", "rtp_start", "rtp_end", "phone_server")
        new = {**db.get_settings(conn), **{k: (form.get(k) or "").strip() for k in keys if k in form}}
        problems = [p for k in keys if k in form for p in [validation.setting_problem(k, new[k], new)] if p]
        if problems:
            return redirect("/einstellungen", _("Nicht gespeichert.") + " " + " ".join(dict.fromkeys(problems)))
        for key in keys:
            if key in form:
                db.set_setting(conn, key, new[key])
        changed()
        return redirect("/einstellungen", _("Gespeichert."))

    # zuletzt eingebaut = läuft als Erstes: fremde Netze und unverschlüsselte Zugriffe gar nicht erst bedienen
    netaccess.install(app, cfg.allowed_nets, cfg.require_https, cfg.public_url, settings=lambda: db.get_settings(conn))
    return app


class RedactPhonebookToken(logging.Filter):
    """Geheimen Teil der Telefonbuch-Adresse aus dem Zugriffsprotokoll (uvicorn.access) heraushalten."""

    PATTERN = re.compile(r"(/telefonbuch/abruf/)[^/?\s]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self.PATTERN.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.msg, str):
            record.msg = self.PATTERN.sub(r"\1***", record.msg)
        return True


def log_config() -> dict:
    """uvicorns Protokoll-Einstellungen, Zugriffsprotokoll ohne Telefonbuch-Geheimnis."""
    import copy

    from uvicorn.config import LOGGING_CONFIG

    conf = copy.deepcopy(LOGGING_CONFIG)
    conf.setdefault("filters", {})["redact_phonebook"] = {"()": RedactPhonebookToken}
    conf["handlers"]["access"].setdefault("filters", []).append("redact_phonebook")
    return conf


def build_asgi(cfg: Config | None = None):
    """App samt Auswertung der Proxy-Header – nur für die eingetragenen Proxys.

    Die Header X-Forwarded-For/-Proto bestimmen Absenderadresse und HTTPS. Von allen anderen
    Absendern werden sie ignoriert; so kann niemand im Netz localhost oder HTTPS vortäuschen.
    """
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    cfg = cfg or from_env()
    proxies = netaccess.parse_trusted_proxies(cfg.trusted_proxies)
    app = ProxyHeadersMiddleware(create_app(cfg), trusted_hosts=proxies)
    if cfg.backend_proxy_only:  # außen herum: prüft die echte Gegenstelle, bevor Proxy-Header zählen
        app = netaccess.BackendGuard(app, proxies)
    return app


def main() -> None:  # pragma: no cover
    import os

    import uvicorn

    uvicorn.run(build_asgi(), host=os.environ.get("HOMEPBX_LISTEN", "0.0.0.0"),
                port=int(os.environ.get("HOMEPBX_PORT", "8080")),
                proxy_headers=False,  # übernimmt build_asgi, nur für die eingetragenen Proxys
                log_config=log_config())


if __name__ == "__main__":  # pragma: no cover
    main()
