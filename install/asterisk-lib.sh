# HomePBX: gemeinsame Funktionen zum Laden, Prüfen und Bauen von Asterisk.
# Wird von install-asterisk.sh und update-asterisk.sh eingebunden (source), nicht direkt aufgerufen.
#
# Quelle: offizielle Downloads (downloads.asterisk.org). Jede Datei wird vor dem Entpacken
# geprüft:
#   1. OpenPGP-Signatur (.tar.gz.asc) gegen den hier fest hinterlegten Schlüssel des
#      Asterisk Development Team (install/keys/asterisk-release-key.asc).
#      Fingerabdruck: F2FC 93DB 7587 BD1F B49E  045A 5D98 4BE3 3719 1CE7
#      Gegengeprüft mit dem Schlüsselbund, den Debian für das Paket „asterisk“ verwendet
#      (debian/upstream/signing-key.asc). Wechselt Asterisk den Schlüssel, bricht die
#      Prüfung ab – dann den neuen Schlüssel bewusst prüfen und hier eintragen.
#   2. SHA-256 aus der .sha256-Datei des Releases (zusätzlich, ersetzt die Signatur nicht).

ASTERISK_MAJOR=${ASTERISK_MAJOR:-22}
ASTERISK_BASE_URL=${ASTERISK_BASE_URL:-https://downloads.asterisk.org/pub/telephony/asterisk}
ASTERISK_KEY_FILE=${ASTERISK_KEY_FILE:-"$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/keys/asterisk-release-key.asc"}
ASTERISK_KEY_FPR=${ASTERISK_KEY_FPR:-F2FC93DB7587BD1FB49E045A5D984BE337191CE7}

# ast_verify TARBALL SIGNATUR SHA256DATEI
# Gibt 0 zurück, wenn die Signatur gültig ist, vom hinterlegten Schlüssel stammt und die
# Prüfsumme passt. Sonst Meldung auf stderr und 1.
ast_verify() {
  local tarball=$1 sig=$2 sumfile=$3 tmp status expected actual
  command -v gpgv >/dev/null && command -v gpg >/dev/null || {
    echo "FEHLER: gpg/gpgv fehlt (apt-get install gpg gpgv)." >&2; return 1; }
  tmp=$(mktemp -d)
  # eigener, leerer Schlüsselbund nur mit dem hinterlegten Schlüssel
  if ! gpg --batch --quiet --dearmor -o "$tmp/key.gpg" < "$ASTERISK_KEY_FILE" 2>/dev/null; then
    echo "FEHLER: Schlüsseldatei $ASTERISK_KEY_FILE nicht lesbar." >&2; rm -rf "$tmp"; return 1
  fi
  status=$(gpgv --status-fd 1 --keyring "$tmp/key.gpg" "$sig" "$tarball" 2>/dev/null || true)
  rm -rf "$tmp"
  # VALIDSIG <Unterschlüssel> … <Hauptschlüssel> – letzter Wert muss unser Fingerabdruck sein
  if ! grep -Eq "^\[GNUPG:\] VALIDSIG [0-9A-F]+ .* ${ASTERISK_KEY_FPR}\$" <<<"$status"; then
    echo "FEHLER: Signatur von $(basename "$tarball") ist ungültig oder stammt nicht vom" >&2
    echo "        Asterisk-Schlüssel $ASTERISK_KEY_FPR. Datei wird NICHT verwendet." >&2
    return 1
  fi
  expected=$(awk 'NR==1 {print tolower($1)}' "$sumfile" 2>/dev/null)
  actual=$(sha256sum "$tarball" | awk '{print $1}')
  if [[ ! $expected =~ ^[0-9a-f]{64}$ || $expected != "$actual" ]]; then
    echo "FEHLER: SHA-256 von $(basename "$tarball") passt nicht zur .sha256-Datei." >&2
    return 1
  fi
  echo "   Signatur und Prüfsumme in Ordnung (Schlüssel $ASTERISK_KEY_FPR)."
}

# ast_fetch NAME ZIELORDNER  → lädt NAME.tar.gz, NAME.tar.gz.asc, NAME.sha256 und prüft sie.
# NAME z. B. asterisk-22-current (neueste) oder asterisk-22.13.0 (feste Version, aus releases/).
ast_fetch() {
  local name=$1 dest=$2 url=$ASTERISK_BASE_URL
  [[ $name == *-current ]] || url="$url/releases"
  mkdir -p "$dest"
  for f in "$name.tar.gz" "$name.tar.gz.asc" "$name.sha256"; do
    rm -f "$dest/$f"
    if ! wget -q -O "$dest/$f" "$url/$f"; then
      echo "FEHLER: $url/$f konnte nicht geladen werden (Version richtig geschrieben?)." >&2
      rm -f "$dest/$f"; return 1
    fi
  done
  ast_verify "$dest/$name.tar.gz" "$dest/$name.tar.gz.asc" "$dest/$name.sha256"
}

# ast_build QUELLORDNER  → configure, Modulauswahl, make (installiert noch nichts)
ast_build() {
  cd "$1"
  ./configure --with-jansson-bundled --with-pjproject-bundled
  make menuselect.makeopts
  # Nur was wir brauchen: PJSIP, keine veralteten Kanäle.
  # chan_sip, chan_skinny und chan_mgcp gibt es in Asterisk 22 nicht mehr; ein unbekannter
  # Name lässt menuselect komplett scheitern. Deutsche Ansagen liefert Asterisk nicht
  # (es gibt kein CORE-SOUNDS-DE-*), die kommen als eigene Audiodateien.
  menuselect/menuselect \
    --disable chan_iax2 --disable chan_unistim --disable chan_motif \
    --enable res_fax --enable app_voicemail --enable cdr_sqlite3_custom \
    menuselect.makeopts
  make -j"$(nproc)"
}

# ---------------------------------------------------------------------------------------------
# Betrieb: systemd-Dienst, Grundeinstellungen, Logrotation, Neustart ohne Gesprächsabbruch.
# Verwendet von install-asterisk.sh (Neuinstallation) und install-homepbx.sh/update.sh (Update).

# Module, die HomePBX nicht braucht. Sie melden sonst bei jedem Start Fehler (fehlende Datenbank,
# RADIUS, LDAP, Entity ID …) und verdecken damit echte Probleme.
AST_NOLOAD=(
  res_config_pgsql res_config_ldap
  cdr_pgsql cel_pgsql cdr_tds cel_tds cdr_radius cel_radius
  cdr_custom cel_custom cdr_sqlite3_custom cel_sqlite3_custom
  res_phoneprov res_pjsip_phoneprov_provider
  res_adsi app_adsiprog app_getcpeid res_smdi
  pbx_dundi res_xmpp res_pjsip_publish_asterisk
  chan_console app_jack
)
AST_NOLOAD_BEGIN="; HomePBX: nicht benötigte Module (Anfang, wird bei jedem Update neu geschrieben)"
AST_NOLOAD_END="; HomePBX: nicht benötigte Module (Ende)"

# ast_write_unit [DATEI] → schreibt die systemd-Unit. Rückgabe 0, wenn sie neu oder geändert ist.
# Eigene Unit statt des alten Init-Skripts aus 'make config': Das meldete beim Neustart
# gelegentlich "already running" und ließ den alten Prozess weiterlaufen.
ast_write_unit() {
  local f=${1:-/etc/systemd/system/asterisk.service} new
  new=$(cat <<'UNIT'
[Unit]
Description=Asterisk Telefonanlage
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=asterisk
Group=asterisk
RuntimeDirectory=asterisk
ExecStart=/usr/sbin/asterisk -mqf -C /etc/asterisk/asterisk.conf
ExecReload=/usr/sbin/asterisk -rx 'core reload'
ExecStop=/usr/sbin/asterisk -rx 'core stop gracefully'
Restart=on-failure
RestartSec=3
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
UNIT
)
  if [[ -f $f && "$(cat "$f")" == "$new" ]]; then
    return 1
  fi
  printf '%s\n' "$new" > "$f"
}

# ast_default_mac → MAC-Adresse der Schnittstelle mit der Standardroute (für die Entity ID)
ast_default_mac() {
  local dev
  dev=$(ip route show default 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')
  cat "/sys/class/net/${dev:-eth0}/address" 2>/dev/null || true
}

# ast_tune_config ETC STAMP [MAC] → passt die Grundeinstellungen von Asterisk an:
#   - modules.conf: nicht benötigte Module nicht laden
#   - asterisk.conf: feste Entity ID (im Container findet Asterisk beim Start sonst manchmal keine MAC)
#   - users.conf: veraltet und von HomePBX nicht genutzt, wird beiseitegelegt
# Setzt AST_CHANGED=1, wenn sich etwas geändert hat (dann ist ein Neustart von Asterisk nötig).
# Von jeder geänderten Datei bleibt beim ersten Mal eine Kopie *.vor-homepbx-STAMP.
ast_tune_config() {
  local etc=$1 stamp=$2 mac=${3:-} f block current tmp m
  AST_CHANGED=0

  f=$etc/modules.conf
  [[ -f $f ]] || printf '[modules]\nautoload=yes\n' > "$f"
  grep -q '^\[modules\]' "$f" || printf '\n[modules]\nautoload=yes\n' >> "$f"
  block=$AST_NOLOAD_BEGIN
  for m in "${AST_NOLOAD[@]}"; do block+=$'\n'"noload => $m.so"; done
  block+=$'\n'$AST_NOLOAD_END
  current=$(sed -n "/^$AST_NOLOAD_BEGIN\$/,/^$AST_NOLOAD_END\$/p" "$f")
  if [[ $current != "$block" ]]; then
    [[ -n $current ]] || cp -p "$f" "$f.vor-homepbx-$stamp"
    sed -i "/^$AST_NOLOAD_BEGIN\$/,/^$AST_NOLOAD_END\$/d" "$f"
    tmp=$(mktemp)
    printf '%s\n' "$block" > "$tmp"
    sed -i "/^\[modules\]/r $tmp" "$f"
    rm -f "$tmp"
    AST_CHANGED=1
  fi

  f=$etc/asterisk.conf
  mac=${mac,,}
  if [[ -f $f ]] && ! grep -Eq '^[[:space:]]*entityid[[:space:]]*=' "$f" &&
     [[ $mac =~ ^([0-9a-f]{2}:){5}[0-9a-f]{2}$ && $mac != 00:00:00:00:00:00 ]]; then
    cp -p "$f" "$f.vor-homepbx-$stamp"
    grep -q '^\[options\]' "$f" || printf '\n[options]\n' >> "$f"
    sed -i "/^\[options\]/a entityid = $mac" "$f"
    AST_CHANGED=1
  fi

  f=$etc/users.conf
  if [[ -f $f ]]; then
    mv "$f" "$f.vor-homepbx-$stamp"
    AST_CHANGED=1
  fi
}

# ast_write_logrotate [DATEI] → Asterisk-Logs wöchentlich rotieren (8 Stück, gepackt).
# Die Anrufliste (cdr-csv) wird nicht rotiert, daraus liest HomePBX die Statistik.
ast_write_logrotate() {
  local f=${1:-/etc/logrotate.d/homepbx-asterisk}
  cat > "$f" <<'CONF'
# HomePBX: Asterisk-Logs aufräumen (die Anrufliste cdr-csv bleibt unberührt)
/var/log/asterisk/messages.log /var/log/asterisk/homepbx-sip.log /var/log/asterisk/full /var/log/asterisk/security.log {
    weekly
    maxsize 20M
    rotate 8
    missingok
    notifempty
    compress
    delaycompress
    sharedscripts
    su asterisk asterisk
    create 0640 asterisk asterisk
    postrotate
        /usr/sbin/asterisk -rx 'logger reload' >/dev/null 2>&1 || true
    endscript
}
CONF
}

# ast_active_calls → Anzahl laufender Gespräche (leer, wenn Asterisk nicht antwortet)
ast_active_calls() {
  asterisk -rx "core show channels count" 2>/dev/null | awk '/active call/ {print $1; exit}'
}

# ast_wait_idle SEKUNDEN → wartet, bis kein Gespräch mehr läuft. 0 = frei, 1 = Zeit abgelaufen.
ast_wait_idle() {
  local max=$1 waited=0 n
  while :; do
    n=$(ast_active_calls)
    [[ -z $n || $n == 0 ]] && return 0
    (( waited >= max )) && return 1
    sleep 10; waited=$((waited + 10))
  done
}

# ast_restart → Asterisk über systemd neu starten. Räumt einen Prozess ab, der noch vom alten
# Init-Skript stammt und beim Stoppen übrig bleibt.
ast_restart() {
  systemctl stop asterisk 2>/dev/null || true
  if pgrep -x asterisk >/dev/null; then
    asterisk -rx 'core stop now' >/dev/null 2>&1 || true
    for _ in $(seq 1 10); do pgrep -x asterisk >/dev/null || break; sleep 1; done
    pkill -x asterisk 2>/dev/null || true
    sleep 1
  fi
  systemctl start asterisk
}
