"""Audiodateien für Ansagen, Sprachmenüs und Mailbox-Begrüßungen.

Hochgeladene Dateien (mp3, m4a, wav, ogg …) wandelt ffmpeg in die Formate um,
die Asterisk ohne Umrechnung abspielt: 8 kHz (wav) und 16 kHz (sln16, für HD-Telefonie).
"""
from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path

from .i18n import _

MAX_UPLOAD = 20 * 1024 * 1024  # 20 MB
MAX_SECONDS = 600


class AudioError(Exception):
    pass


def convert(src: Path, dest_dir: Path, stem: str) -> float:
    """Wandelt src um nach dest_dir/stem.wav und stem.sln16; gibt die Länge in Sekunden zurück."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AudioError(_("ffmpeg ist nicht installiert (apt install ffmpeg)."))
    dest_dir.mkdir(parents=True, exist_ok=True)
    wav, sln = dest_dir / f"{stem}.wav", dest_dir / f"{stem}.sln16"
    tmp_wav, tmp_sln = dest_dir / f".{stem}.tmp.wav", dest_dir / f".{stem}.tmp.sln16"
    base = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
            "-t", str(MAX_SECONDS), "-vn", "-ac", "1"]
    try:
        subprocess.run(base + ["-ar", "8000", "-c:a", "pcm_s16le", "-f", "wav", str(tmp_wav)],
                       check=True, capture_output=True, timeout=120)
        subprocess.run(base + ["-ar", "16000", "-c:a", "pcm_s16le", "-f", "s16le", str(tmp_sln)],
                       check=True, capture_output=True, timeout=120)
    except subprocess.CalledProcessError as exc:
        for p in (tmp_wav, tmp_sln):
            p.unlink(missing_ok=True)
        detail = (exc.stderr or b"").decode(errors="replace").strip().splitlines()
        raise AudioError(_("Die Datei ließ sich nicht umwandeln.") + (f" {detail[-1]}" if detail else "")) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise AudioError(_("Umwandlung fehlgeschlagen: %(error)s", error=exc)) from exc
    with wave.open(str(tmp_wav)) as w:
        seconds = w.getnframes() / float(w.getframerate() or 8000)
    if seconds < 0.2:
        tmp_wav.unlink(missing_ok=True)
        tmp_sln.unlink(missing_ok=True)
        raise AudioError(_("Die Datei enthält keinen hörbaren Ton."))
    for p in (tmp_wav, tmp_sln):
        p.chmod(0o644)
    tmp_wav.replace(wav)
    tmp_sln.replace(sln)
    return round(seconds, 1)


def remove(dest_dir: Path, stem: str) -> None:
    for ext in ("wav", "sln16"):
        (dest_dir / f"{stem}.{ext}").unlink(missing_ok=True)
