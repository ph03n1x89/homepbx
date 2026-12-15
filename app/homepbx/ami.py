"""Minimaler Client fuer die Asterisk Manager-Schnittstelle (AMI).

Nur was HomePBX braucht: anmelden, CLI-Befehle ausfuehren, abmelden.
"""
from __future__ import annotations

import socket


class AMIError(Exception):
    pass


class AMI:
    def __init__(self, host: str, port: int, username: str, secret: str, timeout: float = 5.0):
        self.host, self.port, self.username, self.secret, self.timeout = host, port, username, secret, timeout
        self._sock: socket.socket | None = None
        self._buf = b""

    # --- Verbindung
    def __enter__(self):
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._readline()  # Begruessung "Asterisk Call Manager/..."
        resp = self._action({"Action": "Login", "Username": self.username, "Secret": self.secret, "Events": "off"})
        if resp.get("Response") != "Success":
            raise AMIError("Anmeldung an Asterisk fehlgeschlagen")
        return self

    def __exit__(self, *exc):
        try:
            self._send({"Action": "Logoff"})
        except OSError:
            pass
        if self._sock:
            self._sock.close()

    # --- Protokoll
    def _send(self, fields: dict) -> None:
        data = "".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n"
        assert self._sock
        self._sock.sendall(data.encode())

    def _readline(self) -> str:
        assert self._sock
        while b"\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise AMIError("Verbindung zu Asterisk unterbrochen")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\r\n", 1)
        return line.decode(errors="replace")

    def _read_message(self) -> tuple[dict, list[str]]:
        fields: dict = {}
        output: list[str] = []
        while True:
            line = self._readline()
            if line == "":
                if fields or output:
                    return fields, output
                continue
            key, sep, value = line.partition(": ")
            if key == "Output" and sep:
                output.append(value)
            elif sep and key not in fields:
                fields[key] = value
            else:
                output.append(line)

    def _action(self, fields: dict) -> dict:
        self._send(fields)
        while True:
            msg, _ = self._read_message()
            if "Response" in msg:
                return msg

    def action(self, fields: dict) -> dict:
        """Beliebige AMI-Aktion; Fehler werden als AMIError gemeldet."""
        resp = self._action(fields)
        if resp.get("Response") == "Error":
            raise AMIError(resp.get("Message", "Fehler"))
        return resp

    def command(self, cli: str) -> str:
        """CLI-Befehl ausfuehren, z. B. 'pjsip show registrations'."""
        self._send({"Action": "Command", "Command": cli})
        while True:
            msg, output = self._read_message()
            if "Response" in msg:
                if msg["Response"] == "Error":
                    raise AMIError(msg.get("Message", "Fehler"))
                return "\n".join(output)


def parse_registrations(text: str) -> dict[str, str]:
    """'pjsip show registrations' -> {registrierung: status}"""
    result = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and "/sip:" in parts[0]:
            result[parts[0].split("/")[0]] = parts[2]
    return result


def parse_contacts(text: str) -> dict[str, str]:
    """'pjsip show contacts' -> {aor: status} (Avail, Unavail, Unknown, NonQual)"""
    result = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Contact:") and "/" in line:
            parts = line.split()
            aor = parts[1].split("/")[0]
            status = parts[3] if len(parts) > 3 else "?"
            if result.get(aor) != "Avail":
                result[aor] = status
    return result
