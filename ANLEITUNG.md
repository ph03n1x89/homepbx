# HomePBX installieren – Schritt für Schritt

Diese Anleitung führt dich von einem leeren Debian-Rechner bis zum ersten Telefonat.
Du brauchst keine Vorkenntnisse in Asterisk. Plane etwa eine Stunde ein, davon läuft
eine halbe Stunde die Installation von allein.

**Bitte vorher lesen:** HomePBX ist eine Vorabversion zum Testen und wird ohne Gewähr bereitgestellt;
der Betrieb geschieht auf eigene Verantwortung. Verlasse dich für **Notrufe (110/112)** nie allein
auf diese Anlage, sondern nutze ein davon unabhängiges Telefon. Mailbox, Fax und Anrufliste enthalten
personenbezogene Daten; für deren rechtmäßige Nutzung (Fernmeldegeheimnis, Datenschutz) bist du
selbst verantwortlich. Ausführlich steht das im Abschnitt „Haftungsausschluss“ und „Datenschutz und
Aufzeichnungen“ der [README](README.md). Das ist keine Rechtsberatung.

**Du brauchst:**

- einen Rechner oder Container mit **Debian 12 oder 13** (frisch installiert)
- die **Zugangsdaten deines Telefon-Anbieters** (Rufnummern und Passwort; bei der Telekom
  das Passwort aus dem Kundencenter)
- Internetzugang auf dem Rechner (für den Download von HomePBX von GitHub und von Asterisk)
- ein Telefon zum Testen, z. B. die kostenlose App **Zoiper** auf dem Computer oder Handy

In den Beispielen hat die Anlage die Adresse **192.168.1.10**. Ersetze sie überall durch
die Adresse deines Rechners.

---

## Schritt 1: Debian-Rechner bereitstellen

**Variante A: Proxmox-Container (empfohlen)**

1. In Proxmox links den Speicher (z. B. `local`) wählen → **CT-Vorlagen** → **Vorlagen** →
   `debian-13-standard` herunterladen.
2. Oben rechts **CT erstellen**:
   - *Allgemein*: Hostname `homepbx`, ein Passwort für root vergeben.
     „Unprivilegierter Container“ angehakt lassen.
   - *Vorlage*: die eben geladene Debian-Vorlage
   - *Festplatte*: 8 GB
   - *CPU*: 1 Kern (2 machen die Installation schneller)
   - *Speicher*: 1024 MB
   - *Netzwerk*: **feste IPv4-Adresse** eintragen, z. B. `192.168.1.10/24`, und das Gateway
     (meist die Adresse deines Routers, z. B. `192.168.1.1`)
   - *DNS*: leer lassen (übernimmt den Proxmox-Host) oder den Router eintragen
3. Container starten und mit **Konsole** öffnen. Anmelden als `root` mit deinem Passwort.

**Variante B: eigener Rechner oder virtuelle Maschine**

Debian ohne Desktop installieren, beim Einrichten eine feste IP-Adresse vergeben
(oder im Router die Adresse fest diesem Gerät zuordnen) und als `root` anmelden.

> Warum feste Adresse? Deine Telefone melden sich später genau an dieser Adresse an.

## Schritt 2: System vorbereiten

In der Konsole des Debian-Rechners nacheinander eingeben:

```bash
apt-get update && apt-get -y upgrade
timedatectl set-timezone Europe/Berlin
```

Die Zeitzone ist wichtig für Zeitpläne und die Anrufliste.

Hat das Update neue Systempakete eingespielt, jetzt einmal neu starten und danach wieder als
`root` anmelden:

```bash
reboot
```
Prüfe kurz, ob das Internet geht:

```bash
ping -c 2 deb.debian.org
```

Es sollten zwei Antworten kommen. Abbrechen ist mit `Strg + C` möglich.

## Schritt 3: HomePBX herunterladen

**Weg A: mit Git direkt von GitHub (empfohlen)**

So kommst du später mit einem einzigen Befehl an Updates.

```bash
apt-get install -y git
git clone https://github.com/ph03n1x89/homepbx.git /root/homepbx
```

**Weg B: Archiv von Hand kopieren**

Auf GitHub im Repository **Code → Download ZIP** wählen. Die Datei `homepbx-main.zip` auf den
Rechner bringen, etwa vom Mac aus mit `scp homepbx-main.zip root@192.168.1.10:/root/` oder auf dem
Proxmox-Host mit `pct push <ID> homepbx-main.zip /root/homepbx-main.zip`. Dann:

```bash
apt-get install -y unzip
cd /root && unzip homepbx-main.zip && mv homepbx-main homepbx
```

## Schritt 4: Installieren

```bash
cd /root/homepbx
bash install/install.sh
```

Jetzt passiert alles von allein. Das Skript zeigt nummerierte Schritte (`[3/23]`) und bei den
langen Befehlen eine kleine Fortschrittsanzeige mit Laufzeit:

1. Asterisk 22 wird heruntergeladen und gebaut. **Das dauert 10 bis 30 Minuten.**
   Währenddessen dreht sich nur der Fortschrittsanzeiger, das ist normal.
2. Die Verwaltungs-App wird eingerichtet.

So sieht die Ausgabe auf dem Terminal etwa aus (Auszug):

```
  ╭──────────────────────────────────────────╮
  │  HomePBX · Installation                  │
  │  Telefonanlage für zu Hause              │
  ╰──────────────────────────────────────────╯

▸ [4/23] Bauen (dauert einige Minuten bis eine halbe Stunde)
  ✓ Asterisk bauen (14m 12s)

▸ [9/23] Programm nach /opt/homepbx
  ✓ HomePBX-Programm installieren (31s)
  ...

  ┌─ HomePBX ist installiert ────────────
  │  Oberfläche    http://192.168.1.10:8080/
  │  Protokoll     /var/log/homepbx-install.log
  │
  │  Beim ersten Aufruf legst du dort den ersten Benutzer an.
  │  Einrichtungs- ABCD-EFGH-JKLM-NPQR
  │  schlüssel     (nochmal anzeigen: cat /var/lib/homepbx/setup.key)
  │
  │  Wer darf die Oberfläche öffnen? Eingestellt in /etc/default/homepbx
  │  (HOMEPBX_ALLOWED_NETS). Kommt dein Rechner nicht an die Seite (anderes Netz):
  │  sein Netz dort ergänzen, dann 'systemctl restart homepbx' (siehe ANLEITUNG.md).
  └────────────────────
```

Farben und Symbole gibt es nur auf einem Terminal; läuft das Skript in einer Pipe oder wird
die Ausgabe in eine Datei umgeleitet, kommt schlichter Text. `NO_COLOR=1` schaltet die Farben
aus. Die ausführlichen Ausgaben von apt, pip und make stehen im Protokoll
`/var/log/homepbx-install.log`. Auf dem Bildschirm erscheinen sie nur, wenn ein Schritt
fehlschlägt (dann samt den letzten Zeilen). Das Protokoll gilt auch für `update.sh`.

Den **Einrichtungsschlüssel** notieren. Nur wer ihn kennt, kann den ersten Zugang anlegen –
so kann niemand anderes im Netz deine Anlage übernehmen, bevor du dich angemeldet hast.
Vergessen? In der Konsole des Containers anzeigen lassen:

```bash
cat /var/lib/homepbx/setup.key
```

**Wer darf die Oberfläche öffnen?** Bei einer Neuinstallation nur Geräte aus dem Netz des
Containers (z. B. `192.168.30.0/24`) und das Gerät, von dem aus du per SSH installierst. Das gilt
auch für die Ersteinrichtung mit dem Einrichtungsschlüssel. Sitzt dein Rechner in einem anderen
Netz (z. B. `192.168.20.0/24`), siehst du im Browser „Zugriff nur aus dem Heimnetz erlaubt“ oder gar
keine Seite. Das ist keine Störung, sondern die Zugriffsbeschränkung der Oberfläche. Sie wird **nicht** in der Oberfläche eingestellt: das Feld „Heimnetze“ unter Einstellungen betrifft nur die Telefone (Schritt 6) und hilft hier nicht, außerdem kommst du ja noch gar nicht hinein. Die Zugriffsliste steht nur in der Datei. So erlaubst du dein Netz:

1. In der Konsole des Containers (Proxmox → Container → Konsole, oder per SSH) die Datei öffnen:

   ```bash
   nano /etc/default/homepbx
   ```

2. Die Zeile `HOMEPBX_ALLOWED_NETS=…` um dein Netz ergänzen, Netze mit Komma getrennt
   (einzelne Geräte als IP, ganze Netze mit Schreibweise `/24`). Beispiel:

   ```
   HOMEPBX_ALLOWED_NETS=127.0.0.1/32,192.168.30.0/24,192.168.20.0/24
   ```

3. Speichern (in nano: `Strg+O`, Enter, `Strg+X`) und den Dienst neu starten:

   ```bash
   systemctl restart homepbx
   ```

4. Die Oberfläche im Browser neu laden und mit dem Einrichtungsschlüssel fortfahren.

Alternativ gibst du das Netz gleich beim Installieren mit (die Datei wird nur bei einer
Neuinstallation so angelegt):

```bash
HOMEPBX_ADMIN_NETS=127.0.0.1,192.168.20.0/24 bash install/install.sh
```

Nach der Einrichtung kannst du die Liste wieder auf das nötige Minimum zurücksetzen: dieselbe
Zeile bearbeiten, nur die Netze stehen lassen, aus denen du verwalten willst, und
`systemctl restart homepbx`. Die Telefone brauchen die Oberfläche nicht. Läuft die Oberfläche
hinter einem Reverse-Proxy, entscheidet die Adresse deines Browsers (nicht die des Proxys),
sofern die Proxy-Adresse bei `HOMEPBX_TRUSTED_PROXIES` in derselben Datei steht. Ist gar nichts
mehr erreichbar, hilft ein SSH-Tunnel: `ssh -L 8080:127.0.0.1:8080 root@192.168.30.116`, dann im
Browser `http://127.0.0.1:8080/` öffnen (der Rechner selbst ist immer erlaubt).

Bricht das Skript mit einer Fehlermeldung ab: die angezeigten letzten Zeilen (oder das
Protokoll `/var/log/homepbx-install.log`) notieren, Fehler beheben (meist fehlt Internet) und `bash install/install.sh` einfach erneut starten.

Kontrolle, ob beide Dienste laufen:

```bash
systemctl status asterisk homepbx --no-pager | grep Active
```

Beide Zeilen sollten `active (running)` zeigen.

Steht am Ende zusätzlich **„Bitte den Rechner einmal neu starten“**, dann jetzt `reboot`
eingeben. Debian hat während der Installation Systempakete aktualisiert, die erst nach einem
Neustart greifen. Asterisk und HomePBX starten danach von selbst.

## Schritt 5: Erste Anmeldung

1. Im Browser `http://192.168.1.10:8080/` öffnen.
2. Es erscheint **Willkommen**. Den Einrichtungsschlüssel aus Schritt 4 eingeben, dazu
   Benutzernamen und Passwort (mindestens 10 Zeichen) festlegen. Das ist dein Administrator-Zugang.
   Der Schlüssel gilt nur dieses eine Mal und wird danach gelöscht.
3. Du landest auf der Übersicht. Links steht das Menü: **Übersicht**, **Anrufliste**, **Telefonbuch**,
   dann die Gruppen **Anschluss** (Leitungen, Eingehende und Ausgehende Anrufe), **Geräte** (Telefone, Gruppen)
   und **Funktionen** (Mailboxen, Fax, Sprachmenüs), dazu die aufklappbaren Bereiche **Bausteine**
   (Zeitpläne, Ansagen, Externe Ziele), **Diagnose** (Erreichbarkeit, SIP-Log, Sterncodes) und **System**
   (Einstellungen, Benutzer, Updates, Sicherung). Die Namen in dieser Anleitung entsprechen diesen Einträgen.

## Schritt 6: Grundeinstellungen

Links unter **System** → **Einstellungen** öffnen:

| Feld | Was eintragen |
| --- | --- |
| Eigene Vorwahl ohne 0 | z. B. `30` für Berlin. Damit kannst du Ortsgespräche ohne Vorwahl wählen. |
| Externe Adresse | Die Internet-Adresse deines Anschlusses: ein DynDNS-Name (z. B. von deinem Router) oder deine feste IP. Ohne diesen Eintrag hörst du oft nichts im Gespräch. |
| Heimnetze | Die Netze, in denen deine Telefone stehen, z. B. `192.168.1.0/24`. Das ist eine Telefon-Einstellung (Asterisk behandelt Geräte aus diesen Netzen als lokal, ohne NAT-Umschreibung). Sie hat **nichts** mit dem Zugriff auf die Weboberfläche zu tun, der steht in `/etc/default/homepbx` (siehe Schritt 4). Der Vorschlag passt für die meisten Heimnetze. |
| Adresse der Anlage für die Telefone | Leer lassen, dann wird sie automatisch erkannt. |

Speichern. Den Mailserver brauchst du erst, wenn Mailbox-Nachrichten oder Faxe per E-Mail
kommen sollen.

## Schritt 7: Leitung zum Anbieter anlegen

1. Links **Leitungen & Nummern** → **+ Leitung hinzufügen**.
2. **Anbieter** auswählen, z. B. „Telekom privat (IP-Anschluss)“. Das Formular zeigt dann
   genau die Felder, die dieser Anbieter braucht.
3. Rufnummern eintragen (eine pro Zeile, z. B. `030 1234567`) und das Passwort.
4. Speichern.

> **Getestet** im Alltag sind „Telekom privat (IP-Anschluss)“, „Telekom Cloud PBX“ (Anmeldung per TLS und
> SRTP; der Proxy ist mit `hpbxsec.deutschland-lan.de` voreingestellt, den Namen mit Kundenkennung aus den
> Zugangsdaten nicht verwenden) und „dus.net“. Alle anderen Vorlagen, auch „Telekom CompanyFlex SIP-Trunk“, sind
> ungetestet: Das Formular sagt es, und Rückmeldungen sind willkommen. Mit „Eigener Provider“ trägst du die Werte selbst ein.

**Telekom Cloud PBX:** Alle Werte stehen in den SIP-Zugangsdaten deiner Cloud PBX. Trage ein:
**Rufnummer** (z. B. `+49 421 …`), **Anmeldename** (Form `0176…@tel.t-online.de`), **Passwort** und **SIP-Benutzer**
(Form `+49421…001@tel.t-online.de`; Anmeldename und SIP-Benutzer sind zwei verschiedene Angaben). **Outbound-Proxy**
und **Transport** (TLS) sind voreingestellt, den Port leer lassen. Den Proxy-Namen mit Kundenkennung davor
(`…hpbxsec.deutschland-lan.de`) nicht übernehmen, sondern bei `hpbxsec.deutschland-lan.de` bleiben.

**dus.net:** **Rufnummer**, **Benutzername** (meist `000` plus Rufnummer ohne führende 0, genau wie im
dus.net-Kundenportal) und **Passwort** eintragen. Server und Transport sind voreingestellt.

> Zum Testen reicht eine einzige Rufnummer. Läuft die Nummer noch auf einer anderen
> Anlage (z. B. FritzBox oder FreePBX), dort vorher abmelden, sonst klingelt mal hier, mal dort.

## Schritt 8: Telefon anlegen

1. Links **Telefone** → **+ Telefon hinzufügen**.
2. **Interne Nummer** z. B. `100`, **Name** z. B. `Büro`, **Gerät** passend wählen.
3. **Ruft raus mit Rufnummer**: die Nummer aus Schritt 7.
4. Speichern. Unten auf der Seite stehen jetzt die **Zugangsdaten für das Telefon** und darunter
   eine **Einrichtungshilfe** passend zum gewählten Gerät (Yealink, Snom, Fanvil, Grandstream, Cisco SPA, Gigaset,
   Yealink DECT, FRITZ!Box, Analogadapter, Zoiper, Groundwire, PhonerLite, Linphone, MicroSIP oder
   allgemein), mit deinen Werten schon eingesetzt.

In **Zoiper** (oder deinem Tischtelefon) ein SIP-Konto anlegen und genau diese Daten
übernehmen: Benutzername, Passwort und Server (`192.168.1.10`). Die Einrichtungshilfe zeigt,
wo die Felder im jeweiligen Gerät heißen.

## Schritt 9: Eingehende Anrufe festlegen

Links **Eingehende Anrufe**. Bei deiner Rufnummer als Ziel das Telefon aus Schritt 8 wählen
und speichern.

## Schritt 10: Änderungen anwenden

Oben erscheint der Knopf **Änderungen anwenden**. Klicken.
Steht danach **Asterisk jetzt neu starten** da, auch diesen Knopf drücken.
Das ist beim ersten Mal normal und später immer dann, wenn du Leitungen, Rufnummern oder die
Netz-Einstellungen geändert hast: Die Anmeldung beim Anbieter wird nur so sauber erneuert.
Der Neustart dauert wenige Sekunden, ein laufendes Gespräch bricht dabei ab. Änderungen an
Telefonen, Mailboxen oder Abläufen brauchen keinen Neustart.

Auf der **Übersicht** sollte bei „Rufnummern angemeldet“ jetzt z. B. `1 / 1` stehen.

## Schritt 11: Testen

| Test | So geht's | Erwartet |
| --- | --- | --- |
| Echo | Am Telefon `*43` wählen | Du hörst dich selbst |
| Raus | Dein Handy anrufen | Handy zeigt deine Festnetznummer, Ton in beide Richtungen |
| Rein | Mit dem Handy deine Festnetznummer anrufen | Das Telefon klingelt, Ton in beide Richtungen |

Unter **Anrufliste** siehst du jeden Versuch.

## Wenn etwas nicht klappt

| Problem | Lösung |
| --- | --- |
| Leitung meldet sich nicht an | Passwort und Rufnummer prüfen. Bei der Telekom: Nummer im Kundencenter für IP-Telefonie freigegeben? |
| Telefon verbindet nicht | Benutzername/Passwort/Server exakt wie auf der Telefon-Seite? Telefon im selben Heimnetz? |
| Anruf klappt, aber kein Ton | **Externe Adresse** in den Einstellungen prüfen, danach Änderungen anwenden und Asterisk neu starten |
| Übersicht oder Updates zeigen „Neustart nötig“ | Debian hat Systempakete aktualisiert. Den Rechner bzw. Container neu starten (`reboot`), wenn gerade niemand telefoniert. Welche Pakete es waren: `cat /run/reboot-required.pkgs` |
| Oberfläche nicht erreichbar | `systemctl restart homepbx` und Adresse mit `:8080` am Ende aufrufen. Fehlermeldung beim Start: `journalctl -u homepbx -n 20` (z. B. Tippfehler in `/etc/default/homepbx`) |
| „Zugriff nur aus dem Heimnetz erlaubt“ | Dein Gerät steht nicht in `HOMEPBX_ALLOWED_NETS` (das Feld „Heimnetze“ in den Einstellungen ist etwas anderes, nur für Telefone) oder kommt über einen Proxy, der nicht in `HOMEPBX_TRUSTED_PROXIES` steht. Netze in `/etc/default/homepbx` unter `HOMEPBX_ALLOWED_NETS` ergänzen, dann `systemctl restart homepbx` |
| Leitung oder Telefon war zwischendurch weg | Links unter **Diagnose → Erreichbarkeit** steht jede An- und Abmeldung mit Uhrzeit und Dauer |
| Fehlersuche | Links unter **Diagnose → SIP-Log**: Mitschnitt einschalten, Anruf wiederholen, Mitschnitt ansehen |
| Passwort vergessen | `runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx /opt/homepbx/venv/bin/homepbx passwort NAME` |

## Wie geht es weiter?

- **Sprache**: unten in der Seitenleiste (und auf der Anmeldeseite) zwischen Deutsch und Englisch
  umschalten; angemeldet gilt die Wahl für deinen Zugang auf allen Geräten, auch unter **Mein Zugang**.
  Die Standardsprache für alle anderen und die **Sprache der E-Mails** (Mailbox, Fax,
  Benachrichtigungen) stehen unter **Einstellungen → Sprache**; nach dem Ändern der Mail-Sprache
  „Änderungen anwenden“. Die Ansagen am Telefon sind deine eigenen Audiodateien und bleiben, wie sie sind.
- **Mailbox**: Einstellungen → Mailserver eintragen, dann unter **Mailboxen** anlegen und
  dem Telefon zuordnen.
- **Sprachmenü** („Drücken Sie die 1 …“): eigene Ansage unter **Ansagen** hochladen, dann
  unter **Sprachmenüs** die Tasten belegen.
- **Benachrichtigungen**: unter **Einstellungen → Benachrichtigungen** eine Mailadresse eintragen
  (braucht den Mailserver unter **E-Mail**). Dann meldet HomePBX, wenn eine Rufnummer beim Anbieter
  abgemeldet ist (Standard: nach 5 Minuten) oder ein ausgewähltes Telefon nicht verbunden ist
  (Standard: nach 15 Minuten), auf Wunsch mit Entwarnung. In der Ruhezeit hält es Mails zurück.
- **Rückruf-Hinweis bei verpassten Anrufen**: Ebenfalls unter **Einstellungen → Benachrichtigungen**.
  Hat niemand abgenommen, kommt nach der Wartezeit (Standard 2 Minuten, 0 = sofort) eine Mail mit
  Nummer, Name aus dem Telefonbuch, Uhrzeit und angerufener Nummer. Mehrere Anrufe landen
  gemeinsam in einer Mail. Gesperrte Nummern, Faxe, Mailbox-Anrufe und Anrufer, die später doch
  durchkamen oder zurückgerufen wurden, werden nicht gemeldet. Auf Wunsch nur, wenn bestimmte
  Telefone geklingelt haben. Die Mail geht an dieselbe Adresse wie die anderen Benachrichtigungen.
- **Anrufliste**: oben suchen (Nummer oder Name aus dem Telefonbuch), nach Richtung (eingehend,
  ausgehend, intern, verpasst) und Zeitraum filtern, mit 20, 50, 100 oder allen Einträgen pro Seite
  blättern. „Als CSV herunterladen“ speichert die gewählten Anrufe als Tabelle (Texte, die als Formel
  gelesen würden, bekommen ein `'` vorangestellt). Unter „Wer ruft am häufigsten an?“ stehen die
  häufigsten Anrufer der Auswahl mit Anzahl, verpassten Anrufen und Gesprächszeit; ein Klick auf
  eine Nummer sucht alle ihre Anrufe.
- **Telefonbuch**: unter **Telefonbuch** Kontakte anlegen oder als vCard (iPhone, Mac, Google,
  Fritzbox) bzw. CSV übernehmen. Ruft jemand aus dem Telefonbuch an, zeigen alle Telefone und die
  Anrufliste den Namen. Wirkt sofort, kein „Änderungen anwenden“ nötig. Yealink-Telefone können
  das Telefonbuch abrufen; die Adresse dafür steht unten auf der Seite unter **Auf den Telefonen**.
  Zum Austausch mit anderen Programmen vCard nehmen (verlustfrei). Der CSV-Export ist für
  Tabellenprogramme: Namen und Firmen, die mit `=`, `+`, `-` oder `@` beginnen, bekommen ein `'`
  vorangestellt, damit Excel/LibreOffice sie nicht als Formel ausführen; der CSV-Import entfernt es
  wieder. Rufnummern stehen im internationalen Format (+49…); Excel kann sie beim Öffnen als Zahl
  deuten – dann die Spalten beim Import als „Text“ festlegen.
- **Sperrliste**: Werbeanrufer in der **Anrufliste** mit **Sperren** eintragen, oder im
  **Telefonbuch** auf dem Reiter **Sperrliste** Nummern, Vorwahlen oder alle anonymen Anrufer sperren. Kein Telefon klingelt;
  der Anrufer hört je nach Wahl „Kein Anschluss“ (oder deine eigene Ansage), besetzt oder landet
  still auf einer Mailbox. Wirkt sofort. Die Fax-Nummer ist ausgenommen.
- **Gespeicherte Stände**: Jedes „Änderungen anwenden“ legt den kompletten Stand auf der Anlage ab
  (die letzten 10). Unter **Sicherung → Gespeicherte Stände auf der Anlage** kannst du mit
  **Zurück zu diesem Stand** eine Änderung rückgängig machen; der aktuelle Stand wird vorher gesichert.
- **Sicherung**: unter **Sicherung** regelmäßig herunterladen. Die Datei wird immer mit
  einem Passwort (mind. 10 Zeichen) verschlüsselt. Das Passwort ist der einzige Schlüssel,
  also im Passwort-Manager aufheben. Mit **Sicherung prüfen** kannst du jederzeit testen, ob
  sich eine Datei öffnen lässt, ohne etwas zu verändern. Ältere Sicherungen ohne Passwort
  lassen sich weiter einspielen; danach bitte löschen und neu mit Passwort sichern.
  Auf der Kommandozeile (z. B. für einen Timer, der auf ein NAS sichert):

  ```bash
  runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx \
    /opt/homepbx/venv/bin/homepbx sicherung /pfad/homepbx.hpx      # fragt nach dem Passwort
  runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx \
    /opt/homepbx/venv/bin/homepbx sicherung-pruefen /pfad/homepbx.hpx
  ```

  Ohne Nachfrage liest der Befehl das Passwort aus `HOMEPBX_BACKUP_PASSWORD`.
  Gut zu wissen: Die automatischen Sicherungen vor Updates (`/var/backups/homepbx/`) und vor
  einer Wiederherstellung bleiben auf der Anlage, sind nur für root bzw. HomePBX lesbar und
  nicht verschlüsselt. Ein Proxmox-Backup des ganzen Containers enthält ebenfalls alle
  Zugangsdaten; den Speicherort dafür entsprechend schützen.
  Beim **Wiederherstellen** gilt: ganz oder gar nicht. HomePBX prüft die Sicherung, ersetzt dann
  Datenbank und Ansagen, schreibt die Asterisk-Konfiguration und lässt sie laden. Klappt einer
  dieser Schritte nicht (z. B. Asterisk nicht erreichbar), werden Datenbank, Ansagen und
  Konfiguration auf den vorherigen Stand zurückgesetzt und neu geladen; „wiederhergestellt“
  erscheint nur, wenn der neue Stand aktiv ist. Benutzer, Zugriffsregeln und die
  Telefonbuch-Adresse der laufenden Anlage bleiben immer erhalten – eine einmal gesperrte
  Telefonbuch-Adresse wird durch eine alte Sicherung nicht wieder gültig.
- **Nur noch per HTTPS** (mit Reverse-Proxy wie Nginx Proxy Manager): Proxy auf
  `http://<Adresse>:8080` zeigen lassen und in `/etc/default/homepbx` die Adresse des Proxys
  bei `HOMEPBX_TRUSTED_PROXIES` ergänzen (`systemctl restart homepbx`). Dann die Oberfläche
  über die HTTPS-Adresse öffnen und unter **Einstellungen → Zugriff auf die Oberfläche**
  „Nur noch per HTTPS erreichbar“ einschalten. Das geht nur, wenn du gerade über genau diese
  Adresse verbunden bist; so sperrst du dich nicht aus. Aufrufe über `http://…:8080` landen
  danach auf der HTTPS-Adresse.
  Notfall (Proxy kaputt): auf der Anlage
  `runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx /opt/homepbx/venv/bin/homepbx set web_https_only 0`
  oder vom Container selbst `http://127.0.0.1:8080` öffnen.
  Wer es fest einstellen will: `HOMEPBX_REQUIRE_HTTPS=1` und `HOMEPBX_PUBLIC_URL=https://…`
  in `/etc/default/homepbx`; das hat Vorrang vor der Oberfläche.
  Optional, wenn alles über den Proxy läuft: `HOMEPBX_BACKEND_PROXY_ONLY=1` in
  `/etc/default/homepbx`, dann `systemctl restart homepbx`. Port 8080 nimmt danach nur noch
  Verbindungen vom Proxy (Adressen aus `HOMEPBX_TRUSTED_PROXIES`) und vom Container selbst an;
  alle anderen bekommen „nur über den Proxy erreichbar“. Telefone, die das Telefonbuch abrufen,
  müssen dann die HTTPS-Adresse nutzen (steht unter **Telefonbuch → Auf den Telefonen**).
  Rückweg über die Konsole: Zeile entfernen und `systemctl restart homepbx`. Details und
  Prüfschritte: `docs/firewall.md`.
- **Zwei-Faktor-Anmeldung** (freiwillig, je Benutzer): unten in der Seitenleiste auf deinen
  Benutzernamen (👤) klicken, das öffnet **Mein Zugang** → **Zwei-Faktor-Anmeldung → Einrichten**. QR-Code mit einer Authenticator-App scannen (z. B.
  Passwörter-App auf dem iPhone, Google/Microsoft Authenticator, 2FAS, Bitwarden), aktuellen
  Code und Passwort eingeben. Danach zeigt HomePBX einmalig 10 Notfall-Codes: ausdrucken oder
  im Passwort-Manager ablegen. Bei der Anmeldung fragt HomePBX dann nach dem Passwort den Code.
  Handy verloren: Notfall-Code nehmen, ein anderer Benutzer schaltet es unter **Benutzer** aus,
  oder auf der Anlage:
  `runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx /opt/homepbx/venv/bin/homepbx zwei-faktor-aus NAME`.
  Wichtig: Die Uhr der Anlage muss stimmen (Codes gelten 30 Sekunden).
- **Weitere Personen** (z. B. Familie): unter **Benutzer** mit Rolle **Benutzer** und ihrem
  Telefon anlegen (die Liste zeigt je Zugang **Bearbeiten**, dort Rolle, Telefon, Passwort,
  Sperren und Löschen). Sie sehen dann nur **Mein Telefon**: eigene Anrufe, Mailbox,
  „Nicht stören“, Umleitung und ihren Zugang. Alles andere bleibt Administratoren vorbehalten.
  Notfall, falls kein Administrator mehr da ist:
  `runuser -u homepbx -- env HOMEPBX_DATA=/var/lib/homepbx /opt/homepbx/venv/bin/homepbx admin NAME`.
- **Firewall**: welche Ports wofür nötig sind, steht in `docs/firewall.md`.
- **Update** (wenn die Seite **Updates** eine neue Version meldet, oder einfach ab und zu):

  ```bash
  cd /root/homepbx && bash install/update.sh
  ```

  Das Skript
  1. sichert Datenbank, erzeugte Konfiguration und Ansagen nach
     `/var/backups/homepbx/vor-update-<Datum>.tgz` (die letzten 5 bleiben),
  2. holt den neuen Stand von GitHub (`git pull`),
  3. hält die Oberfläche kurz an, tauscht die Programmdateien und startet sie wieder,
  4. erzeugt die Asterisk-Konfiguration neu und lädt sie.

  Laufende Telefonate werden dabei nicht unterbrochen. Ändert ein Update Grundeinstellungen von
  Asterisk (z. B. welche Module geladen werden), startet das Skript Asterisk einmal neu, aber erst,
  wenn kein Gespräch mehr läuft. Es wartet höchstens 10 Minuten (`HOMEPBX_WAIT_MAX=Sekunden`
  ändert das), sonst meldet es, dass du später `systemctl restart asterisk` ausführen sollst.
  Ältere Installationen, die Asterisk noch über ein Init-Skript starten, stellt das Update dabei
  auf einen eigenen systemd-Dienst um.

  Ganz am Ende steht der Befehl für den Rückweg, z. B.
  `tar xzf /var/backups/homepbx/vor-update-20261210-221130.tgz -C /`, danach
  `systemctl restart homepbx asterisk`.

  Schlägt das Erzeugen der Konfiguration fehl (z. B. weil ein alter Wert die neuen Prüfregeln
  nicht einhält), läuft die Anlage mit dem bisherigen Stand weiter. Dann in der Oberfläche den
  gemeldeten Wert korrigieren und **Änderungen anwenden**.

  Hast du Weg B genommen: neues Archiv entpacken, den Inhalt über `/root/homepbx` kopieren
  (`cp -a homepbx-main/. /root/homepbx/`) und dort `bash install/update.sh` ausführen.
- **Asterisk aktualisieren** (wenn die Seite **Updates** eine neue Asterisk-Version meldet,
  z. B. eine Sicherheitskorrektur):

  1. Auf dem Proxmox-Host einen Snapshot des Containers anlegen, z. B.
     `pct snapshot 100 vor-asterisk-22-13-0` (100 durch die Nummer deines Containers ersetzen).
  2. Im Container:

     ```bash
     cd /root/homepbx && bash install/update-asterisk.sh 22.13.0
     ```

  Das Skript lädt genau diese Version, prüft die digitale Signatur des Asterisk-Teams und die
  Prüfsumme und bricht ab, wenn etwas nicht stimmt. Dann baut es die neue Version, während die
  Anlage normal weiterläuft (10 bis 30 Minuten), fragt nach und installiert. Neu gestartet wird
  Asterisk erst, wenn kein Gespräch mehr läuft. Der Neustart dauert wenige Sekunden, danach
  melden sich Telefone und Leitungen von selbst wieder an.

  Zurück zur alten Version: entweder den Snapshot zurückspielen (`pct rollback 100 vor-asterisk-22-13-0`)
  oder die Sicherung einspielen, deren Pfad das Skript am Ende anzeigt
  (`tar xzf /var/backups/homepbx/asterisk-…tgz -C / && ldconfig && systemctl restart asterisk`).
