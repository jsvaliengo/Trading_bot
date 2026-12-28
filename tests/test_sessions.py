"""Ciclo das sessões do painel (registro no servidor) e limite de tentativas nas rotas da API."""
from __future__ import annotations

import base64

import pyotp
import pytest

from tests.test_auth_2fa import _enable, _login_2fa
from tests.test_dashboard import _csrf, _dashboard_config, _login, _make_bot, _post  # noqa: F401  (fixture autouse)


@pytest.fixture
def panel():
    from trading_bot.web.app import create_app
    app, socketio = create_app(_make_bot())
    app.config["PLATFORM"].create_user("maria", "senha-forte")
    return app, socketio


def _client(app, user="admin", pw="secret"):
    client = app.test_client()
    assert _login(client, user=user, pw=pw).status_code == 302
    return client


def _copy(app, client):
    """Outro navegador com o mesmo cookie de sessão."""
    other = app.test_client()
    other.set_cookie("session", client.get_cookie("session").value)
    return other


def _logout(client):
    client.get("/")
    return client.post("/logout", data={"csrf": _csrf(client)})


def _code(client, path, body, code):
    return client.post(path, json=body, headers={"X-CSRF-Token": _csrf(client), "X-2FA-Code": code})


# ---------- API ----------


def test_api_accepts_only_session(panel):
    app, _ = panel
    for user, pw in (("admin", "secret"), ("maria", "senha-forte"), ("admin", "errada")):
        header = {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}
        r = app.test_client().get("/api/me", headers=header)
        assert r.status_code == 401 and "WWW-Authenticate" not in r.headers
    assert _client(app).get("/api/me").status_code == 200


def test_action_code_has_attempt_limit_shared_with_login(panel):
    app, _ = panel
    client = _client(app)
    secret, _ = _enable(client)
    for _ in range(7):   # sem código não é tentativa: o painel pode abrir o modal quantas vezes quiser
        assert client.post("/api/control/pause", json={}).status_code == 403
    for _ in range(5):
        assert _code(client, "/api/control/pause", {}, "000000").status_code == 403
    r = _code(client, "/api/control/pause", {}, pyotp.TOTP(secret).now())
    assert r.status_code == 429 and "Muitas tentativas" in r.get_json()["error"]
    assert app.config["BOT"].paused is False
    assert _login_2fa(app.test_client(), pyotp.TOTP(secret).now()).status_code == 429   # mesmo contador do passo 2


def test_correct_action_code_resets_the_counter(panel):
    app, _ = panel
    client = _client(app)
    secret, _ = _enable(client)
    for _ in range(2):
        for _ in range(4):
            assert _code(client, "/api/control/pause", {}, "000000").status_code == 403
        assert _code(client, "/api/control/pause", {}, pyotp.TOTP(secret).now()).status_code == 200


def test_current_password_confirmation_has_attempt_limit(panel):
    app, _ = panel
    client = _client(app, "maria", "senha-forte")
    body = {"current": "errada", "new": "outra-senha", "again": "outra-senha"}
    for _ in range(5):
        assert _post(client, "/api/me/password", body).status_code == 403
    assert _post(client, "/api/me/password", {**body, "current": "senha-forte"}).status_code == 429
    assert app.config["PLATFORM"].verify_login("maria", "senha-forte")
    # o contador é da confirmação: quem erra ali não fecha o login do usuário em outro endereço
    assert _login(app.test_client(), user="maria", pw="senha-forte", environ_base={"REMOTE_ADDR": "10.0.0.9"}).status_code == 302


def test_disable_2fa_password_has_attempt_limit(panel):
    app, _ = panel
    client = _client(app)
    secret, _ = _enable(client)
    for _ in range(5):
        assert _code(client, "/api/2fa/disable", {"password": "errada"}, pyotp.TOTP(secret).now()).status_code == 403
    assert _code(client, "/api/2fa/disable", {"password": "secret"}, pyotp.TOTP(secret).now()).status_code == 429


def test_user_management_requires_code_when_2fa_active(panel):
    app, _ = panel
    store = app.config["PLATFORM"]
    uid = store.user_by_name("maria")["id"]
    client = _client(app)
    secret, _ = _enable(client)
    actions = [("/api/users", {"username": "joao", "role": "admin"}, 201), (f"/api/users/{uid}/role", {"role": "admin"}, 200),
               (f"/api/users/{uid}/password", {"password": "outra-senha"}, 200)]
    for path, body, _ in actions:
        r = _post(client, path, body)
        assert r.status_code == 403 and r.get_json()["need_2fa"] is True
    assert store.user_by_name("joao") is None and store.user(uid)["role"] == "user" and store.verify_login("maria", "senha-forte")
    for path, body, ok in actions:
        assert _code(client, path, body, pyotp.TOTP(secret).now()).status_code == ok


def test_enable_2fa_refuses_when_already_active(panel):
    app, _ = panel
    first, second = _client(app), _client(app)
    pending = _post(second, "/api/2fa/setup", {}).get_json()["secret"]
    secret, _ = _enable(first)
    assert _post(second, "/api/2fa/enable", {"code": pyotp.TOTP(pending).now()}).status_code == 409
    assert app.config["PLATFORM"].totp_secret(1) == secret


def test_admin_without_2fa_can_log_in_and_set_it_up(panel, monkeypatch):
    app, _ = panel
    app.config["TWOFA_REQUIRE_ADMIN"] = True
    client = _client(app)
    assert client.get("/").status_code == 200 and client.get("/api/users").status_code == 403
    _enable(client)
    assert client.get("/api/users").status_code == 200


# ---------- sessões ----------


def test_changing_own_password_ends_other_sessions_and_keeps_this_one(panel):
    app, _ = panel
    mine, other, admin = _client(app, "maria", "senha-forte"), _client(app, "maria", "senha-forte"), _client(app)
    mine.get("/")
    copy = _copy(app, mine)
    assert _post(mine, "/api/me/password", {"current": "senha-forte", "new": "outra-senha", "again": "outra-senha"}).status_code == 200
    assert mine.get("/api/me").status_code == 200 and mine.get("/").status_code == 200
    assert other.get("/api/me").status_code == 401 and other.get("/").status_code == 302
    assert copy.get("/api/me").status_code == 401
    assert admin.get("/api/me").status_code == 200   # sessão de outro usuário não é afetada


def test_password_reset_by_admin_ends_user_sessions(panel):
    app, _ = panel
    store = app.config["PLATFORM"]
    admin, maria = _client(app), _client(app, "maria", "senha-forte")
    assert _post(admin, f"/api/users/{store.user_by_name('maria')['id']}/password", {"password": "outra-senha"}).status_code == 200
    assert maria.get("/api/me").status_code == 401 and admin.get("/api/me").status_code == 200
    second = _client(app)
    assert _post(admin, "/api/users/1/password", {"password": "outra-senha"}).status_code == 200   # a própria, pela lista de usuários
    assert admin.get("/api/me").status_code == 200 and second.get("/api/me").status_code == 401


def test_logout_ends_session_on_the_server_only_for_this_browser(panel):
    app, _ = panel
    client, other = _client(app), _client(app)
    client.get("/")
    copy = _copy(app, client)
    assert copy.get("/api/me").status_code == 200
    assert _logout(client).status_code == 302
    assert copy.get("/api/me").status_code == 401 and copy.get("/").status_code == 302
    assert copy.get("/login").status_code == 200   # sem laço de redirecionamento
    assert _login(copy).status_code == 302 and copy.get("/api/me").status_code == 200
    assert other.get("/api/me").status_code == 200


def test_ended_session_cookie_is_not_sent_again(panel):
    """Resposta de um pedido que já estava em andamento não regrava o cookie encerrado por cima do novo."""
    app, _ = panel
    app.add_url_rule("/_t", view_func=lambda: app.config["PLATFORM"].set_password(1, "outra-senha") or "ok")
    client = _client(app)
    client.get("/")
    assert "Set-Cookie" in client.get("/api/me").headers   # renovação normal do "manter conectado"
    assert "Set-Cookie" not in client.get("/_t").headers


def test_deactivated_user_session_does_not_come_back_when_reactivated(panel):
    app, _ = panel
    uid = app.config["PLATFORM"].user_by_name("maria")["id"]
    admin, maria = _client(app), _client(app, "maria", "senha-forte")
    for active in (False, True):
        assert _post(admin, f"/api/users/{uid}/active", {"active": active}).status_code == 200
    assert maria.get("/api/me").status_code == 401
    assert _login(maria, user="maria", pw="senha-forte").status_code == 302


def test_password_change_restarts_a_login_waiting_for_the_code(panel):
    app, _ = panel
    client = _client(app)
    secret, _ = _enable(client)
    waiting = app.test_client()
    _login(waiting)
    waiting.get("/login")
    app.config["PLATFORM"].set_password(1, "outra-senha")
    r = waiting.post("/login/2fa", data={"code": pyotp.TOTP(secret).now(), "csrf": _csrf(waiting)})
    assert r.status_code == 302 and r.headers["Location"] == "/login"
    assert waiting.get("/api/me").status_code == 401
    assert b'name="username"' in waiting.get("/login").data   # volta ao passo da senha


def test_socket_stops_when_session_ends(panel):
    from trading_bot.web.app import broadcast
    app, socketio = panel
    client, other = _client(app), _client(app)
    ended, kept = (socketio.test_client(app, flask_test_client=c) for c in (client, other))
    asking = socketio.test_client(app, flask_test_client=client)
    for s in (ended, kept, asking):
        assert s.is_connected() and s.get_received()
    broadcast(app, socketio, "control_changed", {"paused": True})
    assert [e["name"] for e in ended.get_received()] == ["control_changed"]
    kept.get_received()
    asking.get_received()
    _logout(client)
    asking.emit("request_snapshot")
    assert not asking.is_connected()
    broadcast(app, socketio, "position_opened", {})
    assert not ended.is_connected()
    assert [e["name"] for e in kept.get_received()] == ["position_opened"]
    kept.emit("request_snapshot")
    assert [e["name"] for e in kept.get_received()] == ["snapshot"]


def test_socket_stops_after_password_change_and_deactivation(panel):
    from trading_bot.web.app import broadcast
    app, socketio = panel
    store = app.config["PLATFORM"]
    store.set_role(store.user_by_name("maria")["id"], "admin")
    for end in (lambda: store.set_password(1, "secret"), lambda: store.set_active(1, False)):
        s = socketio.test_client(app, flask_test_client=_client(app))
        assert s.is_connected()
        end()
        broadcast(app, socketio, "position_closed", {})
        assert not s.is_connected()


def test_client_still_cannot_see_another_account(panel):
    app, _ = panel
    maria = _client(app, "maria", "senha-forte")
    for path in ("/api/live", "/api/summary", "/api/history", "/api/snapshot"):
        assert maria.get(path + "?account=1").status_code == 404
    assert maria.get("/api/users").status_code == 403 and maria.get("/api/admin/clients").status_code == 403


def test_sessions_table_is_added_to_an_existing_database(tmp_path):
    from trading_bot.web.platform import PlatformStore
    db = str(tmp_path / "p.db")
    store = PlatformStore(db, secret="s")
    uid = store.create_user("admin", "secret")
    store._conn.execute("DROP TABLE sessions")   # banco de antes desta tabela
    store = PlatformStore(db, secret="s")
    sid = store.open_session(uid)
    again = PlatformStore(db, secret="s")   # 2º boot: idempotente e a sessão continua valendo após o restart
    assert again.session_alive(sid) and not again.session_alive("") and not again.session_alive(None)
    assert again.verify_login("admin", "secret")
