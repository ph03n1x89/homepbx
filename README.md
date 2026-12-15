<p align="center"><img src="app/homepbx/static/icon.svg" alt="HomePBX-Logo" width="120"></p>

# HomePBX

Eine einfache Telefonanlage für Zuhause und das Homelab, auf Basis von Asterisk 22.
Sie kann, was eine echte Telefonanlage kann (mehrere Anbieter, Nebenstellen, Sprachmenü,
Anrufbeantworter, Fax), hat aber eine Oberfläche in Alltagssprache statt der vielen
Fachbegriffe von FreePBX und Co.

Status: **0.9 (Vorabversion)**. Änderungen stehen im [CHANGELOG.md](CHANGELOG.md); es gibt noch keine Releases, der Hauptzweig `main` ist der aktuelle Stand.
Läuft im Alltag an einem privaten Telekom-Anschluss („Telekom privat“). Getestet sind außerdem Telekom Cloud PBX und
dus.net. Die Vorlagen für die übrigen Anbieter sind noch ungetestet, Rückmeldungen sind willkommen.

> **Hinweis:** Vorabversion, keine Gewähr, nicht für Notrufe (110/112) oder geschäftskritische Telefonie. Siehe [Haftungsausschluss](#haftungsausschluss).

## Was HomePBX kann

- **Leitungen** von Telekom (privat und Cloud PBX), Vodafone, 1&1, o2, sipgate, easybell, dus.net, placetel, M-net oder eigenem SIP-Anbieter;
  mehrere Rufnummern je Leitung
- **Telefone** (Tischtelefone wie Yealink, Snom, Fanvil, Grandstream, Cisco SPA; DECT wie Gigaset oder
  Yealink W-Serie; FRITZ!Box/FRITZ!Fon; Analogadapter; Apps wie Zoiper, Groundwire, PhonerLite, Linphone,
  MicroSIP) mit Einrichtungshilfe je Gerät, Gruppen, die gleichzeitig klingeln, externe Ziele wie das Handy
- **Eingehend**: je Rufnummer ein Ablauf, z. B. erst Telefon, dann Mailbox; Regeln für anonyme Anrufer
- **Sprachmenüs** mit eigenen Audiodateien („Drücken Sie die 1 …“), **Zeitpläne** (Bürozeiten, Feiertagsschalter)
- **Anrufbeantworter** mit Versand der Nachricht per E-Mail, **Fax-Empfang** als PDF per E-Mail
- **Telefonbuch** mit Namensanzeige bei Anrufen, Import/Export als vCard und CSV, Abruf durch Yealink-Telefone
- **Sperrliste**: Werbeanrufer, Vorwahlen oder anonyme Anrufer mit einem Klick aus der Anrufliste sperren
- Nicht stören, Rufumleitung und Weiterverbinden über Sterncodes, Heranholen, Besetztlampen (BLF)
- Anrufliste mit Suche, Filtern, Blättern, CSV-Export und „Wer ruft am häufigsten an?“; Statistik, aktive Gespräche, SIP-Mitschnitt zur Fehlersuche
- **Rückruf-Hinweis**: Mail bei verpassten Anrufen (gesammelt, mit Name aus dem Telefonbuch)
- **Erreichbarkeit**: Protokoll, wann Rufnummern und Telefone an- und abgemeldet waren, Mail bei Ausfall
- **Benutzer** mit Rollen (Administrator oder Benutzer mit nur dem eigenen Telefon), freiwillige
  Zwei-Faktor-Anmeldung
- Verschlüsselte Sicherung und Wiederherstellung, gespeicherte Stände bei jedem „Änderungen anwenden“,
  Update-Hinweise
- Oberfläche mit Darkmode, auf dem Handy bedienbar, per Tastatur und Screenreader nutzbar
- **Sprachen**: Oberfläche und Mails auf Deutsch oder Englisch, jederzeit umschaltbar; weitere Sprachen
  lassen sich als eine Datei ergänzen

Bewusst nicht enthalten: Warteschlangen/Callcenter, Mehrmandanten, Abrechnung, Faxversand,
Text-zu-Sprache.

## Voraussetzungen

- Debian 12 oder 13, am einfachsten als LXC-Container auf Proxmox (1 CPU, 1 GB RAM, 8 GB Platte reichen)
- Feste IP-Adresse im Heimnetz
- Zugangsdaten deines Telefonie-Anbieters

## Installation

Ausführlich für Einsteiger: [ANLEITUNG.md](ANLEITUNG.md).

Als root im Container:

```bash
apt-get install -y git
git clone https://github.com/ph03n1x89/homepbx.git /root/homepbx
cd /root/homepbx
bash install/install.sh
```

Alternativ das Repository auf GitHub als ZIP herunterladen (**Code → Download ZIP**), in den
Container kopieren und entpacken. Updates gehen mit Git aber bequemer.

Das Skript baut Asterisk 22 aus dem offiziellen Quellcode (dauert 10 bis 30 Minuten),
richtet die Verwaltungs-App als Dienst ein und zeigt am Ende die Adresse der Oberfläche,
z. B. `http://192.168.1.10:8080/`, und einen einmaligen Einrichtungsschlüssel. Mit diesem
Schlüssel legst du beim ersten Aufruf den ersten Benutzer an (`cat /var/lib/homepbx/setup.key`
zeigt ihn erneut).

Die Oberfläche ist danach nur aus dem Netz des Containers und vom Gerät erreichbar, von dem aus
du installiert hast, auch die Ersteinrichtung. Sitzt dein Rechner in einem anderen Netz, trägst du
es in `/etc/default/homepbx` bei `HOMEPBX_ALLOWED_NETS` ein und startest mit
`systemctl restart homepbx` neu (oder gibst es beim Installieren mit
`HOMEPBX_ADMIN_NETS=127.0.0.1,192.168.20.0/24 bash install/install.sh` an). Einzelheiten:
[ANLEITUNG.md](ANLEITUNG.md), Schritt 4.

Danach in der Oberfläche:

1. **Leitungen**: Anbieter wählen, Rufnummern und Passwort eintragen
2. **Telefone**: Telefone anlegen; die Zugangsdaten für das Gerät stehen danach auf der Seite
3. **Eingehend**: festlegen, was bei Anrufen auf jeder Nummer passiert
4. **Änderungen anwenden**

### Router

Die Anlage meldet sich selbst bei deinem Anbieter an, eine Portfreigabe ist nicht nötig.
Gib in den Einstellungen die öffentliche Adresse deines Anschlusses an (DynDNS-Name oder IP),
damit der Ton in beide Richtungen ankommt.

### Update

```bash
cd /root/homepbx && bash install/update.sh
```

Sichert vorher Einstellungen, Ansagen und Datenbank nach `/var/backups/homepbx/` (die letzten 5),
holt den neuen Stand, richtet die App neu ein, erzeugt die Konfiguration neu und lädt Asterisk neu.
Laufende Gespräche bleiben bestehen, die Oberfläche ist nur ein paar Sekunden weg. Ändert ein
Update Grundeinstellungen von Asterisk (Module, systemd-Dienst), startet das Skript Asterisk
einmal neu, aber erst, wenn kein Gespräch mehr läuft (höchstens 10 Minuten warten, sonst Hinweis).
Am Ende steht der Befehl, mit dem du zur Sicherung zurückkehrst.

Asterisk selbst (eigener Bau, nicht über apt) auf eine neue Version der Reihe 22 bringen:

```bash
cd /root/homepbx && bash install/update-asterisk.sh 22.13.0
```

Prüft die Signatur des Asterisk-Teams (Schlüssel in `install/keys/`), baut im laufenden Betrieb
und startet Asterisk erst neu, wenn kein Gespräch läuft. Details und Rückweg: ANLEITUNG.md.

### Passwort vergessen und andere Notfälle

```bash
H="runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx /opt/homepbx/venv/bin/homepbx"
$H passwort NAME            # neues Passwort setzen
$H zwei-faktor-aus NAME     # Zwei-Faktor-Anmeldung ausschalten (Handy verloren)
$H admin NAME               # Benutzer wieder zum Administrator machen
$H set web_https_only 0     # „Nur noch per HTTPS“ ausschalten (Proxy kaputt)
```

## Sicherheit

- Die Oberfläche gehört ins Heimnetz, nicht ins Internet. Sie antwortet nur Geräten aus den
  erlaubten Netzen (`HOMEPBX_ALLOWED_NETS`) und wertet Proxy-Header nur von eingetragenen
  Reverse-Proxys aus (`HOMEPBX_TRUSTED_PROXIES`).
- Den ersten Zugang legt nur an, wer den Einrichtungsschlüssel aus der Installation kennt.
  Zwei-Faktor-Anmeldung ist je Benutzer einschaltbar, Familienmitglieder bekommen die Rolle
  **Benutzer** und sehen nur ihr eigenes Telefon.
- Über einen Reverse-Proxy lässt sich „Nur noch per HTTPS“ einschalten
  (Einstellungen → Zugriff auf die Oberfläche).
- Welche Ports wofür nötig sind: [docs/firewall.md](docs/firewall.md).
- Telefonie von unterwegs ist bewusst nicht vorgesehen.
- Auslandsgespräche sind je Telefon abschaltbar. Das schützt vor teuren Anrufen,
  falls doch einmal ein Zugang in falsche Hände gerät.

## Aufbau

| Ordner | Inhalt |
| --- | --- |
| `app/` | Verwaltungs-App (Python, FastAPI, SQLite) mit Tests |
| `providers/` | Vorlagen für Telefonie-Anbieter als YAML |
| `install/` | Installationsskripte für Debian |
| `docs/` | Datenmodell, Entscheidungen, Funktionsbeschreibung, Firewall |

Die App speichert alles in einer SQLite-Datenbank und erzeugt daraus die Asterisk-Konfiguration
(`/etc/asterisk/homepbx/`). Fällt die App aus, telefoniert die Anlage weiter.

Entwicklung:

```bash
cd app && python3 -m venv .venv && .venv/bin/pip install -e ".[test]" && .venv/bin/pytest
```

## Neuer Anbieter

Eine Datei in `providers/` anlegen, am besten eine vorhandene Vorlage kopieren.
Wer einen Anbieter erfolgreich getestet hat: gern als Pull Request oder als Issue melden.

## Fehler melden und Sicherheit

Fehler und Wünsche bitte als Issue auf GitHub melden (ohne Passwörter und echte Rufnummern). Sicherheitslücken bitte nicht öffentlich melden, sondern wie in [SECURITY.md](SECURITY.md) beschrieben.

## Neue Sprache

Jede Sprache ist eine Datei `app/homepbx/locales/<code>.yaml`: Schlüssel ist der deutsche Text,
Wert die Übersetzung. Fehlende oder leere Einträge erscheinen auf Deutsch.

```bash
cd app
.venv/bin/homepbx sprache neu fr Français   # Datei anlegen bzw. um neue Texte ergänzen
# leere Einträge ausfüllen (Platzhalter wie %(name)s beibehalten, Mehrzahl als [Einzahl, Mehrzahl])
.venv/bin/homepbx sprache pruefen           # zeigt Fehlendes, Überflüssiges, falsche Platzhalter
.venv/bin/pytest tests/test_i18n.py
```

Unter `_meta` stehen Name und Datumsformate der Sprache. Die Sprache erscheint dann automatisch
in der Auswahl. Die Adressen der Seiten (`/leitungen`, `/telefone` …) bleiben deutsch.

## Haftungsausschluss

HomePBX ist eine **Vorabversion zum Testen**, entwickelt als Hobbyprojekt. Es wird – wie in
der GPL-3.0 beschrieben – **ohne jede Gewähr** bereitgestellt, soweit das Gesetz das zulässt. Der Betrieb
geschieht **auf eigene Verantwortung**.

- **Keine Notrufe verlassen.** Nutze für **110 und 112** immer ein Telefon, das nicht von HomePBX
  abhängt (z. B. Mobiltelefon). Ob und wie Notrufe über deinen Anbieter und diese Anlage laufen,
  ist nicht getestet und nicht zugesichert; eine Standortübermittlung wird nicht geleistet.
- Nicht für geschäftskritische Telefonie oder Umgebungen gedacht, in denen ein Ausfall Schaden anrichtet.
- Eine falsch eingerichtete oder ungesicherte Anlage kann **Kosten verursachen** (z. B. Missbrauch durch
  Dritte, Anrufe zu teuren Zielen). Halte Asterisk und HomePBX aktuell, setze starke Passwörter und
  mache die Anlage nicht ungeschützt aus dem Internet erreichbar (siehe Abschnitt „Sicherheit“).
- Sichere deine Daten regelmäßig (Einstellungen → Sicherung) und teste die Wiederherstellung.
- Die Anbieter-Vorlagen sind teils ungetestet und können sich ändern; Zusagen deines Anbieters
  gelten nur vertraglich zwischen dir und ihm.

## Datenschutz und Aufzeichnungen

Anrufbeantworter (Mailbox), Fax-Empfang, Anrufliste, Telefonbuch, Benachrichtigungen per E-Mail und der
SIP-Mitschnitt zur Fehlersuche speichern oder übermitteln personenbezogene Daten (Rufnummern,
Namen, Sprachnachrichten, Faxinhalte, Zeitpunkte). Du bist als Betreiber selbst dafür verantwortlich,
dass du sie rechtmäßig nutzt:

- Das **Fernmeldegeheimnis** und das Datenschutzrecht (DSGVO, TDDDG) gelten auch im Privathaushalt,
  sobald andere Personen betroffen sind, etwa Mitbewohner, Gäste, Familie oder Mitarbeitende.
- Nachrichten auf der Mailbox und Faxe landen **unverschlüsselt per E-Mail** bei dem Mailserver, den du
  eingestellt hast. Wähle ihn mit Bedacht.
- HomePBX zeichnet **keine Gespräche** auf. Wenn du das nachrüstest, gelten strenge Regeln
  (in der Regel ist die Einwilligung aller Beteiligten nötig).
- Der **SIP-Mitschnitt** enthält Rufnummern und Verbindungsdaten. Schalte ihn nur zur Fehlersuche ein,
  gib ihn nicht ungeprüft weiter und lösche ihn danach.
- Eine automatische Löschfrist gibt es nicht. Lösche alte Mailbox-Nachrichten, Faxe und Anrufe bei Bedarf selbst.

Dies ist ein allgemeiner Hinweis und **keine Rechtsberatung**. Bei Unsicherheit frage eine Fachperson.

## Lizenz

Copyright (C) 2026 ph03n1x89. GPL-3.0-or-later, siehe [LICENSE](LICENSE). HomePBX nutzt [Asterisk](https://www.asterisk.org/) (GPL-2.0) als getrennt laufendes Programm.
Fremdkomponenten und ihre Lizenzen: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
Anbieter- und Gerätenamen sind Marken ihrer Inhaber und werden nur beschreibend genannt.
