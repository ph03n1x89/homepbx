"""Anmeldung und Benutzerverwaltung.

- Passwörter: scrypt mit zufälligem Salz, nur der Hash wird gespeichert.
- Sitzungen: zufälliges Token im Cookie (HttpOnly, SameSite=Lax, Secure bei HTTPS),
  in der Datenbank nur als SHA-256-Hash. Abmeldung nach 12 Stunden ohne Aktivität.
- Schutz gegen fremde Seiten: POST nur, wenn Origin/Referer (falls vorhanden) zur eigenen Adresse passt.
- Bremse gegen Durchprobieren: nach 5 Fehlversuchen je Benutzer/Adresse wachsende Wartezeit.
- Zwei-Faktor (freiwillig je Benutzer): nach dem Passwort ein Code aus der Authenticator-App
  oder ein Notfall-Code (siehe totp.py). Notschalter: homepbx zwei-faktor-aus NAME.
- Rollen: Administratoren dürfen alles. Benutzer (is_admin = 0) gehören zu einem Telefon und
  dürfen nur „Mein Telefon“ (eigene Anrufe, Mailbox, Nicht stören, Umleitung) und „Mein Zugang“.
  Das prüft die Anmelde-Middleware für jede Anfrage (alles andere: 403), nicht nur das Menü.
- Ersteinrichtung: Den ersten Zugang darf nur anlegen, wer den einmaligen Einrichtungsschlüssel
  kennt. Er liegt nur im Container (setup.key im Datenverzeichnis, lesbar für root und die App)
  und wird nach der Einrichtung gelöscht. Wer im Netz zuerst die Seite öffnet, kann die Anlage
  so nicht übernehmen.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import db, i18n, totp
from .i18n import N_, _

COOKIE = "homepbx_session"
IDLE_SECONDS = 12 * 3600
MIN_PASSWORD = 10
# /telefonbuch/abruf/: Abruf durch die Telefone, geschützt durch den geheimen Teil der Adresse
PUBLIC_PATHS = ("/static/", "/login", "/einrichten", "/favicon.ico", "/telefonbuch/abruf/", "/sprache/")
USERNAME_RULE = N_("Benutzername: 2–40 Zeichen, nur Buchstaben, Ziffern und . _ - @")
# Was die Rolle „Benutzer“ aufrufen darf (genau diese Pfade oder darunter); alles andere nur Administratoren
USER_PATHS = ("/mein-telefon", "/konto", "/abmelden")
ROLES = {"admin": N_("Administrator"), "benutzer": N_("Benutzer")}

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


# ---------------------------------------------------------------- Passwörter

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                              dklen=len(bytes.fromhex(digest)))
        return hmac.compare_digest(calc.hex(), digest)
    except (ValueError, TypeError):
        return False


def password_problem(password: str, confirm: str | None = None) -> str | None:
    if len(password) < MIN_PASSWORD:
        return _("Das Passwort muss mindestens %(n)s Zeichen lang sein.", n=MIN_PASSWORD)
    if confirm is not None and password != confirm:
        return _("Die beiden Passwörter stimmen nicht überein.")
    return None


# Hash zum Vergleichen, wenn der Benutzer nicht existiert (gleiche Laufzeit)
_DUMMY_HASH = hash_password(secrets.token_hex(8))


# ---------------------------------------------------------------- Bremse

@dataclass
class Throttle:
    failures: dict = field(default_factory=dict)  # key -> (anzahl, gesperrt_bis)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def wait_seconds(self, key: str) -> int:
        with self.lock:
            count, until = self.failures.get(key, (0, 0.0))
        return max(0, int(until - time.time() + 0.999))

    def fail(self, key: str) -> None:
        with self.lock:
            count, _unused = self.failures.get(key, (0, 0.0))
            count += 1
            delay = 0 if count < 5 else min(900, 30 * 2 ** (count - 5))
            self.failures[key] = (count, time.time() + delay)

    def reset(self, key: str) -> None:
        with self.lock:
            self.failures.pop(key, None)


# ---------------------------------------------------------------- Sitzungen

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int, password_hash: str | None = None) -> str | None:
    """Sitzung anlegen. Mit password_hash nur, solange das Konto noch dieses Passwort hat und aktiv ist.

    Die Prüfung steckt im INSERT selbst: Ein Passwort-Reset (UPDATE, danach Sitzungen löschen) kann
    so weder vor noch zwischen diesen Schritten eine Sitzung mit dem alten Passwort übrig lassen.
    """
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    if password_hash is None:
        conn.execute("INSERT INTO session(token_hash, user_id, created, last_seen) VALUES (?,?,?,?)",
                     (_token_hash(token), user_id, now, now))
    else:
        cur = conn.execute("INSERT INTO session(token_hash, user_id, created, last_seen) "
                           "SELECT ?, id, ?, ? FROM app_user WHERE id = ? AND password_hash = ? AND enabled = 1",
                           (_token_hash(token), now, now, user_id, password_hash))
        if cur.rowcount != 1:
            conn.commit()
            return None
    conn.execute("DELETE FROM session WHERE last_seen < ?", (now - IDLE_SECONDS,))
    conn.execute("UPDATE app_user SET last_login = ? WHERE id = ?", (now, user_id))
    conn.commit()
    return token


def session_user(conn: sqlite3.Connection, token: str | None) -> dict | None:
    if not token:
        return None
    now = int(time.time())
    row = db.row(conn, "SELECT u.*, s.last_seen FROM session s JOIN app_user u ON u.id = s.user_id "
                       "WHERE s.token_hash = ?", (_token_hash(token),))
    if not row or not row["enabled"] or row["last_seen"] < now - IDLE_SECONDS:
        return None
    if now - row["last_seen"] > 60:
        conn.execute("UPDATE session SET last_seen = ? WHERE token_hash = ?", (now, _token_hash(token)))
        conn.commit()
    return row


def end_session(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM session WHERE token_hash = ?", (_token_hash(token),))
        conn.commit()


def end_user_sessions(conn: sqlite3.Connection, user_id: int, keep: str | None = None) -> None:
    if keep:
        conn.execute("DELETE FROM session WHERE user_id = ? AND token_hash != ?", (user_id, _token_hash(keep)))
    else:
        conn.execute("DELETE FROM session WHERE user_id = ?", (user_id,))
    conn.commit()


def user_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM app_user").fetchone()[0]


def user_may_open(user: dict, path: str) -> bool:
    """Darf dieser Benutzer die Seite öffnen? Administratoren alles, Benutzer nur USER_PATHS."""
    if user["is_admin"]:
        return True
    return any(path == p or path.startswith(p + "/") for p in USER_PATHS)


def create_user(conn: sqlite3.Connection, username: str, password: str, is_admin: int = 1,
                extension_id: int | None = None) -> int:
    uid = conn.execute("INSERT INTO app_user(username, password_hash, is_admin, extension_id, extension_since) "
                       "VALUES (?,?,?,?,?)",
                       (username, hash_password(password), is_admin, extension_id,
                        int(time.time()) if extension_id else 0)).lastrowid
    conn.commit()
    return uid


def create_first_user(conn: sqlite3.Connection, username: str, password: str) -> int | None:
    """Ersten Benutzer anlegen – nur, wenn es noch keinen gibt (in einem Schritt, auch bei parallelen Anfragen)."""
    cur = conn.execute("INSERT INTO app_user(username, password_hash, is_admin) "
                       "SELECT ?, ?, 1 WHERE NOT EXISTS (SELECT 1 FROM app_user)",
                       (username, hash_password(password)))
    conn.commit()
    return cur.lastrowid if cur.rowcount == 1 else None


# ---------------------------------------------------------------- Einrichtungsschlüssel

# ohne leicht verwechselbare Zeichen (0/O, 1/I/L); 16 Zeichen = 80 Bit
_KEY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_setup_key() -> str:
    raw = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(16))
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def _normalize_key(key: str) -> str:
    return "".join(c for c in (key or "").upper() if c.isalnum())


def ensure_setup_key(path: Path) -> str:
    """Einrichtungsschlüssel lesen oder einmalig anlegen (Datei nur für den Eigentümer lesbar)."""
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        pass
    key = new_setup_key()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:  # gleichzeitig von anderer Stelle angelegt
        return path.read_text().strip()
    with os.fdopen(fd, "w") as fh:
        fh.write(key + "\n")
    return key


def check_setup_key(path: Path, given: str) -> bool:
    try:
        expected = _normalize_key(path.read_text())
    except OSError:
        return False
    return bool(expected) and hmac.compare_digest(expected.encode(), _normalize_key(given).encode())


def remove_setup_key(path: Path | None) -> None:
    if path:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def valid_username(name: str) -> bool:
    return 2 <= len(name) <= 40 and all(c.isalnum() or c in "._-@" for c in name)


# ---------------------------------------------------------------- Einbau in die App

def _is_https(request: Request) -> bool:
    return request.url.scheme == "https"


def _same_origin(request: Request) -> bool:
    """Origin bzw. Referer muss – falls der Browser ihn schickt – zur angefragten Adresse passen."""
    host = request.headers.get("host", "")
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if value:
            if value == "null":
                return False
            return urlsplit(value).netloc == host
    return True


def disable_totp(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute("UPDATE app_user SET totp_secret = '', totp_recovery = '', totp_last_step = 0 WHERE id = ?",
                 (user_id,))
    conn.commit()


TOTP_COOKIE = "homepbx_2fa"
TOTP_PENDING_SECONDS = 300
TOTP_MAX_TRIES = 5


def install(app, conn: sqlite3.Connection, render, setup_key_file: Path, vault=None,
            set_language=None) -> None:
    """set_language(request, user): legt die Sprache der Anfrage fest (vor jeder Ausgabe)."""
    set_language = set_language or (lambda request, user: None)
    throttle = Throttle()
    setup_lock = threading.Lock()
    totp_lock = threading.Lock()
    pending_logins: dict = {}   # Hash des Cookie-Tokens -> {user_id, next, until, tries}
    pending_setups: dict = {}   # user_id -> (Geheimnis, gültig bis)
    if user_count(conn) == 0:
        ensure_setup_key(setup_key_file)
    else:
        remove_setup_key(setup_key_file)  # Reste einer früheren Einrichtung

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        path = request.url.path
        set_language(request, None)
        if request.method == "POST" and not _same_origin(request):
            return Response(_("Anfrage von fremder Seite abgelehnt."), status_code=403)
        if path.startswith(PUBLIC_PATHS):
            request.state.user = None
            return await call_next(request)
        user = session_user(conn, request.cookies.get(COOKIE))
        set_language(request, user)
        if not user:
            if user_count(conn) == 0:
                return RedirectResponse("/einrichten", status_code=303)
            nxt = path + (("?" + request.url.query) if request.url.query else "")
            return RedirectResponse("/login?next=" + quote(nxt), status_code=303)
        request.state.user = user
        if not user_may_open(user, path):
            if path == "/":  # Startseite für Benutzer ist ihr Telefon
                return RedirectResponse("/mein-telefon", status_code=303)
            resp = render(request, "forbidden.html")
            resp.status_code = 403
            resp.headers["Cache-Control"] = "no-store"
            return resp
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    def _login_response(request: Request, user_id: int, nxt: str,
                        password_hash: str | None = None) -> RedirectResponse | None:
        token = create_session(conn, user_id, password_hash)
        if token is None:
            return None
        target = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
        resp = RedirectResponse(target, status_code=303)
        resp.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=_is_https(request),
                        max_age=IDLE_SECONDS, path="/")
        return resp

    # ------------------------------------------------------------ erster Start
    @app.get("/einrichten", response_class=HTMLResponse)
    def setup_page(request: Request):
        if user_count(conn) > 0:
            return RedirectResponse("/login", status_code=303)
        ensure_setup_key(setup_key_file)
        return render(request, "setup.html", error=None, username="admin", bare=True,
                      key_file=str(setup_key_file))

    @app.post("/einrichten")
    def setup_save(request: Request, username: str = Form(...), password: str = Form(...),
                   password2: str = Form(...), setup_key: str = Form("")):
        if user_count(conn) > 0:
            return RedirectResponse("/login", status_code=303)
        username = username.strip()

        def again(problem: str):
            return render(request, "setup.html", error=problem, username=username, bare=True,
                          key_file=str(setup_key_file))

        key = f"setup:{request.client.host if request.client else '?'}"
        wait = throttle.wait_seconds(key)
        if wait:
            return again(_("Zu viele Fehlversuche. Bitte %(n)s Sekunden warten.", n=wait))
        if not check_setup_key(setup_key_file, setup_key):
            throttle.fail(key)
            return again(_("Der Einrichtungsschlüssel stimmt nicht."))
        problem = None if valid_username(username) else _(USERNAME_RULE)
        problem = problem or password_problem(password, password2)
        if problem:
            return again(problem)
        with setup_lock:
            uid = create_first_user(conn, username, password)
            if uid is None:  # jemand war schneller
                return RedirectResponse("/login", status_code=303)
            remove_setup_key(setup_key_file)
        throttle.reset(key)
        return _login_response(request, uid, "/")

    # ------------------------------------------------------------ Anmeldung
    @app.api_route("/login", methods=["GET", "HEAD"], response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        if user_count(conn) == 0:
            return RedirectResponse("/einrichten", status_code=303)
        return render(request, "login.html", error=None, next=next, username="", bare=True)

    @app.post("/login")
    def login(request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/")):
        username = username.strip()
        ip = request.client.host if request.client else "?"
        keys = [f"u:{username.lower()}", f"ip:{ip}"]
        wait = max(throttle.wait_seconds(k) for k in keys)
        if wait:
            return render(request, "login.html", error=_("Zu viele Fehlversuche. Bitte %(n)s Sekunden warten.", n=wait),
                          next=next, username=username, bare=True)
        user = db.row(conn, "SELECT * FROM app_user WHERE username = ?", (username,))
        ok = verify_password(password, user["password_hash"] if user else _DUMMY_HASH)
        if not (user and ok and user["enabled"]):
            for k in keys:
                throttle.fail(k)
            return render(request, "login.html", error=_("Benutzername oder Passwort ist falsch."),
                          next=next, username=username, bare=True)
        for k in keys:
            throttle.reset(k)
        if user["totp_secret"]:
            return _ask_code(request, user["id"], next, user["password_hash"])
        resp = _login_response(request, user["id"], next, user["password_hash"])
        if resp is None:  # Passwort wurde gerade geändert
            return render(request, "login.html", error=_("Benutzername oder Passwort ist falsch."),
                          next=next, username=username, bare=True)
        return resp

    def _ask_code(request: Request, user_id: int, nxt: str, password_hash: str):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with totp_lock:
            for k in [k for k, v in pending_logins.items() if v["until"] < now]:
                pending_logins.pop(k)
            # Passwort-Stand merken: Nach einem Reset gilt die halbe Anmeldung nicht mehr –
            # auch nicht, wenn das Passwort über die Kommandozeile (anderer Prozess) gesetzt wurde.
            pending_logins[_token_hash(token)] = {"user_id": user_id, "next": nxt, "pw": password_hash,
                                                  "until": now + TOTP_PENDING_SECONDS, "tries": 0}
        resp = render(request, "login_code.html", error=None, bare=True)
        resp.set_cookie(TOTP_COOKIE, token, httponly=True, samesite="strict", secure=_is_https(request),
                        max_age=TOTP_PENDING_SECONDS, path="/login")
        return resp

    def _consume_second_factor(user_id: int, code: str, password_hash: str | None = None) -> bool:
        """Code aus der App oder Notfall-Code prüfen und in der Datenbank verbrauchen.

        Erfolg nur, wenn das UPDATE genau eine Zeile ändert: Es greift nur, solange der gelesene Stand
        (Geheimnis, letzter Zeitschritt bzw. Liste der Notfall-Codes) noch gilt. Zwei gleichzeitige
        Anfragen mit demselben Code können so nicht beide durchkommen; ein inzwischen geändertes
        Konto (2FA aus, neue Codes, gesperrt) ebenfalls nicht.
        """
        if vault is None:
            return False
        user = db.row(conn, "SELECT * FROM app_user WHERE id = ?", (user_id,))
        if not user or not user["enabled"] or not user["totp_secret"]:
            return False
        if password_hash is not None and user["password_hash"] != password_hash:
            return False  # Passwort inzwischen geändert
        pw = user["password_hash"]
        step = totp.verify(vault.decrypt(user["totp_secret"]), code, user["totp_last_step"])
        if step is not None:
            cur = conn.execute("UPDATE app_user SET totp_last_step = ? WHERE id = ? AND enabled = 1 "
                               "AND totp_secret = ? AND totp_last_step < ? AND password_hash = ?",
                               (step, user_id, user["totp_secret"], step, pw))
            conn.commit()
            return cur.rowcount == 1
        rest = totp.use_recovery_code(user["totp_recovery"], code)
        if rest is not None:
            cur = conn.execute("UPDATE app_user SET totp_recovery = ? WHERE id = ? AND enabled = 1 "
                               "AND totp_secret = ? AND totp_recovery = ? AND password_hash = ?",
                               (rest, user_id, user["totp_secret"], user["totp_recovery"], pw))
            conn.commit()
            return cur.rowcount == 1
        return False

    @app.post("/login/code")
    def login_code(request: Request, code: str = Form("")):
        token_key = _token_hash(request.cookies.get(TOTP_COOKIE) or "")
        # Die ausstehende Anmeldung wird für die Dauer der Prüfung herausgenommen: Eine zweite,
        # gleichzeitige Anfrage mit demselben Cookie findet sie nicht und kann nichts abschließen.
        with totp_lock:
            entry = pending_logins.pop(token_key, None)
        if entry and entry["until"] < time.time():
            entry = None

        def restart(error: str):
            resp = render(request, "login.html", error=error, next="/", username="", bare=True)
            resp.delete_cookie(TOTP_COOKIE, path="/login")
            return resp

        if not entry:
            return restart(_("Zeit abgelaufen. Bitte noch einmal anmelden."))
        key = f"2fa:{entry['user_id']}"
        wait = throttle.wait_seconds(key)
        if wait:
            with totp_lock:
                pending_logins[token_key] = entry
            return render(request, "login_code.html", error=_("Zu viele Fehlversuche. Bitte %(n)s Sekunden warten.", n=wait),
                          bare=True)
        if _consume_second_factor(entry["user_id"], code, entry["pw"]):
            throttle.reset(key)
            resp = _login_response(request, entry["user_id"], entry["next"], entry["pw"])
            if resp is None:
                return restart(_("Das Passwort wurde inzwischen geändert. Bitte neu anmelden."))
            resp.delete_cookie(TOTP_COOKIE, path="/login")
            return resp
        if db.row(conn, "SELECT 1 FROM app_user WHERE id = ? AND password_hash = ? AND enabled = 1",
                  (entry["user_id"], entry["pw"])) is None:
            return restart(_("Das Passwort wurde inzwischen geändert. Bitte neu anmelden."))
        throttle.fail(key)
        entry["tries"] += 1
        if entry["tries"] >= TOTP_MAX_TRIES:
            return restart(_("Zu viele falsche Codes. Bitte noch einmal anmelden."))
        with totp_lock:
            pending_logins[token_key] = entry
        return render(request, "login_code.html", error=_("Der Code stimmt nicht."), bare=True)

    @app.post("/abmelden")
    def logout(request: Request):
        end_session(conn, request.cookies.get(COOKIE))
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ------------------------------------------------------------ eigenes Konto
    def _account(request: Request, error: str | None = None):
        u = request.state.user
        return render(request, "account.html", error=error, totp_on=bool(u["totp_secret"]),
                      recovery_left=totp.recovery_left(u["totp_recovery"]))

    @app.get("/konto", response_class=HTMLResponse)
    def account(request: Request):
        return _account(request)

    # ------------------------------------------------------------ Zwei-Faktor
    def _setup_page(request: Request, secret: str, error: str | None = None):
        uri = totp.otpauth_uri(secret, request.state.user["username"])
        return render(request, "totp_setup.html", error=error, qr=totp.qr_svg(uri), secret=totp.group(secret))

    @app.get("/konto/zwei-faktor", response_class=HTMLResponse)
    def totp_setup(request: Request):
        u = request.state.user
        if u["totp_secret"]:
            return RedirectResponse("/konto", status_code=303)
        secret = totp.new_secret()
        with totp_lock:
            pending_setups[u["id"]] = (secret, time.time() + 900)
        return _setup_page(request, secret)

    @app.post("/konto/zwei-faktor", response_class=HTMLResponse)
    def totp_setup_save(request: Request, code: str = Form(""), current: str = Form("")):
        u = request.state.user
        with totp_lock:
            secret, until = pending_setups.get(u["id"], ("", 0.0))
        if not secret or until < time.time() or u["totp_secret"]:
            return RedirectResponse("/konto/zwei-faktor", status_code=303)
        if not verify_password(current, u["password_hash"]):
            return _setup_page(request, secret, _("Das Passwort stimmt nicht."))
        step = totp.verify(secret, code)
        if step is None:
            return _setup_page(request, secret, _("Der Code stimmt nicht. Uhrzeit am Handy prüfen und den aktuellen Code eingeben."))
        codes, stored = totp.new_recovery_codes()
        conn.execute("UPDATE app_user SET totp_secret = ?, totp_last_step = ?, totp_recovery = ? WHERE id = ?",
                     (vault.encrypt(secret), step, stored, u["id"]))
        conn.commit()
        with totp_lock:
            pending_setups.pop(u["id"], None)
        end_user_sessions(conn, u["id"], keep=request.cookies.get(COOKIE))
        return render(request, "totp_codes.html", codes=codes, new=True)

    @app.post("/konto/zwei-faktor/notfallcodes", response_class=HTMLResponse)
    def totp_new_codes(request: Request, current: str = Form("")):
        u = request.state.user
        if not u["totp_secret"]:
            return RedirectResponse("/konto", status_code=303)
        if not verify_password(current, u["password_hash"]):
            return _account(request, _("Das Passwort stimmt nicht."))
        codes, stored = totp.new_recovery_codes()
        conn.execute("UPDATE app_user SET totp_recovery = ? WHERE id = ?", (stored, u["id"]))
        conn.commit()
        return render(request, "totp_codes.html", codes=codes, new=False)

    @app.post("/konto/zwei-faktor/aus")
    def totp_off(request: Request, current: str = Form(""), code: str = Form("")):
        u = request.state.user
        if not verify_password(current, u["password_hash"]):
            return _account(request, _("Das Passwort stimmt nicht."))
        if not _consume_second_factor(u["id"], code):
            return _account(request, _("Der Code stimmt nicht."))
        disable_totp(conn, u["id"])
        return RedirectResponse("/konto?msg=" + quote(_("Zwei-Faktor-Anmeldung ist ausgeschaltet.")), status_code=303)

    @app.post("/konto")
    def account_save(request: Request, current: str = Form(...), password: str = Form(...),
                     password2: str = Form(...)):
        user = request.state.user
        if not verify_password(current, user["password_hash"]):
            return _account(request, _("Das aktuelle Passwort stimmt nicht."))
        problem = password_problem(password, password2)
        if problem:
            return _account(request, problem)
        conn.execute("UPDATE app_user SET password_hash = ? WHERE id = ?", (hash_password(password), user["id"]))
        conn.commit()
        end_user_sessions(conn, user["id"], keep=request.cookies.get(COOKIE))
        return RedirectResponse("/konto?msg=" + quote(_("Passwort geändert. Andere Sitzungen wurden abgemeldet.")),
                                status_code=303)

    # ------------------------------------------------------------ Benutzerverwaltung
    def _users() -> list[dict]:
        rows = db.rows(conn, "SELECT u.id, u.username, u.is_admin, u.enabled, u.created_at, u.last_login, "
                             "u.extension_id, u.totp_secret != '' AS totp_on, "
                             "e.internal_number AS ext_number, e.name AS ext_name "
                             "FROM app_user u LEFT JOIN extension e ON e.id = u.extension_id ORDER BY u.username")
        for r in rows:
            r["last_login_text"] = i18n.fmt_date(datetime.fromtimestamp(r["last_login"])) \
                if r["last_login"] else _("noch nie")
        return rows

    def _back(msg: str, url: str = "/benutzer") -> RedirectResponse:
        return RedirectResponse(url + "?msg=" + quote(msg), status_code=303)

    def _active_admins(exclude: int | None = None) -> int:
        return conn.execute("SELECT COUNT(*) FROM app_user WHERE enabled = 1 AND is_admin = 1 AND id != ?",
                            (exclude or 0,)).fetchone()[0]

    def _phones() -> list[dict]:
        return db.rows(conn, "SELECT id, internal_number, name FROM extension ORDER BY internal_number")

    def _role_values(role: str, extension_id: str) -> tuple[int, int | None] | str:
        """Formularwerte prüfen -> (is_admin, extension_id) oder Fehlertext."""
        if role not in ROLES:
            return _("Bitte eine Rolle wählen.")
        ext = None
        if extension_id.strip():
            try:
                ext = int(extension_id)
            except ValueError:
                return _("Dieses Telefon gibt es nicht.")
            if not db.row(conn, "SELECT id FROM extension WHERE id = ?", (ext,)):
                return _("Dieses Telefon gibt es nicht.")
        if role == "benutzer" and ext is None:
            return _("Ein Benutzer braucht ein Telefon, das ihm gehört.")
        return (1 if role == "admin" else 0), ext

    @app.get("/benutzer", response_class=HTMLResponse)
    def users_page(request: Request):
        return render(request, "users.html", users=_users(), phones=_phones(), roles=ROLES)

    @app.get("/benutzer/{user_id}", response_class=HTMLResponse)
    def user_edit(request: Request, user_id: int):
        u = next((x for x in _users() if x["id"] == user_id), None)
        if not u:
            return _back(_("Benutzer nicht gefunden."))
        return render(request, "user_form.html", u=u, phones=_phones())

    @app.post("/benutzer")
    def user_create(request: Request, username: str = Form(...), password: str = Form(...),
                    password2: str = Form(...), role: str = Form("admin"), extension_id: str = Form("")):
        username = username.strip()
        if not valid_username(username):
            return _back(_(USERNAME_RULE))
        problem = password_problem(password, password2)
        if problem:
            return _back(problem)
        values = _role_values(role, extension_id)
        if isinstance(values, str):
            return _back(values)
        try:
            create_user(conn, username, password, *values)
        except sqlite3.IntegrityError:
            return _back(_("Den Benutzer „%(name)s“ gibt es schon.", name=username))
        if role == "admin":
            return _back(_("Administrator „%(name)s“ angelegt.", name=username))
        return _back(_("Benutzer „%(name)s“ angelegt.", name=username))

    @app.post("/benutzer/{user_id}/rolle")
    def user_role(request: Request, user_id: int, role: str = Form(""), extension_id: str = Form("")):
        u = db.row(conn, "SELECT * FROM app_user WHERE id = ?", (user_id,))
        if not u:
            return _back(_("Benutzer nicht gefunden."))
        here = f"/benutzer/{user_id}"
        values = _role_values(role, extension_id)
        if isinstance(values, str):
            return _back(values, here)
        is_admin, ext = values
        if u["is_admin"] and not is_admin:
            if u["id"] == request.state.user["id"]:
                return _back(_("Du kannst dir nicht selbst die Administrator-Rechte nehmen."), here)
            if u["enabled"] and _active_admins(exclude=u["id"]) == 0:
                return _back(_("Es muss mindestens ein aktiver Administrator bleiben."), here)
        if ext != u["extension_id"]:
            # anderes Telefon: Anrufliste unter „Mein Telefon“ beginnt neu
            conn.execute("UPDATE app_user SET extension_id = ?, extension_since = ? WHERE id = ?",
                         (ext, int(time.time()) if ext else 0, user_id))
        conn.execute("UPDATE app_user SET is_admin = ? WHERE id = ?", (is_admin, user_id))
        conn.commit()
        return _back(_("Gespeichert: „%(name)s“ ist %(role)s.", name=u["username"], role=_(ROLES[role])), here)

    @app.post("/benutzer/{user_id}/passwort")
    def user_password(user_id: int, password: str = Form(...), password2: str = Form(...)):
        problem = password_problem(password, password2)
        if problem:
            return _back(problem, f"/benutzer/{user_id}")
        conn.execute("UPDATE app_user SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))
        conn.commit()
        end_user_sessions(conn, user_id)
        return _back(_("Passwort gesetzt. Der Benutzer muss sich neu anmelden."), f"/benutzer/{user_id}")

    @app.post("/benutzer/{user_id}/zwei-faktor-aus")
    def user_totp_off(request: Request, user_id: int):
        if user_id == request.state.user["id"]:
            return _back(_("Die eigene Zwei-Faktor-Anmeldung bitte unter „Mein Zugang“ ausschalten."))
        disable_totp(conn, user_id)
        end_user_sessions(conn, user_id)
        return _back(_("Zwei-Faktor-Anmeldung für den Benutzer ausgeschaltet. Er kann sie neu einrichten."))

    @app.post("/benutzer/{user_id}/sperren")
    def user_toggle(request: Request, user_id: int):
        u = db.row(conn, "SELECT * FROM app_user WHERE id = ?", (user_id,))
        if not u:
            return _back(_("Benutzer nicht gefunden."))
        if u["id"] == request.state.user["id"]:
            return _back(_("Du kannst dich nicht selbst sperren."))
        if u["enabled"] and _active_admins(exclude=u["id"]) == 0:
            return _back(_("Der letzte aktive Administrator kann nicht gesperrt werden."))
        conn.execute("UPDATE app_user SET enabled = ? WHERE id = ?", (0 if u["enabled"] else 1, user_id))
        conn.commit()
        if u["enabled"]:
            end_user_sessions(conn, user_id)
        if u["enabled"]:
            return _back(_("Benutzer „%(name)s“ gesperrt.", name=u["username"]))
        return _back(_("Benutzer „%(name)s“ entsperrt.", name=u["username"]))

    @app.post("/benutzer/{user_id}/loeschen")
    def user_delete(request: Request, user_id: int):
        u = db.row(conn, "SELECT * FROM app_user WHERE id = ?", (user_id,))
        if not u:
            return _back(_("Benutzer nicht gefunden."))
        if u["id"] == request.state.user["id"]:
            return _back(_("Du kannst dich nicht selbst löschen."))
        if _active_admins(exclude=u["id"]) == 0:
            return _back(_("Der letzte aktive Administrator kann nicht gelöscht werden."))
        conn.execute("DELETE FROM app_user WHERE id = ?", (user_id,))
        conn.commit()
        return _back(_("Benutzer „%(name)s“ gelöscht.", name=u["username"]))
