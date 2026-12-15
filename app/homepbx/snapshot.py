"""Liest den kompletten Stand aus der Datenbank als dict fuer den Generator."""
from __future__ import annotations

import json
import sqlite3

from . import blocklist, db, phonebook
from .crypto import Vault
from .providers import merged_sip


def build(conn: sqlite3.Connection, templates: dict[str, dict], vault: Vault, paths: dict | None = None) -> dict:
    trunks = []
    for t in db.rows(conn, "SELECT * FROM trunk ORDER BY id"):
        tpl = templates.get(t["provider_template"], {"sip": {}})
        t["sip"] = merged_sip(tpl, json.loads(t["overrides"] or "{}"))
        t["password"] = vault.decrypt(t["auth_password"])
        t["numbers"] = db.rows(conn, "SELECT * FROM number WHERE trunk_id = ? ORDER BY id", (t["id"],))
        trunks.append(t)

    extensions = []
    for e in db.rows(conn, "SELECT * FROM extension ORDER BY internal_number"):
        e["password"] = vault.decrypt(e["sip_password"])
        extensions.append(e)

    groups = []
    for g in db.rows(conn, "SELECT * FROM ring_group ORDER BY id"):
        g["members"] = [
            r["extension_id"]
            for r in db.rows(
                conn,
                "SELECT extension_id FROM ring_group_member WHERE ring_group_id = ? ORDER BY position, extension_id",
                (g["id"],),
            )
        ]
        groups.append(g)

    mailboxes = []
    for m in db.rows(conn, "SELECT * FROM mailbox ORDER BY number"):
        m["pin"] = vault.decrypt(m["pin"])
        mailboxes.append(m)

    ivrs = []
    for i in db.rows(conn, "SELECT * FROM ivr ORDER BY id"):
        i["options"] = db.rows(conn, "SELECT * FROM ivr_option WHERE ivr_id = ? ORDER BY digit", (i["id"],))
        ivrs.append(i)

    plans = []
    for p in db.rows(conn, "SELECT * FROM time_plan ORDER BY id"):
        p["rules"] = db.rows(conn, "SELECT * FROM time_rule WHERE plan_id = ? ORDER BY id", (p["id"],))
        plans.append(p)

    settings = db.get_settings(conn)
    mail = {
        "host": settings.get("smtp_host", ""),
        "port": settings.get("smtp_port", "587"),
        "security": settings.get("smtp_security", "starttls"),
        "user": settings.get("smtp_user", ""),
        "password": vault.decrypt(settings.get("smtp_password", "")),
        "from": settings.get("smtp_from", ""),
    }
    settings = {k: v for k, v in settings.items() if k != "smtp_password"}

    return {
        "paths": dict(paths or {}),
        "mail": mail,
        "audio": db.rows(conn, "SELECT * FROM audio ORDER BY id"),
        "mailboxes": mailboxes,
        "announcements": db.rows(conn, "SELECT * FROM announcement ORDER BY id"),
        "ivrs": ivrs,
        "time_plans": plans,
        "fax_targets": db.rows(conn, "SELECT * FROM fax_target ORDER BY id"),
        "contacts": phonebook.contacts(conn),
        "blocked": blocklist.entries(conn),
        "settings": settings,
        "trunks": trunks,
        "extensions": extensions,
        "ring_groups": groups,
        "external_targets": db.rows(conn, "SELECT * FROM external_target ORDER BY id"),
        "caller_rules": db.rows(conn, "SELECT * FROM caller_rule ORDER BY position, id"),
    }
