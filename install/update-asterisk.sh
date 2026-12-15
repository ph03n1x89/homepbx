#!/usr/bin/env bash
# HomePBX: Asterisk innerhalb der Reihe 22 auf eine bestimmte Version aktualisieren.
#
#   bash install/update-asterisk.sh 22.13.0             # fragt vor dem Neustart nach
#   bash install/update-asterisk.sh 22.13.0 --ja        # ohne Rückfrage
#   bash install/update-asterisk.sh 22.13.0 --sofort    # Neustart, ohne auf Gesprächsende zu warten
#
# Ablauf:
#   1. Quellcode der genannten Version laden, Signatur (Asterisk-Schlüssel) und SHA-256 prüfen
#   2. Sicherung der installierten Asterisk-Programme nach /var/backups/homepbx/
#   3. Neue Version bauen – die Anlage läuft dabei normal weiter (dauert 10–30 Minuten)
#   4. Installieren (ohne Beispiel-Konfiguration; /etc/asterisk bleibt unangetastet)
#   5. Warten, bis kein Gespräch mehr läuft, dann Asterisk neu starten
#
# Auswirkungen: Nur beim Neustart in Schritt 5 ist die Anlage einige Sekunden weg. Laufende
# Gespräche würden dabei getrennt, deshalb wartet das Skript standardmäßig, bis keins mehr
# läuft. Telefone und Leitungen melden sich danach von selbst wieder an.
#
# Zurück zur alten Version (siehe Hinweis am Ende der Ausgabe):
#   - am sichersten: vorher in Proxmox einen Snapshot anlegen (pct snapshot <ID> vor-asterisk)
#     und bei Problemen zurückspielen (pct rollback <ID> vor-asterisk)
#   - oder die Sicherung aus Schritt 2 einspielen: tar xzf <Datei> -C / && ldconfig &&
#     systemctl restart asterisk
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/asterisk-lib.sh"

VERSION=${1:-}
shift || true
YES=0; NOW=0
for a in "$@"; do
  case $a in
    --ja) YES=1 ;;
    --sofort) NOW=1 ;;
    *) echo "Unbekannte Option: $a" >&2; exit 2 ;;
  esac
done

SRC_DIR=/usr/src/homepbx-asterisk
BACKUP_DIR=/var/backups/homepbx
STAMP=$(date +%Y%m%d-%H%M%S)
WAIT_MAX=${HOMEPBX_WAIT_MAX:-3600}   # höchstens so lange auf Gesprächsende warten (Sekunden)

[[ $EUID -eq 0 ]] || { echo "Bitte als root ausführen." >&2; exit 1; }
if [[ ! $VERSION =~ ^${ASTERISK_MAJOR}\.[0-9]+\.[0-9]+$ ]]; then
  echo "Bitte die Zielversion angeben, z. B.: bash $0 ${ASTERISK_MAJOR}.13.0" >&2
  echo "Nur Versionen der Reihe ${ASTERISK_MAJOR} (kein Wechsel der Hauptversion, keine Testversionen)." >&2
  exit 2
fi
command -v asterisk >/dev/null || { echo "Asterisk ist nicht installiert – zuerst install/install.sh." >&2; exit 1; }
OLD=$(asterisk -V | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)
if [[ $OLD == "$VERSION" ]]; then
  echo "Asterisk $VERSION ist schon installiert."; exit 0
fi
if [[ $(printf '%s\n%s\n' "$OLD" "$VERSION" | sort -V | tail -1) != "$VERSION" ]]; then
  echo "$VERSION ist älter als die installierte Version $OLD." >&2
  echo "Zurück geht es über die Sicherung oder den Proxmox-Snapshot (siehe Kopf dieses Skripts)." >&2
  exit 2
fi

echo "== Asterisk $OLD -> $VERSION"
echo "   Tipp: Vorher auf dem Proxmox-Host einen Snapshot anlegen: pct snapshot <ID> vor-asterisk-$VERSION"

echo "== Werkzeuge"
apt-get install -y -q wget ca-certificates build-essential gpg gpgv >/dev/null

echo "== Quellcode laden und Signatur prüfen"
ast_fetch "asterisk-$VERSION" "$SRC_DIR"

echo "== Sicherung der installierten Version"
install -d -m 0700 "$BACKUP_DIR"
BACKUP="$BACKUP_DIR/asterisk-$OLD-$STAMP.tgz"
# Programm, Bibliotheken und Module (dorthin schreibt make install; /etc/asterisk bleibt unberührt)
tar czf "$BACKUP" --ignore-failed-read \
  /usr/sbin/asterisk /usr/sbin/astgenkey /usr/sbin/autosupport /usr/sbin/rasterisk /usr/sbin/safe_asterisk \
  /usr/sbin/astcanary /usr/sbin/astdb2sqlite3 /usr/sbin/astdb2bdb /usr/sbin/astversion \
  /usr/lib/libasterisk* /usr/lib/asterisk 2>/dev/null || true
chmod 600 "$BACKUP"
echo "   $BACKUP"

echo "== Entpacken und bauen (dauert 10–30 Minuten, die Anlage läuft weiter)"
rm -rf "$SRC_DIR/asterisk-$VERSION"
tar xzf "$SRC_DIR/asterisk-$VERSION.tar.gz" -C "$SRC_DIR"
(ast_build "$SRC_DIR/asterisk-$VERSION") > "$SRC_DIR/build-$VERSION.log" 2>&1 || {
  echo "FEHLER beim Bauen. Es wurde nichts installiert, Asterisk $OLD läuft weiter." >&2
  echo "Protokoll: $SRC_DIR/build-$VERSION.log (letzte Zeilen:)" >&2
  tail -20 "$SRC_DIR/build-$VERSION.log" >&2
  exit 1
}

if [[ $YES -eq 0 ]]; then
  read -r -p "Bau fertig. Jetzt installieren und Asterisk neu starten? [j/N] " ans
  [[ $ans =~ ^[jJyY]$ ]] || { echo "Abgebrochen. Nichts installiert, Asterisk $OLD läuft weiter."; exit 0; }
fi

echo "== Installieren (ohne Beispiel-Konfiguration)"
make -C "$SRC_DIR/asterisk-$VERSION" install >> "$SRC_DIR/build-$VERSION.log" 2>&1
ldconfig

active_calls() {
  asterisk -rx "core show channels count" 2>/dev/null | awk '/active call/ {print $1; exit}'
}
if [[ $NOW -eq 0 ]]; then
  echo "== Warte, bis kein Gespräch mehr läuft (höchstens $((WAIT_MAX / 60)) Minuten)"
  waited=0
  while [[ $(active_calls) != "0" && $(active_calls) != "" && $waited -lt $WAIT_MAX ]]; do
    sleep 10; waited=$((waited + 10))
  done
  if [[ $waited -ge $WAIT_MAX ]]; then
    echo "   Es laufen noch Gespräche. Neu installiert, aber noch nicht neu gestartet." >&2
    echo "   Später: systemctl restart asterisk   (oder Skript mit --sofort erneut aufrufen)" >&2
    exit 1
  fi
fi

echo "== Asterisk neu starten"
systemctl restart asterisk
for _ in $(seq 1 15); do
  sleep 2
  NEW=$(asterisk -rx "core show version" 2>/dev/null | grep -oE 'Asterisk [0-9.]+' | awk '{print $2}') || true
  [[ -n ${NEW:-} ]] && break
done
if [[ ${NEW:-} == "$VERSION" ]]; then
  echo "== Fertig: Asterisk $VERSION läuft."
else
  echo "WARNUNG: Asterisk meldet '${NEW:-keine Antwort}' statt $VERSION. Bitte prüfen:" >&2
  echo "   systemctl status asterisk --no-pager" >&2
fi
echo "   Zurück zu $OLD: tar xzf $BACKUP -C / && ldconfig && systemctl restart asterisk"
echo "   (oder den Proxmox-Snapshot zurückspielen)"
