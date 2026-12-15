"""Mehrsprachigkeit der Oberfläche und der E-Mails.

Grundidee (wie gettext): Der deutsche Text im Code ist zugleich der Schlüssel. Für jede weitere
Sprache gibt es eine Datei ``locales/<code>.yaml``, die deutsche Texte auf übersetzte abbildet:

    _meta:
      name: English          # so erscheint die Sprache in der Auswahl
      datetime: "%Y-%m-%d %H:%M"
    "Telefone": "Phones"
    "%(n)s Telefone": "%(n)s phones"

Fehlt ein Text in der Datei (oder ist er leer), erscheint der deutsche. Eine neue Sprache ist damit
nur eine neue Datei; ``homepbx sprache neu fr`` legt sie mit allen Texten an, ``homepbx sprache
pruefen`` zeigt, was noch fehlt.

Im Code:
  Python:  ``_("Gespeichert.")``, mit Platzhaltern ``_("Telefon %(nr)s gelöscht.", nr=nr)``
  Jinja:   ``{{ _("Telefone") }}``, ``{{ _("Telefon %(nr)s", nr=e.internal_number) }}``
  Texte, die erst später übersetzt werden (Tabellen auf Modulebene): ``N_("Gruppe")`` markieren und
  bei der Ausgabe ``_(wert)`` aufrufen.

Welche Sprache gerade gilt, steht in einer Kontextvariable: die Web-App setzt sie je Anfrage
(Benutzer → Cookie → Einstellung → Browser), Mail-Programme mit ``use(sprache)``.
"""
from __future__ import annotations

import contextlib
import re
import threading
from contextvars import ContextVar
from datetime import date, datetime
from pathlib import Path

import yaml

LOCALE_DIR = Path(__file__).parent / "locales"
SOURCE = "de"
COOKIE = "homepbx_lang"
CODE = re.compile(r"^[a-z]{2,3}$")

# Formate der Quellsprache; andere Sprachen überschreiben sie im Abschnitt _meta.
SOURCE_META = {
    "name": "Deutsch",
    "date": "%d.%m.%Y",
    "datetime": "%d.%m.%Y %H:%M",
    "datetime_seconds": "%d.%m.%Y %H:%M:%S",
    "day_month": "%d.%m.",
    "weekdays": ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"],
}

_current: ContextVar[str] = ContextVar("homepbx_lang", default=SOURCE)
_lock = threading.Lock()
_catalogs: dict[str, dict] | None = None


def _load() -> dict[str, dict]:
    global _catalogs
    if _catalogs is None:
        with _lock:
            if _catalogs is None:
                cats: dict[str, dict] = {SOURCE: {"_meta": dict(SOURCE_META)}}
                for f in sorted(LOCALE_DIR.glob("*.yaml")):
                    code = f.stem
                    if not CODE.match(code) or code == SOURCE:
                        continue
                    data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
                    meta = dict(SOURCE_META)
                    meta.update(data.pop("_meta", None) or {})
                    meta.setdefault("name", code)
                    cat = {str(k): v for k, v in data.items() if v}
                    cat["_meta"] = meta
                    cats[code] = cat
                _catalogs = cats
    return _catalogs


def reload() -> None:
    """Übersetzungsdateien neu einlesen (für Tests und das Werkzeug)."""
    global _catalogs
    with _lock:
        _catalogs = None


def available() -> list[tuple[str, str]]:
    """Alle Sprachen als (Code, Name); Deutsch zuerst."""
    cats = _load()
    rest = sorted((c for c in cats if c != SOURCE), key=lambda c: cats[c]["_meta"]["name"].lower())
    return [(c, cats[c]["_meta"]["name"]) for c in [SOURCE, *rest]]


def is_available(code: str | None) -> bool:
    return bool(code) and code in _load()


def current() -> str:
    return _current.get()


def set_current(code: str | None) -> None:
    _current.set(code if is_available(code) else SOURCE)


@contextlib.contextmanager
def use(code: str | None):
    """Vorübergehend in einer bestimmten Sprache arbeiten (z. B. beim Erzeugen einer Mail)."""
    token = _current.set(code if is_available(code) else SOURCE)
    try:
        yield
    finally:
        _current.reset(token)


def meta(key: str, lang: str | None = None):
    cats = _load()
    return cats.get(lang or current(), cats[SOURCE])["_meta"].get(key, SOURCE_META.get(key))


def translate(msg: str, lang: str | None = None) -> str:
    """Übersetzung ohne Platzhalter einzusetzen (fehlt sie, bleibt der deutsche Text)."""
    lang = lang or current()
    if lang == SOURCE:
        return msg
    value = _load().get(lang, {}).get(msg)
    if isinstance(value, list):  # Einzahl/Mehrzahl – hier zählt die Einzahl
        value = value[0] if value else None
    return value if isinstance(value, str) and value else msg


def gettext(msg: str, **variables) -> str:
    text = translate(msg)
    return text % variables if variables else text


_ = gettext


def N_(msg: str) -> str:
    """Markiert einen Text zum Übersetzen, ohne ihn jetzt zu übersetzen."""
    return msg


def translate_plural(singular: str, plural: str, n: int, lang: str | None = None) -> str:
    lang = lang or current()
    if lang != SOURCE:
        value = _load().get(lang, {}).get(singular)
        if isinstance(value, list) and len(value) == 2 and all(value):
            return value[0] if n == 1 else value[1]
    return singular if n == 1 else plural


def ngettext(singular: str, plural: str, n: int, **variables) -> str:
    variables.setdefault("num", n)
    return translate_plural(singular, plural, n) % variables


# ---------------------------------------------------------------- Datum und Zeit

def fmt_date(value, kind: str = "datetime") -> str:
    """Datum/Zeit im Format der aktuellen Sprache. kind: date, datetime, datetime_seconds, day_month,
    weekday_day (z. B. „Mo 10.12.“)."""
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        return value
    if kind == "weekday_day":
        day = meta("weekdays")[value.weekday()]
        return f"{day} {value.strftime(meta('day_month'))}"
    if not isinstance(value, (date, datetime)):
        return str(value)
    return value.strftime(meta(kind) or SOURCE_META["datetime"])


def weekday(index: int) -> str:
    return meta("weekdays")[index]


# ---------------------------------------------------------------- Sprache einer Anfrage

def from_accept_language(header: str | None) -> str | None:
    """Beste verfügbare Sprache aus dem Accept-Language-Kopf des Browsers."""
    best: list[tuple[float, int, str]] = []
    for pos, part in enumerate((header or "").split(",")):
        lang, _sep, params = part.strip().partition(";")
        code = lang.strip().lower().split("-")[0]
        q = 1.0
        m = re.search(r"q=([0-9.]+)", params)
        if m:
            try:
                q = float(m.group(1))
            except ValueError:
                q = 0.0
        if code and q > 0 and is_available(code):
            best.append((-q, pos, code))
    return sorted(best)[0][2] if best else None


def resolve(user_lang: str | None, cookie: str | None, default: str | None, accept: str | None) -> str:
    """Welche Sprache gilt? Eigene Wahl des Benutzers, sonst die im Browser gewählte (Cookie),
    sonst die Standardsprache der Anlage, bei „automatisch“ die des Browsers, sonst Deutsch."""
    for code in (user_lang, cookie):
        if is_available(code):
            return code
    if default and default != "auto" and is_available(default):
        return default
    return from_accept_language(accept) or SOURCE


# ---------------------------------------------------------------- Werkzeug: Texte finden

def python_messages(path: Path) -> set[str]:
    """Alle Texte in _("…"), N_("…") und ngettext("…", …) einer Python-Datei."""
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else (
            node.func.attr if isinstance(node.func, ast.Attribute) else "")
        first = node.args[0]
        if name in ("_", "N_", "gettext", "ngettext") and isinstance(first, ast.Constant) \
                and isinstance(first.value, str):
            found.add(first.value)
    return found


TEMPLATE_FUNCS = ("_", "gettext", "ngettext", "N_")


def template_messages(env, path: Path) -> set[str]:
    found: set[str] = set()
    for _line, _func, msg in env.extract_translations(path.read_text(encoding="utf-8"), TEMPLATE_FUNCS):
        if isinstance(msg, str):
            found.add(msg)
        elif isinstance(msg, tuple) and msg and isinstance(msg[0], str):
            found.add(msg[0])
    return found


PROVIDER_TEXT_KEYS = ("name", "description", "hint")


def provider_messages(directory: Path | None = None) -> set[str]:
    """Texte der Provider-Vorlagen (Name, Beschreibung, Hinweis, Feldbezeichnungen), die die
    Oberfläche übersetzt anzeigt. Standard: providers/ neben dem Paket (Quelltext-Checkout)."""
    import yaml

    directory = directory or Path(__file__).resolve().parents[2] / "providers"
    found: set[str] = set()
    for f in sorted(directory.glob("*.yaml")):
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        found |= {data[k] for k in PROVIDER_TEXT_KEYS if isinstance(data.get(k), str)}
        for field in data.get("ask") or []:
            found |= {field[k] for k in ("label", "help") if isinstance(field.get(k), str)}
    return found


def all_messages(env=None) -> set[str]:
    """Alle zu übersetzenden Texte: Python-Dateien, Seitenvorlagen und Provider-Vorlagen."""
    here = Path(__file__).parent
    if env is None:
        env = make_env(here / "templates")
    msgs: set[str] = set()
    for f in sorted(here.glob("*.py")):
        msgs |= python_messages(f)
    for f in sorted((here / "templates").glob("*.html")):
        msgs |= template_messages(env, f)
    msgs |= provider_messages()
    return msgs


def plural_messages(env=None) -> set[str]:
    """Texte, die mit ngettext verwendet werden (brauchen in der Übersetzung [Einzahl, Mehrzahl])."""
    here = Path(__file__).parent
    if env is None:
        env = make_env(here / "templates")
    out: set[str] = set()
    for f in sorted((here / "templates").glob("*.html")):
        for _line, func, msg in env.extract_translations(f.read_text(encoding="utf-8"), TEMPLATE_FUNCS):
            if func == "ngettext" and isinstance(msg, tuple) and msg and isinstance(msg[0], str):
                out.add(msg[0])
    import ast
    for f in sorted(here.glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            name = node.func.id if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) else (
                node.func.attr if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else "")
            if name == "ngettext" and node.args and isinstance(node.args[0], ast.Constant):
                out.add(node.args[0].value)
    return out


PLACEHOLDER = re.compile(r"%\((\w+)\)[sd]")


def check(lang: str) -> dict:
    """Vergleicht eine Sprachdatei mit den Texten im Code: was fehlt, was ist übrig, wo passen
    Platzhalter nicht."""
    cat = _load().get(lang, {})
    msgs = all_messages()
    plurals = plural_messages()
    have = {k for k in cat if k != "_meta"}
    filled = {k for k in have if (all(cat[k]) if isinstance(cat[k], list) else cat[k])}
    wrong = []
    for k in sorted(have & msgs):
        values = cat[k] if isinstance(cat[k], list) else [cat[k]]
        if k in plurals and not isinstance(cat[k], list):
            wrong.append(k)
            continue
        for v in values:
            if set(PLACEHOLDER.findall(str(v))) - set(PLACEHOLDER.findall(k)):
                wrong.append(k)
                break
    return {"missing": sorted(msgs - filled), "unused": sorted(have - msgs), "wrong": wrong, "total": len(msgs)}


def write_catalog(lang: str, name: str | None = None) -> Path:
    """Legt die Sprachdatei an bzw. ergänzt fehlende Texte (leer = noch nicht übersetzt)."""
    path = LOCALE_DIR / f"{lang}.yaml"
    data = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    meta_block = data.pop("_meta", None) or {"name": name or lang}
    plurals = plural_messages()
    for msg in sorted(all_messages()):
        data.setdefault(msg, ["", ""] if msg in plurals else "")
    out = {"_meta": meta_block}
    out.update(dict(sorted(data.items())))
    path.write_text(yaml.safe_dump(out, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    reload()
    return path


# ---------------------------------------------------------------- Jinja

def install_jinja(env) -> None:
    """Hängt _(), ngettext() und den Filter |datum an eine Jinja-Umgebung."""
    env.add_extension("jinja2.ext.i18n")
    env.install_gettext_callables(translate, lambda s, p, n: translate_plural(s, p, n), newstyle=True)
    env.globals["N_"] = N_
    env.globals["lang"] = current
    env.globals["languages"] = available
    env.filters["datum"] = fmt_date


def make_env(directory: Path):
    import jinja2

    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(directory)), autoescape=True)
    install_jinja(env)
    return env
