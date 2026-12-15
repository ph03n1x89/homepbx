# HomePBX: Ausgabe der Installationsskripte (Farben, nummerierte Schritte, Fortschrittsanzeige).
# Wird von install.sh, install-asterisk.sh, install-homepbx.sh und update.sh eingebunden (source).
#
# Verhalten:
#   - Farben und Fortschrittsanzeige nur auf einem Terminal. In einer Pipe oder Datei kommt
#     schlichter Text ohne Steuerzeichen. NO_COLOR=1 oder TERM=dumb schaltet Farben aus.
#   - Symbole (✓ ✗ ▸) nur bei UTF-8-Zeichensatz, sonst ASCII.
#   - Die Ausgabe langer Befehle (apt, pip, make …) landet im Protokoll
#     (/var/log/homepbx-install.log, änderbar mit HOMEPBX_LOG=…) und wird nur bei einem
#     Fehler gezeigt.
#   - Schritte zählt die Bibliothek selbst: jede Zeile "ui_step …" am Zeilenanfang eines
#     Skripts ist ein Schritt (ui_init zählt sie).

# Eigene Zähler für verschachtelte Aufrufe (install.sh → install-asterisk.sh …)
UI_OWNER=0

ui_init() {
  # ui_init DATEI…  → Gesamtzahl der Schritte aus den genannten Skripten, falls nicht schon gesetzt
  local f n
  if [[ -t 1 && -z ${NO_COLOR:-} && ${TERM:-dumb} != dumb ]]; then UI_COLOR=1; else UI_COLOR=0; fi
  if [[ -t 1 && ${TERM:-dumb} != dumb ]]; then UI_TTY=1; else UI_TTY=0; fi
  if [[ ${LC_ALL:-${LC_CTYPE:-${LANG:-}}} =~ [Uu][Tt][Ff]-?8 ]]; then UI_UTF=1; else UI_UTF=0; fi
  if (( UI_COLOR )); then
    C_B=$'\033[1m'; C_D=$'\033[2m'; C_R=$'\033[31m'; C_G=$'\033[32m'
    C_Y=$'\033[33m'; C_C=$'\033[36m'; C_0=$'\033[0m'
  else
    C_B=''; C_D=''; C_R=''; C_G=''; C_Y=''; C_C=''; C_0=''
  fi
  if (( UI_UTF )); then
    S_OK='✓'; S_ERR='✗'; S_WARN='!'; S_STEP='▸'; S_DOT='·'
    S_TL='┌'; S_BL='└'; S_V='│'; S_H='─'
    UI_FRAMES=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)
  else
    S_OK='ok'; S_ERR='X'; S_WARN='!'; S_STEP='>'; S_DOT='-'
    S_TL='+'; S_BL='+'; S_V='|'; S_H='-'
    UI_FRAMES=('|' '/' '-' '\')
  fi

  # Protokoll: bevorzugt /var/log, sonst /tmp (z. B. wenn jemand ohne Rechte aufruft)
  UI_LOG=${HOMEPBX_LOG:-/var/log/homepbx-install.log}
  if ! { : >> "$UI_LOG"; } 2>/dev/null; then UI_LOG=/tmp/homepbx-install-$$.log; : >> "$UI_LOG"; fi
  chmod 600 "$UI_LOG" 2>/dev/null || true
  export HOMEPBX_LOG=$UI_LOG
  printf '\n===== %s  %s =====\n' "$(date '+%F %T')" "$(basename "$0")" >> "$UI_LOG"

  # Zähler gemeinsam für alle Skripte eines Aufrufs (Datei, die der erste Aufrufer anlegt)
  if [[ -z ${UI_STATE:-} || ! -f ${UI_STATE:-} ]]; then
    UI_STATE=$(mktemp /tmp/homepbx-ui.XXXXXX)
    echo 0 > "$UI_STATE"
    export UI_STATE
    UI_OWNER=1
  fi
  if [[ -z ${UI_TOTAL:-} ]]; then
    UI_TOTAL=0
    for f in "$@"; do
      n=$(grep -c '^ui_step ' "$f" || true)
      UI_TOTAL=$((UI_TOTAL + n))
    done
    export UI_TOTAL
  fi
  export DEBIAN_FRONTEND=noninteractive
  trap ui_on_exit EXIT
}

ui_on_exit() {
  local rc=$?
  [[ -n ${UI_PID:-} ]] && kill "$UI_PID" 2>/dev/null
  (( UI_TTY )) && printf '\033[?25h'
  if (( UI_OWNER )); then
    rm -f "$UI_STATE"
    if (( rc != 0 )); then
      printf '\n%s%s Abgebrochen (Fehlercode %s).%s Protokoll: %s\n' "$C_R$C_B" "$S_ERR" "$rc" "$C_0" "$UI_LOG" >&2
      printf '  Meist hilft es, die Ursache zu beheben (z. B. Internetverbindung) und das Skript erneut zu starten.\n' >&2
    fi
  fi
  return $rc
}

# ui_banner TITEL [UNTERTITEL]
ui_banner() {
  local t="HomePBX · $1" u=${2:-}
  ui_pad() { local x=$1; while (( ${#x} < 38 )); do x+=' '; done; printf '%s' "$x"; }
  printf '\n'
  if (( UI_UTF )); then
    printf '  %s╭──────────────────────────────────────────╮%s\n' "$C_C" "$C_0"
    printf '  %s│%s  %s%s%s  %s│%s\n' "$C_C" "$C_0" "$C_B" "$(ui_pad "$t")" "$C_0" "$C_C" "$C_0"
    [[ -n $u ]] && printf '  %s│%s  %s%s%s  %s│%s\n' "$C_C" "$C_0" "$C_D" "$(ui_pad "$u")" "$C_0" "$C_C" "$C_0"
    printf '  %s╰──────────────────────────────────────────╯%s\n' "$C_C" "$C_0"
  else
    printf '  +------------------------------------------+\n'
    printf '  |  %s  |\n' "$(ui_pad "HomePBX - $1")"
    [[ -n $u ]] && printf '  |  %s  |\n' "$(ui_pad "$u")"
    printf '  +------------------------------------------+\n'
  fi
  printf '  %sProtokoll: %s%s\n' "$C_D" "$UI_LOG" "$C_0"
}

# ui_step TEXT → nummerierter Schritt "[3/22] Text". Bei UI_NESTED=1 (Aufruf aus update.sh)
# nur als eingerückte Unterzeile.
ui_step() {
  local n
  printf '\n### %s\n' "$*" >> "$UI_LOG"
  if [[ ${UI_NESTED:-} == 1 ]]; then
    printf '    %s%s %s%s\n' "$C_D" "$S_DOT" "$*" "$C_0"
    return 0
  fi
  n=$(( $(cat "$UI_STATE") + 1 ))
  echo "$n" > "$UI_STATE"
  printf '\n%s%s [%s/%s]%s %s%s%s\n' "$C_C$C_B" "$S_STEP" "$n" "${UI_TOTAL:-?}" "$C_0" "$C_B" "$*" "$C_0"
}

ui_ok()   { printf '  %s%s%s %s\n' "$C_G" "$S_OK" "$C_0" "$*"; }
ui_info() { printf '    %s%s%s\n' "$C_D" "$*" "$C_0"; }
ui_warn() { printf '  %s%s %s%s\n' "$C_Y" "$S_WARN" "$*" "$C_0" >&2; }
ui_err()  { printf '  %s%s %s%s\n' "$C_R" "$S_ERR" "$*" "$C_0" >&2; }

# ui_run BESCHREIBUNG BEFEHL… → führt den Befehl aus, Ausgabe ins Protokoll. Auf dem Terminal
# mit Spinner und Laufzeit. Bei Fehler: letzte Zeilen der Ausgabe anzeigen, Rückgabewert des
# Befehls zurückgeben (mit set -e bricht das Skript dann ab).
ui_run() {
  local label=$1 rc=0 start=$SECONDS i=0 offset secs
  shift
  offset=$(stat -c %s "$UI_LOG" 2>/dev/null || echo 0)
  printf '$ %s\n' "$*" >> "$UI_LOG"
  if (( UI_TTY )); then
    printf '\033[?25l'
    "$@" >> "$UI_LOG" 2>&1 < /dev/null &
    UI_PID=$!
    while kill -0 "$UI_PID" 2>/dev/null; do
      printf '\r\033[K  %s%s%s %s %s%ss%s' "$C_C" "${UI_FRAMES[i % ${#UI_FRAMES[@]}]}" "$C_0" "$label" "$C_D" "$((SECONDS - start))" "$C_0"
      i=$((i + 1))
      sleep 0.1
    done
    wait "$UI_PID" || rc=$?
    UI_PID=''
    printf '\r\033[K\033[?25h'
  else
    "$@" >> "$UI_LOG" 2>&1 < /dev/null || rc=$?
  fi
  secs=$((SECONDS - start))
  if (( rc == 0 )); then
    if (( secs >= 2 )); then ui_ok "$label ${C_D}(${secs}s)${C_0}"; else ui_ok "$label"; fi
    return 0
  fi
  ui_err "$label: fehlgeschlagen (Fehlercode $rc)"
  printf '    %sLetzte Zeilen der Ausgabe:%s\n' "$C_D" "$C_0" >&2
  tail -c +"$((offset + 1))" "$UI_LOG" | tail -n 25 | sed 's/^/    | /' >&2
  printf '    %sVollständiges Protokoll: %s%s\n' "$C_D" "$UI_LOG" "$C_0" >&2
  return "$rc"
}

# Kasten für Zusammenfassungen: ui_box_begin TITEL, ui_kv NAME WERT, ui_box_line TEXT, ui_box_end
ui_box_begin() {
  printf '\n  %s%s%s %s%s%s %s%s\n' "$C_G" "$S_TL" "$S_H" "$C_B" "$1" "$C_0$C_G" "$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H" "$C_0"
}
ui_kv()       { printf '  %s%s%s  %s%-14s%s %s\n' "$C_G" "$S_V" "$C_0" "$C_D" "$1" "$C_0" "$2"; }
ui_kv_hl()    { printf '  %s%s%s  %s%-14s%s %s%s%s\n' "$C_G" "$S_V" "$C_0" "$C_D" "$1" "$C_0" "$C_B$C_Y" "$2" "$C_0"; }
ui_box_line() { printf '  %s%s%s  %s\n' "$C_G" "$S_V" "$C_0" "$*"; }
ui_box_end()  { printf '  %s%s%s%s\n' "$C_G" "$S_BL" "$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H$S_H" "$C_0"; }
