"""Nachrichten in den Mailboxen lesen (Dateien von Asterisk) und löschen (über AMI)."""
from __future__ import annotations

import configparser
import re
from datetime import datetime
from pathlib import Path

from . import i18n
from .i18n import N_

FOLDERS = {"INBOX": N_("neu"), "Old": N_("abgehört")}


def list_messages(vm_dir: Path, box: str, tz=None) -> list[dict]:
    out = []
    for folder, label in FOLDERS.items():
        d = vm_dir / box / folder
        if not d.is_dir():
            continue
        for txt in sorted(d.glob("msg*.txt")):
            cp = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                cp.read_string(txt.read_text(errors="replace"))
            except (OSError, configparser.Error):
                continue
            m = cp["message"] if cp.has_section("message") else {}
            origtime = int(m.get("origtime", "0") or 0)
            out.append({
                "folder": folder,
                "folder_label": label,
                "name": txt.stem,
                "msg_id": m.get("msg_id", ""),
                "callerid": m.get("callerid", ""),
                "time": i18n.fmt_date(datetime.fromtimestamp(origtime, tz)) if origtime else "",
                "origtime": origtime,
                "duration": int(m.get("duration", "0") or 0),
                "has_audio": (d / f"{txt.stem}.wav").exists(),
            })
    out.sort(key=lambda r: r["origtime"], reverse=True)
    return out


def audio_file(vm_dir: Path, box: str, folder: str, name: str) -> Path | None:
    if folder not in FOLDERS or not re.fullmatch(r"msg\d{4}", name) or not re.fullmatch(r"\d{2,6}", box):
        return None
    p = vm_dir / box / folder / f"{name}.wav"
    return p if p.is_file() else None
