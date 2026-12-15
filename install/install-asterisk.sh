#!/usr/bin/env bash
# HomePBX: Asterisk 22 LTS in einem frischen Debian-LXC installieren.
# Aufruf im Container als root:  bash install-asterisk.sh
# Baut Asterisk aus dem offiziellen Quellcode (downloads.asterisk.org), Signatur wird geprüft.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/asterisk-lib.sh"
. "$HERE/ui-lib.sh"

SRC_DIR=/usr/src
# Standard: neueste Version der Reihe 22. Feste Version: ASTERISK_VERSION=22.13.0 bash install-asterisk.sh
NAME="asterisk-${ASTERISK_VERSION:-${ASTERISK_MAJOR}-current}"

if [[ $EUID -ne 0 ]]; then echo "Bitte als root ausführen." >&2; exit 1; fi
if command -v asterisk >/dev/null && asterisk -V | grep -q "Asterisk ${ASTERISK_MAJOR}\."; then
  echo "Asterisk ${ASTERISK_MAJOR} ist bereits installiert: $(asterisk -V)"
  echo "Für ein Update: bash $HERE/update-asterisk.sh VERSION"; exit 0
fi
ui_init "$HERE/install-asterisk.sh"
[[ $UI_OWNER == 1 ]] && ui_banner "Asterisk installieren" "dauert 10 bis 30 Minuten"

ui_step "Pakete aktualisieren"
ui_run "Paketlisten laden" apt-get update
ui_run "Systempakete aktualisieren" apt-get -y upgrade
ui_run "Werkzeuge installieren" apt-get -y install wget ca-certificates build-essential tzdata gpg gpgv logrotate

ui_step "Quellcode laden und Signatur prüfen"
ast_fetch "$NAME" "$SRC_DIR"
cd "$SRC_DIR"
rm -rf "asterisk-${ASTERISK_MAJOR}."*/
tar xzf "$NAME.tar.gz"
cd asterisk-${ASTERISK_MAJOR}.*/

ui_step "Abhängigkeiten installieren"
ui_run "Bibliotheken und Werkzeuge für den Bau" contrib/scripts/install_prereq install

ui_step "Bauen (dauert einige Minuten bis eine halbe Stunde)"
ui_run "Asterisk bauen" ast_build "$PWD"
ui_run "Asterisk installieren" make install
ui_run "Beispiel-Konfiguration anlegen" make samples
ldconfig

ui_step "Eigener Benutzer"
id asterisk >/dev/null 2>&1 || useradd --system --home /var/lib/asterisk --shell /usr/sbin/nologin asterisk
chown -R asterisk:asterisk /etc/asterisk /var/lib/asterisk /var/log/asterisk /var/spool/asterisk /var/run/asterisk 2>/dev/null || true
sed -i 's/^;runuser = .*/runuser = asterisk/; s/^;rungroup = .*/rungroup = asterisk/' /etc/asterisk/asterisk.conf

ui_step "Grundeinstellungen (unbenutzte Module aus, Entity ID, Logrotation)"
ast_tune_config /etc/asterisk "$(date +%Y%m%d-%H%M%S)" "$(ast_default_mac)"
ast_write_logrotate

ui_step "systemd-Dienst"
ast_write_unit /etc/systemd/system/asterisk.service || true
systemctl daemon-reload
ui_run "Dienst aktivieren" systemctl enable asterisk
ui_run "Asterisk starten" systemctl restart asterisk
sleep 3
ui_ok "$(asterisk -rx "core show version" 2>/dev/null || echo 'Asterisk gestartet')"
ui_ok "Asterisk ist fertig installiert."
