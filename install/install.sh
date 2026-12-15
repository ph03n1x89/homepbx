#!/usr/bin/env bash
# HomePBX komplett installieren: Asterisk 22 aus dem Quellcode und die Verwaltungs-App.
# Für ein frisches Debian 12 oder 13 (z. B. ein Proxmox-LXC). Aufruf als root
# im entpackten Projektordner:
#   bash install/install.sh
# Dauert je nach Rechner 10 bis 30 Minuten (Asterisk wird gebaut).
# Erneut ausführen = Update der App; Daten und Einstellungen bleiben erhalten.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

. "$HERE/ui-lib.sh"

[[ $EUID -eq 0 ]] || { echo "Bitte als root ausführen." >&2; exit 1; }
. /etc/os-release
if [[ ${ID:-} != debian || ! ${VERSION_ID:-} =~ ^(12|13)$ ]]; then
  echo "Getestet ist HomePBX nur mit Debian 12 und 13 (gefunden: ${PRETTY_NAME:-unbekannt})." >&2
  [[ ${HOMEPBX_FORCE:-} == 1 ]] || { echo "Trotzdem versuchen: HOMEPBX_FORCE=1 bash install/install.sh" >&2; exit 1; }
fi
if [[ $(timedatectl show -p Timezone --value 2>/dev/null || echo) == "Etc/UTC" ]]; then
  UTC_HINT=1
fi

# Schritte zählen: Ist Asterisk 22 schon da, überspringt install-asterisk.sh seine Schritte
if command -v asterisk >/dev/null && asterisk -V | grep -q "Asterisk 22\."; then
  ui_init "$HERE/install-homepbx.sh"
else
  ui_init "$HERE/install-asterisk.sh" "$HERE/install-homepbx.sh"
fi
ui_banner "Installation" "Telefonanlage für zu Hause"
if [[ ${UTC_HINT:-} == 1 ]]; then
  ui_warn "Zeitzone ist UTC. Für Zeitpläne und Anrufliste empfohlen: timedatectl set-timezone Europe/Berlin"
fi

bash "$HERE/install-asterisk.sh"
bash "$HERE/install-homepbx.sh"
