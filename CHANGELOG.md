# Änderungen

## Unveröffentlicht

### Vorbereitung der Veröffentlichung

- Neu: `SECURITY.md` (Sicherheitslücken privat melden). Installationsweg im README und in der ANLEITUNG: Klon über https. Anbieter-Status (getestet/ungetestet) in der ANLEITUNG ergänzt.

### Rechtliche Hinweise

- Neu: `THIRD-PARTY-NOTICES.md` mit den Lizenzen der Fremdkomponenten (alle mit GPL-3.0 verträglich).
- README und ANLEITUNG: Haftungsausschluss (Vorabversion, keine Gewähr, nicht für Notrufe) sowie Hinweise zu Datenschutz und Fernmeldegeheimnis bei Mailbox, Fax, Anrufliste und SIP-Mitschnitt. Keine Rechtsberatung.

### Telekom-Vorlagen einheitlich benannt

- In der Anbieterliste heißen sie jetzt **Telekom privat (IP-Anschluss)**, **Telekom Cloud PBX** und **Telekom CompanyFlex SIP-Trunk** (der alte DeutschlandLAN SIP-Trunk wird bei der Telekom auf CompanyFlex umgestellt; die Cloud PBX ist ein anderes Produkt). Nur Anzeigenamen: bestehende Leitungen funktionieren unverändert. CompanyFlex bleibt ungetestet; offen sind TLS/SRTP und die Registrierungsnummer.

### Anbieter-Status korrigiert

- **Telekom Cloud PBX** und **dus.net** gelten jetzt als getestet (kein „ungetestet“ mehr in der Anbieterliste). Ungetestet bleiben Telekom CompanyFlex, Vodafone, 1&1, o2, sipgate, easybell, placetel und M-net.
- Der **Eigene Provider** bleibt für alle anderen Anbieter, ist aber ehrlich als „ungetestet“ gekennzeichnet; das Formular sagt jetzt, dass alle Werte aus den Zugangsdaten des Anbieters stammen müssen.

### Telekom Cloud PBX: ausgehende Anrufe

- Die Cloud PBX nimmt ausgehende Anrufe nur an, wenn der Absender der SIP-Benutzer (…001) ist; mit der Rufnummer als Absender antwortet sie „403 Forbidden“. Die Vorlage nutzt darum den SIP-Benutzer als Absender (neuer Wert `sip_user` für `from_user_format`; ohne eingetragenen SIP-Benutzer die Rufnummer). Im Betrieb bestätigt (Anruf wird angenommen und aufgebaut).
- Ton wird als echtes SRTP angeboten (RTP/SAVP), Proxy `hpbxsec.deutschland-lan.de` über TLS.

### Ausgehend: Nummern im Format +49… funktionieren

- Wählt ein Telefon oder eine App (z. B. Groundwire, Telefonbuch-Kontakt) eine Nummer mit `+` am Anfang, wurde der Anruf bisher mit „Extension nicht gefunden“ abgewiesen. Jetzt wird `+49…` (Landesvorwahl aus den Einstellungen) wie eine Wahl mit 0 behandelt, andere `+…`-Nummern wie eine Wahl mit 00. Die Sperren für Ausland und Sonderrufnummern gelten dabei wie sonst auch.

### Neue Anbieter-Vorlage: Telekom Cloud PBX

- Unter **Leitungen → Neu** gibt es den Anbieter **Telekom Cloud PBX** (getestet: Anmeldung, eingehende und ausgehende Anrufe; nicht zu verwechseln mit „Telekom privat“). Eine Anmeldung für die Rufnummer, Registrar tel.t-online.de. Standard ist **TLS**: Als Outbound-Proxy ist `hpbxsec.deutschland-lan.de` voreingestellt, der Port bleibt leer und wird per DNS gefunden (5061). Der Name mit Kundenkennung davor (`a1b2c3d4.hpbxsec…`) aus den Zugangsdaten passt nur über einen Platzhalter zum Zertifikat und wird von Asterisk abgelehnt; mit dem kurzen Namen klappt die Anmeldung (im Betrieb bestätigt). Der unverschlüsselte Name (…hpbx…, Port 5060) ist bei der Telekom im DNS nicht auffindbar.
- Neue Felder für Leitungen: **SIP-Benutzer** (getrennt vom Anmeldenamen, z. B. +49…001@tel.t-online.de; die Domain darf dabei stehen) und **Port des Outbound-Proxys**. Beide stehen auch beim eigenen Anbieter zur Verfügung, wenn eine Vorlage sie abfragt.
- Anrufe an die Rufnummer und an den SIP-Benutzer landen bei der Rufnummer. Als Absender-Adresse für eingehende Anrufe gelten Registrar und Outbound-Proxy.
- **TLS als Transport** (neu, auch für „Eigener Provider“ wählbar): Die Anlage legt bei Bedarf einen TLS-Transport an (Port 5061, TLS 1.2, Zertifikat der Gegenstelle wird mit den Systemzertifikaten geprüft) und verlangt SRTP (SDES, echtes RTP/SAVP). Die Cloud PBX lehnt ausgehende Anrufe sonst mit „488 security violation“ ab. Beim ersten Anwenden startet die Anlage Asterisk einmal neu.
- Eingehende Anrufe: Die Vorlage erkennt Anrufe auch von den Telekom-Servern (217.0.138.0/23), sonst würden sie nicht der Leitung zugeordnet.

### Installations- und Update-Skript übersichtlicher

- `install.sh` und `update.sh` zeigen ein Banner, nummerierte Schritte (`[3/23]`), eine Fortschrittsanzeige mit Laufzeit bei langen Befehlen, grüne Häkchen und hervorgehobene Fehler. Am Ende steht eine Zusammenfassung mit Adresse, Einrichtungsschlüssel und Hinweis zu `HOMEPBX_ALLOWED_NETS`.
- Die Ausgaben von apt, pip und make landen im Protokoll `/var/log/homepbx-install.log` und erscheinen bei einem Fehler mit den letzten Zeilen.
- Farben und Symbole nur auf einem Terminal (in einer Pipe schlichter Text, `NO_COLOR=1` beachtet, ASCII ohne UTF-8). Am Ablauf der Installation ändert sich nichts.

### Anleitung: Zugriff aus einem anderen Netz

ANLEITUNG und README erklären, wie man bei der Ersteinrichtung sein Netz unter `HOMEPBX_ALLOWED_NETS` freigibt, wieder zurückstellt und den SSH-Tunnel als Notzugang nutzt. Der Installer weist am Ende darauf hin.

### Formularseiten breiter und einheitlich

- Formulare (Leitung, Telefon, Gruppe, Mailbox, Ansage, Einstellungen u. a.) sind auf dem Desktop jetzt 800 statt 620 Pixel breit, mit etwas mehr Innenabstand. Hinweise und Anbieterauswahl auf „Neue Leitung“ haben dieselbe Breite wie das Formular. Texte und Handy-Ansicht bleiben unverändert.

### Neue Anbieter-Vorlage: dus.net

- Unter **Leitungen → Neu** gibt es den Anbieter **dus.net** (Status „getestet“). Du trägst Rufnummer, Benutzername und Passwort ein; Server (sip.dus.net), TCP, Registrierung alle 480 s und Codecs sind voreingestellt.
- Der Benutzername ist meist 000 plus Rufnummer ohne führende 0, wird aber nicht abgeleitet, weil er bei manchen Konten abweicht.
- Die dus.net-Anleitung nennt proxy.dus.net über UDP; die Vorlage nutzt die getestete Kombination sip.dus.net über TCP. Beides lässt sich unter Leitungen ändern.

### Weitere Gerätetypen unter Telefone

- Neue Auswahl bei **Gerät**, gruppiert: Tischtelefone (Yealink, Snom, Fanvil, Grandstream GXP/GRP, Cisco SPA/Linksys), DECT und FRITZ!Box (Gigaset, Yealink W-Serie, FRITZ!Box/FRITZ!Fon), Analogadapter (ATA) sowie Apps (Zoiper, Groundwire, PhonerLite, Linphone, MicroSIP).
- Zu jedem Typ gibt es eine Einrichtungshilfe mit deinen Werten (Server, Benutzername, Passwort, UDP, Port). Wo Menünamen je nach Modell abweichen, steht das dabei, statt etwas zu raten.
- Die Asterisk-Einstellungen sind für alle Typen gleich; es ändert sich nur die Anleitung. Bestehende Telefone behalten ihren Typ.
- Telefonbuch: Der Abruf vom Server (Yealink-XML) wird nur für Yealink-Tischtelefone angeboten und erklärt; bei Yealink-Geräten verweist die Einrichtungshilfe darauf.

### Seitenmenü aufgeräumt

- Das Menü ist von 24 Einträgen auf 14 sichtbare Zeilen geschrumpft und zeigt das Wichtige zuerst: Übersicht, Anrufliste, Telefonbuch, dann Anschluss, Geräte, Funktionen.
- **Aktive Gespräche** und **Statistik** sind jetzt Reiter oben in der **Anrufliste**, die **Sperrliste** ein Reiter im **Telefonbuch**. Die Adressen bleiben gleich, Lesezeichen funktionieren weiter.
- Selten gebrauchtes ist eingeklappt: **Bausteine** (Zeitpläne, Ansagen, Externe Ziele), **Diagnose** (Erreichbarkeit, SIP-Log, Sterncodes) und **System**. Auf einer dieser Seiten ist die Gruppe von selbst offen.
- Konto, Abmelden sowie Darstellung und Sprache stehen fest am unteren Rand; das Menü scrollt für sich und springt zur aktuellen Seite.

### Anrufliste: Feinschliff

- „Wer ruft am häufigsten an?“ im Stil der übrigen Seiten: aufklappbare Karte ohne Leerraum, Anrufer mit Name und Nummer ohne Unterstreichung, anonyme Anrufer als „anonym“, Datum im Format der Sprache; auf dem Handy ohne verschachtelte Kästen.

- Dauer lesbar („14 min 40 s“ statt „880 s“); die CSV behält Sekunden.
- Filterzeile bündig: Knopf „Anzeigen“ steht auf Höhe der Felder.
- Eigene Rufnummern (Leitungen) bekommen weder „Sperren“ noch „+ ins Telefonbuch“.

### Verpasste Anrufe und Anrufliste

- **Rückruf-Hinweis per Mail**: Hat bei einem Anruf niemand abgenommen, kommt eine Mail mit Nummer,
  Name aus dem Telefonbuch, Uhrzeit, angerufener Nummer und dem Telefon, das geklingelt hat.
  Mehrere Anrufe innerhalb der Wartezeit (Standard 2 Minuten, 0 = sofort) stehen gemeinsam in einer
  Mail, mehrmaliges Anrufen derselben Nummer wird zusammengefasst. Nicht gemeldet werden gesperrte
  Nummern, Faxe, Anrufe auf der Mailbox, Anrufer, die später doch durchkamen oder zurückgerufen
  wurden, und alles, was vor dem Einschalten lag. In der Ruhezeit kommt die Mail gesammelt danach.
  Einstellungen → Benachrichtigungen → „Verpasste Anrufe“: Schalter, Wartezeit und optional nur für
  bestimmte Telefone. Neue Einstellungen `missed_on` (an), `missed_delay`, `missed_phones`.
- **Anrufliste neu**: ein Eintrag je Anruf (statt je Gesprächsabschnitt) mit Richtung, Gegenseite
  (Name aus dem Telefonbuch), eigener Nummer/Telefon, Ergebnis und Dauer. Suche nach Nummer oder Name,
  Filter nach Richtung (eingehend, ausgehend, intern, verpasst) und Zeitraum, Blättern mit 20, 50
  (Standard), 100 oder alle Einträgen pro Seite, „Als CSV herunterladen“ (Zellen gegen Formeln
  entschärft) und „Wer ruft am häufigsten an?“ (Anzahl, verpasst, Gesprächszeit je Anrufer).

### Erreichbarkeit (Protokolle)

- **Blättern**: Zurück/Weiter und „1–50 von N“; Einträge pro Seite 20, 50 (Standard), 100 oder alle.
- **Filter** nach Art (Leitungen/Telefone) und nach einer einzelnen Leitung oder einem Gerät.
- **Löschen**: einzelne Einträge je Zeile sowie „Alle Einträge dieser Ansicht löschen“ mit Rückfrage
  (ist ein Filter gesetzt, werden nur die gefilterten Einträge gelöscht).

### Sprachen

- **Englisch.** Oberfläche, Fehlermeldungen, Hinweise und Mails gibt es jetzt auch auf Englisch.
  Umschalten jederzeit unten in der Seitenleiste, auf der Anmeldeseite oder unter „Mein Zugang“;
  angemeldet gilt die Wahl für den Zugang auf allen Geräten, sonst für den Browser (Cookie).
- **Standardsprache** unter Einstellungen → Sprache: „Automatisch“ folgt der Spracheinstellung des
  Browsers, sonst Deutsch. Dort auch die **Sprache der E-Mails** (Mailbox-Nachrichten, Faxe,
  Benachrichtigungen, Test-Mail); für Mailbox- und Fax-Mails danach „Änderungen anwenden“.
- Datum und Uhrzeit im Format der Sprache (Englisch: 2026-12-10 09:05).
- **Weitere Sprachen** als eine Datei `app/homepbx/locales/<code>.yaml`; `homepbx sprache neu` legt sie
  an, `homepbx sprache pruefen` und ein Test prüfen Vollständigkeit und Platzhalter. Fehlende Texte
  erscheinen auf Deutsch.
- Neue Einstellungen `language` (auto) und `mail_language` (de), neue Spalte `app_user.language`;
  bestehende Installationen bleiben auf Deutsch, bis jemand umschaltet.

### Sicherheit (dritte Prüfung: Anmeldung und Telefonbuch)

- **Passwort-Reset beendet halbe Anmeldungen.** Wer sich mit dem alten Passwort angemeldet hat und
  gerade nach dem Zwei-Faktor-Code gefragt wird, kommt nach einem Passwort-Wechsel (Mein Zugang,
  Benutzerverwaltung oder `homepbx passwort`) auch mit gültigem Code nicht mehr hinein. Die Sitzung
  entsteht nur, solange das Konto noch das Passwort von der Anmeldung hat (Prüfung direkt beim
  Anlegen der Sitzung, auch bei gleichzeitigen Anfragen).
- Datenbankzugriffe der Oberfläche laufen nacheinander; gleichzeitige Anfragen konnten vorher
  vereinzelt mit einem internen Fehler abbrechen.
- **CSV-Export entschärft:** Namen und Firmen, die mit `=`, `+`, `-`, `@` oder Tab beginnen, bekommen
  ein `'` vorangestellt (kein Formel-Ausführen in Excel/LibreOffice). Der CSV-Import entfernt es
  wieder. Rufnummern bleiben unverändert; verlustfrei austauschen per vCard.

### Sicherheit (dritte Prüfung: Wiederherstellung)

- **Wiederherstellen ganz oder gar nicht.** Nach der Prüfung werden Datenbank und Ansagen ersetzt,
  die Asterisk-Konfiguration geschrieben und geladen. Schlägt einer dieser Schritte fehl (Ansage
  nicht verschiebbar, Datei nicht schreibbar, Asterisk lädt nicht), werden Datenbank, Ansagen und
  Konfigurationsdateien auf den vorherigen Stand zurückgesetzt und Asterisk lädt sie erneut.
  Erfolg wird erst gemeldet, wenn der neue Stand aktiv ist. Auch „Änderungen anwenden“ hinterlässt
  bei einem Schreibfehler keinen Mischstand aus alten und neuen Dateien mehr.
- **Telefonbuch-Adresse bleibt beim Wiederherstellen.** Die Abruf-Adresse der laufenden Anlage wird
  nicht aus der Sicherung übernommen; eine gesperrte Adresse wird nicht wieder gültig. Das
  Geheimnis steht nicht mehr im Zugriffsprotokoll der Oberfläche (Hinweis für Proxys in
  docs/firewall.md).

### Sicherheit (dritte Prüfung: Port nur für den Proxy)

- Neu `HOMEPBX_BACKEND_PROXY_ONLY=1`: Port 8080 nimmt nur noch Verbindungen vom eingetragenen
  Proxy (`HOMEPBX_TRUSTED_PROXIES`) und vom Container selbst an, alle anderen bekommen 403 – auch
  mit gefälschten Proxy-Headern. Standard aus; bestehende Anlagen ändern sich nicht.
  Umstellung und Prüfschritte in docs/firewall.md.

### Sperrliste

- **Neue Sperrliste** (Funktionen → Sperrliste): einzelne Nummern, Vorwahlen oder alle anonymen
  Anrufer sperren. In der Anrufliste und auf der Übersicht sperrt **Sperren** eine Nummer mit einem
  Klick (nicht bei Kontakten aus dem Telefonbuch). Kein Telefon klingelt; der Anrufer hört wahlweise
  die Töne „Kein Anschluss“ ohne Annehmen (oder eine eigene Ansage), besetzt, oder landet still auf
  einer Mailbox. Je Eintrag zählt die Anlage die Treffer.
- Änderungen wirken sofort (nur der Dialplan wird neu geladen). Anrufe auf die Fax-Nummer werden
  nicht geprüft, damit kein Fax verloren geht.

### Dokumentation

- README, ANLEITUNG.md und Update-Beschreibung auf den aktuellen Stand gebracht (neue Funktionen,
  Notfall-Befehle, Update-Ablauf mit Neustart bei Bedarf, Download als ZIP statt Release-Paket).

### Telefone

- **Einrichtungshilfe je Gerät:** Die Telefon-Seite zeigt passend zur Auswahl „Gerät“ eine
  Schritt-für-Schritt-Anleitung für Yealink, Zoiper und Groundwire mit den eigenen Werten, für
  andere Geräte eine allgemeine Übersicht.
- Der angezeigte SIP-Port folgt jetzt der Einstellung statt fest 5060.

### Sicherung

- **Gespeicherte Stände in der Oberfläche:** Jedes „Änderungen anwenden“ speichert den kompletten
  Stand auf der Anlage (die letzten 10). Unter Sicherung lassen sich diese Stände und die Stände vor
  einer Wiederherstellung direkt zurückspielen (mit Rückfrage, aktueller Stand wird vorher
  gesichert), löschen und verschlüsselt herunterladen.
- Die Meldung nach „Änderungen anwenden“ ist kürzer, Dateinamen und Pfad stehen unter „Details“.

### Telefonbuch

- **Neues Telefonbuch** (Funktionen → Telefonbuch): Kontakte mit mehreren Nummern (Mobil, Privat,
  Geschäftlich, Sonstige), Suche nach Name oder Nummer, Import aus vCard (iPhone, Mac, Google,
  Fritzbox) und CSV, Export als vCard und CSV.
- **Namensanzeige:** Ruft eine Nummer aus dem Telefonbuch an, setzt die Anlage den Namen als
  Anrufername. Alle Telefone zeigen ihn, ebenso die Anrufliste, die Übersicht und „Mein Telefon“.
  Neue oder geänderte Kontakte gelten sofort (nur der Dialplan wird neu geladen, kein „Anwenden“
  nötig). Bei Weiterleitungen nach draußen wird der Name nicht mitgeschickt.
- **Anrufliste:** Unbekannte Nummern haben einen Link „+ ins Telefonbuch“.
- **Abruf durch Yealink-Telefone** als Remote Phone Book (XML) über eine geheime Adresse, die nur
  im Heimnetz funktioniert und sich neu erzeugen lässt.

### Neu

- **Erreichbarkeit und Benachrichtigungen:** HomePBX prüft alle 30 Sekunden, ob die Rufnummern
  beim Anbieter angemeldet und die Telefone verbunden sind. Jeder Wechsel steht unter
  „Protokolle → Erreichbarkeit“ (mit Dauer des vorigen Zustands; Datei `erreichbarkeit.jsonl`
  im Datenverzeichnis, die neuesten 3000 Einträge bleiben). Unter „Einstellungen →
  Benachrichtigungen“ lässt sich eine Mailadresse eintragen und festlegen, wann gemailt wird:
  Rufnummer abgemeldet (Standard nach 5 Minuten), ausgewählte Telefone nicht verbunden
  (Standard nach 15 Minuten), jeweils mit oder ohne Entwarnung, dazu eine Ruhezeit, in der
  Mails zurückgehalten und danach nachgeholt werden, falls noch aktuell. Fällt Asterisk ganz aus,
  zählt das als Ausfall. Mehrere Ausfälle landen in einer Mail, kurze Aussetzer lösen nichts aus.
- **Weniger Logzeilen:** `manager.conf` bekommt `displayconnects = no`; die regelmäßigen Abfragen
  der Oberfläche schreiben so nicht mehr bei jeder Verbindung eine Zeile ins Asterisk-Log.

### Oberfläche

- **Übersicht:** Telefone und letzte Anrufe im gleichen Listenstil wie die übrigen Seiten (Name fett,
  Gerät darunter, Status rechts).
- **Handy-Ansicht überarbeitet:** Notruf-Auswahl unter „Ausgehende Anrufe“ und der Link auf der
  Benutzer-Seite ragen nicht mehr über den Rand; Statistik „Je Tag“ als kompakte Tabelle statt
  30 Karten; Sprachmenü-Tasten, Sterncodes und Umleitungsfeld übersichtlicher untereinander;
  „Einrichten“ bei Zwei-Faktor überlappt den Hinweis nicht mehr; Befehle brechen an Leerzeichen um;
  SIP-Log-Filter in voller Breite.
- **Darkmode:** Die Oberfläche folgt automatisch der Hell/Dunkel-Einstellung des Systems.
  In der Seitenleiste lässt sich unter „Darstellung“ fest Hell oder Dunkel wählen (wird im
  Browser gespeichert).

### Betrieb (Auswertung der Logs)

- **Asterisk läuft als richtiger systemd-Dienst.** Ältere Installationen starteten Asterisk noch
  über das Init-Skript; dort griff ein Neustart nicht immer („already running“, alter Prozess lief
  weiter). Das Update stellt auf die eigene Unit um und legt das alte Skript unter
  `/var/backups/homepbx/` ab.
- **Update ohne Ausfall der Oberfläche:** `install-homepbx.sh` hält den Dienst an, bevor die
  Programmdateien getauscht werden, und startet ihn danach. Zusätzlich wartet systemd zwischen
  Startversuchen 2 Sekunden und gibt nicht so schnell auf.
- **Logs werden aufgeräumt:** `/etc/logrotate.d/homepbx-asterisk` rotiert `messages.log` und den
  SIP-Mitschnitt wöchentlich (8 Stück, gepackt, spätestens ab 20 MB). Die Anrufliste bleibt unberührt.
- **Weniger Fehlermeldungen beim Start:** Module, die HomePBX nicht braucht (PostgreSQL, LDAP,
  RADIUS, TDS, eigene CDR/CEL-Formate, Telefon-Provisionierung, ADSI, SMDI, DUNDi, XMPP,
  Soundkarte und JACK), werden
  in `modules.conf` nicht mehr geladen. Die veraltete `users.conf` wird beiseitegelegt, die Entity
  ID fest auf die MAC-Adresse des Containers gesetzt.
- Ändern sich diese Grundeinstellungen, startet `update.sh` Asterisk einmal neu, aber erst, wenn
  kein Gespräch mehr läuft (höchstens 10 Minuten warten, sonst Hinweis).
- Oberfläche: `/favicon.ico` ist ohne Anmeldung erreichbar, `HEAD /login` funktioniert, und fehlt
  in einem Formular ein Pflichtfeld, kommt die Seite mit einer verständlichen Meldung zurück statt
  einer Fehlerseite (422).

### Fax

- Empfangene Faxe lassen sich unter **Fax** löschen (mit Rückfrage, nur Administratoren). Dafür ist
  die Fax-Ablage jetzt für die Gruppe beschreibbar; das Update-Skript stellt das um.

### Sicherheit (zweite Prüfung)

- **Zwei-Faktor:** Ein Code aus der App, ein Notfall-Code und eine ausstehende Anmeldung lassen
  sich auch bei gleichzeitigen Anfragen nur genau einmal verwenden. Der Verbrauch wird in der
  Datenbank bestätigt (Vergleich mit dem gelesenen Stand), erst dann entsteht eine Sitzung. Wurde
  das Konto inzwischen geändert (2FA aus, neue Notfall-Codes, gesperrt), gilt der Code nicht mehr.
- **Mein Telefon:** Die Anrufliste zeigt nur Gespräche ab dem Zeitpunkt, an dem das Telefon dem
  Benutzer zugeordnet wurde. Wird eine interne Nummer neu vergeben oder ein Benutzer einem anderen
  Telefon zugeordnet, sieht er nichts vom Vorgänger. Bestehende Zuordnungen zählen ab dem Update.
  Die Anrufliste der Administratoren bleibt vollständig.

### Sicherheit (Wiederherstellung)

- Eine Sicherung wird vor dem Einspielen vollständig geprüft: frisches Datenbank-Schema der
  laufenden Version, nur erwartete Tabellen und Spalten werden übernommen (kein Schema, keine
  Trigger, keine Views aus der Datei), Schema-Version, Verweise, Entschlüsseln der Passwörter und
  die daraus erzeugte Asterisk-Konfiguration. Erst dann werden Datenbank und Ansagen ersetzt.
  Schlägt etwas fehl, läuft der bisherige Stand unverändert weiter.
- Benutzer, Rollen, Zwei-Faktor und die Zugriffsregeln der Oberfläche (nur HTTPS, HTTPS-Adresse)
  der laufenden Anlage bleiben; eine ältere Sicherung kann sie nicht lockern.
- Ändert sich durch die Sicherung, welches Telefon zu einem Benutzer gehört, weist die Oberfläche
  darauf hin.

### Sicherheit (Netzgrenzen)

- Proxy-Header (`X-Forwarded-For`/`-Proto`) wertet HomePBX selbst aus, nur von den Adressen in
  `HOMEPBX_TRUSTED_PROXIES`. „*“ oder ungültige Einträge verhindern den Start mit klarer Meldung.
- Neuinstallationen: Die Oberfläche ist nur aus dem Netz des Containers, vom Rechner selbst und
  vom installierenden SSH-Gerät erreichbar (`HOMEPBX_ALLOWED_NETS` wird gesetzt, vorab änderbar
  mit `HOMEPBX_ADMIN_NETS`). Bestehende Installationen bleiben unverändert.

### Neu

- **Eigenes Logo und Symbol.** Haus als Sprechblase mit Telefonhörer: im Browser-Tab, als
  Homescreen-Symbol auf Handy/Tablet, in der Kopfzeile, auf der Anmeldeseite und im README.
- **Rollen Administrator und Benutzer.** Administratoren dürfen alles (wie bisher; alle
  vorhandenen Zugänge bleiben Administratoren). Ein **Benutzer** gehört zu einem Telefon und sieht
  nur **Mein Telefon** (eigene Anrufliste, eigene Mailbox anhören/löschen, „Nicht stören“ und
  Umleitung mit den Auslands-/Sondernummern-Sperren des Telefons) und **Mein Zugang** (Passwort,
  Zwei-Faktor). Die Anlage prüft das bei jeder Anfrage, nicht nur im Menü: alle anderen Seiten
  antworten Benutzern mit „Kein Zugriff“. Rolle und Telefon setzt ein Administrator unter
  **Benutzer**; der letzte Administrator kann nicht herabgestuft werden. Auch Administratoren
  können sich ein Telefon zuordnen und bekommen dann „Mein Telefon“ im Menü.
  Notschalter: `homepbx admin NAME`. Beim Wiederherstellen einer Sicherung wird das Telefon
  eines Benutzers über die interne Nummer neu zugeordnet.
- Seite **Benutzer** aufgeräumt: Die Liste zeigt Rolle, Telefon und Status und je Zugang nur noch
  „Bearbeiten“. Rolle (als Auswahl mit Erklärung), Telefon, neues Passwort, Zwei-Faktor aus,
  Sperren und Löschen stehen auf einer eigenen Seite je Benutzer.
- **Zwei-Faktor-Anmeldung** (TOTP, freiwillig je Benutzer): Einrichten unter „Mein Zugang“ per
  QR-Code (auf der Anlage erzeugt), 10 Notfall-Codes zum Ausdrucken, Ausschalten mit Passwort
  und Code, Admins können sie für andere Benutzer ausschalten, Notschalter
  `homepbx zwei-faktor-aus NAME`. Codes gelten nur einmal, Fehlversuche werden gebremst.
  Neue Abhängigkeit: `segno` (QR-Code, BSD-Lizenz).
- „Nur noch per HTTPS“ lässt sich unter **Einstellungen → Zugriff auf die Oberfläche** schalten,
  samt HTTPS-Adresse. Einschalten geht nur, wenn die Seite gerade über genau diese Adresse
  geöffnet ist (Schutz vor Aussperren). Notfall: `homepbx set web_https_only 0`.
  Einträge in `/etc/default/homepbx` haben weiter Vorrang.

### Sicherheit (Zugriff auf die Oberfläche)

- Die Oberfläche antwortet nur noch Geräten aus Heimnetzen (10.x, 172.16–31.x, 192.168.x,
  IPv6 ULA/Link-Local) und dem Rechner selbst, anpassbar mit `HOMEPBX_ALLOWED_NETS`.
- Neu: `HOMEPBX_REQUIRE_HTTPS=1` mit `HOMEPBX_PUBLIC_URL` leitet unverschlüsselte Aufrufe auf
  die HTTPS-Adresse des Reverse-Proxys um (Notzugang vom Rechner selbst bleibt) und setzt HSTS.
  Das Sitzungs-Cookie ist über HTTPS immer `Secure`.
- Zusätzlicher Header `Content-Security-Policy` (keine Einbettung in fremde Seiten, keine
  Formular-Ziele außerhalb).
- Neue Anleitung `docs/firewall.md`: welche Ports wofür nötig sind, mit Beispielen für die
  Proxmox-Firewall und den Router. HomePBX richtet selbst keine Regeln ein.

### Sicherheit (Sicherungen)

- Heruntergeladene Sicherungen sind jetzt **immer** mit einem Passwort verschlüsselt
  (mind. 10 Zeichen, scrypt + Fernet). Ohne Passwort gibt es keine Datei mehr.
- Automatische Sicherungen vor einer Wiederherstellung lassen sich nur noch verschlüsselt
  herunterladen (Passwort beim Herunterladen).
- Neu: **Sicherung prüfen** öffnet eine Sicherung mit dem Passwort und zeigt den Inhalt, ohne
  etwas zu ändern (Wiederherstellungs-Test).
- Neu auf der Kommandozeile: `homepbx sicherung DATEI` und `homepbx sicherung-pruefen DATEI`
  (Passwort per Abfrage oder `HOMEPBX_BACKUP_PASSWORD`).
- Ältere unverschlüsselte Sicherungen lassen sich weiter einspielen; die Oberfläche weist
  dann darauf hin, sie zu löschen.

### Behoben

- **Ausgehende Anrufe nach „Änderungen anwenden“:** Asterisk lädt jetzt nur noch die Teile neu,
  deren Datei sich geändert hat. Ändert sich die Anmeldung einer Leitung beim Anbieter, wird die
  Telefon-Konfiguration nicht mehr im laufenden Betrieb neu geladen, sondern ein Neustart von
  Asterisk angeboten. Vorher konnte das Neuladen jede Leitung bei der Telekom ein zweites Mal
  anmelden; eingehende Anrufe gingen weiter, ausgehende lehnte die Telekom mit „403 Forbidden“ ab.

### Sicherheit

- **Update-Prüfung:** Der Root-Dienst `homepbx-updates` schreibt sein Ergebnis nicht mehr in das
  Datenverzeichnis der App, sondern nach `/var/lib/homepbx-updates/` (gehört root, für die App nur
  lesbar). Die Datei entsteht dort sicher und wird atomar ersetzt; Verknüpfungen (Symlinks), die
  die App anlegt, kann der Dienst nicht mehr versehentlich beschreiben. Der Dienst läuft zusätzlich
  mit `ProtectSystem=full`, `ProtectHome`, `PrivateTmp` und `NoNewPrivileges`.
  Timer und Knopf „Jetzt prüfen“ funktionieren wie bisher.
- **Ersteinrichtung:** Den ersten Zugang kann nur anlegen, wer den einmaligen
  Einrichtungsschlüssel kennt. Er wird bei der Installation angezeigt, liegt in
  `/var/lib/homepbx/setup.key` und wird nach der Einrichtung gelöscht. Fehlversuche werden
  gebremst, parallele Anfragen legen höchstens einen Benutzer an.
- **Umleitungen:** Auslands- und Sonderrufnummernsperre gilt jetzt bei jeder ausgeführten
  Umleitung nach extern, nicht nur beim Einschalten per `*21`. Wer einem Telefon das Ausland
  sperrt und „Änderungen anwenden“ drückt, für den greift eine früher gespeicherte Umleitung
  ins Ausland sofort nicht mehr. Ist das Ziel nicht (mehr) erlaubt, klingelt das Telefon
  normal. Interne Umleitungen und Notrufe 110/112 unverändert.
- **Eingaben prüfen:** Einstellungen und Leitungs-/Provider-Werte werden vor dem Schreiben der
  Asterisk-Konfiguration feldweise geprüft (Netze, IP/Hostnamen, Ports, RTP-Bereich, Anmeldename,
  Codecs, DTMF, Zahlenfelder, Steuerzeichen in Passwörtern). Gleiche Prüfung in der Oberfläche,
  bei `homepbx set`, `homepbx apply` und nach dem Wiederherstellen einer Sicherung.
- Passwörter mit `;` werden korrekt in die Konfiguration geschrieben (`\;`); vorher hat Asterisk
  den Rest ab `;` als Kommentar verworfen.
- **Asterisk-Downloads werden geprüft:** Erstinstallation und das neue Update-Skript prüfen die
  OpenPGP-Signatur gegen den fest hinterlegten Schlüssel des Asterisk Development Team
  (Fingerabdruck `F2FC 93DB 7587 BD1F B49E 045A 5D98 4BE3 3719 1CE7`, in `install/keys/`) und
  die SHA-256-Prüfsumme. Bisher wurde der Quellcode ungeprüft gebaut.
- **Neu: `install/update-asterisk.sh VERSION`** aktualisiert Asterisk innerhalb der Reihe 22
  auf eine genau benannte Version: Sicherung der Programme, Bau im laufenden Betrieb,
  Installation ohne Beispielkonfiguration, Neustart erst ohne laufende Gespräche.
  Rückweg über Proxmox-Snapshot oder die angelegte Sicherung.

### Für bestehende Installationen

- `bash install/update.sh` (bzw. `install/install-homepbx.sh`) genügt. Der Installer legt
  `/var/lib/homepbx-updates/` an, räumt die alte `updates.json` im Datenverzeichnis weg und
  startet eine neue Prüfung. Bis diese fertig ist (unter einer Minute), zeigt die Seite
  „Updates“ „Noch keine Prüfung“.
- Wer schon einen Benutzer hat, merkt von der Ersteinrichtung nichts. Kein Schlüssel nötig.
- Hält eine vorhandene Einstellung die neuen Prüfregeln nicht ein,
  wendet das Update nichts an und meldet den Grund; Asterisk läuft mit dem alten Stand weiter.
  Wert in der Oberfläche korrigieren und „Änderungen anwenden“.

## 0.9.0 (Vorabversion)

Erste öffentliche Version. Leitungen mit Vorlagen für deutsche Anbieter, Telefone, Gruppen,
externe Ziele, eingehende Abläufe je Rufnummer, Sprachmenüs, Zeitpläne, Anrufbeantworter
und Fax-Empfang per E-Mail, Sterncodes, Besetztlampen, Anrufliste, Statistik, aktive Gespräche,
SIP-Mitschnitt, Benutzer, Sicherung, Update-Hinweise. Oberfläche per Tastatur und Screenreader bedienbar. Installation in einem Rutsch mit
`install/install.sh`.
