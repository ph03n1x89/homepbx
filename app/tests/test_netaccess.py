"""Zugriff nur aus erlaubten Netzen, optional nur per HTTPS."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from homepbx import netaccess
from homepbx.config import from_env


def _app(nets=netaccess.DEFAULT_NETS, https=False, url=""):
    app = FastAPI()

    @app.get("/x")
    def x():
        return {"ok": True}

    @app.post("/x")
    def xp():
        return {"ok": True}

    netaccess.install(app, nets, https, url)
    return app


def _client(app, ip, base="http://testserver"):
    return TestClient(app, client=(ip, 5000), base_url=base, follow_redirects=False)


@pytest.mark.parametrize("ip", ["192.168.1.20", "192.168.30.100", "172.20.1.1", "127.0.0.1", "::1", "fd00::5",
                                "::ffff:192.168.20.85"])
def test_home_networks_allowed(ip):
    r = _client(_app(), ip).get("/x")
    assert r.status_code == 200


@pytest.mark.parametrize("ip", ["203.0.113.7", "8.8.8.8", "2001:db8::1", "testclient", ""])
def test_foreign_or_unknown_rejected(ip):
    r = _client(_app(), ip).get("/x")
    assert r.status_code == 403
    assert "Heimnetz" in r.text


def test_custom_networks():
    app = _app(nets="192.168.30.100/32, 127.0.0.1")
    assert _client(app, "192.168.30.100").get("/x").status_code == 200
    assert _client(app, "192.168.20.85").get("/x").status_code == 403


@pytest.mark.parametrize("bad", ["", "10.0.0.0/33", "irgendwas"])
def test_invalid_networks_refuse_to_start(bad):
    with pytest.raises(netaccess.AccessConfigError):
        _app(nets=bad)


def test_csp_and_no_hsts_without_https_mode():
    r = _client(_app(), "192.168.20.85").get("/x")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "strict-transport-security" not in r.headers


def test_https_mode_redirects_plain_http():
    app = _app(https=True, url="https://pbx.example.org/")
    r = _client(app, "192.168.20.85").get("/x?a=1")
    assert r.status_code == 308
    assert r.headers["location"] == "https://pbx.example.org/x?a=1"
    r = _client(app, "192.168.20.85").post("/x")
    assert r.status_code == 403


def test_https_mode_serves_https_with_hsts():
    app = _app(https=True, url="https://pbx.example.org")
    r = _client(app, "192.168.20.85", base="https://pbx.example.org").get("/x")
    assert r.status_code == 200
    assert r.headers["strict-transport-security"].startswith("max-age=")


def test_https_mode_still_allows_local_emergency_access():
    app = _app(https=True, url="https://pbx.example.org")
    assert _client(app, "127.0.0.1").get("/x").status_code == 200


@pytest.mark.parametrize("url", ["", "http://pbx.example.org", "https://pbx.example.org/pfad", "https://"])
def test_https_mode_needs_valid_public_url(url):
    with pytest.raises(netaccess.AccessConfigError):
        _app(https=True, url=url)


def test_from_env_defaults(monkeypatch):
    for k in ("HOMEPBX_ALLOWED_NETS", "HOMEPBX_REQUIRE_HTTPS", "HOMEPBX_PUBLIC_URL"):
        monkeypatch.delenv(k, raising=False)
    cfg = from_env()
    assert cfg.allowed_nets == netaccess.DEFAULT_NETS and not cfg.require_https
    monkeypatch.setenv("HOMEPBX_REQUIRE_HTTPS", "1")
    monkeypatch.setenv("HOMEPBX_PUBLIC_URL", "https://pbx.example.org")
    assert from_env().require_https


def test_login_cookie_secure_behind_https(tmp_path):
    from homepbx.config import Config
    from homepbx.web import create_app
    from .conftest import PROVIDERS
    cfg = Config(data_dir=tmp_path / "d", asterisk_dir=tmp_path / "a", providers_dir=PROVIDERS,
                 cdr_file=tmp_path / "c.csv", ami_host="127.0.0.1", ami_port=1, ami_user="x",
                 ami_secret_file=tmp_path / "n", allowed_nets=netaccess.DEFAULT_NETS,
                 require_https=True, public_url="https://pbx.example.org")
    app = create_app(cfg)
    c = _client(app, "192.168.20.85", base="https://pbx.example.org")
    key = cfg.setup_key_file.read_text().strip()
    r = c.post("/einrichten", data={"username": "admin", "password": "sehr-geheim-1", "password2": "sehr-geheim-1",
                                    "setup_key": key})
    assert r.status_code == 303
    assert "secure" in r.headers["set-cookie"].lower()
    assert _client(app, "8.8.8.8", base="https://pbx.example.org").get("/login").status_code == 403


# ---------------------------------------------------------------- Schalter in der Oberfläche

@pytest.fixture
def ui(tmp_path):
    from homepbx.config import Config
    from homepbx.web import create_app
    from .conftest import PROVIDERS
    cfg = Config(data_dir=tmp_path / "d", asterisk_dir=tmp_path / "a", providers_dir=PROVIDERS,
                 cdr_file=tmp_path / "c.csv", ami_host="127.0.0.1", ami_port=1, ami_user="x",
                 ami_secret_file=tmp_path / "n", allowed_nets=netaccess.DEFAULT_NETS)
    app = create_app(cfg)
    https = _client(app, "192.168.20.85", base="https://pbx.example.org")
    key = cfg.setup_key_file.read_text().strip()
    r = https.post("/einrichten", data={"username": "admin", "password": "sehr-geheim-1", "password2": "sehr-geheim-1",
                                        "setup_key": key})
    assert r.status_code == 303
    plain = _client(app, "192.168.20.85")
    plain.cookies.set("homepbx_session", https.cookies.get("homepbx_session"))
    return app, https, plain


def test_ui_enable_only_from_matching_https(ui):
    app, https, plain = ui
    # über http: Einschalten wird abgelehnt (Aussperr-Schutz)
    r = plain.post("/einstellungen/zugriff", data={"web_public_url": "https://pbx.example.org", "web_https_only": "on"})
    assert "Nicht+eingeschaltet" in r.headers["location"] or "Nicht%20eingeschaltet" in r.headers["location"]
    assert plain.get("/einstellungen").status_code == 200
    # über https, aber andere Adresse eingetragen: abgelehnt
    r = https.post("/einstellungen/zugriff", data={"web_public_url": "https://anders.example.org", "web_https_only": "on"})
    assert "eingeschaltet" in r.headers["location"] and "Gespeichert" not in r.headers["location"]
    # ohne Adresse: abgelehnt
    r = https.post("/einstellungen/zugriff", data={"web_public_url": "", "web_https_only": "on"})
    assert "Nicht%20gespeichert" in r.headers["location"]
    # passende Adresse über https: eingeschaltet
    r = https.post("/einstellungen/zugriff", data={"web_public_url": "https://pbx.example.org/", "web_https_only": "on"})
    assert "Gespeichert" in r.headers["location"]
    r = plain.get("/einstellungen")
    assert r.status_code == 308 and r.headers["location"] == "https://pbx.example.org/einstellungen"
    assert "strict-transport-security" in https.get("/einstellungen").headers
    assert "Nur noch per HTTPS" in https.get("/einstellungen").text
    # Notzugang vom Rechner selbst bleibt
    local = _client(app, "127.0.0.1")
    local.cookies.set("homepbx_session", https.cookies.get("homepbx_session"))
    assert local.get("/einstellungen").status_code == 200
    # Ausschalten geht immer
    r = https.post("/einstellungen/zugriff", data={"web_public_url": "https://pbx.example.org"})
    assert "Gespeichert" in r.headers["location"]
    assert plain.get("/einstellungen").status_code == 200


def test_ui_locked_when_set_in_env(tmp_path):
    from homepbx.config import Config
    from homepbx.web import create_app
    from .conftest import PROVIDERS
    cfg = Config(data_dir=tmp_path / "d", asterisk_dir=tmp_path / "a", providers_dir=PROVIDERS,
                 cdr_file=tmp_path / "c.csv", ami_host="127.0.0.1", ami_port=1, ami_user="x",
                 ami_secret_file=tmp_path / "n", allowed_nets=netaccess.DEFAULT_NETS,
                 require_https=True, public_url="https://pbx.example.org")
    app = create_app(cfg)
    c = _client(app, "192.168.20.85", base="https://pbx.example.org")
    key = cfg.setup_key_file.read_text().strip()
    c.post("/einrichten", data={"username": "admin", "password": "sehr-geheim-1", "password2": "sehr-geheim-1",
                                "setup_key": key})
    assert "fest in" in c.get("/einstellungen").text
    r = c.post("/einstellungen/zugriff", data={"web_public_url": "https://pbx.example.org"})
    from urllib.parse import unquote
    assert "fest" in unquote(r.headers["location"])


def test_cli_emergency_switch_off(ui, monkeypatch):
    from homepbx import cli
    app, https, plain = ui
    https.post("/einstellungen/zugriff", data={"web_public_url": "https://pbx.example.org", "web_https_only": "on"})
    assert plain.get("/einstellungen").status_code == 308
    cfg = app.state.cfg
    monkeypatch.setenv("HOMEPBX_DATA", str(cfg.data_dir))
    assert cli.main(["set", "web_https_only", "0"]) == 0
    assert plain.get("/einstellungen").status_code == 200
    assert cli.main(["set", "web_public_url", "http://x"]) == 2


# ---------------------------------------------------------------- Proxy-Header nur vom eingetragenen Proxy

def _proxied(tmp_path, trusted="192.168.30.100", https_only=False, proxy_only=False):
    from homepbx.config import Config
    from homepbx.web import build_asgi
    from .conftest import PROVIDERS
    cfg = Config(data_dir=tmp_path / "d", asterisk_dir=tmp_path / "a", providers_dir=PROVIDERS,
                 cdr_file=tmp_path / "c.csv", ami_host="127.0.0.1", ami_port=1, ami_user="x",
                 ami_secret_file=tmp_path / "n", allowed_nets="192.168.20.0/24,192.168.30.100/32,127.0.0.1",
                 require_https=https_only, public_url="https://pbx.example.org" if https_only else "",
                 trusted_proxies=trusted, backend_proxy_only=proxy_only)
    return build_asgi(cfg)


def test_forwarded_headers_ignored_from_other_hosts(tmp_path):
    app = _proxied(tmp_path, https_only=True)
    # Gerät im Admin-Netz gibt sich als localhost bzw. HTTPS aus: wird ignoriert
    c = _client(app, "192.168.20.85")
    r = c.get("/login", headers={"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "https"})
    assert r.status_code == 308 and r.headers["location"].startswith("https://pbx.example.org/")
    # Gerät außerhalb der erlaubten Netze kann sich nicht hineinmogeln
    c = _client(app, "192.168.40.7")
    assert c.get("/login", headers={"X-Forwarded-For": "192.168.20.85"}).status_code == 403


def test_forwarded_headers_from_trusted_proxy(tmp_path):
    app = _proxied(tmp_path, https_only=True)
    proxy = _client(app, "192.168.30.100", base="http://pbx.example.org")
    hdr = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.168.20.85", "Host": "pbx.example.org"}
    r = proxy.get("/login", headers=hdr)
    assert r.status_code in (200, 303) and "strict-transport-security" in r.headers
    # über den Proxy, aber Browser aus fremdem Netz: gesperrt
    hdr["X-Forwarded-For"] = "8.8.8.8"
    assert proxy.get("/login", headers=hdr).status_code == 403


@pytest.mark.parametrize("bad", ["*", "192.168.30.100,*", "proxy.example.org"])
def test_trusted_proxies_must_be_explicit(bad):
    with pytest.raises(netaccess.AccessConfigError):
        netaccess.parse_trusted_proxies(bad)


def test_trusted_proxies_parse():
    assert netaccess.parse_trusted_proxies("") == ["127.0.0.1"]
    assert netaccess.parse_trusted_proxies("127.0.0.1, 192.168.30.100") == ["127.0.0.1", "192.168.30.100"]
    assert netaccess.parse_trusted_proxies("192.168.30.0/28") == ["192.168.30.0/28"]


# ---------------------------------------------------------------- Backend-Port nur für den Proxy

def test_backend_only_for_proxy(tmp_path):
    app = _proxied(tmp_path, https_only=True, proxy_only=True)
    hdr = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.168.20.85", "Host": "pbx.example.org"}
    # über den Proxy aus dem Admin-Netz: geht
    r = _client(app, "192.168.30.100", base="http://pbx.example.org").get("/login", headers=hdr)
    assert r.status_code in (200, 303)
    # über den Proxy, Browser aus fremdem Netz: weiter gesperrt (HOMEPBX_ALLOWED_NETS)
    hdr2 = dict(hdr, **{"X-Forwarded-For": "8.8.8.8"})
    assert _client(app, "192.168.30.100").get("/login", headers=hdr2).status_code == 403
    # direkt aus dem Admin-Netz, auch mit gefälschten Headern: abgewiesen, keine Umleitung
    for h in ({}, {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "https"}):
        r = _client(app, "192.168.20.85").get("/login", headers=h)
        assert r.status_code == 403 and "nur über den Proxy" in r.text
    # Telefonbuch-Abruf direkt: ebenfalls nur über den Proxy
    assert _client(app, "192.168.20.85").get("/telefonbuch/abruf/x/yealink.xml").status_code == 403
    # Container selbst (Notzugang): geht
    assert _client(app, "127.0.0.1").get("/login").status_code in (200, 303)


def test_backend_guard_off_by_default(tmp_path):
    app = _proxied(tmp_path, https_only=True)
    assert _client(app, "192.168.20.85").get("/login").status_code == 308


def test_backend_guard_addresses():
    g = netaccess.BackendGuard(None, ["192.168.30.100", "192.168.31.0/28"])
    assert g.allowed("192.168.30.100") and g.allowed("192.168.31.5") and g.allowed("127.0.0.1") and g.allowed("::1")
    assert g.allowed("::ffff:192.168.30.100") and g.allowed("::ffff:127.0.0.1")
    assert not g.allowed("192.168.30.101") and not g.allowed("192.168.20.85") and not g.allowed(None)
    assert not g.allowed("kein-ip")
