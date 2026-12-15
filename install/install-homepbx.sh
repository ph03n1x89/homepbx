#!/usr/bin/env bash
# HomePBX – Verwaltungs-App im Debian-LXC installieren oder aktualisieren.
# Voraussetzung: Asterisk 22 ist installiert (install-asterisk.sh).
# Aufruf im Container als root, aus dem entpackten Projektordner:
#   bash install/install-homepbx.sh
# Mehrfach ausführbar: Daten in /var/lib/homepbx bleiben erhalten.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
. "$SRC/install/asterisk-lib.sh"
. "$SRC/install/ui-lib.sh"
APP_DIR=/opt/homepbx
DATA_DIR=/var/lib/homepbx
AST_DIR=/etc/asterisk
GEN_DIR=$AST_DIR/homepbx
PORT=${HOMEPBX_PORT:-8080}
SOUNDS_DIR=/var/lib/asterisk/sounds/homepbx
VM_DIR=/var/spool/asterisk/voicemail/homepbx
FAX_DIR=/var/spool/asterisk/fax
UPDATES_DIR=/var/lib/homepbx-updates
GEN_FILES="pjsip.conf extensions.conf rtp.conf voicemail.conf features.conf"
# Merker für update.sh: Asterisk muss neu starten (Grundeinstellungen oder Dienst geändert)
RESTART_FLAG=/run/homepbx-asterisk-neustart

[[ $EUID -eq 0 ]] || { echo "Bitte als root ausführen." >&2; exit 1; }
command -v asterisk >/dev/null || { echo "Asterisk fehlt – zuerst install-asterisk.sh." >&2; exit 1; }
ui_init "$SRC/install/install-homepbx.sh"
if [[ $UI_OWNER == 1 ]]; then
  [[ -n ${HOMEPBX_UPDATE:-} ]] && ui_banner "Update" "Verwaltungs-App" || ui_banner "Installation" "Verwaltungs-App"
fi

ui_step "Pakete"
ui_run "Paketlisten laden" apt-get update
ui_run "Python, ffmpeg und Hilfsprogramme installieren" apt-get install -y python3-venv python3-pip ffmpeg libtiff-tools logrotate

ui_step "Benutzer"
id homepbx >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin homepbx
usermod -a -G asterisk homepbx

ui_step "Programm nach $APP_DIR"
# Dienst vorher anhalten: Sonst startet er womöglich, während die Dateien gerade getauscht
# werden, findet das Programm nicht und bleibt nach mehreren Versuchen auf „failed“ stehen.
systemctl stop homepbx 2>/dev/null || true
mkdir -p "$APP_DIR"
rm -rf "$APP_DIR/app" "$APP_DIR/providers"
cp -r "$SRC/app" "$SRC/providers" "$APP_DIR/"
[[ -d $APP_DIR/venv ]] || python3 -m venv "$APP_DIR/venv"
ui_run "Python-Umgebung aktualisieren" "$APP_DIR/venv/bin/pip" install -q --upgrade pip
ui_run "HomePBX-Programm installieren" "$APP_DIR/venv/bin/pip" install -q "$APP_DIR/app"

ui_step "Verzeichnisse"
install -d -o homepbx -g homepbx -m 0750 "$DATA_DIR"
install -d -o homepbx -g asterisk -m 2750 "$GEN_DIR"
for f in $GEN_FILES mail.json; do
  [[ -f $GEN_DIR/$f ]] || install -o homepbx -g asterisk -m 0640 /dev/null "$GEN_DIR/$f"
done
[[ -s $GEN_DIR/mail.json ]] || echo '{}' > "$GEN_DIR/mail.json"
# Ansagen: App schreibt, Asterisk liest
install -d -o homepbx -g asterisk -m 2755 "$SOUNDS_DIR"
# Mailbox und Fax: Asterisk schreibt, App liest (Gruppe asterisk)
install -d -o asterisk -g asterisk -m 2750 "$VM_DIR"
# Fax-Ablage: Gruppe darf schreiben, damit die Oberfläche empfangene Faxe löschen kann
install -d -o asterisk -g asterisk -m 2770 "$FAX_DIR"
chmod g+rx /var/spool/asterisk /var/spool/asterisk/voicemail

ui_step "Asterisk Manager (nur lokal)"
if [[ ! -f $DATA_DIR/ami.secret ]]; then
  umask 077
  head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 > "$DATA_DIR/ami.secret"
  chown homepbx:homepbx "$DATA_DIR/ami.secret"
fi
SECRET=$(cat "$DATA_DIR/ami.secret")
STAMP=$(date +%Y%m%d-%H%M%S)
if ! grep -q "HomePBX" "$AST_DIR/manager.conf" 2>/dev/null; then
  [[ -f $AST_DIR/manager.conf ]] && cp "$AST_DIR/manager.conf" "$AST_DIR/manager.conf.vor-homepbx-$STAMP"
fi
cat > "$AST_DIR/manager.conf" <<CONF
; HomePBX: Manager-Schnittstelle nur auf localhost
[general]
enabled = yes
port = 5038
bindaddr = 127.0.0.1
; Die Oberfläche fragt regelmäßig ab (Status, Erreichbarkeit) – nicht jede Verbindung loggen
displayconnects = no

[homepbx]
secret = $SECRET
deny = 0.0.0.0/0.0.0.0
permit = 127.0.0.1/255.255.255.255
read = system,call,reporting,command,user
write = system,call,reporting,command,user
CONF
chown asterisk:asterisk "$AST_DIR/manager.conf"; chmod 640 "$AST_DIR/manager.conf"
asterisk -rx "manager reload" >/dev/null 2>&1 || true

ui_step "Hauptdateien binden die erzeugten Dateien ein"
for f in $GEN_FILES; do
  if ! grep -q "^#include homepbx/$f" "$AST_DIR/$f" 2>/dev/null; then
    [[ -f $AST_DIR/$f ]] && cp "$AST_DIR/$f" "$AST_DIR/$f.vor-homepbx-$STAMP"
    printf '; Wird von HomePBX verwaltet. Inhalte in %s/%s\n#include homepbx/%s\n' "$GEN_DIR" "$f" "$f" > "$AST_DIR/$f"
    chown asterisk:asterisk "$AST_DIR/$f"
  fi
done

ui_step "Deutsche Töne (Wählton, Freizeichen, Besetzt)"
if [[ -f $AST_DIR/indications.conf ]] && grep -q '^country *= *us' "$AST_DIR/indications.conf"; then
  cp "$AST_DIR/indications.conf" "$AST_DIR/indications.conf.vor-homepbx-$STAMP"
  sed -i 's/^country *= *us/country=de/' "$AST_DIR/indications.conf"
fi

ui_step "SIP-Mitschnitt: eigene Logdatei (wird nur bei 'pjsip set logger on' gefüllt)"
if [[ -f $AST_DIR/logger.conf ]] && ! grep -q '^homepbx-sip.log' "$AST_DIR/logger.conf"; then
  cp "$AST_DIR/logger.conf" "$AST_DIR/logger.conf.vor-homepbx-$STAMP"
  if grep -q '^\[logfiles\]' "$AST_DIR/logger.conf"; then
    sed -i '/^\[logfiles\]/a homepbx-sip.log => verbose(1)' "$AST_DIR/logger.conf"
  else
    printf '\n[logfiles]\nhomepbx-sip.log => verbose(1)\n' >> "$AST_DIR/logger.conf"
  fi
  asterisk -rx "logger reload" >/dev/null 2>&1 || true
fi

ui_step "Asterisk-Logs aufräumen (logrotate)"
ast_write_logrotate /etc/logrotate.d/homepbx-asterisk

ui_step "Asterisk-Grundeinstellungen (unbenutzte Module aus, Entity ID, users.conf)"
ast_tune_config "$AST_DIR" "$STAMP" "$(ast_default_mac)"
[[ $AST_CHANGED == 1 ]] && touch "$RESTART_FLAG"

ui_step "Asterisk als systemd-Dienst"
if ast_write_unit /etc/systemd/system/asterisk.service; then
  # Ältere Installationen liefen über /etc/init.d/asterisk. Das Skript wird beiseitegelegt;
  # der laufende Prozess bleibt bis zum nächsten Neustart (update.sh erledigt das).
  if [[ -f /etc/init.d/asterisk ]]; then
    update-rc.d -f asterisk remove >/dev/null 2>&1 || true
    install -d -m 0700 /var/backups/homepbx
    mv /etc/init.d/asterisk "/var/backups/homepbx/asterisk.init.vor-homepbx-$STAMP"
  fi
  systemctl daemon-reload
  systemctl enable asterisk >/dev/null 2>&1
  touch "$RESTART_FLAG"
fi

ui_step "Anrufliste (CDR) für die App lesbar"
chmod g+rx /var/log/asterisk /var/log/asterisk/cdr-csv 2>/dev/null || true
chmod g+r /var/log/asterisk/messages.log /var/log/asterisk/homepbx-sip.log 2>/dev/null || true

ui_step "Einstellungen des Dienstes (z. B. Reverse-Proxy)"
if [[ ! -f /etc/default/homepbx ]]; then
  # Neuinstallation: Oberfläche nur aus dem eigenen Netz des Containers und vom Gerät, das gerade
  # per SSH installiert. Andere Admin-Netze vorab mit HOMEPBX_ADMIN_NETS=… angeben oder später eintragen.
  if [[ -n "${HOMEPBX_ADMIN_NETS:-}" ]]; then
    ADMIN_NETS="$HOMEPBX_ADMIN_NETS"
  else
    ADMIN_NETS="127.0.0.1/32"
    OWN_NET=$( { ip -o -4 route show scope link 2>/dev/null || true; } | awk '$1 ~ /\// {print $1; exit}')
    [[ -n "$OWN_NET" ]] && ADMIN_NETS="$ADMIN_NETS,$OWN_NET"
    SSH_CLIENT_VAL=${SSH_CLIENT:-}
    SSH_IP=${SSH_CLIENT_VAL%% *}
    [[ -n "$SSH_IP" ]] && ADMIN_NETS="$ADMIN_NETS,$SSH_IP"
  fi
  cat > /etc/default/homepbx <<DEF
# IP-Adressen von Reverse-Proxys (z. B. Nginx Proxy Manager), denen HomePBX
# die Header X-Forwarded-For/-Proto glaubt. Mehrere durch Komma trennen. Nur feste Adressen, kein „*“.
HOMEPBX_TRUSTED_PROXIES=127.0.0.1

# Mit Proxy: Port 8080 nur für die Proxys oben und den Container selbst (andere Geräte: 403).
# Erst einschalten, wenn die Oberfläche über den Proxy läuft. Notzugang: Konsole/SSH-Tunnel auf 127.0.0.1:8080.
#HOMEPBX_BACKEND_PROXY_ONLY=1

# Aus welchen Netzen die Oberfläche erreichbar ist (Komma-getrennt, IPs oder Netze wie 192.168.20.0/24).
# Bei der Installation gesetzt auf: das Netz dieses Containers, den Rechner selbst und das Gerät,
# von dem aus installiert wurde. Weitere Admin-Geräte oder -Netze hier ergänzen, dann
# systemctl restart homepbx. Telefone brauchen die Oberfläche nicht.
HOMEPBX_ALLOWED_NETS=$ADMIN_NETS
DEF
  ui_ok "Oberfläche erreichbar aus: $ADMIN_NETS ${C_D}(änderbar in /etc/default/homepbx)${C_0}"
fi
# Zugriffsregeln (ab 0.9.x) bei bestehenden Installationen als Vorlage ergänzen
if ! grep -q "HOMEPBX_ALLOWED_NETS" /etc/default/homepbx; then
  cat >> /etc/default/homepbx <<'DEF'

# Aus welchen Netzen die Oberfläche erreichbar ist (Komma-getrennt). Ohne Eintrag:
# nur Heimnetze (10.x, 172.16-31.x, 192.168.x, IPv6 fc00::/7 und fe80::/10) und der Rechner selbst.
# Empfohlen: nur das Admin-Netz und ggf. den Proxy, z. B.
#HOMEPBX_ALLOWED_NETS=127.0.0.1,192.168.20.0/24,192.168.30.2
# Nur noch per HTTPS über einen Reverse-Proxy: unverschlüsselte Aufrufe werden auf diese
# Adresse umgeleitet (vom Rechner selbst geht es weiter ohne HTTPS, als Notzugang).
#HOMEPBX_REQUIRE_HTTPS=1
#HOMEPBX_PUBLIC_URL=https://pbx.example.org
# Auf welcher Adresse die Oberfläche lauscht (Standard: alle). Nur über einen Proxy auf
# demselben Rechner: 127.0.0.1
#HOMEPBX_LISTEN=0.0.0.0
DEF
fi

ui_step "systemd-Dienst"
cat > /etc/systemd/system/homepbx.service <<UNIT
[Unit]
Description=HomePBX Verwaltungs-App
After=network-online.target asterisk.service
StartLimitIntervalSec=120
StartLimitBurst=10

[Service]
User=homepbx
Group=asterisk
UMask=0027
Environment=HOMEPBX_DATA=$DATA_DIR
Environment=HOMEPBX_ASTERISK_DIR=$GEN_DIR
Environment=HOMEPBX_PROVIDERS=$APP_DIR/providers
Environment=HOMEPBX_PORT=$PORT
Environment=HOMEPBX_UPDATES_DIR=$UPDATES_DIR
EnvironmentFile=-/etc/default/homepbx
ExecStart=$APP_DIR/venv/bin/python -m homepbx.web
Restart=on-failure
RestartSec=2
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$DATA_DIR $GEN_DIR $SOUNDS_DIR $FAX_DIR
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
ui_step "Update-Prüfung (täglich und auf Knopfdruck aus der Oberfläche)"
# Ergebnis schreibt der Root-Dienst nur in sein eigenes Verzeichnis; die App liest es.
install -d -o root -g root -m 0755 "$UPDATES_DIR"
# frühere Ablage im Datenverzeichnis der App aufräumen (rm folgt keinen Verknüpfungen)
rm -f "$DATA_DIR/updates.json" "$DATA_DIR/updates.tmp"
cat > /etc/systemd/system/homepbx-updates.service <<UNIT
[Unit]
Description=HomePBX: verfügbare Updates prüfen (installiert nichts)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=HOMEPBX_DATA=$DATA_DIR
Environment=HOMEPBX_UPDATES_DIR=$UPDATES_DIR
StateDirectory=homepbx-updates
StateDirectoryMode=0755
UMask=0022
ExecStart=$APP_DIR/venv/bin/homepbx-check-updates
Nice=10
NoNewPrivileges=yes
ProtectSystem=full
ProtectHome=yes
PrivateTmp=yes
UNIT
cat > /etc/systemd/system/homepbx-updates.timer <<'UNIT'
[Unit]
Description=HomePBX: Updates täglich prüfen

[Timer]
OnBootSec=2min
OnCalendar=daily
RandomizedDelaySec=2h
Persistent=true

[Install]
WantedBy=timers.target
UNIT
cat > /etc/systemd/system/homepbx-updates.path <<UNIT
[Unit]
Description=HomePBX: Update-Prüfung auf Anforderung der Oberfläche

[Path]
PathExists=$DATA_DIR/updates.request
Unit=homepbx-updates.service

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
ui_run "Dienste aktivieren" systemctl enable --now homepbx-updates.timer homepbx-updates.path
ui_run "HomePBX-Dienst einschalten" systemctl enable --now homepbx
ui_run "HomePBX (neu) starten" systemctl restart homepbx
systemctl start --no-block homepbx-updates.service

ui_step "Fertig"
IP=$(hostname -I | awk '{print $1}')
# Einrichtungsschlüssel anzeigen, solange noch kein Benutzer angelegt ist (die App legt ihn beim Start an)
USERS=$(runuser -u homepbx -- "$APP_DIR/venv/bin/python" -c "import sqlite3; print(sqlite3.connect('file:$DATA_DIR/homepbx.sqlite3?mode=ro', uri=True).execute('SELECT COUNT(*) FROM app_user').fetchone()[0])" 2>/dev/null || echo 0)
if [[ $USERS == 0 ]]; then
  for _ in $(seq 1 20); do [[ -f $DATA_DIR/setup.key ]] && break; sleep 0.5; done
fi
KEY=
[[ -f $DATA_DIR/setup.key ]] && KEY=$(cat "$DATA_DIR/setup.key")
if [[ -n ${HOMEPBX_UPDATE:-} ]]; then
  ui_ok "App aktualisiert und gestartet."
  ui_info "Oberfläche: http://$IP:$PORT/"
else
  ui_box_begin "HomePBX ist installiert"
  ui_kv "Oberfläche" "http://$IP:$PORT/"
  ui_kv "Protokoll" "$UI_LOG"
  ui_box_line ""
  if [[ -n $KEY ]]; then
    ui_box_line "Beim ersten Aufruf legst du dort den ersten Benutzer an."
    ui_kv_hl "Einrichtungs-" "$KEY"
    ui_kv "schlüssel" "(nochmal anzeigen: cat $DATA_DIR/setup.key)"
    ui_box_line ""
  fi
  ui_box_line "Wer darf die Oberfläche öffnen? Eingestellt in /etc/default/homepbx"
  ui_box_line "(HOMEPBX_ALLOWED_NETS). Kommt dein Rechner nicht an die Seite (anderes Netz):"
  ui_box_line "sein Netz dort ergänzen, dann 'systemctl restart homepbx' (siehe ANLEITUNG.md)."
  ui_box_end
fi
if [[ -n $KEY && -n ${HOMEPBX_UPDATE:-} ]]; then
  echo "   Beim ersten Aufruf legst du dort den ersten Benutzer an. Dafür brauchst du diesen"
  echo "   Einrichtungsschlüssel: $KEY"
  echo "   (später nochmal anzeigen: cat $DATA_DIR/setup.key)"
fi
echo "   Notfall-Zugang: runuser -u homepbx -- env HOMEPBX_DATA=$DATA_DIR $APP_DIR/venv/bin/homepbx passwort NAME"
if [[ -f /run/reboot-required ]]; then
  ui_warn "WICHTIG: Bitte den Rechner einmal neu starten (reboot). Debian hat Systempakete aktualisiert, die erst danach greifen. Asterisk und HomePBX starten von selbst."
fi
echo "   Hinweis: Nach dem ersten Einrichten 'Änderungen anwenden' und Asterisk einmal neu starten."
if [[ -f $RESTART_FLAG && -z ${HOMEPBX_UPDATE:-} ]]; then
  echo "   Asterisk-Grundeinstellungen wurden geändert. Wenn niemand telefoniert: systemctl restart asterisk"
fi
