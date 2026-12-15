"""E-Mail-Versand über den SMTP-Server, den der Nutzer in der Oberfläche einträgt.

Drei Einstiege:
  homepbx-sendmail -t        Ersatz für sendmail; Asterisk (Mailbox) reicht die fertige Mail auf stdin herein.
  homepbx-fax2mail DATEI AN ANRUFER STATUS SEITEN
                             Wandelt ein empfangenes Fax (TIFF) in PDF um und verschickt es.
  send_test(config, an)      Test-Mail aus der Oberfläche.

Die Zugangsdaten liegen in mail.json, das der Generator neben die Asterisk-Konfiguration
schreibt (nur für root, homepbx und die Gruppe asterisk lesbar).
"""
from __future__ import annotations

import json
import os
import smtplib
import ssl
import subprocess
import sys
import syslog
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, getaddresses, make_msgid
from pathlib import Path

from . import i18n
from .i18n import _, ngettext

DEFAULT_CONFIG = "/etc/asterisk/homepbx/mail.json"


class MailError(Exception):
    pass


def load_config(path: str | Path | None = None) -> dict:
    p = Path(path or os.environ.get("HOMEPBX_MAIL_CONFIG", DEFAULT_CONFIG))
    try:
        cfg = json.loads(p.read_text())
    except (OSError, ValueError) as exc:
        raise MailError(_("Mail-Einstellungen nicht lesbar: %(error)s", error=exc)) from exc
    if not cfg.get("host"):
        raise MailError(_("Es ist kein Mailserver eingetragen."))
    return cfg


def send(cfg: dict, msg: EmailMessage, recipients: list[str] | None = None, timeout: float = 20) -> None:
    """Schickt die Nachricht über den eingetragenen SMTP-Server."""
    host, port = cfg["host"], int(cfg.get("port") or 587)
    security = cfg.get("security", "starttls")
    sender = cfg.get("from") or cfg.get("user")
    if not sender:
        raise MailError(_("Es ist keine Absender-Adresse eingetragen."))
    if not recipients:
        recipients = [a for _, a in getaddresses(msg.get_all("To", []) + msg.get_all("Cc", [])) if a]
    if not recipients:
        raise MailError(_("Die Nachricht hat keinen Empfänger."))
    if msg.get("Date") is None:
        msg["Date"] = formatdate(localtime=True)
    if msg.get("Message-ID") is None:
        msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    context = ssl.create_default_context()
    try:
        if security == "ssl":
            server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
        with server:
            server.ehlo()
            if security == "starttls":
                server.starttls(context=context)
                server.ehlo()
            if cfg.get("user"):
                server.login(cfg["user"], cfg.get("password", ""))
            server.send_message(msg, from_addr=sender, to_addrs=recipients)
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(_("Versand über %(server)s fehlgeschlagen: %(error)s", server=f"{host}:{port}", error=exc)) from exc


def send_test(cfg: dict, to: str, language: str | None = None) -> None:
    """Test-Mail; der Text in der Sprache für Mails, Fehlermeldungen in der Sprache der Oberfläche."""
    with i18n.use(language or i18n.current()):
        msg = _test_message(cfg, to)
    send(cfg, msg, [to])


def _test_message(cfg: dict, to: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = _("HomePBX: Test-E-Mail")
    msg["From"] = f"HomePBX <{cfg.get('from') or cfg.get('user')}>"
    msg["To"] = to
    msg.set_content(_("Hallo,\n\ndiese Test-E-Mail zeigt: HomePBX kann E-Mails verschicken.\n"
                      "Mailbox-Nachrichten und Faxe kommen auf diesem Weg bei dir an.\n\nDeine HomePBX\n"))
    return msg


def _log(text: str) -> None:
    syslog.openlog("homepbx-mail")
    syslog.syslog(text)
    print(text, file=sys.stderr)


# ---------------------------------------------------------------- sendmail-Ersatz

def sendmail_main(argv: list[str] | None = None) -> int:
    """Liest eine fertige Mail von stdin (wie 'sendmail -t') und verschickt sie."""
    raw = sys.stdin.buffer.read()
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    try:
        cfg = load_config()
        # Absender immer auf das eingetragene Konto setzen, sonst lehnen viele Server ab
        sender = cfg.get("from") or cfg.get("user")
        if sender:
            del msg["From"]
            msg["From"] = f"HomePBX <{sender}>"
        send(cfg, msg)
    except MailError as exc:
        _log(f"Mailbox-Mail nicht verschickt: {exc}")
        return 1
    _log(f"Mailbox-Mail an {msg.get('To')} verschickt.")
    return 0


# ---------------------------------------------------------------- Fax

def tiff_to_pdf(tif: Path) -> Path:
    pdf = tif.with_suffix(".pdf")
    try:
        subprocess.run(["tiff2pdf", "-o", str(pdf), str(tif)], check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MailError(_("Fax konnte nicht in PDF umgewandelt werden: %(error)s", error=exc)) from exc
    return pdf


def fax_message(cfg: dict, to: str, caller: str, status: str, pages: str, pdf: Path | None) -> EmailMessage:
    msg = EmailMessage()
    sender = cfg.get("from") or cfg.get("user")
    msg["From"] = f"HomePBX <{sender}>"
    msg["To"] = to
    who = caller or _("unbekannt")
    if pdf:
        if pages.isdigit():
            msg["Subject"] = ngettext("Fax von %(who)s (%(num)s Seite)", "Fax von %(who)s (%(num)s Seiten)",
                                      int(pages), who=who)
        else:
            msg["Subject"] = _("Fax von %(who)s (? Seiten)", who=who)
        msg.set_content(_("Hallo,\n\nein Fax von %(who)s ist eingegangen. Es hängt als PDF an.\n\nDeine HomePBX\n",
                          who=who))
        msg.add_attachment(pdf.read_bytes(), maintype="application", subtype="pdf", filename=pdf.name)
    else:
        msg["Subject"] = _("Fax von %(who)s konnte nicht empfangen werden", who=who)
        msg.set_content(_("Hallo,\n\nvon %(who)s kam ein Fax-Anruf, der Empfang ist aber fehlgeschlagen "
                          "(Status: %(status)s).\n\nDeine HomePBX\n", who=who, status=status or _("unbekannt")))
    return msg


def fax2mail_main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv) + [""] * 5
    tif, to, caller, status, pages = Path(args[0]), args[1], args[2], args[3], args[4]
    pdf = None
    try:
        cfg = load_config()
        if tif.is_file() and tif.stat().st_size > 0:
            pdf = tiff_to_pdf(tif)
        with i18n.use(cfg.get("language")):
            message = fax_message(cfg, to, caller, status, pages, pdf)
        send(cfg, message, [to])
    except MailError as exc:
        _log(f"Fax-Mail nicht verschickt: {exc}")
        return 1
    if pdf and tif.exists():
        tif.unlink()  # das PDF bleibt als Ablage, das TIFF braucht keiner mehr
    _log(f"Fax von {caller or 'unbekannt'} an {to} verschickt (Status {status}).")
    return 0
