"""Update-Übersicht: welche Pakete im HomePBX-Container und welche Asterisk-Version neu sind.

Die Prüfung braucht root (apt-get update) und läuft deshalb nicht in der App, sondern als
eigener systemd-Dienst `homepbx-updates` (täglich per Timer oder auf Knopfdruck über eine
Anforderungsdatei, die eine .path-Unit beobachtet). Installiert wird nichts automatisch.

Trennung der Rechte:
- Die Anforderung (updates.request) legt die App in ihrem eigenen Datenverzeichnis an.
  Der Root-Dienst löscht sie dort nur (unlink folgt keinen Verknüpfungen).
- Das Ergebnis schreibt der Root-Dienst ausschließlich in ein Verzeichnis, das root gehört
  (/var/lib/homepbx-updates, per systemd StateDirectory). Die temporäre Datei entsteht dort
  mit O_EXCL und wird atomar umbenannt. So kann die App den Root-Dienst nicht über
  Verknüpfungen (Symlinks) dazu bringen, fremde Dateien zu überschreiben.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import stat
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

STATUS_DIR = Path("/var/lib/homepbx-updates")
ASTERISK_RELEASES = "https://downloads.asterisk.org/pub/telephony/asterisk/releases/"
APT_LINE = re.compile(r"^(?P<name>[^/\s]+)/(?P<origin>\S+)\s+(?P<new>\S+)\s+(?P<arch>\S+)"
                      r"(?:\s+\[upgradable from: (?P<old>[^\]]+)\])?")


def parse_apt(text: str) -> list[dict]:
    """Ausgabe von `apt list --upgradable` in eine Liste übersetzen."""
    out = []
    for line in text.splitlines():
        m = APT_LINE.match(line.strip())
        if not m:
            continue
        out.append({"name": m["name"], "new": m["new"], "old": m["old"] or "",
                    "security": "security" in m["origin"]})
    out.sort(key=lambda p: (not p["security"], p["name"]))
    return out


def _vkey(v: str) -> tuple:
    return tuple(int(x) for x in v.split("."))


def latest_asterisk(listing: str, major: int) -> str:
    """Höchste Version x.y.z einer Hauptversion aus dem Verzeichnis-Listing der Downloads."""
    found = {m for m in re.findall(rf"asterisk-({major}\.\d+\.\d+)\.tar\.gz", listing)}
    return max(found, key=_vkey) if found else ""


def installed_asterisk(text: str) -> str:
    m = re.search(r"Asterisk (\d+\.\d+\.\d+)", text)
    return m.group(1) if m else ""


def newer(a: str, b: str) -> bool:
    """Ist Version b neuer als a?"""
    try:
        return bool(a and b) and _vkey(b) > _vkey(a)
    except ValueError:
        return False


def load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def request_check(request_file: Path) -> None:
    request_file.write_text(str(int(time.time())))


# ---------------------------------------------------------------- läuft als root

def _run(cmd: list[str], timeout: int = 600) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"})
        return p.returncode, p.stdout + p.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def check(out_file: Path, request_file: Path | None = None) -> dict:
    result: dict = {"checked_at": int(time.time()), "errors": []}
    rc, txt = _run(["apt-get", "update", "-qq"])
    if rc != 0:
        result["errors"].append("Paketquellen konnten nicht aktualisiert werden: " + txt.strip()[-300:])
    rc, txt = _run(["apt", "list", "--upgradable"])
    result["packages"] = parse_apt(txt)

    rc, txt = _run(["asterisk", "-V"], timeout=10)
    inst = installed_asterisk(txt)
    result["asterisk_installed"] = inst
    result["asterisk_latest"] = ""
    if inst:
        try:
            with urllib.request.urlopen(ASTERISK_RELEASES, timeout=20) as r:
                listing = r.read().decode("utf-8", "replace")
            result["asterisk_latest"] = latest_asterisk(listing, int(inst.split(".")[0]))
        except OSError as exc:
            result["errors"].append(f"Asterisk-Versionen nicht abrufbar: {exc}")
    rc, txt = _run(["uname", "-r"], timeout=5)
    result["kernel"] = txt.strip()
    rc, txt = _run(["test", "-f", "/var/run/reboot-required"], timeout=5)
    result["reboot_required"] = rc == 0

    publish(out_file, json.dumps(result, ensure_ascii=False, indent=1))
    if request_file:
        try:
            request_file.unlink()
        except OSError:
            pass
    return result


def _check_status_dir(directory: Path) -> None:
    """Zielverzeichnis muss ein echtes Verzeichnis sein, das nur dem eigenen Benutzer gehört."""
    st = os.lstat(directory)
    if not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"{directory} ist kein Verzeichnis")
    if st.st_uid != os.geteuid() or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise RuntimeError(f"{directory} darf nur dem Dienst-Benutzer gehören und nur für ihn schreibbar sein")


def publish(out_file: Path, text: str) -> None:
    """Ergebnis atomar veröffentlichen: sichere temporäre Datei im Zielverzeichnis, dann umbenennen."""
    directory = out_file.parent
    _check_status_dir(directory)
    fd, tmp = tempfile.mkstemp(prefix=".updates-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fchmod(fh.fileno(), 0o644)  # App liest mit
            os.fsync(fh.fileno())
        os.replace(tmp, out_file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main() -> None:
    data = Path(os.environ.get("HOMEPBX_DATA", "/var/lib/homepbx"))
    status_dir = Path(os.environ.get("HOMEPBX_UPDATES_DIR", str(STATUS_DIR)))
    try:
        res = check(status_dir / "updates.json", data / "updates.request")
    finally:  # Anforderung immer entfernen, sonst startet die .path-Unit den Dienst erneut
        try:
            (data / "updates.request").unlink()
        except OSError:
            pass
    n = len(res.get("packages", []))
    print(f"{n} Paket(e) aktualisierbar, Asterisk {res.get('asterisk_installed')} "
          f"(neueste {res.get('asterisk_latest') or 'unbekannt'})")
    sys.exit(0)
