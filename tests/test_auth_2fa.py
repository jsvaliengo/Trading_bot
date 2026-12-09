"""2FA TOTP do dashboard: migração, ativação, login em 2 passos, admin obrigatório e ações sensíveis com código."""
from __future__ import annotations

import sqlite3

import pyotp
from werkzeug.security import generate_password_hash

from tests.test_dashboard import _basic_auth, _csrf, _dashboard_config, _login, _make_bot, _post  # noqa: F401  (fixture autouse)


def _app():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    return app


def _enable(client):
    """Ativa o 2FA do usuário logado pelo fluxo real; devolve (segredo, códigos de recuperação)."""
    client.get("/")
    setup = _post(client, "/api/2fa/setup", {}).get_json()
    assert setup["ok"] and setup["uri"].startswith("otpauth://totp/Orbe:") and setup["qr_svg"].startswith("<svg")
    r = _post(client, "/api/2fa/enable", {"code": pyotp.TOTP(setup["secret"]).now()})
    assert r.status_code == 200 and len(r.get_json()["recovery"]) == 10
    return setup["secret"], r.get_json()["recovery"]


def _login_2fa(client, code, user="admin", pw="secret"):
    r = _login(client, user=user, pw=pw)
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")   # senha ok → passo 2
    client.get("/login")   # passo 2 renderiza (e emite o CSRF da sessão pendente)
    return client.post("/login/2fa", data={"code": code, "csrf": _csrf(client)})


def test_migration_adds_totp_columns_and_store_roundtrip(tmp_path):
    from trading_bot.web.platform import PlatformStore
    db = tmp_path / "p.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,"
                      " display_name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);")
    con.execute("INSERT INTO users VALUES (1, 'admin', ?, 'admin', '2026-01-01')", (generate_password_hash("secret"),))
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")
    assert store.user(1)["totp_enabled"] == 0 and store.totp_secret(1) == ""
    store.enable_totp(1, "JBSWY3DPEHPK3PXP", ["aaaaa-11111", "bbbbb-22222"])
    assert store.totp_secret(1) == "JBSWY3DPEHPK3PXP" and store.user(1)["totp_enabled"] == 1
    raw = sqlite3.connect(db).execute("SELECT totp_secret_enc, totp_recovery_enc FROM users WHERE id = 1").fetchone()
    assert "JBSWY3DPEHPK3PXP" not in raw[0] and "aaaaa" not in raw[1]   # cifrado, hashes
    assert store.consume_recovery(1, "AAAAA-11111") and not store.consume_recovery(1, "aaaaa-11111")   # consome uma vez
    assert not store.consume_recovery(1, "zzzzz-00000")
    login = store.verify_login("admin", "secret")
    assert login["totp_enabled"] == 1 and "totp_secret_enc" not in login and "totp_recovery_enc" not in login
    store.disable_totp(1)
    assert store.totp_secret(1) == "" and PlatformStore(str(db), secret="s").user(1)["totp_enabled"] == 0


def test_setup_enable_rejects_wrong_code_and_never_leaks_secret():
    app = _app()
    client = app.test_client()
    _login(client)
    client.get("/")
    assert client.post("/api/2fa/setup", json={}).status_code == 400   # CSRF
    setup = _post(client, "/api/2fa/setup", {}).get_json()
    assert _post(client, "/api/2fa/enable", {"code": "000000"}).status_code == 401
    assert app.config["PLATFORM"].user(1)["totp_enabled"] == 0   # nada gravado antes do código certo
    _post(client, "/api/2fa/enable", {"code": pyotp.TOTP(setup["secret"]).now()})
    me = client.get("/api/me").get_json()
    assert me["user"]["totp_enabled"] == 1 and setup["secret"] not in client.get("/api/me").data.decode()
    assert _post(client, "/api/2fa/setup", {}).status_code == 409   # já ativo


def test_login_two_steps_pending_session_is_not_logged_in_and_rate_limit():
    app = _app()
    client = app.test_client()
    _login(client)
    secret, recovery = _enable(client)
    client.get("/")
    client.post("/logout", data={"csrf": _csrf(client)})
    r = _login(client)
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert client.get("/api/live").status_code == 401        # pendente não é sessão
    assert client.get("/").status_code == 302
    assert "autenticador" in client.get("/login").data.decode()   # passo 2 na mesma tela
    assert client.post("/login/2fa", data={"code": "000000", "csrf": _csrf(client)}).status_code == 401
    r = client.post("/login/2fa", data={"code": pyotp.TOTP(secret).now(), "csrf": _csrf(client)})
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    assert client.get("/api/live").status_code == 200
    # código de recuperação entra uma vez
    client.get("/")
    client.post("/logout", data={"csrf": _csrf(client)})
    assert _login_2fa(client, recovery[0]).status_code == 302
    client.get("/")
    client.post("/logout", data={"csrf": _csrf(client)})
    assert _login_2fa(client, recovery[0]).status_code == 401
    # rate limit: 5 erros em 5 min bloqueiam até o código certo
    for _ in range(4):
        assert client.post("/login/2fa", data={"code": "111111", "csrf": _csrf(client)}).status_code == 401
    assert client.post("/login/2fa", data={"code": pyotp.TOTP(secret).now(), "csrf": _csrf(client)}).status_code == 429


def test_admin_without_2fa_is_locked_to_setup_and_logout(monkeypatch):
    from trading_bot.core.config import config as global_config
    monkeypatch.setattr(global_config, "DASHBOARD_2FA_REQUIRE_ADMIN", True, raising=False)
    app = _app()
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    assert 'id="twofa-gate"' in html and 'data-2fa="0"' in html and "2FA inativo" in html
    assert client.get("/api/me").status_code == 200
    assert client.get("/api/live").status_code == 403
    assert client.get("/api/users").status_code == 403
    assert client.post("/api/control/pause", json={}).status_code == 403
    assert _post(client, "/api/me/password", {"current": "secret", "new": "outra-senha", "again": "outra-senha"}).status_code == 403
    assert client.get("/api/live", headers=_basic_auth("admin", "secret")).status_code == 403   # Basic Auth também
    _enable(client)
    html = client.get("/").data.decode()
    assert 'id="twofa-gate"' not in html and 'data-2fa="1"' in html
    assert client.get("/api/live").status_code == 200 and client.get("/api/users").status_code == 200
    # usuário comum: 2FA opcional, sem aviso
    app.config["PLATFORM"].create_user("maria", "senha-forte")
    maria = app.test_client()
    assert _login(maria, user="maria", pw="senha-forte").status_code == 302
    assert 'id="twofa-gate"' not in maria.get("/").data.decode() and maria.get("/api/me").status_code == 200


def test_sensitive_routes_require_code_only_when_2fa_active():
    app = _app()
    store = app.config["PLATFORM"]
    store.create_user("maria", "senha-forte")
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    acc = store.create_account(store.user_by_name("maria")["id"], "bitget", "m")
    assert _post(maria, f"/api/accounts/{acc}/keys", {"api_key": "k", "api_secret": "s", "passphrase": "p"}).status_code == 200
    assert _post(maria, "/api/me/password", {"current": "senha-forte", "new": "outra-senha", "again": "outra-senha"}).status_code == 200
    secret, recovery = _enable(maria)
    r = _post(maria, "/api/me/password", {"current": "outra-senha", "new": "senha-forte", "again": "senha-forte"})
    assert r.status_code == 403 and r.get_json()["need_2fa"] is True
    hdr = lambda code: {"X-CSRF-Token": _csrf(maria), "X-2FA-Code": code}  # noqa: E731
    assert maria.post(f"/api/accounts/{acc}/keys", json={"api_key": "k", "api_secret": "s", "passphrase": "p"}, headers=hdr("000000")).status_code == 403
    assert maria.post(f"/api/accounts/{acc}/keys", json={"api_key": "k", "api_secret": "s", "passphrase": "p"},
                      headers=hdr(pyotp.TOTP(secret).now())).status_code == 200
    assert maria.post("/api/me/password", json={"current": "outra-senha", "new": "senha-forte", "again": "senha-forte"},
                      headers=hdr(recovery[0])).status_code == 200   # código de recuperação também vale
    assert maria.post("/api/me/password", json={"current": "senha-forte", "new": "x" * 8, "again": "x" * 8},
                      headers=hdr(recovery[0])).status_code == 403   # e é consumido
    # controles (conta sem bot → 409 depois do código; sem código → 403)
    assert maria.post("/api/control/pause", json={}, headers=hdr("")).status_code == 403
    assert maria.post("/api/control/pause", json={}, headers=hdr(pyotp.TOTP(secret).now())).status_code == 409
    # desativar exige senha + código
    assert maria.post("/api/2fa/disable", json={"password": "senha-forte"}, headers=hdr("")).status_code == 403
    assert maria.post("/api/2fa/disable", json={"password": "errada"}, headers=hdr(pyotp.TOTP(secret).now())).status_code == 403
    assert maria.post("/api/2fa/disable", json={"password": "senha-forte"}, headers=hdr(pyotp.TOTP(secret).now())).status_code == 200
    assert maria.get("/api/me").get_json()["user"]["totp_enabled"] == 0
    assert _post(maria, "/api/me/password", {"current": "senha-forte", "new": "outra-senha", "again": "outra-senha"}).status_code == 200


def test_admin_control_routes_demand_code_when_2fa_active():
    app = _app()
    client = app.test_client()
    _login(client)
    secret, _ = _enable(client)
    bot = app.config["BOT"]
    assert client.post("/api/control/pause", json={}).status_code == 403 and bot.paused is False
    assert client.post("/api/control/pause", json={}, headers={"X-2FA-Code": pyotp.TOTP(secret).now()}).status_code == 200
    assert bot.paused is True
    assert client.post("/api/positions/ADAUSDT/close", json={"confirm": "ADAUSDT"}).status_code == 403
    assert client.post("/api/positions/ADAUSDT/close", json={"confirm": "ADAUSDT"},
                       headers={"X-2FA-Code": pyotp.TOTP(secret).now()}).status_code == 200
    assert client.post("/api/control/close_all", json={}, headers={"X-2FA-Code": "abc"}).status_code == 403
    bot._close_all_positions_daily_target.assert_not_called()


def test_secret_never_logged(caplog):
    import logging
    app = _app()
    client = app.test_client()
    _login(client)
    with caplog.at_level(logging.DEBUG):
        secret, recovery = _enable(client)
    text = caplog.text
    assert "2FA ativado" in text and secret not in text and all(c not in text for c in recovery)


def test_defensive_route_demands_code_when_2fa_active():
    app = _app()
    client = app.test_client()
    _login(client)
    secret, _ = _enable(client)
    bot = app.config["BOT"]
    bot.breaker = None
    r = client.post("/api/control/defensive", json={"on": True})
    assert r.status_code == 403 and r.get_json()["need_2fa"] is True and not hasattr(bot, "defensive")
    assert client.post("/api/control/defensive", json={"on": True}, headers={"X-2FA-Code": pyotp.TOTP(secret).now()}).status_code == 200
    assert bot.defensive is True
