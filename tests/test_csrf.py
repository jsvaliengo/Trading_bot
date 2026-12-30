"""Token da sessão em toda rota de escrita do painel (auth.csrf_guard): sem ele nada é executado."""
from __future__ import annotations

import pyotp
import pytest

from tests.test_dashboard import _csrf, _dashboard_config, _logged, _login, _make_bot, _post  # noqa: F401  (fixture autouse)
from trading_bot.web import auth
from trading_bot.web.app import create_app

WRITES = {"POST", "PUT", "PATCH", "DELETE"}
CONTROLS = [("/api/control/pause", {}), ("/api/control/resume", {}), ("/api/control/defensive", {"on": True}),
            ("/api/control/close_all", {"reason": "teste"}), ("/api/positions/ADAUSDT/close", {"confirm": "ADAUSDT", "side": "LONG"})]


def _bot():
    return _make_bot(paused="intacto", defensive="intacto")


def _untouched(bot) -> bool:
    return (bot.paused == "intacto" and getattr(bot, "defensive", "intacto") == "intacto"
            and not bot._close_all_positions_daily_target.called and not bot.close_position_manual.called)


@pytest.mark.parametrize("path,body", CONTROLS)
def test_control_refused_without_or_with_foreign_token_and_runs_once_with_own(path, body):
    bot = _bot()
    app, _ = create_app(bot)
    client, other = _logged(app), _logged(app)
    client.get("/")
    other.get("/")
    assert _csrf(client) != _csrf(other)
    for headers in ({}, {"X-CSRF-Token": ""}, {"X-CSRF-Token": _csrf(other)}):
        r = client.post(path, json=body, headers=headers)
        assert r.status_code == 400 and r.headers["X-CSRF-Refused"] == "1", headers
        # texto puro (sem \\u00e1): a página aberta antes do deploy mostra o corpo da resposta como veio
        assert "Recarregue a página e tente de novo" in r.get_data(as_text=True)
        assert _untouched(bot)
    r = _post(client, path, body)
    assert r.status_code == 200 and "X-CSRF-Refused" not in r.headers and not _untouched(bot)
    assert bot._close_all_positions_daily_target.call_count + bot.close_position_manual.call_count == (1 if "close" in path else 0)


def test_every_write_route_refuses_session_without_token():
    """Rota nova de escrita nasce protegida; exceção só entra em auth.CSRF_EXEMPT de propósito."""
    bot = _bot()
    app, _ = create_app(bot)
    client = _logged(app)
    client.get("/")
    assert auth.CSRF_EXEMPT == {"login", "login_2fa", "logout", "webhook"}
    seen = set()
    for rule in app.url_map.iter_rules():
        for method in rule.methods & WRITES:
            if rule.endpoint in auth.CSRF_EXEMPT:
                seen.add(rule.endpoint)
                continue
            path = rule.build({a: 1 for a in rule.arguments})[1]
            r = client.open(path, method=method, json={})
            assert r.status_code == 400 and r.headers.get("X-CSRF-Refused") == "1", f"{method} {rule.rule} sem proteção"
    assert seen == auth.CSRF_EXEMPT and _untouched(bot)


def test_expired_session_is_401_not_token_error():
    """Sem sessão a resposta é 401 (o painel leva ao login), nunca "recarregue a página"."""
    app, _ = create_app(_bot())
    for path in ("/api/control/pause", "/api/accounts", "/api/2fa/setup", "/api/plan"):
        r = app.test_client().post(path, json={}, headers={"X-CSRF-Token": "x"})
        assert r.status_code == 401 and "X-CSRF-Refused" not in r.headers


def test_me_renews_token_after_new_login():
    """Página antiga: token do login anterior é recusado; /api/me entrega o da sessão atual e a repetição executa."""
    bot = _bot()
    app, _ = create_app(bot)
    client = _logged(app)
    client.get("/")
    old = _csrf(client)
    client.post("/logout", data={"csrf": old})
    _login(client)
    assert client.post("/api/control/pause", headers={"X-CSRF-Token": old}).status_code == 400 and _untouched(bot)
    me = client.get("/api/me")
    assert me.get_json()["csrf"] != old and "Access-Control-Allow-Origin" not in me.headers
    assert client.post("/api/control/pause", headers={"X-CSRF-Token": me.get_json()["csrf"]}).status_code == 200
    assert bot.paused is True


def test_refusal_does_not_spend_2fa_code():
    """A recusa vem antes do 2FA: o mesmo código (inclusive o de recuperação, de uso único) vale na repetição."""
    bot = _bot()
    app, _ = create_app(bot)
    client = _logged(app)
    client.get("/")
    app.config["PLATFORM"].enable_totp(1, pyotp.random_base32(), ["aaaaa-bbbbb"])
    for _ in range(auth.LOGIN_MAX_FAILURES + 1):   # nem conta como tentativa errada
        assert client.post("/api/control/close_all", json={}, headers={"X-2FA-Code": "aaaaa-bbbbb"}).status_code == 400
    hdr = {"X-CSRF-Token": _csrf(client)}
    assert client.post("/api/control/close_all", json={}, headers=hdr).status_code == 403   # token não substitui o 2FA
    assert _untouched(bot)
    assert client.post("/api/control/close_all", json={}, headers={**hdr, "X-2FA-Code": "aaaaa-bbbbb"}).status_code == 200
    assert client.post("/api/control/close_all", json={}, headers={**hdr, "X-2FA-Code": "aaaaa-bbbbb"}).status_code == 403
    assert bot._close_all_positions_daily_target.call_count == 1


def test_token_does_not_widen_account_access():
    bot = _bot()
    app, _ = create_app(bot)
    app.config["PLATFORM"].create_user("maria", "senha-forte")
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    for path, body in CONTROLS:
        assert _post(maria, path + "?account=1", body).status_code == 404
    assert _untouched(bot)
