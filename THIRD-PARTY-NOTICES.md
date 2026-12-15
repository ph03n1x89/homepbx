# Fremdkomponenten und Lizenzen

HomePBX selbst steht unter der **GPL-3.0-or-later** (siehe [LICENSE](LICENSE)).
Diese Datei nennt die Fremdteile, die HomePBX nutzt. Sie ist eine Übersicht nach bestem
Wissen und keine Rechtsberatung. Maßgeblich sind die Lizenztexte der jeweiligen Projekte.
Stand: Dezember 2026, Versionen wie beim Test installiert; neuere Versionen können
abweichen (`pip show <Paket>` zeigt die Lizenz der installierten Version).

*English summary: HomePBX is GPL-3.0-or-later. It ships no third-party source or assets
except its own logo. Python dependencies (all permissive licenses compatible with GPL-3.0)
and system packages are downloaded and installed at install time, not distributed in this
repository. Asterisk (GPL-2.0) is a separate program that HomePBX controls through
configuration files and its manager interface; it is not linked or bundled.*

## Im Repository enthalten

| Teil | Herkunft / Lizenz |
|---|---|
| Programmcode, Vorlagen (`providers/*.yaml`), Übersetzungen, Doku | Eigenes Werk, GPL-3.0-or-later |
| Logo und Symbole (`app/homepbx/static/icon.svg`, `icon-512.png`, `favicon-32.png`, `apple-touch-icon.png`) | Eigener Entwurf für HomePBX, GPL-3.0-or-later; enthält keine fremden Logos |
| `app.js`, `live.js`, `theme.js`, `style.css` | Eigenes Werk. Keine Schriftdateien (es wird die Systemschrift des Geräts genutzt), keine JavaScript- oder CSS-Bibliotheken, keine Verweise auf Fremdserver (CDN) |
| Audiodateien | Keine mitgeliefert. Ansagen und Warteschleifenmusik bringt man selbst mit |

## Werden beim Installieren aus dem Internet geladen (nicht mitgeliefert)

### Python-Abhängigkeiten (`app/pyproject.toml`)

| Paket | Lizenz |
|---|---|
| FastAPI | MIT |
| Starlette | BSD-3-Clause |
| Uvicorn | BSD-3-Clause |
| Jinja2 | BSD-3-Clause |
| MarkupSafe | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| PyYAML | MIT |
| cryptography | Apache-2.0 oder BSD-3-Clause |
| Segno (QR-Codes) | BSD-3-Clause |
| Pydantic, pydantic-core, annotated-types | MIT |
| anyio, idna, click, h11, typing-extensions, typing-inspection u. a. (Unterabhängigkeiten) | MIT, BSD-3-Clause, PSF-2.0 |
| Nur für Tests: pytest, httpx | MIT, BSD-3-Clause |

Alle genannten Lizenzen sind mit der GPL-3.0 verträglich (Apache-2.0 ist mit GPL-3.0
kompatibel, nicht mit GPL-2.0-only; das betrifft HomePBX nicht, weil es GPL-3.0 nutzt).
Die Pakete werden bei der Installation per `pip` von PyPI bezogen; ihre Lizenztexte
liegen dort im Paket (`*.dist-info/`).

### Asterisk

- Asterisk (<https://www.asterisk.org/>) wird von `install/install-asterisk.sh` als
  Quelltext vom Asterisk-Projekt heruntergeladen, geprüft und kompiliert. Lizenz:
  **GPL-2.0** mit Zusatzausnahmen des Projekts (siehe `COPYING`/`LICENSE` im Asterisk-Quelltext).
- HomePBX bindet Asterisk **nicht** in sein Programm ein. Es schreibt Konfigurationsdateien
  und spricht über die Manager-Schnittstelle (AMI) mit einem getrennt laufenden Prozess. Damit
  entsteht kein gemeinsames Programm, und der Unterschied GPL-2.0 / GPL-3.0 spielt keine Rolle.
  Wer Asterisk weitergibt, muss dessen Lizenzbedingungen selbst einhalten.
- „Asterisk“ ist eine Marke des Asterisk-Projekts bzw. seines Inhabers (derzeit Sangoma). HomePBX ist kein
  Produkt dieser Organisation und nicht von ihr unterstützt.

### Systempakete (Debian)

`python3-venv`, `python3-pip`, `ffmpeg`, `libtiff-tools`, `logrotate`, `build-essential`, `wget`,
`gpg` u. a. kommen aus den Debian-Paketquellen und stehen unter ihren eigenen Lizenzen
(u. a. GPL, LGPL, BSD). Sie werden nur installiert, nicht von HomePBX weitergegeben.

## Namen von Anbietern und Geräten

Namen wie Telekom, Vodafone, 1&1, o2, sipgate, easybell, dus.net, placetel, M-net, Yealink, Snom,
Fanvil, Grandstream, Cisco, Gigaset, FRITZ!Box, Zoiper, Groundwire, Linphone, PhonerLite und MicroSIP
sind Marken ihrer jeweiligen Inhaber. HomePBX verwendet sie nur beschreibend (Vorlagen und
Einrichtungshilfen), enthält keine fremden Logos und steht mit keinem der Unternehmen in Verbindung.
Die Verbindungsdaten der Vorlagen sind öffentlich dokumentierte Angaben der Anbieter; für ihre
Richtigkeit gibt es keine Gewähr.

## Fehlt etwas?

Wenn hier eine Komponente oder Lizenz fehlt oder falsch angegeben ist, bitte ein Issue im
Repository eröffnen.
