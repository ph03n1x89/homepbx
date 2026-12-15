"""Provider-Vorlagen (providers/*.yaml) laden."""
from __future__ import annotations

from pathlib import Path

import yaml


def load_templates(directory: str | Path) -> dict[str, dict]:
    templates: dict[str, dict] = {}
    for path in sorted(Path(directory).glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        tid = data.get("id") or path.stem
        data.setdefault("sip", {})
        data.setdefault("ask", [])
        data.setdefault("order", 500)
        data.setdefault("status", "ungetestet")
        templates[tid] = data
    return dict(sorted(templates.items(), key=lambda kv: (kv[1]["order"], kv[1].get("name", kv[0]))))


# Felder aus „ask“, die als Abweichung (overrides) gespeichert werden; der Rest sind Spalten der Leitung
SIP_FIELDS = {"server", "outbound_proxy", "outbound_proxy_port", "sip_user", "transport", "from_domain", "register_per_number"}


def overrides_from_form(template: dict, form) -> dict:
    """Nur die Felder, die die Vorlage abfragt, als Abweichung übernehmen."""
    o: dict = {}
    for f in template.get("ask", []):
        key = f.get("key")
        if key not in SIP_FIELDS:
            continue
        if f.get("type") == "bool":
            o[key] = "on" in form.getlist(key)
            continue
        value = (form.get(key) or "").strip()
        if f.get("choices") and value not in f["choices"]:
            continue
        if value:
            o[key] = value
    return o


def merged_sip(template: dict, overrides: dict | None) -> dict:
    """SIP-Werte der Vorlage, ueberschrieben durch die Abweichungen der Leitung."""
    sip = dict(template.get("sip", {}))
    sip.update({k: v for k, v in (overrides or {}).items() if v not in (None, "")})
    return sip
