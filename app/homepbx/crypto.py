"""Verschluesselung gespeicherter Passwoerter.

Der Schluessel liegt in einer eigenen Datei ausserhalb der Datenbank
(nur fuer den App-Benutzer lesbar). Wer nur die Datenbank kopiert,
hat damit keine Passwoerter im Klartext.
"""
from __future__ import annotations

import os
import secrets
import string
from pathlib import Path

from cryptography.fernet import Fernet


class Vault:
    def __init__(self, key_file: str | Path):
        path = Path(key_file)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(Fernet.generate_key())
        self._fernet = Fernet(path.read_bytes().strip())

    def encrypt(self, plain: str) -> str:
        if not plain:
            return ""
        return self._fernet.encrypt(plain.encode()).decode()

    def decrypt(self, token: str) -> str:
        if not token:
            return ""
        return self._fernet.decrypt(token.encode()).decode()


def generate_password(length: int = 24) -> str:
    """Starkes Passwort ohne Zeichen, die in Konfigurationsdateien stoeren."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def generate_pin(length: int = 6) -> str:
    return "".join(secrets.choice(string.digits) for _ in range(length))
