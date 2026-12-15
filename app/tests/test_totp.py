"""Zwei-Faktor-Anmeldung (TOTP) mit Notfall-Codes."""
import base64
import re

import pytest
from fastapi.testclient import TestClient

from homepbx import totp

from .test_web import client  # noqa: F401  (Fixture: eingeloggter Admin „admin“)

PW = "sehr-geheim-1"


def test_rfc6238_vector():
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert totp.code_at(secret, 59 // 30) == "287082"          # 94287082, letzte 6 Ziffern
    assert totp.code_at(secret, 1111111109 // 30) == "081804"  # 07081804


def test_verify_window_and_replay():
    s = totp.new_secret()
    now = 1_700_000_000
    step = totp.current_step(now)
    assert totp.verify(s, totp.code_at(s, step), now=now) == step
    assert totp.verify(s, totp.code_at(s, step - 1), now=now) == step - 1
    assert totp.verify(s, totp.code_at(s, step - 3), now=now) is None
    # schon benutzt: gleicher oder älterer Zeitschritt zählt nicht
    assert totp.verify(s, totp.code_at(s, step), last_step=step, now=now) is None
    assert totp.verify(s, "12345", now=now) is None and totp.verify(s, "", now=now) is None


def test_recovery_codes_single_use():
    codes, stored = totp.new_recovery_codes()
    assert len(codes) == 10 and totp.recovery_left(stored) == 10
    assert all(re.fullmatch(r"[A-Z2-9]{5}-[A-Z2-9]{5}", c) for c in codes)
    assert codes[0] not in stored
    rest = totp.use_recovery_code(stored, codes[0].lower().replace("-", " "))
    assert rest is not None and totp.recovery_left(rest) == 9
    assert totp.use_recovery_code(rest, codes[0]) is None
    assert totp.use_recovery_code(rest, "XXXXX-XXXXX") is None


def test_otpauth_uri_and_qr():
    s = totp.new_secret()
    uri = totp.otpauth_uri(s, "anna")
    assert uri.startswith("otpauth://totp/HomePBX%3Aanna?secret=" + s)
    assert totp.qr_svg(uri).startswith("<svg")


def _enable(c):
    page = c.get("/konto/zwei-faktor").text
    assert "<svg" in page
    secret = re.search(r"<code>([A-Z2-7 ]{20,})</code>", page).group(1).replace(" ", "")
    # falsches Passwort / falscher Code: nicht eingeschaltet
    step = totp.current_step()
    assert "Passwort stimmt nicht" in c.post("/konto/zwei-faktor",
                                             data={"code": totp.code_at(secret, step), "current": "falsch"}).text
    assert "Code stimmt nicht" in c.post("/konto/zwei-faktor", data={"code": "000000", "current": PW}).text \
        or totp.code_at(secret, step) == "000000"
    r = c.post("/konto/zwei-faktor", data={"code": totp.code_at(secret, totp.current_step()), "current": PW})
    codes = re.findall(r"<code>([A-Z2-9]{5}-[A-Z2-9]{5})</code>", r.text)
    assert len(codes) == 10
    return secret, codes


def _fresh(secret):
    """Code des nächsten Zeitschritts: noch nicht benutzt und im erlaubten Fenster (+1)."""
    return totp.code_at(secret, totp.current_step() + 1)


def _login(app, code=None):
    c = TestClient(app, follow_redirects=False)
    r = c.post("/login", data={"username": "admin", "password": PW, "next": "/telefone"})
    return c, r


def test_full_flow(client):  # noqa: F811
    secret, codes = _enable(client)
    assert "eingeschaltet" in client.get("/konto").text
    app = client.app
    # Passwort allein reicht nicht mehr
    c, r = _login(app)
    assert r.status_code == 200 and "Code eingeben" in r.text
    assert c.get("/telefone").status_code == 303
    # falscher Code
    assert "Code stimmt nicht" in c.post("/login/code", data={"code": "999999"}).text \
        or totp.code_at(secret, totp.current_step()) == "999999"
    # richtiger Code -> angemeldet, Ziel bleibt erhalten
    code = _fresh(secret)
    r = c.post("/login/code", data={"code": code})
    assert r.status_code == 303 and r.headers["location"] == "/telefone"
    assert c.get("/telefone").status_code == 200
    # gleicher Code ein zweites Mal: abgelehnt (Wiederholung)
    c2, _ = _login(app)
    assert "Code stimmt nicht" in c2.post("/login/code", data={"code": code}).text
    # Notfall-Code geht, aber nur einmal
    r = c2.post("/login/code", data={"code": codes[0]})
    assert r.status_code == 303
    c3, _ = _login(app)
    assert "Code stimmt nicht" in c3.post("/login/code", data={"code": codes[0]}).text
    assert "Noch 9 Notfall-Codes" in c2.get("/konto").text


def test_code_step_needs_password_first(client):  # noqa: F811
    _enable(client)
    c = TestClient(client.app, follow_redirects=False)
    r = c.post("/login/code", data={"code": "123456"})
    assert "noch einmal anmelden" in r.text
    assert c.get("/telefone").status_code == 303


def test_too_many_wrong_codes_restart_login(client):  # noqa: F811
    secret, _ = _enable(client)
    c, _ = _login(client.app)
    good = _fresh(secret)
    bad = "111111" if good != "111111" else "222222"
    for _ in range(4):
        assert "Code stimmt nicht" in c.post("/login/code", data={"code": bad}).text
    assert "noch einmal anmelden" in c.post("/login/code", data={"code": bad}).text
    # Sitzung für den Code ist verbraucht, auch ein richtiger Code hilft jetzt nicht mehr
    assert "noch einmal anmelden" in c.post("/login/code", data={"code": good}).text


def test_disable_needs_password_and_code(client):  # noqa: F811
    secret, codes = _enable(client)
    assert "Passwort stimmt nicht" in client.post("/konto/zwei-faktor/aus", data={"current": "x", "code": codes[1]}).text
    assert "Code stimmt nicht" in client.post("/konto/zwei-faktor/aus", data={"current": PW, "code": "ZZZZZ-ZZZZZ"}).text
    r = client.post("/konto/zwei-faktor/aus", data={"current": PW, "code": codes[1]}, follow_redirects=False)
    assert r.status_code == 303
    c, r = _login(client.app)
    assert r.status_code == 303  # wieder nur Passwort


def test_new_recovery_codes_replace_old(client):  # noqa: F811
    _, codes = _enable(client)
    r = client.post("/konto/zwei-faktor/notfallcodes", data={"current": PW})
    new = re.findall(r"<code>([A-Z2-9]{5}-[A-Z2-9]{5})</code>", r.text)
    assert len(new) == 10 and set(new).isdisjoint(codes)
    c, _ = _login(client.app)
    assert "Code stimmt nicht" in c.post("/login/code", data={"code": codes[0]}).text
    assert c.post("/login/code", data={"code": new[0]}, follow_redirects=False).status_code == 303


def test_secret_stored_encrypted(client):  # noqa: F811
    secret, _ = _enable(client)
    row = client.app.state.conn.execute("SELECT totp_secret, totp_recovery FROM app_user WHERE username='admin'").fetchone()
    assert secret not in row[0] and row[0].startswith("gAAAA")
    assert client.app.state.vault.decrypt(row[0]) == secret


def test_admin_and_cli_can_switch_off(client, monkeypatch):  # noqa: F811
    from homepbx import auth, cli
    conn = client.app.state.conn
    other = auth.create_user(conn, "anna", PW)
    conn.execute("UPDATE app_user SET totp_secret = ? WHERE id = ?", (client.app.state.vault.encrypt(totp.new_secret()), other))
    conn.commit()
    assert "Zwei-Faktor ausschalten" in client.get(f"/benutzer/{other}").text
    client.post(f"/benutzer/{other}/zwei-faktor-aus")
    assert conn.execute("SELECT totp_secret FROM app_user WHERE id = ?", (other,)).fetchone()[0] == ""
    # eigener Zugang: nur unter „Mein Zugang“
    _enable(client)
    me = conn.execute("SELECT id FROM app_user WHERE username='admin'").fetchone()[0]
    r = client.post(f"/benutzer/{me}/zwei-faktor-aus", follow_redirects=False)
    assert conn.execute("SELECT totp_secret FROM app_user WHERE id = ?", (me,)).fetchone()[0] != ""
    # Notschalter auf der Kommandozeile
    monkeypatch.setenv("HOMEPBX_DATA", str(client.cfg.data_dir))
    assert cli.main(["zwei-faktor-aus", "admin"]) == 0
    assert conn.execute("SELECT totp_secret FROM app_user WHERE id = ?", (me,)).fetchone()[0] == ""
    assert cli.main(["zwei-faktor-aus", "gibtsnicht"]) == 1


# ---------------------------------------------------------------- gleichzeitige Anfragen

def _sessions(app):
    return app.state.conn.execute(
        "SELECT COUNT(*) FROM session s JOIN app_user u ON u.id = s.user_id WHERE u.username = 'admin'").fetchone()[0]


def _race(clients, code, monkeypatch):
    """Alle Clients schicken gleichzeitig denselben Code. Prüfung künstlich verlangsamt, damit sich
    die Anfragen sicher überschneiden."""
    import threading
    import time as _t

    real_verify = totp.verify

    def slow_verify(*a, **kw):
        _t.sleep(0.05)
        return real_verify(*a, **kw)

    monkeypatch.setattr(totp, "verify", slow_verify)
    real_use = totp.use_recovery_code

    def slow_use(*a, **kw):
        _t.sleep(0.05)
        return real_use(*a, **kw)

    monkeypatch.setattr(totp, "use_recovery_code", slow_use)
    barrier = threading.Barrier(len(clients))
    results = []

    def go(c):
        barrier.wait()
        r = c.post("/login/code", data={"code": code})
        results.append(r.status_code)

    threads = [threading.Thread(target=go, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_same_pending_login_completes_once(client, monkeypatch):  # noqa: F811
    secret, _ = _enable(client)
    c, _ = _login(client.app)
    token = c.cookies.get("homepbx_2fa")
    clients = []
    for _ in range(6):
        x = TestClient(client.app, follow_redirects=False)
        x.cookies.set("homepbx_2fa", token, path="/login")
        clients.append(x)
    before = _sessions(client.app)
    results = _race(clients, _fresh(secret), monkeypatch)
    assert results.count(303) == 1
    assert _sessions(client.app) == before + 1


def test_same_totp_code_in_parallel_logins_only_once(client, monkeypatch):  # noqa: F811
    secret, _ = _enable(client)
    clients = [_login(client.app)[0] for _ in range(6)]
    before = _sessions(client.app)
    results = _race(clients, _fresh(secret), monkeypatch)
    assert results.count(303) == 1
    assert _sessions(client.app) == before + 1


def test_same_recovery_code_in_parallel_logins_only_once(client, monkeypatch):  # noqa: F811
    _, codes = _enable(client)
    clients = [_login(client.app)[0] for _ in range(6)]
    before = _sessions(client.app)
    results = _race(clients, codes[3], monkeypatch)
    assert results.count(303) == 1
    assert _sessions(client.app) == before + 1
    left = client.app.state.conn.execute("SELECT totp_recovery FROM app_user WHERE username='admin'").fetchone()[0]
    assert totp.recovery_left(left) == 9


def test_code_rejected_after_2fa_reset_meanwhile(client):  # noqa: F811
    secret, codes = _enable(client)
    c, _ = _login(client.app)
    # Während der Code-Abfrage werden neue Notfall-Codes erzeugt: alte gelten nicht mehr
    client.post("/konto/zwei-faktor/notfallcodes", data={"current": PW})
    assert "Code stimmt nicht" in c.post("/login/code", data={"code": codes[0]}).text


# ---------------------------------------------------------------- Passwort-Reset während der Code-Abfrage

NEW_PW = "ganz-neu-geheim-2"


def _reset_own(client, me):
    client.post("/konto", data={"current": PW, "password": NEW_PW, "password2": NEW_PW})


def _reset_admin_page(client, me):
    client.post(f"/benutzer/{me}/passwort", data={"password": NEW_PW, "password2": NEW_PW})


def _reset_cli(client, me, monkeypatch=None):
    import getpass

    from homepbx import cli
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOMEPBX_DATA", str(client.cfg.data_dir))
        mp.setattr(getpass, "getpass", lambda prompt="": NEW_PW)
        assert cli.main(["passwort", "admin"]) == 0


@pytest.mark.parametrize("reset", [_reset_own, _reset_admin_page, _reset_cli], ids=["konto", "benutzer", "cli"])
def test_password_reset_ends_pending_2fa_login(client, reset):  # noqa: F811
    conn = client.app.state.conn
    secret, codes = _enable(client)
    me = conn.execute("SELECT id FROM app_user WHERE username='admin'").fetchone()[0]
    old_hash = conn.execute("SELECT password_hash FROM app_user WHERE id = ?", (me,)).fetchone()[0]
    c, r = _login(client.app)          # mit dem alten Passwort, wartet auf den Code
    assert "homepbx_2fa" in c.cookies
    reset(client, me)
    assert conn.execute("SELECT password_hash FROM app_user WHERE id = ?", (me,)).fetchone()[0] != old_hash
    before = _sessions(client.app)
    r = c.post("/login/code", data={"code": _fresh(secret)})
    assert r.status_code == 200 and "Passwort wurde inzwischen geändert" in r.text
    assert _sessions(client.app) == before
    # Code und Notfall-Code wurden dabei nicht verbraucht
    row = conn.execute("SELECT totp_last_step, totp_recovery FROM app_user WHERE id = ?", (me,)).fetchone()
    assert row[0] < totp.current_step() + 1 and totp.recovery_left(row[1]) == 10
    # Anmeldung mit dem neuen Passwort klappt weiter
    c2 = TestClient(client.app, follow_redirects=False)
    c2.post("/login", data={"username": "admin", "password": NEW_PW, "next": "/"})
    assert c2.post("/login/code", data={"code": codes[0]}).status_code == 303


def test_reset_racing_with_code_check_leaves_no_session(client, monkeypatch):  # noqa: F811
    """Der Reset kommt, während der Code gerade geprüft wird: keine Sitzung mit dem alten Passwort."""
    import threading

    conn = client.app.state.conn
    secret, _ = _enable(client)
    me = conn.execute("SELECT id FROM app_user WHERE username='admin'").fetchone()[0]
    c, _ = _login(client.app)
    real_verify = totp.verify
    in_check, go_on = threading.Event(), threading.Event()

    def verify_and_wait(*a, **kw):
        res = real_verify(*a, **kw)
        in_check.set()
        go_on.wait(5)
        return res

    monkeypatch.setattr(totp, "verify", verify_and_wait)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", c.post("/login/code", data={"code": _fresh(secret)})))
    t.start()
    assert in_check.wait(5)
    monkeypatch.setattr(totp, "verify", real_verify)
    _reset_admin_page(client, me)       # Passwort ändern und Sitzungen beenden
    go_on.set()
    t.join()
    assert out["r"].status_code != 303
    assert _sessions(client.app) == 0 or all(
        r[0] != me for r in conn.execute("SELECT user_id FROM session").fetchall())


def test_password_login_after_reset_with_old_hash_gets_no_session(client):  # noqa: F811
    from homepbx import auth
    conn = client.app.state.conn
    me = conn.execute("SELECT id, password_hash FROM app_user WHERE username='admin'").fetchone()
    assert auth.create_session(conn, me[0], "veralteter-hash") is None
    assert auth.create_session(conn, me[0], me[1]) is not None
