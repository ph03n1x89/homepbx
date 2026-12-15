"""Erzeugte Konfiguration schreiben und Asterisk neu laden.

HomePBX schreibt nur in ein eigenes Unterverzeichnis (z. B. /etc/asterisk/homepbx/).
Die Hauptdateien in /etc/asterisk binden diese per #include ein (siehe install/).
Vor jedem Schreiben wird der alte Stand gesichert.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .ami import AMI, AMIError
from .i18n import _

RELOAD_COMMANDS = [
    "module reload res_pjsip.so",
    "module reload res_rtp_asterisk.so",
    "dialplan reload",
    "module reload app_voicemail.so",
    "module reload features",
]

# Welche Datei mit welchem Befehl neu geladen wird. Nur geänderte Dateien werden geladen:
# Ein Neuladen von res_pjsip kann die Leitungen beim Anbieter ein zweites Mal anmelden,
# ohne die alte Anmeldung zu löschen. Die Telekom lehnt danach ausgehende Anrufe mit 403 ab.
RELOAD_FOR_FILE = {
    "pjsip.conf": "module reload res_pjsip.so",
    "rtp.conf": "module reload res_rtp_asterisk.so",
    "extensions.conf": "dialplan reload",
    "phonebook.conf": "dialplan reload",
    "blocklist.conf": "dialplan reload",
    "voicemail.conf": "module reload app_voicemail.so",
    "features.conf": "module reload features",
}


@dataclass
class ApplyResult:
    changed: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)   # vorher nicht vorhanden
    reloaded: bool = False
    restart_needed: bool = False
    lines_changed: bool = False
    backup_dir: str | None = None
    saved_state: str | None = None
    messages: list[str] = field(default_factory=list)


def _transport_blocks(text: str) -> str:
    return "".join(re.findall(r"^\[transport-[^\]]+\]\n.*?(?=^\[|\Z)", text, re.S | re.M))


def _registration_blocks(text: str) -> str:
    """Alle Abschnitte mit type=registration (Anmeldung der Leitungen beim Anbieter)."""
    blocks = re.findall(r"^\[[^\]]+\]\n.*?(?=^\[|\Z)", text, re.S | re.M)
    return "".join(b for b in blocks if re.search(r"^type=registration$", b, re.M))


def reload_commands(changed: list[str], skip_pjsip: bool = False) -> list[str]:
    cmds = []
    for cmd in RELOAD_COMMANDS:
        files = [n for n, c in RELOAD_FOR_FILE.items() if c == cmd]
        if any(n in changed for n in files) or any(n not in RELOAD_FOR_FILE for n in changed):
            cmds.append(cmd)
    if skip_pjsip:
        cmds = [c for c in cmds if c != RELOAD_FOR_FILE["pjsip.conf"]]
    return cmds


def write_files(files: dict[str, str], target_dir: str | Path, backup_root: str | Path,
                keep_backups: int = 20) -> ApplyResult:
    target, backups = Path(target_dir), Path(backup_root)
    target.mkdir(parents=True, exist_ok=True)
    res = ApplyResult()

    old = {n: (target / n).read_text() if (target / n).exists() else None for n in files}
    res.changed = [n for n, text in files.items() if old[n] != text]
    res.created = [n for n in res.changed if old[n] is None]
    if not res.changed:
        res.messages.append(_("Keine Änderungen an der Konfiguration."))
        return res

    if old.get("pjsip.conf") is not None and "pjsip.conf" in files:
        res.restart_needed = _transport_blocks(old["pjsip.conf"]) != _transport_blocks(files["pjsip.conf"])
        res.lines_changed = _registration_blocks(old["pjsip.conf"]) != _registration_blocks(files["pjsip.conf"])
        if res.lines_changed:
            res.restart_needed = True

    stamp = time.strftime("%Y%m%d-%H%M%S")
    bdir = backups / stamp
    bdir.mkdir(parents=True, exist_ok=True)
    for name, text in old.items():
        if text is not None:
            shutil.copy2(target / name, bdir / name)
    res.backup_dir = str(bdir)

    try:
        for name in res.changed:
            tmp = target / f".{name}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w") as fh:
                fh.write(files[name])
            os.replace(tmp, target / name)
    except OSError:
        rollback_files(res, target)  # kein Mischstand aus alten und neuen Dateien
        raise

    # alte Sicherungen aufraeumen
    all_backups = sorted(p for p in backups.iterdir() if p.is_dir())
    for p in all_backups[:-keep_backups]:
        shutil.rmtree(p, ignore_errors=True)
    return res


def rollback_files(res: ApplyResult, target_dir: str | Path) -> None:
    """Geänderte Dateien aus der Sicherung von write_files zurücklegen, neu angelegte entfernen."""
    target = Path(target_dir)
    for name in res.changed:
        (target / f".{name}.tmp").unlink(missing_ok=True)
        if name in res.created:
            (target / name).unlink(missing_ok=True)
        elif res.backup_dir:
            tmp = target / f".{name}.rollback"
            shutil.copy2(Path(res.backup_dir) / name, tmp)
            os.replace(tmp, target / name)


def reload_strict(ami: AMI, res: ApplyResult) -> None:
    """Wie reload_asterisk, aber jeder Fehler bricht ab (für das Umschalten beim Wiederherstellen)."""
    with ami as conn:
        for cmd in reload_commands(res.changed, skip_pjsip=res.lines_changed):
            conn.command(cmd)
    res.reloaded = True


def reload_asterisk(ami: AMI, res: ApplyResult) -> ApplyResult:
    try:
        with ami as conn:
            for cmd in reload_commands(res.changed, skip_pjsip=res.lines_changed):
                conn.command(cmd)
        res.reloaded = True
        res.messages.append(_("Asterisk hat die neue Konfiguration geladen."))
        if res.lines_changed:
            res.messages.append(_(
                "Die Anmeldung der Leitungen hat sich geändert. Telefone und Leitungen "
                "übernehmen das erst nach einem Neustart von Asterisk."
            ))
        elif res.restart_needed:
            res.messages.append(_(
                "Netzwerk-Einstellungen (Transports) haben sich geändert. "
                "Dafür ist ein Neustart von Asterisk nötig."
            ))
    except (OSError, AMIError) as exc:
        res.messages.append(_("Asterisk konnte nicht neu geladen werden: %(error)s", error=exc))
    return res


def restart_asterisk(ami: AMI) -> str:
    with ami as conn:
        try:
            conn.command("core restart when convenient")
        except (OSError, AMIError):
            # Ohne laufende Gespraeche beendet Asterisk sofort und kappt dabei die
            # AMI-Verbindung, bevor eine Antwort kommt. Das ist der Normalfall.
            pass
    return _("Asterisk startet neu, sobald keine Gespräche mehr laufen.")
