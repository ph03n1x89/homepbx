"""SQLite-Datenbank der Verwaltungs-App.

Bewusst ohne ORM: ein Schema, eine Verbindung, kleine Hilfsfunktionen.
Tabellen und Felder folgen docs/datenmodell.md.
"""
from __future__ import annotations

import contextlib
import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS setting (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trunk (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL,
    provider_template TEXT NOT NULL,
    enabled           INTEGER NOT NULL DEFAULT 1,
    auth_username     TEXT NOT NULL DEFAULT '',
    auth_password     TEXT NOT NULL DEFAULT '',   -- verschluesselt (crypto.py)
    overrides         TEXT NOT NULL DEFAULT '{}', -- JSON
    created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS number (
    id          INTEGER PRIMARY KEY,
    trunk_id    INTEGER NOT NULL REFERENCES trunk(id) ON DELETE CASCADE,
    e164        TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL DEFAULT '',
    register    INTEGER NOT NULL DEFAULT 1,
    target_type TEXT NOT NULL DEFAULT 'hangup',
    target_id   INTEGER,
    enabled     INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS extension (
    id                  INTEGER PRIMARY KEY,
    internal_number     TEXT NOT NULL UNIQUE,
    name                TEXT NOT NULL,
    device_kind         TEXT NOT NULL DEFAULT 'other',
    sip_username        TEXT NOT NULL UNIQUE,
    sip_password        TEXT NOT NULL,            -- verschluesselt
    outbound_number_id  INTEGER REFERENCES number(id) ON DELETE SET NULL,
    allow_international INTEGER NOT NULL DEFAULT 0,
    allow_premium       INTEGER NOT NULL DEFAULT 0,
    max_contacts        INTEGER NOT NULL DEFAULT 1,
    ring_seconds        INTEGER NOT NULL DEFAULT 30,
    enabled             INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS ring_group (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    internal_number TEXT UNIQUE,
    strategy        TEXT NOT NULL DEFAULT 'all',   -- all | sequential
    ring_seconds    INTEGER NOT NULL DEFAULT 30,
    fallback_type   TEXT NOT NULL DEFAULT 'hangup',
    fallback_id     INTEGER
);

CREATE TABLE IF NOT EXISTS ring_group_member (
    ring_group_id INTEGER NOT NULL REFERENCES ring_group(id) ON DELETE CASCADE,
    extension_id  INTEGER NOT NULL REFERENCES extension(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ring_group_id, extension_id)
);

CREATE TABLE IF NOT EXISTS external_target (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    number    TEXT NOT NULL,
    via_number_id INTEGER REFERENCES number(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS caller_rule (
    id          INTEGER PRIMARY KEY,
    match       TEXT NOT NULL,              -- 'anonymous' oder Nummernpraefix
    number_id   INTEGER REFERENCES number(id) ON DELETE CASCADE,  -- NULL = alle
    target_type TEXT NOT NULL,
    target_id   INTEGER,
    position    INTEGER NOT NULL DEFAULT 0
);

-- ---------------- Etappe 3
CREATE TABLE IF NOT EXISTS audio (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    filename    TEXT NOT NULL DEFAULT '',     -- ohne Endung, im Ansagen-Verzeichnis
    duration    REAL NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS mailbox (
    id                INTEGER PRIMARY KEY,
    number            TEXT NOT NULL UNIQUE,   -- Postfachnummer, z. B. 800
    name              TEXT NOT NULL,
    pin               TEXT NOT NULL DEFAULT '',   -- verschluesselt
    email             TEXT NOT NULL DEFAULT '',
    attach            INTEGER NOT NULL DEFAULT 1,
    delete_after_mail INTEGER NOT NULL DEFAULT 0,
    greeting_audio_id INTEGER REFERENCES audio(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS announcement (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    audio_id  INTEGER REFERENCES audio(id) ON DELETE SET NULL,
    then_type TEXT NOT NULL DEFAULT 'hangup',
    then_id   INTEGER
);

CREATE TABLE IF NOT EXISTS ivr (
    id                INTEGER PRIMARY KEY,
    name              TEXT NOT NULL,
    audio_id          INTEGER REFERENCES audio(id) ON DELETE SET NULL,
    invalid_audio_id  INTEGER REFERENCES audio(id) ON DELETE SET NULL,
    timeout           INTEGER NOT NULL DEFAULT 5,
    retries           INTEGER NOT NULL DEFAULT 2,
    allow_direct_dial INTEGER NOT NULL DEFAULT 0,
    timeout_type      TEXT NOT NULL DEFAULT 'hangup',
    timeout_id        INTEGER
);

CREATE TABLE IF NOT EXISTS ivr_option (
    ivr_id      INTEGER NOT NULL REFERENCES ivr(id) ON DELETE CASCADE,
    digit       TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id   INTEGER,
    PRIMARY KEY (ivr_id, digit)
);

CREATE TABLE IF NOT EXISTS time_plan (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT 'auto',   -- auto | open | closed
    open_type   TEXT NOT NULL DEFAULT 'hangup',
    open_id     INTEGER,
    closed_type TEXT NOT NULL DEFAULT 'hangup',
    closed_id   INTEGER
);

CREATE TABLE IF NOT EXISTS time_rule (
    id       INTEGER PRIMARY KEY,
    plan_id  INTEGER NOT NULL REFERENCES time_plan(id) ON DELETE CASCADE,
    days     TEXT NOT NULL DEFAULT 'mon&tue&wed&thu&fri',
    start    TEXT NOT NULL DEFAULT '08:00',
    end      TEXT NOT NULL DEFAULT '18:00'
);

CREATE TABLE IF NOT EXISTS app_user (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 1,
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login    INTEGER
);

CREATE TABLE IF NOT EXISTS session (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
    created    INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS fax_target (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL,
    email TEXT NOT NULL
);

-- ---------------- Telefonbuch
CREATE TABLE IF NOT EXISTS contact (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    company    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS contact_number (
    id         INTEGER PRIMARY KEY,
    contact_id INTEGER NOT NULL REFERENCES contact(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL DEFAULT 'mobile',   -- mobile | home | work | other
    e164       TEXT NOT NULL,                    -- +49…
    position   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS contact_number_e164 ON contact_number(e164);

-- ---------------- Sperrliste (AUTOINCREMENT: eine ID wird nie neu vergeben, die Trefferzähler in der
-- AstDB hängen an ihr)
CREATE TABLE IF NOT EXISTS blocked (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,                    -- number | prefix | anonymous
    value      TEXT NOT NULL DEFAULT '',         -- +49… bzw. Anfang +49900, leer bei anonymous
    action     TEXT NOT NULL DEFAULT 'ansage',   -- ansage | besetzt | mailbox
    note       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

# Spalten, die mit Etappe 3 zu bestehenden Tabellen dazukamen
MIGRATIONS = {
    "app_user": {
        "totp_secret": "TEXT NOT NULL DEFAULT ''",      # verschlüsselt; leer = Zwei-Faktor aus
        "totp_last_step": "INTEGER NOT NULL DEFAULT 0",  # zuletzt benutzter Zeitschritt (gegen Wiederholung)
        "totp_recovery": "TEXT NOT NULL DEFAULT ''",     # JSON-Liste der Hashes der Notfall-Codes
        # Rolle „Benutzer“ (is_admin = 0): das eigene Telefon. Bestehende Zugänge sind alle Administratoren
        # (is_admin war bisher immer 1) und behalten das.
        "extension_id": "INTEGER REFERENCES extension(id) ON DELETE SET NULL",
        # Seit wann das Telefon diesem Benutzer gehört (Unix-Zeit). „Mein Telefon“ zeigt nur Anrufe ab
        # diesem Zeitpunkt – wird eine interne Nummer neu vergeben, sieht der Neue nichts vom Vorgänger.
        "extension_since": "INTEGER NOT NULL DEFAULT 0",
        # Sprache der Oberfläche für diesen Benutzer (de, en …); leer = Standard der Anlage bzw. Browser
        "language": "TEXT NOT NULL DEFAULT ''",
    },
    "extension": {
        "noanswer_type": "TEXT NOT NULL DEFAULT 'hangup'",
        "noanswer_id": "INTEGER",
        "mailbox_id": "INTEGER REFERENCES mailbox(id) ON DELETE SET NULL",
    },
}

DEFAULT_SETTINGS = {
    "country_code": "49",
    "area_code": "",                 # z. B. 30 (ohne fuehrende 0)
    "local_nets": "10.0.0.0/8,192.168.0.0/16,172.16.0.0/12",
    "external_address": "",          # DynDNS-Name oder feste IP, leer = keine
    "sip_port": "5060",
    "rtp_start": "10000",
    "rtp_end": "20000",
    "emergency_number_id": "",       # Rufnummer fuer Notrufe 110/112
    "pending_changes": "0",
    "tone_zone": "de",
    "phone_server": "",
    "sip_trace_until": "0",          # Mitschnitt läuft bis (Unix-Zeit)
    "sip_trace_offset": "0",         # Dateigröße beim Start des Mitschnitts              # Adresse, die Telefone als SIP-Server eintragen
    "timezone": "Europe/Berlin",
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_security": "starttls",     # starttls | ssl | none
    "smtp_user": "",
    "smtp_password": "",             # verschluesselt
    "smtp_from": "",
    "alert_email": "",               # Benachrichtigungen (Leitung/Telefon weg) an diese Adresse, leer = aus
    "alert_line_down": "1",          # Warnen, wenn eine Rufnummer abgemeldet ist
    "alert_line_minutes": "5",       # … und zwar so lange
    "alert_line_up": "1",            # Entwarnung, wenn sie wieder angemeldet ist
    "alert_phones": "",              # Telefone (IDs, Komma), deren Ausfall gemeldet wird
    "alert_phone_minutes": "15",
    "alert_phone_up": "1",
    "alert_quiet_from": "",          # Ruhezeit HH:MM–HH:MM: Mails kommen danach, falls noch aktuell
    "alert_quiet_to": "",
    "missed_on": "1",                # Verpasste Anrufe per Mail melden (an alert_email)
    "missed_delay": "2",             # Minuten sammeln, dann eine Mail für alle
    "missed_phones": "",             # nur wenn eines dieser Telefone geklingelt hat (IDs, Komma); leer = alle
    "web_https_only": "0",           # Oberfläche nur per HTTPS (über Reverse-Proxy)
    "web_public_url": "",            # HTTPS-Adresse der Oberfläche, z. B. https://pbx.example.org
    "phonebook_token": "",           # geheimer Teil der Abruf-Adresse für Telefone (leer = noch keiner)
    "block_mailbox_id": "",          # Sperrliste: Mailbox für „still auf die Mailbox“
    "block_audio_id": "",            # Sperrliste: eigene Ansage statt „Kein Anschluss“-Tönen
    "language": "auto",              # Standardsprache der Oberfläche: auto (wie der Browser) | de | en …
    "mail_language": "de",           # Sprache der E-Mails (Mailbox, Fax, Benachrichtigungen)
}


class _Result:
    """Ergebnis einer Abfrage, schon vollständig gelesen (wie ein Cursor nutzbar)."""

    __slots__ = ("_rows", "_pos", "rowcount", "lastrowid")

    def __init__(self, rows: list, rowcount: int, lastrowid):
        self._rows, self._pos, self.rowcount, self.lastrowid = rows, 0, rowcount, lastrowid

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        self._pos += 1
        return self._rows[self._pos - 1]

    def fetchall(self) -> list:
        rest, self._pos = self._rows[self._pos:], len(self._rows)
        return rest

    def __iter__(self):
        return iter(self.fetchall())


class LockedConnection(sqlite3.Connection):
    """Eine Verbindung für alle Threads der Web-App – Zugriffe nacheinander.

    Python-sqlite3 verträgt keine gleichzeitigen Abfragen auf derselben Verbindung (gelegentlich
    „bad parameter or other API misuse“). Jede Abfrage läuft deshalb unter einer Sperre und wird
    sofort vollständig gelesen.
    """

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._lock = threading.RLock()

    def execute(self, sql, params=()):
        with self._lock:
            cur = super().execute(sql, params)
            return _Result(cur.fetchall(), cur.rowcount, cur.lastrowid)

    def executemany(self, sql, seq):
        with self._lock:
            cur = super().executemany(sql, seq)
            return _Result([], cur.rowcount, cur.lastrowid)

    def executescript(self, script):
        with self._lock:
            return super().executescript(script)

    def commit(self):
        with self._lock:
            super().commit()

    def rollback(self):
        with self._lock:
            super().rollback()

    def backup(self, target, **kw):
        other = getattr(target, "_lock", None) or contextlib.nullcontext()
        with self._lock, other:
            super().backup(target, **kw)


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False, factory=LockedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    added = set()
    for table, cols in MIGRATIONS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                added.add(f"{table}.{col}")
    if "app_user.extension_since" in added:
        # Bestehende Zuordnungen: Ab jetzt zählen (vorsichtig – ältere Anrufe könnten von einem
        # Vorgänger mit derselben Nummer stammen). Die Anrufliste der Administratoren bleibt vollständig.
        conn.execute("UPDATE app_user SET extension_since = CAST(strftime('%s','now') AS INTEGER) "
                     "WHERE extension_id IS NOT NULL")
    conn.execute(
        "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(SCHEMA_VERSION),),
    )
    for key, value in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO setting(key, value) VALUES (?, ?)", (key, value))
    conn.commit()


def get_settings(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM setting")}


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO setting(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def mark_pending(conn: sqlite3.Connection, pending: bool = True) -> None:
    set_setting(conn, "pending_changes", "1" if pending else "0")


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params)]


def row(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None
