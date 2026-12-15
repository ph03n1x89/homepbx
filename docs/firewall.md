# Firewall: was HomePBX braucht

Diese Übersicht hilft beim Einrichten von Firewall-Regeln auf dem Proxmox-Host
und im Router. HomePBX selbst richtet **keine** Regeln ein. Die Beispiele
benutzen Platzhalter-Netze, bitte durch die eigenen ersetzen:

| Platzhalter        | Bedeutung                                   |
|--------------------|---------------------------------------------|
| `PBX`              | Container mit HomePBX, z. B. 192.168.30.10  |
| `TELEFONE`         | Netz der Telefone und Softphones            |
| `ADMIN`            | Geräte, die die Oberfläche öffnen dürfen    |
| `PROXY`            | Reverse-Proxy (z. B. Nginx Proxy Manager)   |

Bevor du Regeln scharf schaltest: Eine Sicherung herunterladen und eine
Konsole auf dem Proxmox-Host offen lassen (`pct enter <ID>`). Wer sich aussperrt,
kommt so immer noch hinein.

## Eingehend zum Container

| Dienst              | Port / Protokoll                  | Von                  | Hinweis |
|---------------------|-----------------------------------|----------------------|---------|
| SIP (Telefone)      | 5060 UDP und TCP                  | `TELEFONE`           | Port ist in den Einstellungen änderbar („SIP-Port“) |
| Sprache (RTP)       | 10000–20000 UDP                   | `TELEFONE`           | Bereich in den Einstellungen („RTP von/bis“) |
| Oberfläche          | 8080 TCP                          | `PROXY`, `ADMIN`     | Bei HTTPS über den Proxy reicht `PROXY` |
| SSH (falls genutzt) | 22 TCP                            | `ADMIN`              | |
| Manager (AMI)       | 5038 TCP                          | niemand              | lauscht nur auf 127.0.0.1 |
| Alles andere        |                                   | sperren              | |

**Aus dem Internet:** keine Portfreigabe nötig und keine einrichten. Die Anlage
meldet sich selbst beim Anbieter an; der Router lässt Antworten und Sprache über
die bestehende Verbindung zurück. Damit das auch bei Weiterleitungen klappt,
sendet HomePBX von sich aus Sprachpakete („RTP-Keepalive“).

## Ausgehend vom Container

| Ziel                       | Port / Protokoll           | Wofür |
|----------------------------|----------------------------|-------|
| SIP-Server des Anbieters   | 5060 TCP oder UDP (je nach Leitung) | Anmeldung und Gespräche |
| Internet                   | 1024–65535 UDP             | Sprache zum Anbieter (dessen Medienserver wechseln) |
| DNS-Server                 | 53 UDP/TCP                 | Namen auflösen (auch SRV-Einträge des Anbieters) |
| Zeitserver                 | 123 UDP                    | richtige Uhrzeit für Anrufliste und Zeitpläne |
| Mailserver                 | 465 oder 587 TCP           | Mailbox- und Fax-Mails |
| Paketquellen, GitHub       | 443 TCP                    | Updates |
| Telefone                   | 5060 UDP/TCP, RTP-Bereich  | Anrufe zu den Telefonen |

## Beispiel: Proxmox-Firewall für den Container

Datei `/etc/pve/firewall/<ID>.fw` auf dem Host. Die Firewall muss zusätzlich auf
Rechenzentrums- und Host-Ebene eingeschaltet sein, sonst wirkt die Datei nicht.
Die Netzwerkkarte des Containers braucht in Proxmox die Option „Firewall“.

```
[OPTIONS]
enable: 1
policy_in: DROP
policy_out: ACCEPT

[IPSET telefone]
192.168.20.0/24

[IPSET admin]
192.168.20.0/24

[RULES]
IN ACCEPT -source +telefone -p udp -dport 5060 -log nolog
IN ACCEPT -source +telefone -p tcp -dport 5060 -log nolog
IN ACCEPT -source +telefone -p udp -dport 10000:20000 -log nolog
IN ACCEPT -source 192.168.30.2 -p tcp -dport 8080 -log nolog   # Reverse-Proxy
IN ACCEPT -source +admin -p tcp -dport 8080 -log nolog
IN ACCEPT -source +admin -p tcp -dport 22 -log nolog
IN ACCEPT -p icmp -log nolog
```

`policy_out: ACCEPT` ist bewusst gewählt: Die Medienserver des Anbieters
wechseln, eine feste Liste veraltet schnell.

## Beispiel: Router (z. B. UniFi, Zonen-Firewall)

- Netz der Telefone → Container: SIP 5060 UDP/TCP und RTP 10000–20000 UDP erlauben.
- Netz der Admin-Geräte → Container: 8080 TCP (oder nur über den Proxy) erlauben.
- Alle anderen Netze (Gäste, IoT) → Container: blockieren.
- Internet → Container: keine Portweiterleitung.
- Bei „SIP ALG“/„SIP-Helfer“ im Router: ausschalten, er verfälscht oft die Anmeldung.

## Was HomePBX selbst prüft

- Die Oberfläche antwortet nur Geräten aus Heimnetzen (10.x, 172.16–31.x,
  192.168.x, IPv6 fc00::/7 und fe80::/10) und dem Container selbst. Andere Netze
  bekommen „Zugriff nur aus dem Heimnetz erlaubt“. Anpassen mit
  `HOMEPBX_ALLOWED_NETS` in `/etc/default/homepbx`.
- Neuinstallationen tragen in `HOMEPBX_ALLOWED_NETS` nur das Netz des Containers, den Rechner
  selbst und das installierende SSH-Gerät ein (vorab änderbar mit `HOMEPBX_ADMIN_NETS=…`).
  Ältere Installationen ohne Eintrag erlauben weiter alle Heimnetze; empfohlen ist, dort das
  Admin-Netz und den Proxy fest einzutragen.
- Die Header `X-Forwarded-For`/`-Proto` gelten nur von den Adressen in
  `HOMEPBX_TRUSTED_PROXIES` (Standard 127.0.0.1; „*“ ist nicht erlaubt). Von allen anderen
  Geräten werden sie ignoriert, so kann niemand localhost oder HTTPS vortäuschen. Beim Proxy
  (z. B. Nginx Proxy Manager) müssen diese Header gesetzt werden (Standard bei NPM).
- Zwei getrennte Listen:

  | Einstellung | Bedeutung | Beispiel |
  |---|---|---|
  | `HOMEPBX_TRUSTED_PROXIES` | Welche Proxys **zum Port 8080** verbinden dürfen (mit `HOMEPBX_BACKEND_PROXY_ONLY=1`) und deren Header gelten | `127.0.0.1,<PROXY-IP>` |
  | `HOMEPBX_ALLOWED_NETS` | Aus welchen **Client-Netzen** die Oberfläche geöffnet werden darf (Absender laut Proxy bzw. direkt) | `127.0.0.1/32,<ADMIN-NETZ>/24` |

  Mit `HOMEPBX_BACKEND_PROXY_ONLY=1` weist HomePBX Verbindungen auf Port 8080 ab, die nicht vom
  Proxy oder vom Container selbst kommen (403 „nur über den Proxy erreichbar“) – auch wenn sie
  gefälschte Proxy-Header mitschicken. Standard ist aus.

  Umstellen einer bestehenden Anlage (über die Container-Konsole, z. B. `pct enter <ID>`):
  1. `cp /etc/default/homepbx /root/default-homepbx.vorher`
  2. Prüfen, dass `HOMEPBX_TRUSTED_PROXIES` die Proxy-Adresse enthält und die Oberfläche über
     den Proxy funktioniert. `HOMEPBX_ALLOWED_NETS` bei Bedarf auf das Admin-Netz verkleinern
     (nichts davon wird beim Update automatisch geändert).
  3. `HOMEPBX_BACKEND_PROXY_ONLY=1` ergänzen, `systemctl restart homepbx`.
  4. Soll-Ergebnisse:
     - `curl -s -o /dev/null -w '%{http_code}\n' https://<HTTPS-ADRESSE>/login` vom Admin-Gerät → `200`
     - `curl -s -o /dev/null -w '%{http_code}\n' http://<CONTAINER-IP>:8080/login` vom Admin-Gerät → `403`
     - `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/login` im Container → `200` oder `303`
     - Yealink-Telefonbuch über die HTTPS-Adresse lädt weiter.
  5. Rückweg: `cp /root/default-homepbx.vorher /etc/default/homepbx && systemctl restart homepbx`.
- Mit `HOMEPBX_REQUIRE_HTTPS=1` und `HOMEPBX_PUBLIC_URL=https://…` leitet sie
  unverschlüsselte Aufrufe auf die HTTPS-Adresse des Proxys um. Vom Container
  selbst geht es weiter ohne HTTPS (Notzugang).
- Die Telefonbuch-Adresse für die Telefone (`/telefonbuch/abruf/<geheim>/yealink.xml`)
  enthält ein Geheimnis. HomePBX schreibt es nicht ins eigene Zugriffsprotokoll (dort steht
  `***`). Ein Proxy protokolliert die volle Adresse: bei Nginx Proxy Manager im Proxy-Host unter
  „Advanced“ z. B. `location /telefonbuch/abruf/ { access_log off; proxy_pass http://<Adresse>:8080; }`
  eintragen oder die Telefone direkt auf `http://<Adresse>:8080` zeigen lassen. Nach Verdacht:
  unter **Telefonbuch** eine neue Abruf-Adresse erzeugen.
- Telefone ohne Passwort gibt es nicht; anonyme SIP-Anrufe aus dem Netz werden
  nicht angenommen.

Nach einer Änderung an `/etc/default/homepbx`: `systemctl restart homepbx`.
