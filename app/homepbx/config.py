"""Einstellungen der App aus Umgebungsvariablen (systemd-Unit setzt sie)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .netaccess import DEFAULT_NETS


@dataclass
class Config:
    data_dir: Path
    asterisk_dir: Path
    providers_dir: Path
    cdr_file: Path
    ami_host: str
    ami_port: int
    ami_user: str
    ami_secret_file: Path
    sounds_dir: Path = Path("/var/lib/asterisk/sounds/homepbx")
    voicemail_dir: Path = Path("/var/spool/asterisk/voicemail/homepbx")
    fax_dir: Path = Path("/var/spool/asterisk/fax")
    bin_dir: Path = Path("/opt/homepbx/venv/bin")
    asterisk_log: Path = Path("/var/log/asterisk/messages.log")
    sip_trace_log: Path = Path("/var/log/asterisk/homepbx-sip.log")
    # Ergebnis der Update-Prüfung: schreibt nur der Root-Dienst, die App liest (None = Datenverzeichnis, für Tests)
    updates_dir: Path | None = None
    # Zugriff auf die Oberfläche: erlaubte Netze (None = keine Prüfung, nur für Tests),
    # HTTPS-Zwang und die Adresse, auf die dann umgeleitet wird
    allowed_nets: str | None = None
    require_https: bool = False
    public_url: str = ""
    # Reverse-Proxys, deren X-Forwarded-Header gelten (alle anderen Anfragen: Header werden ignoriert)
    trusted_proxies: str = "127.0.0.1"
    backend_proxy_only: bool = False   # Port 8080 nur für den Proxy (und den Container selbst)

    def paths(self) -> dict:
        """Pfade, die der Generator in die Asterisk-Konfiguration schreibt."""
        return {"sounds": str(self.sounds_dir), "fax": str(self.fax_dir), "bin": str(self.bin_dir),
                "mail_config": str(self.asterisk_dir / "mail.json"),
                "phonebook": str(self.asterisk_dir / "phonebook.conf"),
                "blocklist": str(self.asterisk_dir / "blocklist.conf")}

    @property
    def db_file(self) -> Path:
        return self.data_dir / "homepbx.sqlite3"

    @property
    def key_file(self) -> Path:
        return self.data_dir / "secret.key"

    @property
    def updates_file(self) -> Path:
        return (self.updates_dir or self.data_dir) / "updates.json"

    @property
    def updates_request(self) -> Path:
        return self.data_dir / "updates.request"

    @property
    def setup_key_file(self) -> Path:
        return self.data_dir / "setup.key"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    def ami_secret(self) -> str:
        try:
            return self.ami_secret_file.read_text().strip()
        except OSError:
            return ""


def from_env() -> Config:
    e = os.environ.get
    data = Path(e("HOMEPBX_DATA", "/var/lib/homepbx"))
    return Config(
        data_dir=data,
        asterisk_dir=Path(e("HOMEPBX_ASTERISK_DIR", "/etc/asterisk/homepbx")),
        providers_dir=Path(e("HOMEPBX_PROVIDERS", "/opt/homepbx/providers")),
        cdr_file=Path(e("HOMEPBX_CDR", "/var/log/asterisk/cdr-csv/Master.csv")),
        ami_host=e("HOMEPBX_AMI_HOST", "127.0.0.1"),
        ami_port=int(e("HOMEPBX_AMI_PORT", "5038")),
        ami_user=e("HOMEPBX_AMI_USER", "homepbx"),
        ami_secret_file=Path(e("HOMEPBX_AMI_SECRET_FILE", str(data / "ami.secret"))),
        sounds_dir=Path(e("HOMEPBX_SOUNDS", "/var/lib/asterisk/sounds/homepbx")),
        voicemail_dir=Path(e("HOMEPBX_VOICEMAIL", "/var/spool/asterisk/voicemail/homepbx")),
        fax_dir=Path(e("HOMEPBX_FAX", "/var/spool/asterisk/fax")),
        bin_dir=Path(e("HOMEPBX_BIN", "/opt/homepbx/venv/bin")),
        asterisk_log=Path(e("HOMEPBX_ASTERISK_LOG", "/var/log/asterisk/messages.log")),
        allowed_nets=e("HOMEPBX_ALLOWED_NETS") or DEFAULT_NETS,
        require_https=e("HOMEPBX_REQUIRE_HTTPS", "0").strip().lower() in ("1", "ja", "yes", "true"),
        public_url=e("HOMEPBX_PUBLIC_URL", ""),
        trusted_proxies=e("HOMEPBX_TRUSTED_PROXIES", "127.0.0.1"),
        backend_proxy_only=e("HOMEPBX_BACKEND_PROXY_ONLY", "0").strip().lower() in ("1", "ja", "yes", "true"),
        sip_trace_log=Path(e("HOMEPBX_SIP_LOG", "/var/log/asterisk/homepbx-sip.log")),
        updates_dir=Path(e("HOMEPBX_UPDATES_DIR", "/var/lib/homepbx-updates")),
    )
