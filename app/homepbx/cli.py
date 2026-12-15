"""Kommandozeile fuer Einrichtung und Wartung.

  python -m homepbx.cli apply            # Konfiguration erzeugen, schreiben, Asterisk neu laden
  python -m homepbx.cli check            # nur pruefen, nichts schreiben
  python -m homepbx.cli set KEY WERT     # Einstellung setzen (z. B. phone_server 192.168.1.10)
  python -m homepbx.cli set web_https_only 0     # Notfall: HTTPS-Pflicht der Oberfläche ausschalten
  python -m homepbx.cli passwort NAME    # Benutzer anlegen oder Passwort neu setzen (Notfall-Zugang)
  python -m homepbx.cli admin NAME       # Notfall: Benutzer zum Administrator machen
  python -m homepbx.cli einrichtungsschluessel   # Schlüssel für die Ersteinrichtung anzeigen
  python -m homepbx.cli zwei-faktor-aus NAME     # Notfall: Zwei-Faktor-Anmeldung eines Benutzers ausschalten
  python -m homepbx.cli sicherung DATEI          # verschlüsselte Sicherung schreiben
  python -m homepbx.cli sicherung-pruefen DATEI  # Sicherung öffnen und Inhalt anzeigen (ändert nichts)
  python -m homepbx.cli set language en          # Standardsprache der Oberfläche (auto, de, en, …)
  python -m homepbx.cli sprache pruefen [CODE]   # Sprachdateien mit den Texten im Code vergleichen
  python -m homepbx.cli sprache neu CODE NAME    # Sprachdatei anlegen/ergänzen, z. B. sprache neu fr Français

Das Passwort der Sicherung wird abgefragt oder aus HOMEPBX_BACKUP_PASSWORD gelesen
(für automatische Sicherungen, z. B. per Timer auf ein NAS).
"""
from __future__ import annotations

import getpass
import os
import re
import sys

from . import apply as applymod
from . import db, generator, snapshot, validation
from .ami import AMI
from .config import from_env
from .crypto import Vault
from .providers import load_templates


def _build():
    cfg = from_env()
    conn = db.connect(cfg.db_file)
    db.init(conn)
    snap = snapshot.build(conn, load_templates(cfg.providers_dir), Vault(cfg.key_file), cfg.paths())
    return cfg, conn, snap


def check() -> int:
    _, _, snap = _build()
    errors = generator.validate(snap)
    for e in errors:
        print("FEHLER:", e)
    if not errors:
        print("Konfiguration ist in Ordnung.")
    return 1 if errors else 0


def apply() -> int:
    cfg, conn, snap = _build()
    errors = generator.validate(snap)
    if errors:
        for e in errors:
            print("FEHLER:", e)
        print("Nichts angewendet.")
        return 1
    res = generator.generate(snap)
    for w in res.warnings:
        print("Hinweis:", w)
    result = applymod.write_files(res.files, cfg.asterisk_dir, cfg.backup_dir)
    if result.changed:
        applymod.reload_asterisk(AMI(cfg.ami_host, cfg.ami_port, cfg.ami_user, cfg.ami_secret()), result)
    if result.reloaded or not result.changed:
        db.mark_pending(conn, False)
    for m in result.messages:
        print(m)
    if result.restart_needed:
        print("Hinweis: Neustart von Asterisk nötig (systemctl restart asterisk).")
    return 0


def _backup_password(confirm: bool) -> tuple[str, str]:
    """(Passwort, Wiederholung) – aus der Umgebung oder interaktiv."""
    pw = os.environ.get("HOMEPBX_BACKUP_PASSWORD")
    if pw is not None:
        return pw, pw
    pw = getpass.getpass("Passwort der Sicherung: ")
    return pw, (getpass.getpass("Passwort wiederholen: ") if confirm else pw)


def backup_write(target: str) -> int:
    from . import backup

    cfg = from_env()
    conn = db.connect(cfg.db_file)
    db.init(conn)
    pw, repeat = _backup_password(confirm=True)
    problem = backup.password_problem(pw, repeat)
    if problem:
        print("FEHLER:", problem)
        return 2
    data = backup.create(conn, cfg.key_file, cfg.sounds_dir, pw)
    tmp = f"{target}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, target)
    print(f"Sicherung geschrieben: {target} ({len(data) // 1024} KB, verschlüsselt)")
    return 0


def backup_check(source: str) -> int:
    from . import backup

    try:
        with open(source, "rb") as fh:
            data = fh.read(backup.MAX_SIZE + 1)
    except OSError as exc:
        print("FEHLER:", exc)
        return 2
    try:
        info = backup.inspect(data, _backup_password(confirm=False)[0] if backup.is_encrypted(data) else "")
    except backup.BackupError as exc:
        print("FEHLER:", exc)
        return 1
    print(f"In Ordnung: Sicherung vom {info['created']}, {info['number']} Rufnummern, {info['extension']} Telefone, "
          f"{info['mailbox']} Mailboxen, {info['ivr']} Sprachmenüs, {info['sounds']} Audiodateien.")
    if not info["encrypted"]:
        print("Achtung: nicht verschlüsselt. Bitte neu mit Passwort sichern und diese Datei löschen.")
    return 0


def language_cmd(args: list[str]) -> int:
    """Werkzeug für Übersetzer (im Quelltext-Ordner ausführen, dort liegen die Sprachdateien)."""
    from . import i18n

    if args[0] == "neu" and len(args) in (2, 3) and re.fullmatch(r"[a-z]{2,3}", args[1]) \
            and args[1] != i18n.SOURCE:
        path = i18n.write_catalog(args[1], args[2] if len(args) == 3 else None)
        r = i18n.check(args[1])
        print(f"{path}: {r['total'] - len(r['missing'])} von {r['total']} Texten übersetzt.")
        print("Leere Einträge ausfüllen, dann: homepbx sprache pruefen " + args[1])
        return 0
    if args[0] == "pruefen" and len(args) <= 2:
        codes = [args[1]] if len(args) == 2 else [c for c, _n in i18n.available() if c != i18n.SOURCE]
        ok = True
        for code in codes:
            r = i18n.check(code)
            print(f"{code}: {r['total'] - len(r['missing'])} von {r['total']} Texten übersetzt")
            for label, key in (("fehlt", "missing"), ("überflüssig", "unused"), ("Platzhalter/Mehrzahl falsch", "wrong")):
                for msg in r[key][:20]:
                    print(f"  {label}: {msg!r}")
                if len(r[key]) > 20:
                    print(f"  … und {len(r[key]) - 20} weitere ({label})")
            ok = ok and not (r["missing"] or r["unused"] or r["wrong"])
        return 0 if ok else 1
    print(__doc__)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    cmd = args[0] if args else ""
    if cmd == "check":
        return check()
    if cmd == "apply":
        return apply()
    if cmd == "passwort" and len(args) == 2:
        import getpass

        from . import auth

        cfg = from_env()
        conn = db.connect(cfg.db_file)
        db.init(conn)
        pw = getpass.getpass("Neues Passwort: ")
        problem = auth.password_problem(pw, getpass.getpass("Wiederholen: "))
        if problem:
            print(problem)
            return 1
        u = db.row(conn, "SELECT * FROM app_user WHERE username = ?", (args[1],))
        if u:
            conn.execute("UPDATE app_user SET password_hash = ?, enabled = 1 WHERE id = ?",
                         (auth.hash_password(pw), u["id"]))
            conn.commit()
            auth.end_user_sessions(conn, u["id"])
            print(f"Passwort für {args[1]} gesetzt und Benutzer entsperrt.")
        else:
            auth.create_user(conn, args[1], pw)
            print(f"Benutzer {args[1]} angelegt.")
        auth.remove_setup_key(cfg.setup_key_file)
        return 0
    if cmd == "admin" and len(args) == 2:
        cfg = from_env()
        conn = db.connect(cfg.db_file)
        db.init(conn)
        cur = conn.execute("UPDATE app_user SET is_admin = 1, enabled = 1 WHERE username = ?", (args[1],))
        conn.commit()
        if cur.rowcount != 1:
            print(f"Benutzer „{args[1]}“ gibt es nicht.")
            return 1
        print(f"„{args[1]}“ ist jetzt Administrator.")
        return 0
    if cmd == "zwei-faktor-aus" and len(args) == 2:
        from . import auth

        cfg = from_env()
        conn = db.connect(cfg.db_file)
        db.init(conn)
        user = db.row(conn, "SELECT * FROM app_user WHERE username = ?", (args[1],))
        if not user:
            print(f"Benutzer „{args[1]}“ gibt es nicht.")
            return 1
        auth.disable_totp(conn, user["id"])
        auth.end_user_sessions(conn, user["id"])
        print(f"Zwei-Faktor-Anmeldung für „{user['username']}“ ausgeschaltet. Anmeldung jetzt nur mit Passwort.")
        return 0
    if cmd == "einrichtungsschluessel":
        from . import auth

        cfg = from_env()
        conn = db.connect(cfg.db_file)
        db.init(conn)
        if auth.user_count(conn) > 0:
            print("Die Anlage ist schon eingerichtet. Notfall-Zugang: homepbx passwort NAME")
            return 1
        print(auth.ensure_setup_key(cfg.setup_key_file))
        return 0
    if cmd == "sicherung" and len(args) == 2:
        return backup_write(args[1])
    if cmd == "sicherung-pruefen" and len(args) == 2:
        return backup_check(args[1])
    if cmd == "sprache" and len(args) >= 2:
        return language_cmd(args[1:])
    if cmd == "set" and len(args) == 3:
        cfg = from_env()
        conn = db.connect(cfg.db_file)
        db.init(conn)
        if args[1] not in db.DEFAULT_SETTINGS or args[1] == "smtp_password":
            print(f"Unbekannte Einstellung: {args[1]}")
            return 2
        problem = validation.setting_problem(args[1], args[2], {**db.get_settings(conn), args[1]: args[2]})
        if problem:
            print("FEHLER:", problem)
            return 2
        db.set_setting(conn, args[1], args[2])
        if not args[1].startswith("web_"):  # Zugriff auf die Oberfläche betrifft Asterisk nicht
            db.mark_pending(conn, True)
        print(f"{args[1]} = {args[2]}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
