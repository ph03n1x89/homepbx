#!/usr/bin/env bash
# HomePBX aktualisieren: Sicherung anlegen, neuen Stand holen, App neu einrichten.
# Aufruf als root im HomePBX-Ordner (z. B. /root/homepbx):
#   bash install/update.sh
# Telefonate laufen weiter: Asterisk wird normalerweise nur neu geladen. Ändern sich die
# Grundeinstellungen von Asterisk (Module, Dienst), startet es einmal neu, aber erst, wenn kein
# Gespräch mehr läuft (höchstens HOMEPBX_WAIT_MAX Sekunden warten, Standard 600).
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_DIR=/var/backups/homepbx
STAMP=$(date +%Y%m%d-%H%M%S)

[[ $EUID -eq 0 ]] || { echo "Bitte als root ausführen." >&2; exit 1; }
. "$SRC/install/ui-lib.sh"
cd "$SRC"
ui_init "$SRC/install/update.sh"
ui_banner "Update" "Sicherung, neuer Stand, App neu einrichten"

ui_step "Sicherung nach $BACKUP_DIR"
install -d -m 0700 "$BACKUP_DIR"
tar czf "$BACKUP_DIR/vor-update-$STAMP.tgz" --ignore-failed-read \
  /var/lib/homepbx /etc/asterisk/homepbx /var/lib/asterisk/sounds/homepbx 2>/dev/null || true
chmod 600 "$BACKUP_DIR/vor-update-$STAMP.tgz"
# nur die letzten 5 Sicherungen behalten
ls -1t "$BACKUP_DIR"/vor-update-*.tgz 2>/dev/null | tail -n +6 | xargs -r rm -f
ui_ok "Sicherung: $BACKUP_DIR/vor-update-$STAMP.tgz"

if [[ -d .git ]]; then
  ui_step "Neuen Stand holen"
  OLD=$(git rev-parse --short HEAD)
  ui_run "git pull" git pull --ff-only
  NEW=$(git rev-parse --short HEAD)
  if [[ $OLD == "$NEW" ]]; then
    ui_ok "Schon aktuell ($NEW)."
  else
    ui_ok "$OLD -> $NEW"
  fi
else
  ui_step "Kein Git-Ordner: verwende die Dateien in $SRC (entpacktes Paket)"
fi

ui_step "App neu einrichten"
HOMEPBX_UPDATE=1 UI_NESTED=1 bash install/install-homepbx.sh
# nach git pull die neue Fassung laden
. "$SRC/install/asterisk-lib.sh"

ui_step "Konfiguration neu erzeugen und Asterisk neu laden"
if runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx HOMEPBX_ASTERISK_DIR=/etc/asterisk/homepbx \
     HOMEPBX_PROVIDERS=/opt/homepbx/providers /opt/homepbx/venv/bin/homepbx apply; then
  ui_ok "Konfiguration angewendet."
else
  ui_warn "Konfiguration nicht angewendet. In der Oberfläche prüfen und 'Änderungen anwenden'."
fi

RESTART_FLAG=/run/homepbx-asterisk-neustart
ui_step "Asterisk-Neustart (nur wenn nötig)"
if [[ ! -f $RESTART_FLAG ]]; then
  ui_ok "Nicht nötig."
else
  ui_info "Grundeinstellungen geändert: Neustart, sobald kein Gespräch mehr läuft"
  if ast_wait_idle "${HOMEPBX_WAIT_MAX:-600}"; then
    ast_restart
    rm -f "$RESTART_FLAG"
    for _ in $(seq 1 15); do
      sleep 2
      asterisk -rx "core show uptime" >/dev/null 2>&1 && break
    done
    if systemctl is-active --quiet asterisk; then
      ui_ok "Asterisk läuft wieder. Telefone und Leitungen melden sich von selbst an."
    else
      ui_err "Asterisk läuft nicht. Bitte prüfen: systemctl status asterisk --no-pager"
    fi
  else
    ui_warn "Es laufen noch Gespräche. Später neu starten: systemctl restart asterisk"
  fi
fi
ui_box_begin "Update fertig"
ui_kv "Protokoll" "$UI_LOG"
ui_box_end
echo "   Zurück zum alten Stand: Sicherung mit 'tar xzf $BACKUP_DIR/vor-update-$STAMP.tgz -C /' einspielen."
