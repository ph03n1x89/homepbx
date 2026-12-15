# Entscheidungen

Stand: 2026-12-09. Neue Entscheidungen unten anhängen, alte nicht löschen, sondern als ersetzt markieren.

| Nr. | Datum | Entscheidung | Begründung |
| --- | --- | --- | --- |
| 1 | 2026-12-09 | Eigenbau auf Asterisk-Basis statt FRITZ!Box oder anderer PBX-Oberfläche | Mehrere Provider, Nebenstellen und Sprachmenü im eigenen Homelab, aber einfacher als FreePBX |
| 2 | 2026-12-09 | Debian-LXC auf Proxmox, kein Docker | Homelab läuft komplett auf Proxmox |
| 3 | 2026-12-09 | Asterisk 22 LTS mit PJSIP | Langer Support (Sicherheitsupdates bis 16.10.2029), bekannt aus FreePBX |
| 4 | 2026-12-09 | Verwaltungs-App in Python (FastAPI), serverseitig gerenderte Seiten, SQLite | Ein Prozess, wenig Abhängigkeiten, Backup = eine Datei |
| 5 | 2026-12-09 | Die App erzeugt Asterisk-Konfigurationsdateien und lädt sie neu; kein Dialplan zur Laufzeit über die App | Anlage telefoniert weiter, wenn die App ausfällt; nachvollziehbar und testbar |
| 6 | 2026-12-09 | Provider-Vorlagen als YAML-Dateien | Neue Provider ohne Code-Änderung |
| 7 | 2026-12-09 | Zuerst nur die Telekom; andere Anbieter über die Vorlage „eigener Provider" (inzwischen weitere Vorlagen, siehe providers/) | Fokus aufs MVP |
| 8 | 2026-12-09 | Sprachmenü-Ansagen nur als eigene Audiodateien, kein Text-zu-Sprache | Bewusst einfach gehalten |
| 9 | 2026-12-09 | Oberfläche nur auf Deutsch (ersetzt durch Nr. 15) | Bewusst einfach gehalten |
| 10 | 2026-12-09 | Keine Telefonie von außerhalb des Heimnetzes, auch nicht per VPN | Sicherheit; Groundwire klingelt damit nur im Heim-WLAN |
| 11 | 2026-12-09 | Lokales Git-Repository, kein GitHub (ersetzt durch Nr. 14) | Für die Entwicklung; Veröffentlichung siehe unten |
| 12 | 2026-12-09 | Code-Bezeichner auf Englisch, Doku und Oberfläche auf Deutsch | Leichter für spätere Mitwirkende |
| 13 | 2026-12-09 | Fax-Empfang als PDF per E-Mail kommt in 1.0 (Etappe 3); Faxversand nicht | Fax wird oft nur auf einer Nummer genutzt |
| 14 | 2026-12-09 | Veröffentlichung als Open Source unter GPL-3.0-or-later, öffentliches Repository mit frischer Historie | Ohne persönliche Daten aus der Entwicklungszeit |
| 15 | 2026-12-11 | Oberfläche mehrsprachig: Deutsch ist Quellsprache und Rückfall, je Sprache eine YAML-Datei in `app/homepbx/locales/` (deutscher Text → Übersetzung), erste weitere Sprache Englisch. Umschalten jederzeit (Seitenleiste, Anmeldeseite, „Mein Zugang“), Standard in den Einstellungen oder nach Browser. Mails in einer eigenen „Sprache der E-Mails“. Adressen der Seiten (z. B. `/leitungen`) bleiben deutsch | Weitere Sprachen ohne Code-Änderung; ein Test prüft Vollständigkeit. Übersetzte Adressen brächten nur doppelte Routen und kaputte Lesezeichen, Nutzer sehen die Adresse kaum. Ansagen am Telefon sind eigene Audiodateien und nicht betroffen |
