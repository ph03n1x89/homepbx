# Datenmodell

Stand: 2026-12-09, ursprünglicher Entwurf (Etappe 0); das tatsächliche Schema steht in `app/homepbx/db.py` und ist inzwischen größer. „Etappe“ bezeichnet frühere Entwicklungsschritte. Tabellen- und Feldnamen auf Englisch (Code),
Namen in der Oberfläche auf Deutsch in Klammern.

Alle Einstellungen liegen in **einer SQLite-Datei** der App. Asterisk liest sie nie direkt;
der Generator erzeugt daraus die Konfigurationsdateien (siehe Abschnitt „Abbildung auf Asterisk").

## Überblick

```
Provider-Vorlage (YAML) ──┐
                          ▼
                     trunk (Leitung) ──< number (Rufnummer) ──► Ziel
                                                              │
extension (Telefon) ──< ring_group_member >── ring_group (Gruppe)
      │                                                       │
      ├── voicemail_box (Anrufbeantworter)                    │
      └── forward_rule (Umleitung)                            │
                                                              ▼
ivr (Sprachmenü) ──< ivr_option ──► Ziel        time_condition (Zeitplan) ──► Ziel (passt / passt nicht)
        └── audio_file (Ansage)
```

## Das Konzept „Ziel"

Fast jede Regel endet bei einem Ziel: wohin geht ein Anruf? Ein Ziel ist immer ein Paar
aus `target_type` und `target_id`.

| target_type | Bedeutung (Oberfläche) | target_id zeigt auf |
| --- | --- | --- |
| `extension` | Telefon | extension.id |
| `ring_group` | Gruppe | ring_group.id |
| `voicemail` | Anrufbeantworter | voicemail_box.id |
| `ivr` | Sprachmenü | ivr.id |
| `time_condition` | Zeitplan | time_condition.id |
| `announcement` | Ansage abspielen, dann auflegen | audio_file.id |
| `external` | Weiterleitung an eine externe Nummer (z. B. Handy) | external_target.id |
| `fax` | Fax empfangen, als PDF per E-Mail (Etappe 3) | fax_target.id |
| `hangup` | Auflegen | – |

Die App prüft beim Speichern, dass Ziele existieren und keine Schleifen entstehen
(z. B. Zeitplan A → Zeitplan B → Zeitplan A).

## Tabellen

### trunk (Leitung)

Ein Konto bei einem Provider.

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | Anzeigename, z. B. „Telekom" |
| provider_template | text | Dateiname der Vorlage, z. B. `telekom` oder `custom` |
| enabled | bool | |
| auth_username | text | Anmeldename, Bedeutung je Vorlage |
| auth_password | text | verschlüsselt gespeichert |
| overrides | json | Abweichungen von der Vorlage (nur bei `custom` oder für Experten) |
| created_at | datetime | |

### number (Rufnummer)

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| trunk_id | int | gehört zu dieser Leitung |
| e164 | text | Rufnummer international, z. B. `+4930123456` |
| label | text | z. B. „Privat", „Büro" |
| register | bool | eigene Anmeldung beim Provider (Telekom: ja, je Nummer) |
| target_type, target_id | | Ziel für eingehende Anrufe |
| enabled | bool | |

### external_target (Externes Ziel)

Eine externe Rufnummer als Ziel, z. B. ein Handy. Heute in FreePBX: „Misc Destinations".

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | z. B. „Handy Anna" |
| number | text | externe Rufnummer |
| trunk_id | int | über welche Leitung weitergeleitet wird |

### caller_rule (Regel nach Anrufer)

Wird vor den Rufnummer-Zielen geprüft. Heute in FreePBX: Inbound Route mit CID „anonymous".

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| match | text | `anonymous` oder ein Nummernmuster |
| number_id | int, optional | nur für diese Rufnummer, leer = alle |
| target_type, target_id | | Ziel |
| position | int | Reihenfolge |

### extension (Telefon)

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| internal_number | text | interne Nummer, z. B. `10` |
| name | text | z. B. „Yealink Büro" |
| device_kind | text | `yealink`, `zoiper`, `groundwire`, `other` (für Hilfetexte und spätere Provisionierung) |
| sip_username | text | wird erzeugt |
| sip_password | text | wird erzeugt, stark |
| outbound_trunk_id | int | über diese Leitung wird raus telefoniert |
| outbound_number_id | int | diese Rufnummer wird angezeigt |
| allow_international | bool | Standard: aus (Schutz vor Gebührenbetrug) |
| allow_premium | bool | 0900 und Ähnliches, Standard: aus |
| max_contacts | int | Anzahl gleichzeitig angemeldeter Geräte, Standard 1 |
| enabled | bool | |

### ring_group (Gruppe) und ring_group_member

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | z. B. „Alle Telefone" |
| internal_number | text | optional, um die Gruppe intern anzurufen |
| strategy | text | `all` (alle gleichzeitig) oder `sequential` (nacheinander) |
| ring_seconds | int | wie lange klingeln |
| fallback_type, fallback_id | | Ziel, wenn keiner abnimmt |

`ring_group_member`: ring_group_id, extension_id, position.

### voicemail_box (Anrufbeantworter) – Etappe 3

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | |
| extension_id | int, optional | zugehöriges Telefon (für Nachrichten-Anzeige am Telefon) |
| pin | text | für Abfrage am Telefon |
| greeting_audio_id | int, optional | eigene Ansage |
| email | text, optional | Nachrichten per E-Mail |
| max_message_seconds | int | |

### ivr (Sprachmenü) und ivr_option – Etappe 3

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | |
| greeting_audio_id | int | „Für X drücken Sie 1 …" |
| timeout_seconds | int | Wartezeit auf eine Taste |
| max_retries | int | Wiederholungen bei falscher oder keiner Eingabe |
| timeout_type, timeout_id | | Ziel, wenn nichts gedrückt wird |

`ivr_option`: ivr_id, digit (`0`–`9`, `*`, `#`), target_type, target_id.
Verschachtelung entsteht, wenn ein Ziel wieder ein Sprachmenü ist.

### audio_file (Ansage) – Etappe 3

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | |
| original_filename | text | hochgeladene Datei (MP3, WAV, …) |
| stored_path | text | von der App nach WAV, Mono, 8 oder 16 kHz umgewandelt |
| duration_seconds | real | |

### time_condition (Zeitplan) und time_rule – Etappe 3

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | z. B. „Nachtruhe" |
| match_type, match_id | | Ziel, wenn eine Regel passt |
| nomatch_type, nomatch_id | | Ziel sonst |
| use_holidays | bool | Feiertage zählen als „passt" |

`time_rule`: time_condition_id, weekdays (z. B. `mon-fri`), time_from, time_to.
`holiday`: date, name. Bundesland-Vorlagen später.

### forward_rule (Umleitung) – Etappe 3

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| extension_id | int | |
| mode | text | `always`, `busy`, `no_answer` |
| destination | text | externe Nummer |
| delay_seconds | int | nur bei `no_answer` |
| enabled | bool | |

### fax_target (Fax-Empfang) – Etappe 3

| Feld | Typ | Bedeutung |
| --- | --- | --- |
| id | int | |
| name | text | z. B. „Fax Büro" |
| email | text | Empfänger der PDF-Datei |

### blocklist_entry (Sperrliste) – Etappe 3

number_pattern (exakt oder Präfix), note, created_at. Dazu eine Einstellung
„unterdrückte Nummern abweisen".

### user (Benutzer) – Etappe 4

username, password_hash, created_at. Zunächst nur eine Rolle (Admin).

### setting (Einstellungen)

Schlüssel/Wert, z. B. `country_code=49`, `area_code`, `internal_range=10-99`,
`emergency_trunk_id`, `reject_anonymous`.

### Anrufliste

Keine eigene Tabelle der App. Asterisk schreibt die Anrufliste (CDR) in eine eigene
SQLite-Datei; die App liest sie nur.

## Abbildung auf Asterisk

| Datenmodell | Erzeugt in Asterisk |
| --- | --- |
| trunk + Vorlage | `pjsip.conf`: endpoint, auth, aor, identify für die Leitung |
| number mit `register=true` | `pjsip.conf`: eine registration je Rufnummer, `contact_user` = Rufnummer, damit eingehende Anrufe der richtigen Nummer zugeordnet werden (in Etappe 1 prüfen) |
| number → Ziel | `extensions.conf`: Kontext `from-trunk-<id>`, je Rufnummer ein Sprung zum Ziel |
| extension | `pjsip.conf`: endpoint, auth, aor; `extensions.conf`: interne Nummer im Kontext `internal` |
| Ausgehend | `extensions.conf`: Kontext `outbound-<extension>` mit Notruf (110, 112) immer über `emergency_trunk_id`, Sperren für Ausland und 0900 je nach Telefon |
| ring_group | `extensions.conf`: Unterprogramm mit Dial auf alle oder nacheinander |
| voicemail_box | `voicemail.conf` |
| ivr, time_condition, blocklist | `extensions.conf`: eigene Kontexte |

Jede erzeugte Datei beginnt mit dem Hinweis „Automatisch erzeugt – nicht von Hand ändern".
Nach dem Schreiben lädt die App die Module über die Asterisk Manager-Schnittstelle neu.

## Offene Punkte

- Wie die Telekom eingehende Anrufe adressiert (Request-URI, `To`-Header) und ob
  `contact_user` je Registrierung zur Zuordnung reicht: in Etappe 1 prüfen.
- Verschlüsselung der Passwörter: Schlüssel in einer Datei außerhalb der Datenbank,
  nur für den App-Benutzer lesbar.
