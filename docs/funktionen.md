# Funktionen im Detail: Mailbox, Sprachmenü, Zeitpläne, Fax, E-Mail

Neu in der Oberfläche:

- **Ansagen**: eigene Audiodateien hochladen (MP3, M4A, WAV, OGG). ffmpeg wandelt sie in 8 kHz WAV und 16 kHz SLN16 um
  (`/var/lib/asterisk/sounds/homepbx/audio-<id>.*`). „Ansage als Ziel“ spielt eine Datei ab und leitet dann weiter.
- **Mailboxen**: Nummer, PIN, E-Mail, Anhang, Löschen nach Versand, eigene Begrüßung. Ohne Begrüßung gibt es nur den
  Piepton (Option `s`), damit keine englischen Standardansagen laufen. Nachrichten anhören und löschen in der
  Oberfläche (Löschen per AMI `VoicemailRemove`). Am Telefon: `*97` eigene Mailbox, `*98` beliebige Mailbox
  (Asterisk-Menü, mangels deutscher Sounds auf Englisch). MWI-Lämpchen über `mailboxes=` am Telefon.
- **Telefone**: „Wenn keiner abnimmt oder besetzt“ (beliebiges Ziel) und zugeordnete Mailbox.
- **Sprachmenüs**: Begrüßung, Tasten 0–9 und *, Wartezeit, Wiederholungen, Ansage bei falscher Taste, Ziel ohne Eingabe,
  optional direkte Durchwahl.
- **Zeitpläne**: Zeilen aus Wochentagen + Uhrzeit, Ziel „in der Zeit“/„außerhalb“, Schalter (nach Plan / immer offen /
  immer geschlossen). `GotoIfTime` mit Zeitzone Europe/Berlin.
- **Fax**: Fax-Ziel = E-Mail-Adresse. `ReceiveFax` (res_fax_spandsp), danach Hangup-Handler →
  `homepbx-fax2mail` (tiff2pdf, Versand als PDF, bei Fehlschlag Hinweis-Mail). PDFs bleiben in `/var/spool/asterisk/fax`
  und sind unter „Fax“ abrufbar.
- **Einstellungen → E-Mail**: eigener SMTP-Server (Host, Port, STARTTLS/SSL/keine, Benutzer, Passwort verschlüsselt,
  Absender), Test-Mail. Der Generator schreibt `mail.json` (0640, Gruppe asterisk); Mailbox nutzt
  `mailcmd=homepbx-sendmail`. Postfix im Container wird nicht verwendet.
- **Einstellungen → Adresse der Anlage für die Telefone** (`phone_server`), damit hinter dem Reverse-Proxy die
  richtige SIP-Adresse angezeigt wird.
- Deutsche Töne: `tone_zone=de` an allen Endpoints, `indications.conf` auf `country=de`.

Prüfung beim Anwenden: fehlende Audiodateien, ungültige Tasten/Zeiten/PINs/E-Mails und Weiterleitungen im Kreis
(auch über Ansagen, Zeitpläne und „wenn keiner abnimmt“).

## Telefonbuch

Kontakte liegen in den Tabellen `contact` und `contact_number` (Nummern als E.164).

- **Namensanzeige:** Der Generator schreibt `phonebook.conf` (Kontext `homepbx-phonebook`, je
  Schreibweise einer Nummer eine Extension `c<nummer>`, die `CALLERID(name)` setzt). `extensions.conf`
  bindet die Datei per `#tryinclude` ein; jeder Eingangskontext `in-n…` ruft sie per `GosubIf` auf,
  bevor die Anrufer-Regeln greifen. Schreibweisen: `+49…`, `0049…`, `49…`, `0…`.
- Änderungen im Telefonbuch schreiben nur `phonebook.conf` neu und laden den Dialplan
  (`dialplan reload`); offene Änderungen anderer Seiten bleiben offen. Ist Asterisk nicht
  erreichbar, wird „Änderungen anwenden“ angeboten.
- **Abruf durch Telefone:** `/telefonbuch/abruf/<schlüssel>/yealink.xml` ohne Anmeldung, der
  Schlüssel steht in der Einstellung `phonebook_token`. Die Netz- und HTTPS-Regeln gelten wie für
  die übrige Oberfläche.

## Sperrliste

Einträge liegen in der Tabelle `blocked` (Nummer, Vorwahl oder anonym, Aktion, Notiz).

- Der Generator schreibt `blocklist.conf`, `extensions.conf` bindet sie per `#tryinclude` ein; die
  Eingangskontexte prüfen sie vor den Regeln nach Anrufer. Fax-Ziele sind ausgenommen.
- Aktionen: `ansage` (SIT-Töne und Auflegen ohne Annehmen, oder eigene Ansage `block_audio_id`),
  `besetzt`, `mailbox` (Mailbox `block_mailbox_id`, ohne Klingeln).
- Änderungen schreiben nur `blocklist.conf` und laden den Dialplan neu, wie beim Telefonbuch.
  Trefferzahlen stehen in der AstDB unter `HOMEPBX_BLOCK`.

## Erreichbarkeit und Benachrichtigungen

- Ein Hintergrund-Thread der App fragt alle 30 Sekunden per AMI die Anmeldungen der Leitungen und
  die Verbindungen der Telefone ab. Jeder Wechsel landet in `erreichbarkeit.jsonl` im
  Datenverzeichnis (neueste 3000 Einträge) und unter Protokolle → Erreichbarkeit.
- Mails nach den Einstellungen `alert_*` (Adresse, Minuten bis zur Meldung, Entwarnung, Auswahl der
  Telefone, Ruhezeit). Der Zustand liegt in `linewatch.json`.
