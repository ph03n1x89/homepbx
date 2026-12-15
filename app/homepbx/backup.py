"""Sicherung und Wiederherstellung der kompletten Konfiguration.

Eine Sicherung ist eine .tar.gz-Datei mit
  manifest.json      Format, Schema-Version, Zeitpunkt
  homepbx.sqlite3    Datenbank (ohne Anmelde-Sitzungen)
  secret.key         Schlüssel für die gespeicherten Passwörter
  sounds/…           hochgeladene Ansagen
Heruntergeladene Sicherungen werden immer mit einem Passwort verschlüsselt (scrypt + Fernet).
Das Passwort ist der einzige Schlüssel: Ohne es lässt sich die Sicherung nicht öffnen.
Ältere, unverschlüsselte Sicherungen lassen sich weiterhin einspielen.

Beim Wiederherstellen werden Passwörter auf den Schlüssel dieser Installation
umgeschlüsselt. Benutzer und Anmeldungen der Oberfläche bleiben, wie sie sind.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from . import db
from .i18n import _

FORMAT = 1
MAGIC = b"HOMEPBX-ENC1\n"
MAX_SIZE = 300 * 1024 * 1024
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
SOUND_SUFFIXES = (".wav", ".sln16")
# verschlüsselte Spalten: (Tabelle, Spalte)
SECRET_COLUMNS = [("trunk", "auth_password"), ("extension", "sip_password"), ("mailbox", "pin")]
SECRET_SETTINGS = ["smtp_password"]
KEEP_TABLES = ["app_user", "session"]  # bleiben beim Wiederherstellen unverändert
# Einstellungen der laufenden Anlage, die eine (womöglich ältere) Sicherung nicht ändern darf:
# Zugriffsregeln der Oberfläche und lokaler Zustand
LOCAL_SETTINGS = ["web_https_only", "web_public_url", "pending_changes", "sip_trace_until", "sip_trace_offset",
                  # Abruf-Adresse der Telefone: eine früher gesperrte Adresse darf eine alte Sicherung
                  # nicht wiederbeleben; die Telefone dieser Anlage rufen weiter ab.
                  "phonebook_token"]


MIN_PASSWORD = 10


class BackupError(Exception):
    def __init__(self, msg: str = "", old_state_active: bool = False):
        super().__init__(msg)
        self.old_state_active = old_state_active


def password_problem(password: str, repeat: str) -> str | None:
    """Fehlertext, wenn das Passwort für eine neue Sicherung nicht taugt."""
    if not password:
        return _("Bitte ein Passwort für die Sicherung vergeben. Ohne Passwort stünden alle Zugangsdaten lesbar in der Datei.")
    if password != repeat:
        return _("Die beiden Passwörter stimmen nicht überein.")
    if len(password) < MIN_PASSWORD:
        return _("Das Passwort für die Sicherung braucht mindestens %(n)s Zeichen.", n=MIN_PASSWORD)
    return None


def encrypt(data: bytes, password: str) -> bytes:
    if not password:
        raise BackupError(_("Ohne Passwort wird nichts verschlüsselt."))
    if is_encrypted(data):
        raise BackupError(_("Die Sicherung ist schon verschlüsselt."))
    salt = secrets.token_bytes(16)
    return MAGIC + salt + Fernet(_key_from_password(password, salt)).encrypt(data)


def _key_from_password(password: str, salt: bytes) -> bytes:
    raw = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
    return base64.urlsafe_b64encode(raw)


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mtime: float) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), int(mtime), 0o600
    tar.addfile(info, io.BytesIO(data))


def create(conn: sqlite3.Connection, key_file: Path, sounds_dir: Path, password: str = "") -> bytes:
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "homepbx.sqlite3"
        dst = sqlite3.connect(copy)
        conn.commit()
        conn.backup(dst)
        dst.execute("DELETE FROM session")
        dst.commit()
        dst.execute("VACUUM")
        dst.close()
        schema = db.row(conn, "SELECT value FROM meta WHERE key = 'schema_version'")
        manifest = {"app": "HomePBX", "format": FORMAT, "schema": int(schema["value"]) if schema else db.SCHEMA_VERSION,
                    "created": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            _add_bytes(tar, "manifest.json", json.dumps(manifest, indent=2).encode(), now)
            _add_bytes(tar, "homepbx.sqlite3", copy.read_bytes(), now)
            _add_bytes(tar, "secret.key", Path(key_file).read_bytes(), now)
            if sounds_dir.is_dir():
                for f in sorted(sounds_dir.iterdir()):
                    if f.is_file() and f.suffix in SOUND_SUFFIXES and SAFE_NAME.match(f.name):
                        _add_bytes(tar, f"sounds/{f.name}", f.read_bytes(), f.stat().st_mtime)
        data = buf.getvalue()
    if password:
        data = encrypt(data, password)
    return data


def is_encrypted(data: bytes) -> bool:
    return data.startswith(MAGIC)


def _unpack(data: bytes, password: str) -> dict:
    if is_encrypted(data):
        if not password:
            raise BackupError(_("Die Sicherung ist mit einem Passwort geschützt. Bitte das Passwort eingeben."))
        salt = data[len(MAGIC):len(MAGIC) + 16]
        try:
            data = Fernet(_key_from_password(password, salt)).decrypt(data[len(MAGIC) + 16:])
        except InvalidToken:
            raise BackupError(_("Das Passwort passt nicht zu dieser Sicherung.")) from None
    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError):
        raise BackupError(_("Die Datei ist keine HomePBX-Sicherung.")) from None
    out: dict = {"sounds": {}}
    with tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            if m.name in ("manifest.json", "homepbx.sqlite3", "secret.key"):
                out[m.name] = tar.extractfile(m).read()
            elif m.name.startswith("sounds/"):
                name = m.name[len("sounds/"):]
                if SAFE_NAME.match(name) and name.endswith(SOUND_SUFFIXES):
                    out["sounds"][name] = tar.extractfile(m).read()
    for need in ("manifest.json", "homepbx.sqlite3", "secret.key"):
        if need not in out:
            raise BackupError(_("Die Datei ist keine vollständige HomePBX-Sicherung."))
    try:
        manifest = json.loads(out["manifest.json"])
    except ValueError:
        raise BackupError(_("Die Sicherung ist beschädigt (manifest.json).")) from None
    if manifest.get("app") != "HomePBX" or manifest.get("format") != FORMAT:
        raise BackupError(_("Die Datei ist keine HomePBX-Sicherung."))
    if int(manifest.get("schema", 0)) > db.SCHEMA_VERSION:
        raise BackupError(_("Die Sicherung stammt von einer neueren HomePBX-Version. Bitte zuerst HomePBX aktualisieren."))
    out["manifest"] = manifest
    return out


def inspect(data: bytes, password: str = "") -> dict:
    """Kurzinfo über eine Sicherung (für die Bestätigung)."""
    parts = _unpack(data, password)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "x.sqlite3"
        path.write_bytes(parts["homepbx.sqlite3"])
        c = _open_archive_db(path)
        try:
            have = _tables(c)
            counts = {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] if t in have else 0
                      for t in ("number", "extension", "mailbox", "ivr")}
        except sqlite3.DatabaseError:
            raise BackupError(_("Die Datenbank in der Sicherung ist beschädigt.")) from None
        finally:
            c.close()
    return {"created": parts["manifest"].get("created", "?"), "sounds": len(parts["sounds"]),
            "encrypted": is_encrypted(data), **counts}


def _open_archive_db(path: Path) -> sqlite3.Connection:
    """Datenbank aus der Sicherung nur lesend öffnen; Trigger und Views darin werden nie ausgeführt."""
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA trusted_schema = OFF")
        if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise BackupError(_("Die Datenbank in der Sicherung ist beschädigt."))
    except sqlite3.DatabaseError:
        c.close()
        raise BackupError(_("Die Datenbank in der Sicherung ist beschädigt.")) from None
    return c


def _columns(c: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in c.execute(f'PRAGMA table_info("{table}")')]


def _tables(c: sqlite3.Connection) -> set[str]:
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _copy_rows(src: sqlite3.Connection, dst: sqlite3.Connection, table: str, where: str = "", args=()) -> None:
    """Zeilen einer Tabelle übernehmen – nur Spalten, die es im aktuellen Schema gibt."""
    cols = [c for c in _columns(dst, table) if c in set(_columns(src, table))]
    if not cols:
        return
    q = ", ".join(f'"{c}"' for c in cols)
    rows = src.execute(f'SELECT {q} FROM "{table}" {where}', args).fetchall()
    dst.executemany(f'INSERT INTO "{table}" ({q}) VALUES ({", ".join("?" * len(cols))})',
                    [tuple(r) for r in rows])


def restore(data: bytes, password: str, conn: sqlite3.Connection, vault, sounds_dir: Path, check=None,
            activate=None) -> dict:
    """Sicherung einspielen – erst alles prüfen, dann umschalten.

    1. Ein frisches Schema der laufenden Version anlegen und nur erwartete Tabellen und Spalten aus der
       Sicherung übernehmen (kein Schema, keine Trigger, keine Views aus der Datei).
    2. Passwörter auf den Schlüssel dieser Anlage umschlüsseln, Benutzer/Rollen/2FA und lokale
       Zugriffsregeln der laufenden Anlage behalten, Telefone der Benutzer über die interne Nummer zuordnen.
    3. Prüfen: Verweise (foreign_key_check) und – über check(neue_db) – die erzeugte Asterisk-Konfiguration.
    4. Ansagen vorbereiten. Erst wenn alles passt: Datenbank ersetzen, Ansagen an ihren Platz.
    5. activate() schreibt die Asterisk-Konfiguration und lädt sie (darf eine Ausnahme werfen und
       räumt dann seine eigenen Dateien selbst zurück). Schlägt Schritt 4 oder 5 fehl, werden
       Datenbank und Ansagen auf den vorherigen Stand zurückgesetzt.
    Bei einem Fehler bleibt bzw. ist wieder der bisherige Stand aktiv (BackupError).
    """
    parts = _unpack(data, password)
    try:
        old = Fernet(parts["secret.key"].strip())
    except ValueError:
        raise BackupError(_("Der Schlüssel in der Sicherung ist ungültig.")) from None

    def rekey(token: str) -> str:
        if not token:
            return ""
        try:
            return vault.encrypt(old.decrypt(token.encode()).decode())
        except InvalidToken:
            raise BackupError(_("Gespeicherte Passwörter in der Sicherung lassen sich nicht entschlüsseln.")) from None

    notes: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        arch_path = Path(tmp) / "archiv.sqlite3"
        arch_path.write_bytes(parts["homepbx.sqlite3"])
        arch = _open_archive_db(arch_path)
        new = db.connect(Path(tmp) / "neu.sqlite3")
        try:
            have = _tables(arch)
            ver = arch.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() \
                if "meta" in have else None
            try:
                if ver and int(ver[0]) > db.SCHEMA_VERSION:
                    raise BackupError(_("Die Sicherung stammt von einer neueren HomePBX-Version. "
                                        "Bitte zuerst HomePBX aktualisieren."))
            except ValueError:
                raise BackupError(_("Die Sicherung ist beschädigt (Schema-Version).")) from None
            db.init(new)
            new.execute("PRAGMA foreign_keys = OFF")
            try:
                for table in sorted(_tables(new) - {"meta", *KEEP_TABLES}):
                    if table not in have:
                        continue  # ältere Sicherung ohne diese Tabelle
                    new.execute(f'DELETE FROM "{table}"')
                    if table == "setting":
                        keys = [k for k in db.DEFAULT_SETTINGS if k not in LOCAL_SETTINGS]
                        _copy_rows(arch, new, table, f"WHERE key IN ({', '.join('?' * len(keys))})", keys)
                    else:
                        _copy_rows(arch, new, table)
            except sqlite3.DatabaseError as exc:
                raise BackupError(_("Die Sicherung passt nicht zu dieser HomePBX-Version (%(error)s).", error=exc)) from None
            for key, value in db.DEFAULT_SETTINGS.items():  # fehlende Einstellungen ergänzen
                new.execute("INSERT OR IGNORE INTO setting(key, value) VALUES (?, ?)", (key, value))
            # lokale Zugriffsregeln und Zustand der laufenden Anlage behalten
            for key in LOCAL_SETTINGS:
                r = db.row(conn, "SELECT value FROM setting WHERE key = ?", (key,))
                new.execute("UPDATE setting SET value = ? WHERE key = ?",
                            (r["value"] if r else db.DEFAULT_SETTINGS.get(key, ""), key))
            new.execute("UPDATE setting SET value = '0' WHERE key = 'sip_trace_until'")

            for table, col in SECRET_COLUMNS:
                for r in db.rows(new, f"SELECT id, {col} AS v FROM {table}"):
                    new.execute(f"UPDATE {table} SET {col} = ? WHERE id = ?", (rekey(r["v"]), r["id"]))
            for key in SECRET_SETTINGS:
                r = db.row(new, "SELECT value FROM setting WHERE key = ?", (key,))
                if r:
                    new.execute("UPDATE setting SET value = ? WHERE key = ?", (rekey(r["value"]), key))

            # Benutzer, Rollen, 2FA und Anmeldungen der laufenden Installation übernehmen
            for table in KEEP_TABLES:
                _copy_rows(conn, new, table)
            # Telefon der Benutzer über die interne Nummer neu zuordnen (IDs in der Sicherung können
            # zu anderen Telefonen gehören). Gibt es die Nummer nicht mehr, wird die Zuordnung gelöst.
            old_ext = {r["id"]: r for r in db.rows(conn, "SELECT id, internal_number, name FROM extension")}
            new_ext = {r["internal_number"]: r for r in db.rows(new, "SELECT id, internal_number, name FROM extension")}
            for u in db.rows(new, "SELECT id, username, extension_id FROM app_user WHERE extension_id IS NOT NULL"):
                before = old_ext.get(u["extension_id"])
                after = new_ext.get(before["internal_number"]) if before else None
                new.execute("UPDATE app_user SET extension_id = ? WHERE id = ?",
                            (after["id"] if after else None, u["id"]))
                if not after:
                    notes.append(_("„%(name)s“ hat kein Telefon mehr (Nummer gibt es in der Sicherung nicht).",
                                   name=u["username"]))
                elif after["name"] != before["name"]:
                    notes.append(_("„%(name)s“ gehört jetzt zu %(number)s %(phone)s (vorher %(before)s) – bitte prüfen.",
                                   name=u["username"], number=after["internal_number"],
                                   phone=after["name"], before=before["name"]))

            broken = new.execute("PRAGMA foreign_key_check").fetchall()
            if broken:
                tables = ", ".join(sorted({r[0] for r in broken}))
                raise BackupError(_("Die Sicherung ist nicht stimmig: ungültige Verweise in %(tables)s.", tables=tables))
            new.commit()
            if check:
                problems = check(new)
                if problems:
                    raise BackupError(_("Sicherung nicht eingespielt, die Konfiguration daraus wäre fehlerhaft:")
                                      + " " + " ".join(problems[:5]))

            arch_token = db.row(arch, "SELECT value FROM setting WHERE key = 'phonebook_token'") \
                if "setting" in have else None
            here_token = db.row(conn, "SELECT value FROM setting WHERE key = 'phonebook_token'")
            if arch_token and arch_token["value"] and arch_token["value"] != (here_token or {}).get("value"):
                notes.append(_("Die Telefonbuch-Adresse dieser Anlage bleibt. Telefone, die noch die Adresse "
                               "aus der Sicherung nutzen, bitte unter Telefonbuch neu einrichten."))

            # Ansagen vorbereiten (noch nicht sichtbar)
            sounds_dir.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".restore-", dir=sounds_dir))
            previous = Path(tempfile.mkdtemp(prefix=".restore-alt-", dir=sounds_dir))
            moved: list[str] = []          # Ansagen, die schon ersetzt sind
            old_db = sqlite3.connect(":memory:")
            try:
                for name, blob in parts["sounds"].items():
                    with open(staging / name, "wb") as fh:
                        fh.write(blob)
                    os.chmod(staging / name, 0o644)
                # bisherigen Stand festhalten: Datenbank als Kopie, gleichnamige Ansagen daneben
                conn.commit()
                conn.backup(old_db)
                for name in parts["sounds"]:
                    if (sounds_dir / name).exists():
                        shutil.copy2(sounds_dir / name, previous / name)
                # Umschalten: Datenbank in einem Schritt ersetzen, dann die Ansagen, dann Asterisk
                try:
                    new.backup(conn)
                    for name in parts["sounds"]:
                        os.replace(staging / name, sounds_dir / name)
                        moved.append(name)
                    if activate:
                        activate()
                except Exception as exc:  # noqa: BLE001 – jeder Fehler: zurück auf den alten Stand
                    old_db.backup(conn)
                    for name in moved:
                        if (previous / name).exists():
                            os.replace(previous / name, sounds_dir / name)
                        else:
                            (sounds_dir / name).unlink(missing_ok=True)
                    raise BackupError(_("Umschalten fehlgeschlagen (%(error)s). Der bisherige Stand ist wieder aktiv.",
                                        error=exc), old_state_active=True) from exc
            finally:
                old_db.close()
                shutil.rmtree(staging, ignore_errors=True)
                shutil.rmtree(previous, ignore_errors=True)
        finally:
            new.close()
            arch.close()
    conn.execute("PRAGMA foreign_keys = ON")
    return {"sounds": len(parts["sounds"]), "created": parts["manifest"].get("created", "?"),
            "encrypted": is_encrypted(data), "notes": notes}


def save_local(data: bytes, directory: Path, prefix: str, keep: int = 5) -> Path:
    """Sicherung im Datenverzeichnis ablegen (z. B. automatisch vor dem Wiederherstellen)."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    path, n = directory / f"{prefix}-{stamp}.tar.gz", 1
    while path.exists():  # zwei Stände in derselben Sekunde
        n += 1
        path = directory / f"{prefix}-{stamp}-{n}.tar.gz"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    for old in sorted(directory.glob(f"{prefix}-*.tar.gz"))[:-keep]:
        old.unlink(missing_ok=True)
    return path
