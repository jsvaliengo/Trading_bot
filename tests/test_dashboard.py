"""
Testes do dashboard Flask (Phase 3).

Cobre:
- create_app recusa subir sem credenciais
- /api/healthz é público
- Rotas autenticadas exigem sessão do login
- /api/snapshot retorna estrutura esperada
- /api/control/pause e /resume mutam bot.paused
- /api/control/close_all chama _close_all_positions_daily_target com reason
- collect_summary / collect_positions / collect_regime: estruturas
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import re
import requests

from trading_bot.core.config import config as global_config, exchange_label
from trading_bot.web import data as dashboard_data


@pytest.fixture(autouse=True)
def _dashboard_config(monkeypatch, tmp_path):
    """Aplica DASHBOARD_* defaults no config global pra cada teste.

    USE_TESTNET é @property derivada de ENVIRONMENT — monkeypatcham ENVIRONMENT.
    platform.db (users/accounts) vai pro tmp: nunca no runtime/ do repo.
    """
    monkeypatch.setattr(global_config, "PLATFORM_DB_PATH", str(tmp_path / "platform.db"), raising=False)
    monkeypatch.setattr(global_config, "PLATFORM_SECRET", "", raising=False)
    # worker.enabled nasce em RUNTIME_DIR/accounts/N quando a checagem passa: nunca no runtime/ do repo
    monkeypatch.setattr(global_config, "RUNTIME_DIR", str(tmp_path / "rt"), raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_ENABLED", True, raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_USERNAME", "admin", raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_PASSWORD", "secret", raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_SECRET_KEY", "test-secret-key", raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_HOST", "127.0.0.1", raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_PORT", 5050, raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_POLL_INTERVAL_SECONDS", 5, raising=False)
    monkeypatch.setattr(global_config, "ENVIRONMENT", "testnet", raising=False)
    monkeypatch.setattr(global_config, "AI_CONSULTIVE_MODE", "off", raising=False)
    monkeypatch.setattr(global_config, "REGIME_CLASSIFIER_ENABLED", True, raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_2FA_REQUIRE_ADMIN", False, raising=False)   # test_auth_2fa liga de volta


# ---------- Bot mock factory ----------


def _make_bot(*, username: str = "admin", password: str = "secret", **overrides) -> SimpleNamespace:
    """Bot mínimo aceito pelo dashboard. Use overrides pra customizar estado."""
    # Aplicar overrides no config global se passados via kwargs
    if username != "admin":
        global_config.DASHBOARD_USERNAME = username
    if password != "secret":
        global_config.DASHBOARD_PASSWORD = password

    bot = SimpleNamespace(
        initial_capital=overrides.get("initial_capital", 100.0),
        last_known_balance=overrides.get("last_known_balance", 110.0),
        total_pnl=overrides.get("total_pnl", 10.0),
        daily_realized_pnl=overrides.get("daily_realized_pnl", 2.5),
        closed_trades_count=overrides.get("closed_trades_count", 3),
        paused=overrides.get("paused", False),
        running=overrides.get("running", True),
        known_positions=overrides.get("known_positions", {}),
        trade_history=overrides.get("trade_history", []),
        portfolio_history=overrides.get("portfolio_history", []),
        _regime_committed=overrides.get("_regime_committed", {}),
        _regime_observations=overrides.get("_regime_observations", {}),
        _positions_lock=None,
        _close_all_positions_daily_target=MagicMock(return_value=""),
        close_position_manual=MagicMock(return_value=True),
    )
    return bot


def _csrf(client) -> str:
    with client.session_transaction() as s:
        return s.get("csrf", "")


def _login(client, user="admin", pw="secret", next_="/", **extra):
    """GET /login (pega o CSRF da sessão) e POST com as credenciais."""
    client.get("/login")
    data = {"username": user, "password": pw, "csrf": _csrf(client), "next": next_, "remember": "1"}
    return client.post("/login", data=data, **extra)


def _logged(app):
    """Cliente já logado como admin."""
    client = app.test_client()
    assert _login(client).status_code == 302
    return client


# ---------- create_app ----------


def test_create_app_refuses_without_username():
    from trading_bot.web.app import create_app
    bot = _make_bot(username="")
    with pytest.raises(RuntimeError, match="DASHBOARD_USERNAME"):
        create_app(bot)


def test_create_app_refuses_without_password():
    from trading_bot.web.app import create_app
    bot = _make_bot(password="")
    with pytest.raises(RuntimeError, match="DASHBOARD_USERNAME"):
        create_app(bot)


def test_create_app_succeeds_with_credentials():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    app, socketio = create_app(bot)
    assert app is not None
    assert socketio is not None
    assert app.config["DASHBOARD_USERNAME"] == "admin"


# ---------- Plataforma: users/accounts ----------


def test_platform_seed_from_env_is_idempotent_and_hashes_password(tmp_path):
    from trading_bot.web.platform import PlatformStore
    monkeypatch_cfg = SimpleNamespace(DASHBOARD_USERNAME="admin", DASHBOARD_PASSWORD="secret", EXCHANGE="bitget",
                                      BITGET_API_KEY="k1", BITGET_API_SECRET="s1", BITGET_PASSPHRASE="p1")
    store = PlatformStore(str(tmp_path / "p.db"), secret="segredo")
    first = store.seed_from_env(monkeypatch_cfg)
    assert first == {"user_id": 1, "account_id": 1}
    assert store.seed_from_env(monkeypatch_cfg) == first   # 2º boot: nada duplicado
    user = store.user_by_name("admin")
    assert user["password_hash"] != "secret" and user["password_hash"].startswith(("scrypt:", "pbkdf2:"))
    assert store.verify_login("admin", "secret")["id"] == 1 and store.verify_login("admin", "errada") is None
    assert store.verify_login("ninguem", "secret") is None
    acc = store.account(1)
    assert acc["user_id"] == 1 and acc["exchange"] == "bitget" and "api_key" not in acc
    # chaves cifradas no disco, decifradas só por account_credentials com o mesmo segredo
    raw = store._conn.execute("SELECT api_key_enc, passphrase_enc FROM accounts WHERE id = 1").fetchone()
    # texto cifrado é base64 aleatório: checar substring ("k1" in ...) era flaky (CI de 4b1fc16)
    assert raw["api_key_enc"].startswith("gAAAA") and raw["passphrase_enc"].startswith("gAAAA")
    assert store.account_credentials(1) == {"api_key": "k1", "api_secret": "s1", "passphrase": "p1"}
    other = PlatformStore(str(tmp_path / "p.db"), secret="outro-segredo")
    assert other.account_credentials(1) == {"api_key": "", "api_secret": "", "passphrase": ""}


def test_platform_seed_without_secret_keeps_account_but_no_keys(tmp_path):
    from trading_bot.web.platform import PlatformStore
    cfg = SimpleNamespace(DASHBOARD_USERNAME="admin", DASHBOARD_PASSWORD="secret", EXCHANGE="bitget",
                          BITGET_API_KEY="k1", BITGET_API_SECRET="s1", BITGET_PASSPHRASE="p1")
    store = PlatformStore(str(tmp_path / "p.db"), secret="")
    assert store.seed_from_env(cfg)["account_id"] == 1
    assert store.account_credentials(1) == {"api_key": "", "api_secret": "", "passphrase": ""}
    with pytest.raises(RuntimeError):
        store.encrypt("x")


def test_login_uses_users_table_and_env_only_as_fallback():
    """Senha trocada na tabela vale no login; o .env deixa de ser segunda chance para quem existe lá.
    Usuário que NÃO existe na tabela ainda entra pelo .env (compatibilidade)."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    store = app.config["PLATFORM"]
    client = app.test_client()
    assert _login(client).status_code == 302
    with client.session_transaction() as s:
        assert s["user_id"] == 1 and s["username"] == "admin"
    client.get("/")   # renova o CSRF da sessão (o login limpa a sessão) antes do logout
    client.post("/logout", data={"csrf": _csrf(client)})
    with store._lock, store._conn:
        from werkzeug.security import generate_password_hash
        store._conn.execute("UPDATE users SET password_hash = ? WHERE id = 1", (generate_password_hash("nova"),))
    r = _login(client, pw="secret")
    assert r.status_code == 200 and "inválidos" in r.data.decode()
    assert _login(client, pw="nova").status_code == 302


def test_api_routes_resolve_account_of_logged_user():
    """Rotas de dados recebem ?account=N: default = 1ª conta do usuário; conta de outro usuário,
    inexistente ou sem bot neste processo → 404; valor inválido → 400. /api/me lista as contas."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    me = client.get("/api/me").get_json()
    assert me["user"]["username"] == "admin" and [a["id"] for a in me["accounts"]] == [1]
    assert me["accounts"][0]["exchange"] and "api_key" not in me["accounts"][0]
    assert client.get("/api/live").status_code == 200
    assert client.get("/api/live?account=1").status_code == 200
    assert client.get("/api/history?account=2").status_code == 404
    assert client.get("/api/live?account=x").status_code == 400
    assert _post(client, "/api/control/pause?account=2", {}).status_code == 404
    store = app.config["PLATFORM"]
    uid = store.create_user("outro", "senha2")
    acc = store.create_account(uid, "bitget", "conta do outro")
    assert client.get(f"/api/summary?account={acc}").status_code == 404   # admin vê a conta do outro, mas ela não tem chaves
    client.get("/")   # renova o CSRF da sessão antes do logout
    client.post("/logout", data={"csrf": _csrf(client)})
    assert client.get("/").status_code == 302
    _login(client, user="outro", pw="senha2")
    assert client.get("/api/live").status_code == 404   # conta do outro não tem bot neste processo
    assert client.get("/api/me").get_json()["accounts"][0]["label"] == "conta do outro"


def test_index_shows_logged_user_and_platform_placeholders():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    assert 'id="profile"' in html and ">admin<" in html and "admin · 1 conta</small>" in html
    nav = html.split('<nav class="nav" id="nav">')[1].split("</nav>")[0]
    assert 'href="#accounts"' in nav and 'href="#users"' in nav and nav.count('aria-disabled="true"') == 0
    assert 'data-page="users"' in html and 'id="profile-btn"' in html and 'data-role="admin"' in html


# ---------- Plataforma › Usuários (admin) e Meu perfil ----------


def _post(client, path, body, code=""):
    """POST JSON com o CSRF da sessão no header (o token nasce no render da página, como no browser)."""
    if not _csrf(client):
        client.get("/")
    return client.post(path, json=body, headers={"X-CSRF-Token": _csrf(client), "X-2FA-Code": code})


def _accept_terms(client):
    """Cliente aceita os termos vigentes: exigido antes de conectar a própria conta (test_terms.py)."""
    assert _post(client, "/api/me/terms", {"version": client.get("/api/me").get_json()["terms"]["version"]}).status_code == 200


def test_platform_migration_adds_role_and_active_and_user_1_is_admin(tmp_path):
    """Banco da fase 1 (sem role/active) ganha as colunas no boot; usuário 1 vira admin; login recusa inativo."""
    import sqlite3
    from trading_bot.web.platform import PlatformStore
    from werkzeug.security import generate_password_hash
    db = tmp_path / "p.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,"
                      " display_name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);")
    con.execute("INSERT INTO users VALUES (1, 'admin', ?, 'admin', '2026-01-01')", (generate_password_hash("secret"),))
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")
    assert store.user(1)["role"] == "admin" and store.user(1)["active"] == 1
    uid = store.create_user("maria", "senha-forte", role="user")
    assert store.verify_login("maria", "senha-forte")["role"] == "user"
    store.set_active(uid, False)
    assert store.verify_login("maria", "senha-forte") is None   # desativado não loga
    store.set_active(uid, True)
    store.set_role(uid, "admin")
    assert store.verify_login("maria", "senha-forte")["role"] == "admin"
    with pytest.raises(ValueError):
        store.set_role(uid, "root")
    assert [u["username"] for u in store.users()] == ["admin", "maria"] and store.users()[0]["accounts"] == 0
    assert PlatformStore(str(db), secret="s").user(1)["role"] == "admin"   # 2º boot: migração idempotente


def test_users_api_admin_only_csrf_and_self_protection():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    # CSRF obrigatório nos POSTs da plataforma
    assert client.post("/api/users", json={"username": "x"}).status_code == 400
    r = _post(client, "/api/users", {"username": "maria", "display_name": "Maria", "role": "user"})
    assert r.status_code == 201 and r.get_json()["user"]["role"] == "user"
    generated = r.get_json()["password"]
    assert generated and len(generated) >= 8
    assert _post(client, "/api/users", {"username": "maria"}).status_code == 409
    assert _post(client, "/api/users", {"username": "a b"}).status_code == 400
    assert _post(client, "/api/users", {"username": "joao", "password": "curta"}).status_code == 400
    users = client.get("/api/users").get_json()["users"]
    assert [u["username"] for u in users] == ["admin", "maria"] and "password_hash" not in users[0]
    uid = users[1]["id"]
    # admin não mexe no próprio papel/status
    assert _post(client, "/api/users/1/active", {"active": False}).status_code == 400
    assert _post(client, "/api/users/1/role", {"role": "user"}).status_code == 400
    assert _post(client, f"/api/users/{uid}/role", {"role": "admin"}).get_json()["user"]["role"] == "admin"
    assert _post(client, f"/api/users/{uid}/role", {"role": "user"}).status_code == 200
    assert _post(client, "/api/users/999/password", {}).status_code == 404
    # senha definida pelo admin não volta na resposta; gerada volta uma vez
    assert _post(client, f"/api/users/{uid}/password", {"password": "nova-senha-1"}).get_json()["password"] is None
    client.get("/")
    client.post("/logout", data={"csrf": _csrf(client)})
    assert _login(client, user="maria", pw=generated).status_code == 200   # senha antiga já não vale
    assert _login(client, user="maria", pw="nova-senha-1").status_code == 302
    # user comum: sem menu Usuários, 403 na API, página não existe no HTML
    html = client.get("/").data.decode()
    assert 'href="#users"' not in html and 'data-page="users"' not in html and 'data-role="user"' in html
    assert client.get("/api/users").status_code == 403
    assert _post(client, "/api/users", {"username": "z"}).status_code == 403
    # meu perfil: senha atual confere, nova 2x
    assert _post(client, "/api/me/password", {"current": "errada", "new": "outra-senha", "again": "outra-senha"}).status_code == 403
    assert _post(client, "/api/me/password", {"current": "nova-senha-1", "new": "outra-senha", "again": "diferente"}).status_code == 400
    assert _post(client, "/api/me/password", {"current": "nova-senha-1", "new": "outra-senha", "again": "outra-senha"}).status_code == 200
    client.get("/")
    client.post("/logout", data={"csrf": _csrf(client)})
    assert _login(client, user="maria", pw="outra-senha").status_code == 302


def test_deactivated_user_loses_open_session_and_cannot_login():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    store = app.config["PLATFORM"]
    uid = store.create_user("maria", "senha-forte")
    admin, maria = app.test_client(), app.test_client()
    _login(admin)
    _login(maria, user="maria", pw="senha-forte")
    assert maria.get("/api/me").status_code == 200
    assert _post(admin, f"/api/users/{uid}/active", {"active": False}).status_code == 200
    assert maria.get("/api/me").status_code == 401            # sessão aberta cai na hora
    assert maria.get("/").status_code == 302
    r = _login(maria, user="maria", pw="senha-forte")
    assert r.status_code == 200 and b"inv" in r.data           # não loga mais


def test_login_rate_limit_per_username_too():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    for _ in range(5):
        _login(client, pw="errada", environ_base={"REMOTE_ADDR": f"10.0.0.{_}"})
    r = _login(client, pw="secret", environ_base={"REMOTE_ADDR": "10.0.0.99"})
    assert r.status_code == 429   # IPs diferentes, mesmo usuário: bloqueado


# ---------- Relatórios › Histórico de fills (endpoint privado da conta, com cache) ----------

_FILLS = [
    {"time": 1795255260000, "symbol": "ADAUSDT", "side": "buy", "action": "open", "position_side": "LONG", "price": 0.1428,
     "qty": 130.0, "notional": 18.564, "fee": -0.0111, "fee_coin": "USDT", "profit": 0.0, "role": "taker", "order_id": "o1", "trade_id": "t1"},
    {"time": 1795258860000, "symbol": "ADAUSDT", "side": "sell", "action": "close", "position_side": "LONG", "price": 0.1442,
     "qty": 130.0, "notional": 18.746, "fee": -0.0112, "fee_coin": "USDT", "profit": 0.182, "role": "taker", "order_id": "o2", "trade_id": "t2"},
    {"time": 1795262400000, "symbol": "BNBUSDT", "side": "sell", "action": "open", "position_side": "SHORT", "price": 612.0,
     "qty": 0.02, "notional": 12.24, "fee": -0.0073, "fee_coin": "USDT", "profit": 0.0, "role": "maker", "order_id": "o3", "trade_id": "t3"},
]


def _bot_with_fills(tmp_path, fills=None):
    from trading_bot.core.trade_store import TradeStore
    store = TradeStore(str(tmp_path / "f.db"))
    # trade do bot aberto 20 s antes do fill de abertura e fechado 30 s depois do fill de fechamento → os dois batem
    store.record_open({"timestamp": "2026-11-21T10:00:40+00:00", "symbol": "ADAUSDT", "signal": "BUY", "side": "LONG", "qty": 130.0,
                       "value": 18.56, "entry_price": 0.1428, "stop_loss": None, "take_profit": None, "strategy_name": "primary",
                       "strategy_type": "martingale_hedge", "double_first": False, "ai_consultive": {}})
    store.record_close(symbol="ADAUSDT", side="LONG", entry_price=0.1428, exit_price=0.1442, exit_at="2026-11-21T11:01:30+00:00",
                       pnl_gross=0.182, pnl_net=0.16, fees=0.022, close_reason="tp", strategy_name="primary")
    bot = _make_bot()
    bot.trade_store = store
    calls = []

    def get_fills(symbol=None, start_ms=None, end_ms=None, limit=500):
        calls.append({"symbol": symbol, "start_ms": start_ms, "end_ms": end_ms, "limit": limit})
        return [f for f in (fills if fills is not None else _FILLS) if not symbol or f["symbol"] == symbol]

    bot.exchange = SimpleNamespace(get_fills=get_fills, get_open_positions=lambda: [])
    return bot, calls


@pytest.fixture(autouse=True)
def _fills_cache_clear(monkeypatch):
    from trading_bot.web import fills
    monkeypatch.setattr(fills, "_cache", {})


def test_fills_route_matches_bot_trades_filters_and_paginates(tmp_path):
    from trading_bot.web.app import create_app
    bot, calls = _bot_with_fills(tmp_path)
    app, _ = create_app(bot)
    client = app.test_client()
    assert client.get("/api/fills").status_code == 401
    _login(client)
    d = client.get("/api/fills?from=2026-11-20&to=2026-11-21").get_json()
    assert d["total"] == 3 and [f["trade_id"] for f in d["fills"]] == ["t3", "t2", "t1"]   # mais recente primeiro
    assert d["matched"] == 2 and {f["trade_id"]: f["bot_trade_id"] for f in d["fills"]} == {"t3": None, "t2": 1, "t1": 1}
    assert d["symbols"] == ["ADAUSDT", "BNBUSDT"] and d["fee_total"] == pytest.approx(-0.0296) and d["profit_total"] == pytest.approx(0.182)
    assert d["from"] == "2026-11-20" and d["to"] == "2026-11-21"
    assert calls[0]["start_ms"] == 1795132800000 and calls[0]["end_ms"] == 1795305599999 and calls[0]["symbol"] is None
    # filtros: lado e par (o par vai pra exchange; o lado filtra aqui)
    assert [f["trade_id"] for f in client.get("/api/fills?from=2026-11-20&to=2026-11-21&side=SHORT").get_json()["fills"]] == ["t3"]
    assert client.get("/api/fills?from=2026-11-20&to=2026-11-21&symbol=adausdt").get_json()["total"] == 2 and calls[-1]["symbol"] == "ADAUSDT"
    assert client.get("/api/fills?side=UP").status_code == 400 and client.get("/api/fills?page=x").status_code == 400
    # ordenação por coluna (lista completa, antes de paginar); empate → mais recente primeiro; None por último
    assert [f["trade_id"] for f in client.get("/api/fills?from=2026-11-20&to=2026-11-21&sort=profit&dir=desc").get_json()["fills"]] == ["t2", "t3", "t1"]
    assert [f["trade_id"] for f in client.get("/api/fills?from=2026-11-20&to=2026-11-21&sort=symbol&dir=asc").get_json()["fills"]] == ["t2", "t1", "t3"]
    assert [f["bot_trade_id"] for f in client.get("/api/fills?from=2026-11-20&to=2026-11-21&sort=bot_trade_id&dir=asc").get_json()["fills"]] == [1, 1, None]
    assert client.get("/api/fills?sort=order_id").status_code == 400 and client.get("/api/fills?dir=up").status_code == 400
    # paginação
    p = client.get("/api/fills?from=2026-11-20&to=2026-11-21&per_page=2&page=2").get_json()
    assert p["pages"] == 2 and p["page"] == 2 and [f["trade_id"] for f in p["fills"]] == ["t1"]
    # cache: mesma consulta não volta na exchange
    n = len(calls)
    client.get("/api/fills?from=2026-11-20&to=2026-11-21")
    assert len(calls) == n


def test_match_bot_trades_covers_leg_lifetime_partial_closes_and_open_leg():
    from trading_bot.web.fills import match_bot_trades
    h = 3600_000
    # trade #7: perna XRP SHORT de 10:00 a 12:00 (exit gravado 40 s depois do último fill); trade #9: perna ainda aberta desde 13:00
    trades = [{"id": 7, "symbol": "XRPUSDT", "side": "SHORT", "opened_at": "2026-11-25T10:00:00+00:00", "exit_at": "2026-11-25T12:00:40+00:00", "qty": 1207.0},
              {"id": 9, "symbol": "XRPUSDT", "side": "SHORT", "opened_at": "2026-11-25T13:00:00+00:00", "exit_at": None, "qty": 11.0}]
    t0 = 1795600800000   # 2026-11-25T10:00:00Z
    def mk(ms, action, qty, side="SHORT", sym="XRPUSDT"):
        return {"time": ms, "symbol": sym, "position_side": side, "action": action, "qty": qty}
    fills = [mk(t0 + 5000, "open", 11.0),                  # abre a base
             mk(t0 + h, "open", 22.0),                     # adiciona nível 1 no meio da perna
             mk(t0 + 2 * h, "close", 816.0),               # fechamento em 2 fills parciais da mesma ordem
             mk(t0 + 2 * h + 1000, "close", 391.0),
             mk(t0 + 2 * h + 1000, "close", 392.0, side="LONG"),   # outro lado: nada do bot
             mk(t0 + 3 * h + 2000, "open", 11.0),          # perna #9 ainda aberta
             mk(t0 + 2 * h + 30 * 60_000, "open", 11.0)]   # entre as pernas: manual / fora do bot
    match_bot_trades(fills, trades)
    assert [f["bot_trade_id"] for f in fills] == [7, 7, 7, 7, None, 9, None]
    # qty com 1 unidade de diferença em relação ao trade gravado também bate (a regra é a vida da perna, não a qty)
    one_off = [mk(t0 + 2 * h, "close", 70.0, sym="ADAUSDT")]
    match_bot_trades(one_off, [{"id": 3, "symbol": "ADAUSDT", "side": "SHORT", "opened_at": "2026-11-25T11:00:00+00:00", "exit_at": "2026-11-25T12:00:10+00:00", "qty": 69.0}])
    assert one_off[0]["bot_trade_id"] == 3


def test_fills_csv_and_exchange_without_fills(tmp_path):
    from trading_bot.web.app import create_app
    bot, _ = _bot_with_fills(tmp_path)
    app, _ = create_app(bot)
    client = app.test_client()
    _login(client)
    r = client.get("/api/fills?from=2026-11-20&to=2026-11-21&format=csv&per_page=1")
    assert r.status_code == 200 and r.mimetype == "text/csv" and "attachment" in r.headers["Content-Disposition"]
    lines = r.data.decode().splitlines()
    assert lines[0].startswith("time,symbol,position_side,action,side,price,qty") and len(lines) == 4   # CSV traz tudo, não só a página
    assert lines[1].startswith("2026-11-21T12:00:00+00:00,BNBUSDT,SHORT,open,sell,612.0,0.02") and lines[2].endswith(",o2,t2,1")
    bot.exchange = SimpleNamespace(get_open_positions=lambda: [])
    assert client.get("/api/fills").status_code == 501


def test_bitget_get_fills_paginates_and_normalizes(monkeypatch):
    import tests.test_bitget_client as tb
    conn = tb._make(monkeypatch)
    pages = {None: {"fillList": [{"tradeId": "t%d" % i, "orderId": "o%d" % i, "symbol": "ADAUSDT", "price": "0.14", "baseVolume": "10",
                                  "quoteVolume": "1.4", "side": "buy", "tradeSide": "open", "profit": "0", "tradeScope": "taker",
                                  "feeDetail": [{"feeCoin": "USDT", "totalFee": "-0.00084"}], "cTime": str(1795255260000 - i)} for i in range(100)],
                    "endId": "t99"},
             "t99": {"fillList": [{"tradeId": "t100", "orderId": "o100", "symbol": "ADAUSDT", "price": "0.15", "baseVolume": "10",
                                   "quoteVolume": "", "side": "buy", "tradeSide": "close", "profit": "0.1", "tradeScope": "maker",
                                   "feeDetail": [{"feeCoin": "BGB", "totalFee": "-0.001"}, {"feeCoin": "USDT", "totalFee": "-0.0002"}],
                                   "cTime": "1795255000000"}], "endId": "t100"}}
    conn.http.routes[("GET", "/api/v2/mix/order/fills")] = lambda q, b: {"code": "00000", "data": pages[q.get("idLessThan")]}
    out = conn.get_fills(symbol="ADAUSDT", start_ms=1, end_ms=2, limit=500)
    assert len(out) == 101 and conn.http.calls[-2]["query"]["symbol"] == "ADAUSDT" and conn.http.calls[-1]["query"]["idLessThan"] == "t99"
    assert conn.http.calls[-2]["query"]["startTime"] == "1" and "ACCESS-KEY" in conn.http.calls[-1]["headers"]   # privado: assinado
    f0, f100 = out[0], out[100]
    assert f0 == {"time": 1795255260000, "symbol": "ADAUSDT", "side": "buy", "action": "open", "position_side": "LONG", "price": 0.14,
                  "qty": 10.0, "notional": 1.4, "fee": pytest.approx(-0.00084), "fee_coin": "USDT", "profit": 0.0, "role": "taker",
                  "order_id": "o0", "trade_id": "t0"}
    assert f100["action"] == "close" and f100["position_side"] == "LONG" and f100["side"] == "sell" and f100["notional"] == pytest.approx(1.5)   # buy+close = fecha LONG (vende); sem quoteVolume → qty×preço
    assert f100["fee"] == pytest.approx(-0.0012) and f100["fee_coin"] == "BGB" and f100["profit"] == 0.1 and f100["role"] == "maker"
    # 2ª chamada com limite menor pára na 1ª página
    assert len(conn.get_fills(limit=50)) == 50


def test_bitget_hedge_closes_filter_match_and_export_on_their_own_side(tmp_path, monkeypatch):
    """Pernas LONG e SHORT do mesmo par, do fill cru da Bitget até a rota: cada fechamento fica com o lado e o trade da sua perna."""
    import tests.test_bitget_client as tb
    from trading_bot.core.trade_store import TradeStore
    from trading_bot.web.app import create_app
    store = TradeStore(str(tmp_path / "h.db"))
    for side, opened, closed in (("LONG", "10:00:00", "11:00:00"), ("SHORT", "10:30:00", "12:00:00")):
        store.record_open({"timestamp": f"2026-11-21T{opened}+00:00", "symbol": "ADAUSDT", "side": side, "qty": 100.0, "value": 14.0,
                           "entry_price": 0.14, "strategy_name": "m", "strategy_type": "martingale_hedge"})
        store.record_close(symbol="ADAUSDT", side=side, entry_price=0.14, exit_price=0.141, exit_at=f"2026-11-21T{closed}+00:00",
                           pnl_gross=0.1, pnl_net=0.08, fees=0.02, close_reason="tp", strategy_name="m")
    ids = {t["side"]: t["id"] for t in store.closed_trades(None, limit=10)}
    t0 = 1795255200000   # 2026-11-21T10:00:00Z
    conn = tb._make(monkeypatch)
    conn.http.routes[("GET", "/api/v2/mix/order/fills")] = {"code": "00000", "data": {"endId": "", "fillList": [
        {"tradeId": tid, "orderId": "o" + tid, "symbol": "ADAUSDT", "price": "0.14", "baseVolume": "100", "side": side,
         "tradeSide": trade_side, "profit": "0", "tradeScope": "taker", "cTime": str(t0 + minute * 60_000)}
        for tid, side, trade_side, minute in (("sc", "sell", "close", 120), ("lc", "buy", "close", 60), ("so", "sell", "open", 30), ("lo", "buy", "open", 0))]}}
    bot = _make_bot()
    bot.trade_store, bot.exchange = store, conn
    client = create_app(bot)[0].test_client()
    _login(client)
    url = "/api/fills?from=2026-11-21&to=2026-11-21"
    assert {f["trade_id"]: f["bot_trade_id"] for f in client.get(url).get_json()["fills"]} == {
        "lo": ids["LONG"], "lc": ids["LONG"], "so": ids["SHORT"], "sc": ids["SHORT"]}
    assert [f["trade_id"] for f in client.get(url + "&side=LONG").get_json()["fills"]] == ["lc", "lo"]
    assert [f["trade_id"] for f in client.get(url + "&side=SHORT").get_json()["fills"]] == ["sc", "so"]
    rows = [line.split(",") for line in client.get(url + "&format=csv").data.decode().splitlines()[1:]]
    assert [(r[13], r[2], r[3], r[4]) for r in rows] == [("sc", "SHORT", "close", "buy"), ("lc", "LONG", "close", "sell"),
                                                         ("so", "SHORT", "open", "sell"), ("lo", "LONG", "open", "buy")]


def test_fills_page_and_menu_item_are_wired(tmp_path):
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    assert re.search(r'<a class="nav-item" href="#fills" data-page="fills" title="Histórico de execuções">.*?<span>Execuções</span></a>', html)
    for i in ("fills-table", "fills-filters", "fl-symbol", "fl-side", "fl-from", "fl-to", "fills-csv", "fills-pager"):
        assert f'id="{i}"' in html, i
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "function fetchFills(" in js and "fillsVisible(name === 'fills')" in js and "format: 'csv'" in js


# ---------- Mercado › BTC (API pública da Bitget, com cache) ----------

_MK_ROUTES = {
    "/api/v2/mix/market/candles": [["1795258800000", "57905.3", "58625.4", "57834.2", "58184.1", "2204.9", "1.28e8"],
                                   ["1795255200000", "57800.0", "57950.0", "57700.0", "57905.3", "1800.0", "1.0e8"]],
    "/api/v2/mix/market/ticker": [{"lastPr": "58314.6", "markPrice": "58314.6", "indexPrice": "58337.02", "change24h": "-0.05099",
                                   "high24h": "62150", "low24h": "55098.5", "usdtVolume": "6389433244.35", "baseVolume": "109476.43",
                                   "fundingRate": "-0.000021", "holdingAmount": "33826.58"}],
    "/api/v2/mix/market/current-fund-rate": [{"fundingRate": "-0.000021", "fundingRateInterval": "8", "nextUpdate": "1795276800000"}],
    "/api/v2/mix/market/history-fund-rate": [{"fundingRate": "-0.000029", "fundingTime": "1795248000000"}, {"fundingRate": "0.000010", "fundingTime": "1795219200000"}],
    "/api/v2/mix/market/open-interest": {"openInterestList": [{"symbol": "BTCUSDT", "size": "33826.58"}], "ts": "1795263440061"},
    "/api/v2/mix/market/account-long-short": [{"longAccountRatio": "0.8136", "shortAccountRatio": "0.1864", "longShortAccountRatio": "4.3648", "ts": "1795158000000"}],
    "/api/v2/mix/market/position-long-short": [{"longPositionRatio": "0.4976", "shortPositionRatio": "0.5024", "longShortPositionRatio": "0.9904", "ts": "1795158000000"}],
}


@pytest.fixture
def _bitget_public(monkeypatch):
    """requests.get do módulo market responde com fixtures (nada de rede); conta as chamadas por path."""
    from trading_bot.web import market
    calls = []

    def fake_get(url, params=None, timeout=None):
        path = url.replace(market.BASE_URL, "")
        calls.append((path, dict(params or {})))
        if path not in _MK_ROUTES:
            return SimpleNamespace(json=lambda: {"code": "40404", "msg": "Request URL NOT FOUND", "data": None})
        return SimpleNamespace(json=lambda: {"code": "00000", "msg": "success", "data": _MK_ROUTES[path]})

    monkeypatch.setattr(market.requests, "get", fake_get)
    monkeypatch.setattr(market, "LS_GAP_S", 0.0)
    for name, value in (("_cache", {}), ("_ls_cache", {}), ("_ls_jobs", {}), ("_ls_next", {"at": 0.0})):
        monkeypatch.setattr(market, name, value)
    return calls


def test_market_btc_route_parses_public_bitget_payloads(_bitget_public):
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    assert client.get("/api/market/BTCUSDT").status_code == 401   # exige login/Basic como o resto de /api
    _login(client)
    assert client.get("/api/market/btc").status_code == 400 and client.get("/api/market/ADA-USDT").status_code == 400
    assert client.get("/api/market/ETHBTC").status_code == 400   # só perpétuos USDT-M
    d = client.get("/api/market/BTCUSDT?interval=4h").get_json()
    assert d["symbol"] == "BTCUSDT" and d["interval"] == "4h" and [c["t"] for c in d["candles"]] == [1795255200, 1795258800]   # ascendente, em segundos
    assert d["candles"][1] == {"t": 1795258800, "o": 57905.3, "h": 58625.4, "l": 57834.2, "c": 58184.1, "v": 2204.9}
    t = d["ticker"]
    assert t["last"] == 58314.6 and t["change_24h_pct"] == pytest.approx(-5.099) and t["open_interest_btc"] == 33826.58
    assert t["open_interest_usdt"] == pytest.approx(33826.58 * 58314.6) and t["basis_pct"] == pytest.approx((58314.6 - 58337.02) / 58337.02 * 100)
    f = d["funding"]
    assert f["rate_pct"] == pytest.approx(-0.0021) and f["interval_hours"] == 8 and f["next_at"].startswith("2026-11-21T16:00:00")
    assert [h["rate_pct"] for h in f["history"]] == pytest.approx([0.001, -0.0029])   # cronológico
    ls = d["long_short"]
    assert ls["accounts_long_pct"] == pytest.approx(81.36) and ls["positions_ratio"] == 0.9904 and len(ls["history"]) == 1
    paths = [p for p, _ in _bitget_public]
    assert paths[0] == "/api/v2/mix/market/candles" and _bitget_public[0][1] == {"symbol": "BTCUSDT", "productType": "USDT-FUTURES", "granularity": "4H", "limit": 200}
    assert all("ACCESS-KEY" not in str(c) for c in _bitget_public)   # público: sem assinatura


def test_market_caches_per_symbol_and_interval(_bitget_public):
    from trading_bot.web import market
    a = market.fetch_market("ADAUSDT", "1h")
    n = len(_bitget_public)
    assert a["symbol"] == "ADAUSDT" and all(p[1].get("symbol") == "ADAUSDT" for p in _bitget_public)
    assert market.fetch_market("adausdt", "1h") is a and len(_bitget_public) == n           # cache (símbolo normalizado)
    assert market.fetch_market("ADAUSDT", "xx")["interval"] == "1h" and len(_bitget_public) == n   # intervalo inválido → 1h
    market.fetch_market("ADAUSDT", "1m")
    m = len(_bitget_public)
    assert m > n                                                                             # outro timeframe busca de novo
    market.fetch_market("BTCUSDT", "1h")
    assert len(_bitget_public) > m                                                           # outro par busca de novo
    with pytest.raises(ValueError):
        market.fetch_market("BTC", "1h")


def test_market_btc_optional_parts_fail_soft_and_candles_fail_hard(_bitget_public, monkeypatch):
    from trading_bot.web import market
    from trading_bot.web.app import create_app
    monkeypatch.setitem(_MK_ROUTES, "/api/v2/mix/market/account-long-short", None)
    monkeypatch.delitem(_MK_ROUTES, "/api/v2/mix/market/position-long-short")
    d = market.fetch_market("BTCUSDT", "1h")
    assert d["long_short"] is None and d["ticker"]["last"] == 58314.6
    monkeypatch.delitem(_MK_ROUTES, "/api/v2/mix/market/candles")
    monkeypatch.setattr(market, "_cache", {})
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    r = client.get("/api/market/BTCUSDT")
    assert r.status_code == 502 and r.get_json()["ok"] is False


def test_market_page_and_menu_item_are_wired():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    assert re.search(r'<a class="nav-item" href="#market" data-page="market" title="Mercado">.*?<span>Mercado</span></a>', html)
    for i in ("mk-pairs", "mk-chart", "mk-tf", "mk-funding-chart", "mk-ls-chart", "mk-last", "mk-mark", "mk-funding", "mk-oi", "mk-ls"):
        assert f'id="{i}"' in html, i
    assert html.count("vendor/lightweight-charts-") == 1   # a mesma lib do modal 1m, carregada uma vez
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    # mesmo gráfico do modal 1m: buildChart/chartFill/chartLevels (velas + volume + EMAs + linhas das pernas)
    assert "function buildChart(" in js and js.count("buildChart(") == 4 and "chartLevels(mk.g, mk.sym)" in js   # modal 1m, aba Mercado e gráfico da visão geral
    assert "function renderMarket(" in js and "/api/market/${encodeURIComponent(mk.sym)}?interval=" in js and "marketVisible(name === 'market')" in js
    # chips de par: pares ativos do martingale (mesma fonte do anel) + BTC de referência; padrão = 1º ativo
    assert "function renderMarketPairs(" in js and "ovChartSyms(live || {}).slice(0, 12)" in js and "'BTCUSDT'" not in js.split('function renderMarketPairs(')[1].split('\n    }\n')[0] and "renderMarketPairs(l);" in js


# ---------- Rotas HTTP ----------


def test_healthz_is_public():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    r = client.get("/api/healthz")
    assert r.status_code == 200
    assert r.get_json() == {"ok": True}
    # scripts/caddy/maintenance.html e o deployToast do main.js só tomam o app como de volta com este header
    assert r.headers["X-App-Version"]


def test_html_is_no_store_but_static_is_not():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    assert client.get("/login").headers.get("Cache-Control") == "no-store"
    assert "no-store" not in (client.get("/static/js/main.js").headers.get("Cache-Control") or "")


def test_snapshot_requires_auth():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    r = client.get("/api/snapshot")
    assert r.status_code == 401


def test_snapshot_accepts_valid_auth():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = _logged(app)
    r = client.get("/api/snapshot")
    assert r.status_code == 200
    payload = r.get_json()
    assert "summary" in payload
    assert "positions" in payload
    assert "recent_trades" in payload
    assert "regime" in payload
    assert "portfolio_history" in payload
    assert payload["tz_offset_hours"] == float(global_config.DAILY_PNL_TZ_OFFSET_HOURS or 0.0)


def test_index_requires_auth_returns_html():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    r = client.get("/")
    assert r.status_code == 302 and r.headers["Location"] == "/login?next=/"
    assert _login(client).status_code == 302
    r = client.get("/")
    assert r.status_code == 200
    assert "Teste ao vivo".encode() in r.data and b"Forward test" not in r.data   # termo em inglês só dentro de tabela
    assert b"socket.io" in r.data.lower() or b"socket.io" in r.data
    # Topo: relógio (main.js atualiza a cada segundo), toggle de tema e Sair (POST com CSRF).
    assert b'id="clock"' in r.data and b'id="theme-toggle"' in r.data
    assert b'action="/logout"' in r.data and b'name="csrf"' in r.data
    # Topo em uma linha: chip de contexto (exchange + estado), câmbio/tema num bloco e menu do avatar (Esc/clique fora no main.js)
    html = r.data.decode()
    assert 'id="ctx-chip"' in html and 'id="state-pill"' in html and 'id="top-tools"' in html and 'id="fx-toggle"' in html
    assert 'id="profile-btn"' in html and 'aria-expanded="false" aria-controls="user-menu"' in html and 'id="user-menu" hidden' in html
    menu = html.split('id="user-menu"')[1].split("</header>")[0]
    assert 'id="password-btn"' in menu and 'href="/termos">Termos de uso' in menu and 'action="/logout"' in menu and 'id="um-tools"' in menu
    # Versão na URL dos assets: sem isso o navegador usa JS antigo após deploy.
    assert b"/static/js/main.js?v=" in r.data and b"/static/css/style.css?v=" in r.data


def test_static_version_vem_do_deploy_sha_lido_uma_vez_no_boot(monkeypatch, tmp_path):
    """HTML e assets têm que ter a mesma versão pra um processo: rsync troca o main.js
    ~10s antes do restart e o mtime por request fazia o template antigo puxar o JS novo."""
    from trading_bot.web import data as dash
    from trading_bot.web.app import create_app
    monkeypatch.setattr(global_config, "PROJECT_ROOT", str(tmp_path))
    (tmp_path / "runtime").mkdir()
    info = tmp_path / "runtime" / "deploy_info.json"
    info.write_text('{"deploy_sha": "b8740eb1234567890abc"}')
    dash._deploy_cache.update({"mtime": None, "data": {}})
    app, _ = create_app(_make_bot())
    assert app.config["STATIC_VERSION"] == "b8740eb12345"
    client = app.test_client()
    _login(client)
    page = client.get("/")
    assert b"/static/js/main.js?v=b8740eb12345" in page.data
    # Auto-atualização: a página guarda a versão e toda resposta (HTML e /api/*) a anuncia no header.
    assert b'data-app-version="b8740eb12345"' in page.data
    assert page.headers["X-App-Version"] == "b8740eb12345"
    assert client.get("/api/live").headers["X-App-Version"] == "b8740eb12345"
    # Deploy novo no disco com o processo vivo: a versão NÃO muda até o restart.
    info.write_text('{"deploy_sha": "ffff00001111"}')
    dash._deploy_cache.update({"mtime": None, "data": {}})
    assert b"/static/js/main.js?v=b8740eb12345" in client.get("/").data
    assert client.get("/api/live").headers["X-App-Version"] == "b8740eb12345"

    # Sem deploy_info (dev/testes): versão estável e não vazia.
    info.unlink()
    dash._deploy_cache.update({"mtime": None, "data": {}})
    app2, _ = create_app(_make_bot())
    v = app2.config["STATIC_VERSION"]
    assert v and v == create_app(_make_bot())[0].config["STATIC_VERSION"]


def test_martingale_dashboard_is_ring_legs_sheet_pnl_health():
    """Sem card "Escada martingale"; no martingale o main.js esconde ft/pos/rdist/calendário (Equity ×
    Performance ficam) e move a linha de tiles pra dentro do anel (tiles Equity, Não realizado e Realizado hoje
    somem: saldo no centro do anel, P&L nos KPIs do topo)."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    assert "mg-card" not in html and "mg-params" not in html and "Escada martingale" not in html
    for i in ("status", "tile-equity", "tile-unreal", "tile-today", "hold-card", "eqperf-row", "rdist-row", "legs-sum"):
        assert f'id="{i}"' in html, i
    assert html.index('id="eq-card"') < html.index('id="eqperf-row"') < html.index('id="perf-card"') < html.index("</section>", html.index('id="eqperf-row"'))   # Equity está na grade da visão geral; Performance fica na linha de baixo
    assert html.index('id="rdist-row"') < html.index('id="cal-card"') < html.index("</section>", html.index('id="rdist-row"'))
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "'tradingbot-open:' + d.id" in js
    # Equity/Não realizado/Realizado hoje somem em qualquer conta (duplicam os KPIs do topo); stop só com martingale
    # posições têm um lugar só: escadas (#legs-card) com martingale, tabela agrupada (#hold-card) sem; a lista #pos-card saiu.
    # O anel de alocação vale para qualquer conta com posição (renderRing decide), não só com martingale.
    assert "$('hold-card').hidden = !!m; $('legs-card').hidden = !m;" in js and "$('tile-stop').hidden = !m;" in js
    assert 'id="pos-card"' not in html and "function renderPositions(" not in js and "$('ring-card').hidden = !m && !list.length;" in js
    assert "$('tile-equity').hidden = $('tile-unreal').hidden = $('tile-today').hidden = true;" in js
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert ".ring-card .status { flex:none; display:grid; grid-template-columns:repeat(2, minmax(0,1fr)); grid-auto-rows:1fr;" in css
    assert "$('eqperf-row').hidden" not in js   # Equity × Performance aparecem também no martingale
    assert "rc.appendChild(st)" in js and "$('mg-list').addEventListener('click', onClose)" in js
    assert 'id="ring-stats"' in html and html.index('class="kpis kpis-top"') < html.index('id="ring-stats"') < html.index('id="ring-card"')   # KPIs logo abaixo do saldo
    # pernas como cards: cabeçalho, escada em barra, régua com legenda fixa (sem rótulo ancorado), grade de métricas; perna vazia compacta
    for marker in ('class="leg-h', 'class="leg-ladder"', 'class="ruler-legend"', 'class="leg-grid"', 'class="leg wait"'):
        assert marker in js, marker
    assert "WebSocket de klines" not in js


def test_collect_health_has_no_klines_ws_line():
    """A linha "WebSocket de klines" saiu do card Saúde: o payload não traz mais `ws` e o badge
    "tudo ok" não depende dela (get_ws_stats da exchange nem é consultado)."""
    bot = _make_bot()
    bot.exchange = SimpleNamespace(get_ws_stats=lambda: (_ for _ in ()).throw(AssertionError("não devia consultar")),
                                   get_user_stream_stats=lambda: {"started": True, "error_count": 0})
    h = dashboard_data.collect_health(bot, {"paused": False})
    assert "ws" not in h and h["user_stream"]["started"] is True


def test_ring_card_badges_and_legs_list():
    """Anel da carteira (SVG com gradientes + badges por par) sempre aberto no topo; pernas e ações em "Pernas ativas"."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    ring = html.split('id="ring-card"')[1].split("</section>")[0]
    assert html.index('id="ring-card"') < html.index('class="status"')
    assert '<svg class="ring"' in ring and '<circle class="ring-track"' in ring and 'id="ring-segs"' in ring
    assert 'id="ring-center"' in ring and 'id="ring-state"' in ring and 'id="ring-list"' in ring
    assert "ring-badges" not in html and "linearGradient" not in ring   # sem etiquetas flutuando sobre o anel nem gradiente por fatia
    legs = html.split('id="legs-card"')[1].split("</section>")[0]
    assert "Posições abertas" in legs and 'id="legs-sum"' in legs and 'id="mg-list"' in legs
    assert 'id="legs-card"' in html.split('<div class="page" data-page="overview"')[1].split('<div class="page"')[0]
    for b in ("btn-pause", "btn-resume", "btn-close-all"):
        assert f'id="{b}"' in legs and html.count(f'id="{b}"') == 1
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    # anel: fatias com canto arredondado e vao fino, 5 cores em ordem fixa (o resto neutro), destaque no mouse/clique
    assert "function renderRing(" in js and "function ringSlice(a0, a1)" in js and "function ringFocus()" in js
    assert "const ringColor = (i) => `var(--ring-${i < RING_COLORS ? i + 1 : 'rest'})`;" in js and "RING_COLORS = 5" in js
    assert 'class="ring-row" data-symbol="${esc(p.symbol)}" aria-pressed="false"' in js   # legenda clicavel (teclado incluso)
    assert "ring-badge" not in js and "ring-mk" not in js and "i % 5" not in js           # cor nunca repete em ciclo
    assert "$('ring-card').addEventListener('pointerover'" in js and "if (e.pointerType !== 'mouse') return;" in js
    # Mesa: alocação monocromática (cor só em ganho/perda), rampa da tinta clara ao fundo; o claro inverte a rampa
    assert ":root { --ring-1:#E8EEF6; --ring-2:#AEB8C6; --ring-3:#7E8A9B; --ring-4:#566273; --ring-5:#3A4452; --ring-rest:#262E3A; }" in css
    assert ':root[data-theme="light"] { --ring-1:#121820;' in css and "#ring-segs.focus .ring-seg:not(.on) { opacity:.28; }" in css
    assert ".ring-seg { fill:var(--c); stroke:var(--c); stroke-width:8; stroke-linejoin:round;" in css and ".ring-seg.sel" not in css   # o par escolhido nao vira mais contorno tracejado
    assert '<circle class="ring-orbit" cx="160" cy="160" r="107"/>' in ring and "RING_RO = 147, RING_RI = 121" in js


def test_legs_drawdown_flag_ui_present():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    legs = html.split('id="legs-card"')[1].split("</section>")[0]
    assert 'id="legs-flag"' in legs and "4ª entrada" in legs and "6ª entrada" in legs
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "function legFlag(" in js and "const LEG_FLAG = " in js and "badge leg-flag" in js and "flag-${flag}" in js
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert ".leg.flag-warn" in css and ".leg.flag-bad" in css and ".legs-flag" in css


def test_legs_compact_mode_ui_present():
    """Posições: chips Compacto|Detalhado (aria-pressed), linha compacta por par com toque que expande uma perna
    (role=button + aria-expanded), ordenação por atenção e liquidação "—" quando 0/ausente/longe demais (>100%)."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    legs = html.split('id="legs-card"')[1].split("</section>")[0]
    for s in ('data-legs-mode="compact"', 'data-legs-mode="detailed"', ">Compacto<", ">Detalhado<", 'aria-pressed="true"'):
        assert s in legs, s
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "function renderLegs(" in js and "const LEGS_MODE_KEY = " in js and "function setLegsMode(" in js
    # Mesa: o modo compacto é o livro espelhado (LONG | par | SHORT); a escada de cada lado é o botão que abre, numa linha
    # embaixo do par, o card detalhado daquela perna (acordeão: legOpen); Detalhado abre todas
    assert 'class="leg-row" role="button" tabindex="0" aria-expanded="${open}"' in js and 'aria-expanded="true"' in js
    assert "legsMode === 'detailed' || legOpen === legKey(l)" in js and "card(l, legsMode !== 'detailed')" in js and "const byRisk = " in js
    assert '<table class="book">' in js and "<th colspan=\"5\" class=\"l\">LONG</th>" in js
    assert "function liqCell(" in js and "dist > 100 ? '—'" in js and "liqCell(pos.liquidation_price, pos.mark_price)" in js
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert ".leg.mini" in css and ".leg-pair" in css and "#mg-list.compact" in css and ".leg-pair > .leg.open" in css
    # celular: a linha compacta não herda o Fechar 100% do mobile.css nem o `.leg .pr-close { width:100% }` do card detalhado
    mobile = css.split("/* Celular: as duas pernas do par empilhadas")[1].split("}\n@media")[0]
    assert ".leg.mini .pr-close, .leg.mini .pr-close .btn-xs { width:auto; }" in mobile and ".leg.mini { flex-wrap:wrap; align-items:flex-end;" in mobile
    assert ".leg:not(.mini) .pr-close { grid-column:auto; width:100%; }" in css


def test_overview_chart_autorotate_chip_present():
    """Chip "auto 30s" ao lado do seletor do gráfico; o main.js alterna o par a cada OV_ROTATE_MS e desliga na escolha manual."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    head = html.split('id="ov-chart-card"')[1].split("</header>")[0]
    assert html.count('id="ov-rotate"') == 1 and 'class="chip on" id="ov-rotate"' in head and head.index('id="ov-sym"') < head.index('id="ov-rotate"')
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "const OV_ROTATE_MS = 30000" in js and "function ovRotateTick(" in js and "function ovRotate(" in js
    assert "setInterval(ovRotateTick, OV_ROTATE_MS)" in js and "document.hidden || !chart.hidden" in js and "syms.length < 2" in js
    assert "addEventListener('change', () => { ovRotate(false);" in js


def test_all_cards_start_closed_and_have_id_for_persistence():
    """Todo <details class="card"> nasce fechado (sem `open`) e tem id, para o localStorage lembrar o que o usuário abriu."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    tags = re.findall(r'<details class="card[^"]*"[^>]*>', html)
    assert len(tags) >= 8   # o Equity virou card fixo (Desempenho da carteira) na grade da visão geral
    assert not [t for t in tags if re.search(r"\bopen\b", t)]
    assert not [t for t in tags if 'id="' not in t]


def test_equity_range_defaults_to_all_and_overview_keeps_cards_closed():
    """Equity: a aba "Teste" (janela do forward test Donchian) saiu; "Tudo" é a padrão.
    Na visão geral (hash #overview) o eq-card não é aberto automaticamente: só páginas
    compostas apenas de cards recolhíveis abrem o primeiro."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    assert 'data-range="test"' not in html and "Teste</button>" not in html
    assert '<button class="chip on" role="tab" data-range="all" aria-selected="true">Tudo</button>' in html
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "chartRange: 'all'" in js and "range === 'test'" not in js
    assert "cards.every(c => c.tagName === 'DETAILS')" in js


def test_mobile_first_pwa_metas_hero_and_tabbar():
    """Celular: metas de PWA/iOS, hero no topo fixo, barra inferior com as mesmas páginas do menu lateral; login com input 16px."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    login = client.get("/login").data.decode()
    _login(client)
    html = client.get("/").data.decode()
    for page in (html, login):
        assert 'viewport-fit=cover' in page and 'name="apple-mobile-web-app-capable" content="yes"' in page
        assert 'rel="apple-touch-icon"' in page and 'rel="manifest"' in page
    assert 'id="hd-equity"' in html and 'id="hd-today"' in html
    tabbar = re.findall(r'<nav class="tabbar"[^>]*>(.*?)</nav>', html, re.S)[0]
    for page in re.findall(r'data-page="([^"]+)"', tabbar):
        assert f'<div class="page" data-page="{page}"' in html
    manifest = client.get("/static/manifest.webmanifest").get_json(force=True)
    assert manifest["orientation"] == "portrait"   # instalado no Android, não gira; o iPhone ignora
    icons = manifest["icons"]
    assert {i.get("purpose") for i in icons} == {None, "any", "maskable"}
    for icon in icons:   # existe, tem o tamanho declarado e é opaco (o iOS pinta transparência de preto)
        resp = client.get(icon["src"])
        assert resp.status_code == 200 and resp.data.startswith(b"\x89PNG"), icon["src"]
        width, height = (int.from_bytes(resp.data[i:i + 4], "big") for i in (16, 20))
        assert f"{width}x{height}" == icon["sizes"], icon["src"]
        assert resp.data[25] == 2 and b"tRNS" not in resp.data.split(b"IDAT")[0], icon["src"]   # RGB sem alfa
    css = open("trading_bot/web/static/css/login.css", encoding="utf-8").read()
    assert "font-size:16px" in css.split(".login-field input {")[1].split("}")[0]


def test_theme_toggle_applies_before_first_paint_and_never_follows_os():
    """Tema escuro (padrão, Ébano) ou claro só pelo botão (tradingbot-theme no localStorage, aplicado no
    <head> antes do primeiro paint); nunca pelo prefers-color-scheme do sistema. O login continua só escuro."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    login_page = client.get("/login").data
    _login(client)
    html = client.get("/").data
    assert b'<meta name="color-scheme" content="dark light">' in html
    assert html.index(b"tradingbot-theme") < html.index(b"</head>") and b'id="theme-toggle"' in html
    assert b"prefers-color-scheme" not in html and b"prefers-color-scheme" not in login_page
    # no login o tema salvo só vale na casca do celular; no computador ele continua sempre escuro
    assert login_page.index(b"<=500&&") < login_page.index(b"tradingbot-theme") < login_page.index(b"</head>") and login_page.count(b"tradingbot-theme") == 1
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    assert "prefers-color-scheme" not in css and 'color-scheme: dark' in css.split("[data-theme=")[0]
    assert 'color-scheme: light' in css.split('[data-theme="light"]')[1].split("}")[0]


def test_shell_sidebar_kpis_and_pages():
    """Shell CryptoZone: menu lateral com as páginas, 3 KPIs com sparkline, cada card existente dentro de
    uma única página (o main.js só troca o `hidden` das páginas; ids/rotas/APIs não mudam)."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    app.config["PLATFORM"].set_layout(1, "mesa")   # estrutura da Mesa; o padrão é Órbita
    _login(client)
    html = client.get("/").data.decode()
    assert 'id="sidebar"' in html and 'id="sidebar-toggle"' in html and 'id="sidebar-backdrop"' in html
    assert 'id="sidebar-collapse" type="button" aria-controls="sidebar" aria-expanded="true"' in html and 'nav-toggle' not in html   # menu recolhível (desktop), sem accordion
    assert "localStorage.getItem('orbe-side')" in html   # estado recolhido aplicado no <head>, antes do primeiro paint
    assert html.count('class="nav-item" href=') == 13 and html.count('title="') >= 14   # 13 itens (admin: + Clientes, Créditos, Usuários); nome no tooltip (rail só com ícones)
    assert 'href="#system" data-page="system" title="Sistema"' in html and 'href="#system/eng-card"' not in html   # Motor Donchian fica oculto fora do Donchian: um tile só
    pages = re.findall(r'<div class="page" data-page="([^"]+)"', html.split('<template id="app-tpl">')[0])   # o molde da casca de celular é inerte no computador
    assert pages == ["overview", "pnl", "sheet", "coins", "market", "fills", "tax", "sim", "accounts", "users", "clients", "credits", "system"]
    nav = html.split('<nav class="nav" id="nav">')[1].split("</nav>")[0]
    assert set(re.findall(r'data-page="([^"]+)"', nav)) == set(pages)
    # três seções com rótulo (Painel, Mercado, Administração), itens apontando para página/card existentes
    assert re.findall(r'data-group="([^"]+)"', nav) == ["main", "market", "admin"]
    for target in re.findall(r'data-target="([^"]+)"', nav):
        assert f'id="{target}"' in html, target
    assert html.count('class="page" data-page="overview"') == 1 and ' hidden' in re.findall(r'<div class="page" data-page="pnl"[^>]*>', html)[0]
    for k in ("equity", "margin", "unreal", "pnl", "funding"):
        assert f'id="kpi-{k}"' in html, k
    for k in ("equity", "pnl", "funding"):
        assert f'id="kpi-{k}-spark"' in html, k
    assert 'id="kpi-margin-bar"' in html and 'id="kpi-unreal-legs"' in html
    assert "Depósito" not in html and "Buy Coin" not in html   # conta de perpétuos, não spot
    # cada card segue existindo exatamente uma vez, agora dentro de uma página
    for i in ("ring-card", "legs-card", "status", "ft-card", "hold-card", "pnl-card", "eqperf-row", "sheet-card", "trades-card", "rdist-row", "eng-card", "health-card"):
        assert html.count(f'id="{i}"') == 1, i
    body = html.split("<main")[1]
    assert body.index('id="pnl-card"') > body.index('data-page="pnl"') and body.index('id="sheet-card"') > body.index('data-page="sheet"')
    assert client.get("/static/css/shell.css").status_code == 200
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "function showPage(" in js and "function renderKpis(" in js and "hashchange" in js
    assert "function futLine(" in js and js.count("${futLine(") == 1   # posições Donchian (linha extra da tabela); as pernas do martingale têm a própria grade


def test_live_always_carries_sheet_and_js_renders_it_without_runner():
    """Planilha CoinTech2u é estática: /api/live traz `sheet` (faixa da equity atual) mesmo sem runner
    do martingale, e o main.js renderiza o card sempre (o runner só acrescenta score e pares ativos)."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot(last_known_balance=320.0))
    client = app.test_client()
    _login(client)
    live = client.get("/api/live").get_json()
    assert live["martingale"] is None
    sheet = live["sheet"]
    assert sheet["rows"] and sheet["current"] == 1 and sheet["rows"][1][1] == 300   # $320 → faixa 300
    assert sheet["scores"] == {} and sheet["green"] and sheet["red"]
    html = client.get("/").data.decode()
    assert html.split('<template id="app-tpl">')[0].count('class="empty page-empty"') == 7
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "$('sheet-card').hidden = !sheet; renderSheet(sheet" in js and "function pageEmpties(" in js


def test_collect_positions_exposes_perp_fields_from_exchange():
    """Perpétuo: alavancagem, notional (qty × marca), margem, liquidação e ROE (P&L / margem) vêm da
    exchange; sem exchange ficam None (nunca inventa)."""
    known = {"ADAUSDT_LONG": {"symbol": "ADAUSDT", "side": "LONG", "entry_price": 0.50, "quantity": 100.0}}
    bot = _make_bot(known_positions=known)
    p = dashboard_data.collect_positions(bot)[0]
    assert p["leverage"] is None and p["liquidation_price"] is None and p["roe_percent"] is None
    assert p["margin_usd"] is None and p["notional"] == pytest.approx(50.0)   # qty × entrada sem marca
    bot.exchange = SimpleNamespace(get_open_positions=lambda: [
        {"symbol": "ADAUSDT", "side": "LONG", "quantity": 100.0, "entry_price": 0.50, "mark_price": 0.52,
         "unrealized_pnl": 2.0, "leverage": 20, "liquidation_price": 0.4761, "margin": 2.5}])
    p = dashboard_data.collect_positions(bot)[0]
    assert p["leverage"] == 20 and p["notional"] == pytest.approx(52.0) and p["margin_usd"] == 2.5
    assert p["liquidation_price"] == 0.4761 and p["roe_percent"] == pytest.approx(80.0)
    # exchange sem marginSize (Binance/OKX): margem = notional / alavancagem
    bot.exchange = SimpleNamespace(get_open_positions=lambda: [
        {"symbol": "ADAUSDT", "side": "LONG", "quantity": 100.0, "entry_price": 0.50, "mark_price": 0.50,
         "unrealized_pnl": 0.0, "leverage": 10}])
    p = dashboard_data.collect_positions(bot)[0]
    assert p["margin_usd"] == pytest.approx(5.0) and p["liquidation_price"] is None and p["roe_percent"] == 0.0


# ---------- Login por sessão ----------


def test_login_page_renders_form():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    r = app.test_client().get("/login?next=/x")
    assert r.status_code == 200
    assert b'autocomplete="username"' in r.data and b'autocomplete="current-password"' in r.data
    assert b'name="next" value="/x"' in r.data


def test_login_wrong_password_shows_error_and_logs(caplog):
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    with caplog.at_level("WARNING"):
        r = _login(client, pw="wrong")
    assert r.status_code == 200 and "Usuário ou senha inválidos" in r.get_data(as_text=True)
    assert client.get("/").status_code == 302
    msgs = [rec.getMessage() for rec in caplog.records if rec.levelname == "WARNING"]
    assert any("Login do dashboard falhou" in m and "'admin'" in m for m in msgs)
    assert not any("wrong" in m for m in msgs)


def test_login_success_redirects_to_next_and_grants_access():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    r = _login(client, next_="/?tab=pnl")
    assert r.status_code == 302 and r.headers["Location"] == "/?tab=pnl"
    assert client.get("/").status_code == 200
    assert client.get("/api/live").status_code == 200
    assert _post(client, "/api/control/pause", {}).status_code == 200
    cookie = client.get_cookie("session")
    assert cookie is not None and cookie.http_only and cookie.same_site == "Lax" and not cookie.secure
    assert cookie.expires is not None  # "lembrar-me": cookie persistente (30 dias)


def test_login_ignores_absolute_next():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    for bad in ("https://evil.example/", "//evil.example/x", "/\\evil.example", "javascript:alert(1)"):
        client = app.test_client()
        r = _login(client, next_=bad)
        assert r.status_code == 302 and r.headers["Location"] == "/", bad


def test_login_requires_csrf_token():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    r = client.post("/login", data={"username": "admin", "password": "secret", "csrf": "forged"})
    assert r.status_code == 400
    assert client.get("/").status_code == 302


def test_api_without_auth_is_401_json():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    r = client.get("/api/live")
    assert r.status_code == 401 and r.get_json()["ok"] is False
    assert client.post("/api/control/pause").status_code == 401


def test_login_cookie_is_session_only_unless_remember():
    """Sem 'remember' o cookie morre com o navegador; com ele ganha Expires/Max-Age."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    client.get("/login")
    r = client.post("/login", data={"username": "admin", "password": "secret", "csrf": _csrf(client), "next": "/"})
    cookie = r.headers.get("Set-Cookie", "")
    assert r.status_code == 302 and "session=" in cookie
    assert "Expires=" not in cookie and "Max-Age=" not in cookie
    r = _login(app.test_client())  # helper manda remember=1
    cookie = r.headers.get("Set-Cookie", "")
    assert "Expires=" in cookie  # Werkzeug emite só Expires (sem Max-Age) p/ sessão permanente
    # A página de login nasce com o "manter conectado" desmarcado.
    assert b'name="remember" value="1" checked' not in client.get("/login").data


def test_logout_clears_session():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    assert client.get("/").status_code == 200
    # Sem CSRF o logout é ignorado (SameSite=Lax + token).
    client.post("/logout", data={})
    assert client.get("/").status_code == 200
    r = client.post("/logout", data={"csrf": _csrf(client)})
    assert r.status_code == 302 and r.headers["Location"] == "/login"
    assert client.get("/").status_code == 302


def test_login_rate_limit_blocks_sixth_attempt():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    for _ in range(5):
        assert _login(client, pw="wrong").status_code == 200
    r = _login(client, pw="secret")  # até a senha certa é barrada
    assert r.status_code == 429 and "Muitas tentativas" in r.get_data(as_text=True)
    assert client.get("/").status_code == 302


def test_login_rate_limit_uses_forwarded_for_only_with_trust_proxy(monkeypatch):
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    for _ in range(5):
        _login(client, pw="wrong", headers={"X-Forwarded-For": "10.0.0.1"})
    # Sem TRUST_PROXY o header é ignorado: o IP real (test client) já está bloqueado.
    assert client.post("/login", data={"username": "admin", "password": "secret", "csrf": _csrf(client)}, headers={"X-Forwarded-For": "10.0.0.2"}).status_code == 429

    monkeypatch.setattr(global_config, "DASHBOARD_TRUST_PROXY", True, raising=False)
    app2, _ = create_app(_make_bot())
    client2 = app2.test_client()
    for _ in range(5):
        _login(client2, pw="wrong", headers={"X-Forwarded-For": "10.0.0.1"})
    assert client2.post("/login", data={"username": "admin", "password": "wrong", "csrf": _csrf(client2)}, headers={"X-Forwarded-For": "10.0.0.1"}).status_code == 429
    # outro IP e outro usuário: passa (o mesmo usuário de outro IP continua bloqueado: limite também por nome)
    assert client2.post("/login", data={"username": "outro", "password": "wrong", "csrf": _csrf(client2)}, headers={"X-Forwarded-For": "10.0.0.2"}).status_code == 200


def test_socket_rejects_connection_without_session():
    from trading_bot.web.app import create_app
    app, socketio = create_app(_make_bot())
    anon = socketio.test_client(app)
    assert anon.is_connected() is False
    flask_client = app.test_client()
    _login(flask_client)
    logged = socketio.test_client(app, flask_test_client=flask_client)
    assert logged.is_connected() is True
    assert any(e["name"] == "snapshot" for e in logged.get_received())


# ---------- Controls ----------


def test_pause_sets_paused_true():
    from trading_bot.web.app import create_app
    bot = _make_bot(paused=False)
    app, _ = create_app(bot)
    client = _logged(app)
    r = _post(client, "/api/control/pause", {})
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "paused": True}
    assert bot.paused is True


def test_resume_sets_paused_false(caplog):
    from trading_bot.web.app import create_app
    bot = _make_bot(paused=True)
    app, _ = create_app(bot)
    client = _logged(app)
    with caplog.at_level("WARNING"):
        r = _post(client, "/api/control/resume", {})
    assert r.status_code == 200
    assert bot.paused is False
    # filtra pela mensagem: threads de fundo (ex.: restart do user stream) podem logar WARNING antes
    assert any("Bot retomado via dashboard /api/control/resume" in r.getMessage() for r in caplog.records if r.levelname == "WARNING")


def test_close_all_invokes_bot_method_with_reason():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    app, _ = create_app(bot)
    client = _logged(app)
    r = _post(client, "/api/control/close_all", {"reason": "test reason"})
    assert r.status_code == 200
    bot._close_all_positions_daily_target.assert_called_once_with("test reason")


def _close_position(client, symbol, body):
    return _post(client, f"/api/positions/{symbol}/close", body)


def _drain_bot():
    bot = _make_bot()
    r = bot.martingale = SimpleNamespace(pairs={"ADAUSDT": {}, "BNBUSDT": {}}, drain={"BNBUSDT"}, swaps={}, _announce=MagicMock(), rotation=MagicMock(),
                                         _can_add=lambda s: True, swap_refusal=lambda s: "está bloqueada na página Moedas" if s == "LINKUSDT" else "")
    r.drop_swap = lambda s: r.swaps.pop(s, None)
    bot.exchange = SimpleNamespace()
    bot.save_state = MagicMock()
    return bot


def test_drain_route_admin_csrf_symbol_and_persist():
    """Drenar/Manter pelo painel: on/off altera runner.drain, grava o state na hora e anuncia; símbolo fora de
    runner.pairs → 400; sem CSRF → 400."""
    from trading_bot.web.app import create_app
    bot = _drain_bot()
    app, _ = create_app(bot)
    client = app.test_client()
    _login(client)
    assert client.post("/api/control/drain", json={"symbol": "ADAUSDT", "on": True}).status_code == 400   # sem CSRF
    r = _post(client, "/api/control/drain", {"symbol": "ADAUSDT", "on": True})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "symbol": "ADAUSDT", "on": True, "draining": ["ADAUSDT", "BNBUSDT"]}
    assert bot.martingale.drain == {"ADAUSDT", "BNBUSDT"} and bot.save_state.call_count == 1
    assert "ADAUSDT entrou na drenagem" in bot.martingale._announce.call_args[0][0]
    r = _post(client, "/api/control/drain", {"symbol": "bnbusdt", "on": False})   # símbolo normalizado
    assert r.status_code == 200 and r.get_json()["draining"] == ["ADAUSDT"]
    assert bot.martingale.drain == {"ADAUSDT"} and bot.save_state.call_count == 2
    assert _post(client, "/api/control/drain", {"symbol": "XRPUSDT", "on": True}).status_code == 400
    assert _post(client, "/api/control/drain", {}).status_code == 400
    assert bot.martingale.drain == {"ADAUSDT"}


def test_drain_route_only_owner_and_no_runner_409():
    from trading_bot.web.app import create_app
    bot = _drain_bot()
    app, _ = create_app(bot)
    app.config["PLATFORM"].create_user("maria", "senha-forte")
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    assert _post(maria, "/api/control/drain?account=1", {"symbol": "ADAUSDT", "on": True}).status_code == 404   # conta alheia é invisível
    assert app.test_client().post("/api/control/drain", json={"symbol": "ADAUSDT", "on": True}).status_code == 401
    assert bot.martingale.drain == {"BNBUSDT"}
    del bot.martingale   # conta sem martingale (ex.: Donchian) → 409
    admin = app.test_client()
    _login(admin)
    assert _post(admin, "/api/control/drain", {"symbol": "ADAUSDT", "on": True}).status_code == 409


def test_swap_route_reserves_the_chosen_coin_and_drain_off_cancels():
    """Trocar pelo painel: aceita ETH ou ETHUSDT, drena a atual e guarda o destino; pedir de novo muda; Manter/Cancelar desfaz,
    inclusive depois de a antiga fechar. Moeda recusada, repetida, vazia ou de fora volta 400 com o motivo e nada muda."""
    from trading_bot.web.app import create_app
    bot = _drain_bot()
    app, _ = create_app(bot)
    client = app.test_client()
    _login(client)
    url, r = "/api/control/swap", bot.martingale
    assert client.post(url, json={"symbol": "ADAUSDT", "to": "ETH"}).status_code == 400 and not r.swaps     # sem CSRF
    ok = _post(client, url, {"symbol": "adausdt", "to": "eth"})
    assert ok.status_code == 200 and ok.get_json() == {"ok": True, "symbol": "ADAUSDT", "to": "ETHUSDT", "draining": ["ADAUSDT", "BNBUSDT"]}
    assert r.swaps == {"ADAUSDT": "ETHUSDT"} and bot.save_state.call_count == 1 and "ADAUSDT → ETHUSDT" in r._announce.call_args[0][0]
    for body, why in (({"symbol": "ADAUSDT", "to": "LINK"}, "bloqueada"), ({"symbol": "ADAUSDT", "to": "BNB"}, "já opera"), ({"symbol": "ADAUSDT"}, "escolha a moeda"),
                      ({"symbol": "BNBUSDT", "to": "ETH"}, "destino de outra troca"), ({"symbol": "ADAUSDT", "to": "NADA"}, "fora das moedas"), ({"symbol": "XRPUSDT", "to": "ETH"}, "par ativo")):
        bad = _post(client, url, body)
        assert bad.status_code == 400 and why in bad.get_json()["error"], (body, bad.get_json())
    assert r.swaps == {"ADAUSDT": "ETHUSDT"} and bot.save_state.call_count == 1
    assert _post(client, url, {"symbol": "ADAUSDT", "to": "LTCUSDT"}).status_code == 200 and r.swaps == {"ADAUSDT": "LTCUSDT"}
    r.pairs.pop("ADAUSDT")                                                      # fechou e a escolhida ainda não entrou
    assert _post(client, "/api/control/drain", {"symbol": "ADAUSDT", "on": True}).status_code == 400
    assert _post(client, "/api/control/drain", {"symbol": "ADAUSDT", "on": False}).status_code == 200
    assert r.swaps == {} and r.drain == {"BNBUSDT"}


def test_swap_route_only_owner_and_no_runner_409():
    from trading_bot.web.app import create_app
    bot = _drain_bot()
    app, _ = create_app(bot)
    app.config["PLATFORM"].create_user("maria", "senha-forte")
    maria, admin, body = app.test_client(), app.test_client(), {"symbol": "ADAUSDT", "to": "ETH"}
    _login(maria, user="maria", pw="senha-forte")
    assert _post(maria, "/api/control/swap?account=1", body).status_code == 404
    assert app.test_client().post("/api/control/swap", json=body).status_code == 401
    assert bot.martingale.swaps == {} and bot.martingale.drain == {"BNBUSDT"}
    del bot.martingale
    _login(admin)
    assert _post(admin, "/api/control/swap", body).status_code == 409


def test_overview_tables_have_filters_sort_and_drain_button():
    """Posições/Watchlist: chips + busca + cabeçalhos ordenáveis (th[data-sort] como o histórico); coluna Drenagem só
    pro admin; JS usa um único helper tableView; Trocar/Drenar são um bloco só, usado na Órbita, na Mesa e no celular."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    app.config["PLATFORM"].create_user("maria", "senha-forte")
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    hold = html.split('id="hold-card"')[1].split("</section>")[0]
    watch = html.split('id="watch-card"')[1].split("</section>")[0]
    assert 'id="hold-filters"' in hold and 'id="hold-q"' in hold and [m for m in re.findall(r'data-f="([^"]*)"', hold)] == ["", "LONG", "SHORT"]
    assert [m for m in re.findall(r'data-sort="([^"]+)"', hold)] == ["symbol", "pnl", "roe", "notional", "age"]
    # Drenagem saiu da tabela (oculta com martingale, onde o botão faz sentido) e foi para o card das escadas
    assert 'id="hold-drain-h"' not in html and 'colspan="8"' in hold and 'id="hold-note" hidden' in hold
    assert 'id="watch-filters"' in watch and 'id="watch-q"' in watch and [m for m in re.findall(r'data-f="([^"]*)"', watch)] == ["", "active", "green", "yellow", "red"]
    assert [m for m in re.findall(r'data-sort="([^"]+)"', watch)] == ["symbol", "last", "change", "star"]
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    assert 'data-role="admin"' in html and 'data-role="admin"' not in maria.get("/").data.decode()
    js = client.get("/static/js/main.js").data.decode()
    legs_js = js.split("function renderLegs(")[1].split("// ───────── Anel da carteira")[0]
    exit_js = js.split("function exitButtons(")[1].split("\n    }")[0]   # os mesmos botões nos dois layouts e na folha do celular
    assert "if (!accountHasBot() || observer ||" in exit_js and "data-drain=" in exit_js and "data-swap=" in exit_js
    assert "${exitBar(m, sym)}" in legs_js and '<div class="le-b">${exitButtons(m, sym)}</div>' in legs_js   # Órbita: faixa; Mesa: centro do par
    assert "for (const id of ['mg-list', 'legs-swap']) { $(id).addEventListener('click', onDrain); $(id).addEventListener('click', onSwap); }" in js
    assert 'id="legs-swap" hidden' in html and "apiPost('/api/control/swap', { symbol: sym, to: v.sc })" in js
    assert js.count("function tableView(") == 1 and "tableView('hold'" in js and "tableView('watch'" in js
    assert "data-drain=" in js and "'/api/control/drain'" in js and "...drainAsk(mgOf(state.live), sym, on)" in js and not re.search(r"(?<![\w.])confirm\(", js) and "'Cancelar' : off ? 'Manter' : 'Drenar'" in js
    assert '<span class="badge warn">drenando</span>' in js
    assert ".slice(0, Math.max(8, a.length))" in js.split("const watchSyms = ")[1].split("\n")[0] and "watchFilter(s, v.f)" in js   # corte depois do filtro
    css = client.get("/static/css/shell.css").data.decode()
    assert ".tfilt" in css and ".tsearch" in css


def test_close_position_requires_matching_confirm():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    app, _ = create_app(bot)
    client = _logged(app)
    for body in ({}, {"confirm": "ETHUSDT"}):
        r = _close_position(client, "BTCUSDT", body)
        assert r.status_code == 400 and r.get_json()["ok"] is False
    bot.close_position_manual.assert_not_called()


def test_close_position_rejects_symbol_not_open():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    bot.close_position_manual = MagicMock(side_effect=LookupError("BTCUSDT não tem posição aberta"))
    app, _ = create_app(bot)
    r = _close_position(_logged(app), "BTCUSDT", {"confirm": "BTCUSDT"})
    assert r.status_code == 404 and "BTCUSDT" in r.get_json()["error"]


def test_close_position_calls_bot_with_symbol_and_manual_reason():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    app, _ = create_app(bot)
    r = _close_position(_logged(app), "BTCUSDT", {"confirm": "BTCUSDT"})
    body = r.get_json()
    assert r.status_code == 200 and body.pop("server_time") and body == {"ok": True, "symbol": "BTCUSDT", "note": ""}
    bot.close_position_manual.assert_called_once_with("BTCUSDT", "Manual (dashboard)", side=None)


def test_live_server_time_is_taken_before_reading_positions(monkeypatch):
    """O painel solta o botão Fechar comparando server_time com a hora do fechamento: leitura começada antes não conta."""
    from trading_bot.web import data
    read_at = []
    monkeypatch.setattr(data, "collect_positions", lambda bot: read_at.append(datetime.utcnow()) or [])
    live = data.collect_live(_make_bot())
    assert datetime.fromisoformat(live["server_time"].rstrip("Z")) <= read_at[0]


def test_close_position_passes_side_and_rejects_bad_side():
    """Hedge: LONG e SHORT do mesmo símbolo; o dashboard manda o lado da perna que o usuário clicou."""
    from trading_bot.web.app import create_app
    bot = _make_bot()
    app, _ = create_app(bot)
    r = _close_position(_logged(app), "ADAUSDT", {"confirm": "ADAUSDT", "side": "SHORT"})
    assert r.status_code == 200
    bot.close_position_manual.assert_called_once_with("ADAUSDT", "Manual (dashboard)", side="SHORT")
    r = _close_position(_logged(app), "ADAUSDT", {"confirm": "ADAUSDT", "side": "both"})
    assert r.status_code == 400 and bot.close_position_manual.call_count == 1


def test_close_answers_tell_what_may_be_left():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    bot.close_position_manual = MagicMock(return_value="pode restar uma parte")
    bot._close_all_positions_daily_target.return_value = "não fecharam: ADAUSDT LONG"
    client = _logged(create_app(bot)[0])
    r = _close_position(client, "BTCUSDT", {"confirm": "BTCUSDT"})
    assert r.status_code == 200 and r.get_json()["note"] == "pode restar uma parte"
    r = _post(client, "/api/control/close_all", {})
    assert r.status_code == 502 and r.get_json()["error"] == "não fecharam: ADAUSDT LONG"


def test_close_position_reports_unconfirmed_close():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    bot.close_position_manual = MagicMock(return_value=False)
    app, _ = create_app(bot)
    r = _close_position(_logged(app), "BTCUSDT", {"confirm": "BTCUSDT"})
    assert r.status_code == 502 and r.get_json()["ok"] is False


def test_close_all_returns_500_when_bot_method_fails():
    from trading_bot.web.app import create_app
    bot = _make_bot()
    bot._close_all_positions_daily_target = MagicMock(side_effect=RuntimeError("boom"))
    app, _ = create_app(bot)
    client = _logged(app)
    r = _post(client, "/api/control/close_all", {})
    assert r.status_code == 500
    payload = r.get_json()
    assert payload["ok"] is False


def test_control_endpoints_require_auth():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    assert client.post("/api/control/pause").status_code == 401
    assert client.post("/api/control/resume").status_code == 401
    assert client.post("/api/control/close_all").status_code == 401


# ---------- Coletor de dados ----------


def test_collect_summary_liquidation_is_account_level_cushion(monkeypatch):
    """summary.liquidation = quanto a equity pode cair até a margem de manutenção (liquidação da CONTA em margem cruzada);
    None quando a corretora não informa a manutenção. O painel mostra isso no lugar do preço de liquidação por posição."""
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)
    bot = _make_bot(initial_capital=100.0, last_known_balance=120.0, total_pnl=20.0)
    bot.exchange = SimpleNamespace(
        get_daily_pnl_from_binance=lambda: {"total": 0.0}, get_open_positions=lambda: [],
        get_account_info=lambda: {"wallet_balance": 120.0, "unrealized_pnl": -20.0, "maintenance_margin": 5.0},
    )
    liq = dashboard_data.collect_summary(bot)["liquidation"]
    assert liq == {"maintenance_margin": 5.0, "cushion_usd": 95.0, "cushion_pct": 95.0}   # equity 100 − manutenção 5
    other = _make_bot(initial_capital=100.0, last_known_balance=120.0, total_pnl=20.0)
    other.exchange = SimpleNamespace(
        get_daily_pnl_from_binance=lambda: {"total": 0.0}, get_open_positions=lambda: [],
        get_account_info=lambda: {"wallet_balance": 120.0, "unrealized_pnl": -20.0},
    )
    assert dashboard_data.collect_summary(other)["liquidation"] is None
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert "const lq = s.liquidation, tl = $('tile-liq'); tl.hidden = !lq || !positions.length;" in js
    assert 'id="tile-liq" hidden' in html and "Distância até a liquidação" in html


def test_numbers_use_brazilian_format_everywhere_in_js():
    """Preços e quantidades saíam em en-US ("1,455.7", "68,889.7") ao lado de valores em pt-BR ("$14.752,08")."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "'en-US'" not in js and js.count("toLocaleString('pt-BR'") >= 4
    price = js.split("price(v) {")[1].split("\n")[0]
    assert "toLocaleString('pt-BR'" in price


def test_risk_panel_sits_right_below_the_balance_cards():
    """Painel de risco no topo da visão geral: queda atual contra o limite, margem em uso e distância até a liquidação
    da conta (+ stop de portfólio com martingale), cada um com barra. Esses números saíram da linha de tiles e do card
    "Margem em uso" (um lugar por número); "Desde o início" virou card do topo; a linha de tiles some se ficar vazia."""
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert html.index('class="kpis kpis-top"') < html.index('id="risk-card"') < html.index('id="ring-stats"') < html.index('<div class="ov-grid">') < html.index('id="report-card"')   # resumo de ontem é leitura: abaixo da grade
    risk = html.split('id="risk-card"')[1].split("</section>")[0]
    assert [m for m in re.findall(r'<span class="tl">([^<{]+)\{\{ info\(', risk)] == ["Queda desde o maior saldo", "Margem em uso", "Distância até a liquidação", "Stop da conta"]
    for i in ("st-dd", "st-dd-of", "st-dd-f", "st-dd-w", "rk-dd-m", "rk-margin", "rk-margin-f", "rk-margin-m", "st-liq", "st-liq-f", "rk-liq-m", "st-stop", "st-stop-f", "rk-stop-m"):
        assert f'id="{i}"' in risk and html.count(f'id="{i}"') == 1, i
    assert 'id="tile-liq" hidden' in risk and 'id="tile-stop" hidden' in risk and risk.count('role="progressbar"') == 4
    status = html.split('id="status"')[1].split("</section>")[0]
    assert "Queda desde o pico" not in status and "Desde o início" not in status and 'id="st-net"' not in html
    assert 'id="kpi-net"' in html and "const netEl = $('kpi-net');" in js and "setTile('st-net'" not in js
    assert "function riskMeter(id, pct, level) {" in js
    assert "`/ stop aos ${stopLimit(st)}`" in js and "riskMeter('rk-dd-m', k, lv);" in js
    assert "riskMeter('rk-liq-m', 100 - lq.cushion_pct," in js and "riskMeter('rk-margin-m', pct, mLevel);" in js and "riskMeter('rk-stop-m'," in js
    assert ".status-row:not(:has(.tile:not([hidden]))) { display:none; }" in css and ".risk .meter.hot i { background:var(--bad); }" in css


def test_charts_and_loose_numbers_use_brazilian_format():
    """Eixos dos gráficos (Chart.js e velas), rótulos das linhas de preço e valores da planilha saíam em formato
    americano ("$10000", "0.44800", "15.31 ciclos/dia") ao lado do resto em pt-BR."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert js.count("callback: v => '$' + fmt.num(v, 0) }") == 1 and "Number(v).toFixed(0) }" not in js
    assert "callback: v => (inBrl() ? 'R$ ' : '$') + fmt.num(fmt.cur(v), 0) }" in js   # eixo do saldo segue o toggle R$
    assert "localization: { locale: 'pt-BR', priceFormatter: (v) => fmt.num(v, g.dec) }" in js and "g.dec = dec;" in js
    assert ".toFixed(4)} USDT" not in js and "fmt.num(Math.abs(l.unrealized_pnl_usd), 4)} USDT" in js
    assert "flat(v) {" in js and "$${r.stop}" not in js and "$${pj.next_bank}" not in js and "$${nxt[1]}" not in js
    assert "function mmdd(v) { const s = String(this.getLabelForValue(v));" in js   # eixo de datas em dia/mês
    from trading_bot.web import simulation
    assert simulation._num(15.31) == "15,31" and simulation._num(1680) == "1.680" and simulation._num(20.5) == "20,5"


def test_no_text_below_12px_and_top_cards_never_clip():
    """Texto de apoio vivia em 10–11,5px; o piso agora é 12px (só letras dentro de ícones ficam menores). Os 4 cards
    do topo viram 2×2 antes de ficarem estreitos demais para o valor (cortava com e sem o menu lateral)."""
    import re as _re
    keep = (".cell-coin .coin", ".ai-avatar", ".pnl-cal .day b { font-size:9.5px")
    for name in ("style.css", "shell.css"):
        for line in open(f"trading_bot/web/static/css/{name}", encoding="utf-8").read().split("\n"):
            for m in _re.finditer(r"font-size:(\d+(?:\.\d+)?)px", line):
                rule = line[line.rfind("}", 0, m.start()) + 1:m.end()]
                assert float(m.group(1)) >= 12 or any(k in rule for k in keep), (name, rule)
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    shell = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert "small { font-size:max(12px, .86em); }" in css
    assert "@media (max-width: 980px), (min-width: 1101px) and (max-width: 1220px) { .kpis-top { grid-template-columns:repeat(2, minmax(0,1fr)); } }" in shell
    # celular estreito: 2×2 compacto (sem ícone nem frase), para o resumo caber na primeira tela
    assert ".kpis-top { grid-template-columns:1fr; }" not in shell
    assert "    .kpis-top .kpi-ic, .kpis-top .kpi-s { display:none; }" in shell.split("@media (max-width: 480px) {")[-1]
    kpi_s = [line for line in shell.split("\n") if line.startswith(".kpi-s {")][0]
    assert "white-space:normal" in kpi_s and "ellipsis" not in kpi_s   # subtítulo quebra, nunca "…"
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "const tickFont = { family: MONO, size: 12 };" in js


def test_panel_copy_is_portuguese_and_each_number_has_one_place():
    """Termos em inglês fora de tabela (trades, win rate, open interest, fees, snapshot, watchlist…) e números repetidos
    (saldo atual no gráfico, contagem de posições no tile, nº de operações em três lugares) saíram."""
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    for term in ("Trades por semana", "Drawdown máximo", "funding pagos", "Open interest", "Watchlist da estratégia", "<h2>Trades</h2>",
                 "Win rate", "Profit factor", ">Notional<", ">Fee<", "fees da corretora", "e fills direto"):
        assert term not in html, term
    for term in ("trade(s)", "win rate", "dia(s) com snapshot", "fees da corretora", "IC 95%", "(bootstrap)", "% notional", "equity bruto"):
        assert term not in js, term
    # um lugar por número
    assert "`Partindo de ${fmt.money(first.y)} em ${fmt.dateTime(first.x)}" in js and "a ${fmt.money(last.y)} (" not in js
    assert "$('tile-pos').hidden = !max;" in js and 'id="tile-pos" hidden' in html
    assert "'dividida por par'" in js and "operações fechadas · taxas" not in js and "financiamento acumulado ${" not in js
    assert "$('hold-total-w').hidden = !pos.length;" in js and 'id="hold-total-w"' in html
    assert "const multiStrat = new Set(rows.map(t => t.strategy_type)).size > 1;" in js   # sem "martingale_hedge" em toda linha
    from trading_bot.web import forward_test
    src = open(forward_test.__file__, encoding="utf-8").read()
    assert "IC 95%" not in src and "com 95% de confiança, o resultado médio por operação é positivo" in src


def test_collect_summary_includes_kpis(monkeypatch):
    """Summary com fonte Binance (mockada). Testnet sem SIMULATED_BALANCE_USD
    significa equity = wallet + unrealized."""
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)
    bot = _make_bot(initial_capital=100.0, last_known_balance=120.0, total_pnl=20.0)
    bot.exchange = SimpleNamespace(
        get_daily_pnl_from_binance=lambda: {"total": 5.0},
        get_account_info=lambda: {"wallet_balance": 120.0, "unrealized_pnl": 2.0},
        get_open_positions=lambda: [],
    )
    summary = dashboard_data.collect_summary(bot)
    assert summary["initial_capital"] == 100.0
    # total_pnl agora é ACUMULADO: sem trade_store cai no bot_total_pnl (20.0)
    # + unrealized (2.0) = 22.0. (Antes usava só o realizado do DIA e zerava.)
    assert summary["total_pnl"] == 22.0
    # P&L HOJE continua sendo o realizado diário da Binance
    assert summary["daily_pnl"] == 5.0
    assert summary["unrealized_pnl"] == 2.0
    # Equity = wallet + unrealized = 122.0 (não-simulado, inalterado)
    assert summary["last_balance"] == 122.0
    # Bot counters preservados pra debug
    assert summary["bot_total_pnl"] == 20.0
    assert summary["paused"] is False
    assert summary["running"] is True
    assert summary["environment"] == "testnet"
    assert summary["exchange"] == exchange_label(global_config)


def test_income_since_sums_by_type_caches_and_falls_back(monkeypatch):
    """Helper único do "desde o início": filtra REALIZED_PNL/FUNDING_FEE/COMMISSION (TRANSFER fora) a partir de
    `since` (piso PNL_SINCE_UTC), 1 chamada por conta a cada 5 min; None sem since, sem método ou com erro (1 WARNING)."""
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "", raising=False)
    dashboard_data._income_cache.clear()
    calls = []

    def hist(**kw):
        calls.append(kw)
        return [_inc(1_000, "REALIZED_PNL", 5.0), _inc(2_000, "COMMISSION", -0.5), _inc(3_000, "FUNDING_FEE", -0.1), _inc(4_000, "TRANSFER", 100.0)]
    ex = SimpleNamespace(get_income_history=hist)
    rows = dashboard_data.income_since(ex, 1_000)
    assert calls == [{"limit": 5000, "start_time": 1_000, "raise_errors": True}]
    assert dashboard_data.income_totals(rows) == pytest.approx({"trades": 5.0, "funding": -0.1, "commission": -0.5, "net": 4.4})
    assert dashboard_data.income_totals(rows, 2_000)["net"] == pytest.approx(-0.6)
    assert dashboard_data.income_since(ex, 1_000) is rows and len(calls) == 1          # cache por conta
    assert dashboard_data.income_since(ex, None) is None and dashboard_data.income_since(SimpleNamespace(), 1_000) is None
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "1970-01-01T00:00:02Z", raising=False)
    assert dashboard_data.income_since(ex, 1_000) is not rows and calls[-1]["start_time"] == 2_000   # piso do reset de banca

    def boom(**kw):
        raise RuntimeError("bills off")
    assert dashboard_data.income_since(SimpleNamespace(get_income_history=boom), 1_000) is None


def test_collect_summary_capital_and_since_start_from_exchange_statement(monkeypatch):
    """Capital inicial exibido = wallet − extrato desde o início; P&L total = equity − esse capital; funding/taxas
    acumulados do mesmo extrato. O bot_state (initial_capital=100) só vale sem extrato."""
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "", raising=False)
    dashboard_data._income_cache.clear()
    bot = _make_bot(initial_capital=100.0)
    bot.account_created_ms = 1_000
    bot.exchange = SimpleNamespace(
        get_daily_pnl_from_binance=lambda: {"total": 5.0},
        get_account_info=lambda: {"wallet_balance": 120.0, "unrealized_pnl": 2.0},
        get_income_history=lambda **kw: [_inc(1_500, "REALIZED_PNL", 30.0), _inc(1_600, "COMMISSION", -1.0), _inc(1_700, "FUNDING_FEE", 0.5),
                                         _inc(1_800, "TRANSFER", 50.0)],
    )
    s = dashboard_data.collect_summary(bot)
    assert s["since_start"] == pytest.approx({"trades": 30.0, "funding": 0.5, "commission": -1.0, "net": 29.5, "from": s["since_start"]["from"]})
    assert s["since_start"]["from"].startswith("1970-01-01T00:00:01")
    assert s["initial_capital"] == pytest.approx(90.5) and s["total_pnl"] == pytest.approx(31.5) and s["last_balance"] == 122.0
    assert s["roi_percent"] == pytest.approx(31.5 / 90.5 * 100, abs=1e-3)
    assert s["funding_fee_total"] == 0.5 and s["commission_total"] == -1.0
    # fallback: extrato indisponível → bot_state/DB como antes, sem quebrar
    bot.exchange.get_income_history = lambda **kw: (_ for _ in ()).throw(RuntimeError("off"))
    dashboard_data._income_cache.clear()
    s = dashboard_data.collect_summary(bot)
    assert s["since_start"] is None and s["initial_capital"] == 100.0 and s["total_pnl"] == 22.0


def test_collect_summary_daily_pnl_breakdown(monkeypatch):
    """Subtítulo do card "Realizado hoje": parcelas por tipo somam o total."""
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)
    bot = _make_bot()
    bot.exchange = SimpleNamespace(
        get_daily_pnl_from_binance=lambda: {"total": 0.31, "realized_pnl": 0.35, "funding_fee": -0.02, "commission": -0.02},
        get_account_info=lambda: {"wallet_balance": 120.0, "unrealized_pnl": 0.0},
        get_open_positions=lambda: [],
    )
    summary = dashboard_data.collect_summary(bot)
    assert summary["daily_pnl_breakdown"] == {"trades": 0.35, "funding": -0.02, "commission": -0.02}
    assert sum(summary["daily_pnl_breakdown"].values()) == pytest.approx(summary["daily_pnl"])


def test_collect_summary_uses_simulated_cap_in_testnet(monkeypatch):
    """Com SIMULATED_BALANCE_USD ativo, equity = cap + ACUMULADO + unrealized.

    Antes somava só o realizado do DIA (zerava na virada). Agora soma o
    acumulado (sem trade_store, cai no bot_total_pnl=10.0 default)."""
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 130.0, raising=False)
    bot = _make_bot(initial_capital=130.0)  # total_pnl default = 10.0
    bot.exchange = SimpleNamespace(
        get_daily_pnl_from_binance=lambda: {"total": 1.5},
        get_account_info=lambda: {"wallet_balance": 130.0, "unrealized_pnl": -0.20},
        get_open_positions=lambda: [],
    )
    summary = dashboard_data.collect_summary(bot)
    # 130 (cap) + 10.0 (acumulado) - 0.20 (unrealized) = 139.80
    assert summary["last_balance"] == pytest.approx(139.80, abs=0.001)


def test_collect_positions_serializes_known_positions():
    positions = {
        "BTCUSDT_LONG": {
            "symbol": "BTCUSDT",
            "side": "LONG",
            "entry_price": 50000.0,
            "quantity": 0.01,
            "strategy_name": "trend_strong",
            "strategy_type": "trend_signal",
            "custom_stop_loss": 49000.0,
            "custom_take_profit": 51000.0,
            "trailing_activation_pct": 0.7,
            "trailing_distance_pct": 0.4,
        }
    }
    bot = _make_bot(known_positions=positions)
    out = dashboard_data.collect_positions(bot)
    assert len(out) == 1
    p = out[0]
    assert p["symbol"] == "BTCUSDT"
    assert p["side"] == "LONG"
    assert p["entry_price"] == 50000.0
    assert p["trailing_activation_pct"] == 0.7


def test_collect_positions_exposes_effective_trailing_from_bot(monkeypatch):
    """NEAR 16/10: o painel mostrava 'trail 0.7/0.4%' (toFixed(1) de 0.7311/0.40,
    os valores ATR) e parecia o fallback do .env. O snapshot traz os MESMOS
    valores que o bot usa (_get_position_trailing_params), e o .env só quando a
    posição não tem ATR."""
    from trading_bot.core.bot import TradingBot

    monkeypatch.setattr(global_config, "TRAILING_ACTIVATION_PERCENT", 0.70, raising=False)
    monkeypatch.setattr(global_config, "TRAILING_DISTANCE_PERCENT", 0.40, raising=False)
    positions = {
        "NEARUSDT_SHORT": {
            "symbol": "NEARUSDT", "side": "SHORT", "entry_price": 4.9945, "quantity": 12.0,
            "trailing_activation_pct": 0.7311, "trailing_distance_pct": 0.40,
        },
        "ETHUSDT_LONG": {  # reconciliada, sem ATR → fallback do .env
            "symbol": "ETHUSDT", "side": "LONG", "entry_price": 2000.0, "quantity": 0.1,
            "trailing_activation_pct": None, "trailing_distance_pct": None,
        },
    }
    bot = _make_bot(known_positions=positions)
    bot.positions = SimpleNamespace(get=lambda k: positions.get(k, {}))
    bot._get_known_position = lambda k: TradingBot._get_known_position(bot, k)
    bot._get_position_trailing_params = lambda k: TradingBot._get_position_trailing_params(bot, k)

    out = {p["key"]: p for p in dashboard_data.collect_positions(bot)}
    near = out["NEARUSDT_SHORT"]
    assert (near["trailing_activation_pct"], near["trailing_distance_pct"]) == (0.7311, 0.40)
    assert near["trailing_activation_price"] == pytest.approx(4.9945 * (1 - 0.007311))
    eth = out["ETHUSDT_LONG"]
    assert (eth["trailing_activation_pct"], eth["trailing_distance_pct"]) == (0.70, 0.40)
    assert eth["trailing_activation_price"] == pytest.approx(2000.0 * 1.007)


def test_collect_regime_filters_to_active_trading_pairs(monkeypatch):
    """Regime classifier acumula obs de TODOS os pares analisados; o painel
    só deve mostrar os pares ATIVOS (em TRADING_PAIRS ou com posição aberta)."""
    monkeypatch.setattr(global_config, "TRADING_PAIRS", ["BTCUSDT", "ETHUSDT"], raising=False)
    bot = _make_bot(
        _regime_committed={"BTCUSDT": "trend", "DOGEUSDT": "range", "FILUSDT": "squeeze"},
        _regime_observations={
            "BTCUSDT": ["trend", "trend"],
            "ETHUSDT": ["range"],
            "DOGEUSDT": ["range", "range"],
            "FILUSDT": ["squeeze"],
        },
    )
    regime = dashboard_data.collect_regime(bot)
    # Só BTCUSDT/ETHUSDT estão em TRADING_PAIRS
    assert regime["committed"] == {"BTCUSDT": "trend"}
    assert set(regime["observations"].keys()) == {"BTCUSDT", "ETHUSDT"}
    assert "DOGEUSDT" not in regime["observations"]
    assert "FILUSDT" not in regime["observations"]


def test_collect_regime_includes_pairs_with_open_positions(monkeypatch):
    """Mesmo fora de TRADING_PAIRS, pares com posição aberta entram no painel."""
    monkeypatch.setattr(global_config, "TRADING_PAIRS", ["BTCUSDT"], raising=False)
    bot = _make_bot(
        known_positions={"XRPUSDT_LONG": {"symbol": "XRPUSDT"}},
        _regime_committed={"XRPUSDT": "trend", "OTHERUSDT": "range"},
        _regime_observations={"XRPUSDT": ["trend"], "OTHERUSDT": ["range"]},
    )
    regime = dashboard_data.collect_regime(bot)
    assert "XRPUSDT" in regime["committed"]
    assert "OTHERUSDT" not in regime["committed"]


def test_collect_recent_trades_reverses_order_and_limits():
    history = [
        {"timestamp": "2026-05-01T10:00:00", "symbol": "BTCUSDT", "side": "LONG", "pnl_net": 1.0},
        {"timestamp": "2026-05-02T10:00:00", "symbol": "ETHUSDT", "side": "SHORT", "pnl_net": -0.5},
        {"timestamp": "2026-05-03T10:00:00", "symbol": "SOLUSDT", "side": "LONG", "pnl_net": 0.3},
    ]
    bot = _make_bot(trade_history=history)
    trades = dashboard_data.collect_recent_trades(bot, limit=2)
    assert len(trades) == 2
    # Mais recentes primeiro
    assert trades[0]["symbol"] == "SOLUSDT"
    assert trades[1]["symbol"] == "ETHUSDT"


def test_collect_martingale_none_without_runner_and_present_with_it():
    bot = _make_bot()
    assert dashboard_data.collect_martingale(bot, [], {"last_balance": 100.0}) is None
    calls = []
    bot.martingale = SimpleNamespace(ladder=lambda positions, equity: calls.append((positions, equity)) or {"legs": []})
    out = dashboard_data.collect_martingale(bot, [{"symbol": "ADAUSDT"}], {"last_balance": 100.0})
    assert out["legs"] == [] and out["sheet"]["current"] == 0
    assert calls == [([{"symbol": "ADAUSDT"}], 100.0)]
    bot.martingale = SimpleNamespace(ladder=lambda positions, equity: 1 / 0)
    assert dashboard_data.collect_martingale(bot, [], {}) is None


def test_project_next_bank_math():
    from datetime import date
    out = dashboard_data.project_next_bank(307.17, 500, 0.49, date(2026, 11, 10))
    assert out["gap"] == pytest.approx(192.83) and out["eta_days"] == 394 and out["eta_date"] == "2027-12-09"
    assert dashboard_data.project_next_bank(307.17, 500, -0.2, date(2026, 11, 10))["eta_days"] is None
    assert dashboard_data.project_next_bank(600.0, 500, 1.0, date(2026, 11, 10))["eta_days"] == 0
    assert dashboard_data.project_next_bank(307.17, None, 1.0, date(2026, 11, 10)) == {"next_bank": None, "gap": None, "eta_days": None, "eta_date": None}


def test_martingale_projection_uses_realized_trades_window():
    """Ritmo = P&L realizado do martingale / dias desde o 1º trade (máx. 14), sem contar hoje se hoje não fechou trade."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    rows = [{"exit_at": (now - timedelta(days=1, hours=2)).isoformat(), "pnl_net": 2.0, "strategy_type": "martingale_hedge"},
            {"exit_at": (now - timedelta(days=1, hours=1)).isoformat(), "pnl_net": -0.5, "strategy_type": "martingale_hedge"}]
    bot = _make_bot()
    bot.trade_store = SimpleNamespace(closed_trades=lambda strategy_type=None, limit=2000: rows)
    bot.martingale = SimpleNamespace(ladder=lambda positions, equity: {"legs": []})
    pj = dashboard_data.collect_martingale(bot, [], {"last_balance": 310.0})["sheet"]["projection"]
    assert pj["trades"] == 2 and pj["next_bank"] == 500 and pj["gap"] == pytest.approx(190.0)
    assert pj["days_elapsed"] in (1, 2) and pj["avg_daily"] == pytest.approx(1.5 / pj["days_elapsed"])
    assert pj["eta_days"] == pj["days_elapsed"] * 127  # ceil(190 / (1.5/d))
    bot.trade_store = SimpleNamespace(closed_trades=lambda strategy_type=None, limit=2000: [])
    assert dashboard_data.collect_martingale(bot, [], {"last_balance": 310.0})["sheet"]["projection"] is None


# ---------- collect_forward_test: card "Desde o início" por estratégia ----------


def _fake_store(rows):
    calls = []

    def closed_trades(strategy_type=None, limit=2000):
        calls.append(strategy_type)
        return [r for r in rows if strategy_type is None or r["strategy_type"] == strategy_type]

    return SimpleNamespace(closed_trades=closed_trades, calls=calls)


_ROWS = [
    # anterior ao início do forward test Donchian (24/10): fora do Donchian conta mesmo assim
    {"strategy_type": "martingale_hedge", "symbol": "ADAUSDT", "exit_at": "2026-06-01T10:00:00+00:00",
     "pnl_net": 1.5, "fees": 0.10, "funding": -0.02},
    {"strategy_type": "martingale_hedge", "symbol": "ADAUSDT", "exit_at": "2026-11-08T10:00:00+00:00",
     "pnl_net": 2.0, "fees": 0.20, "funding": 0.01},
    {"strategy_type": "martingale_hedge", "symbol": "ADAUSDT", "exit_at": "2026-11-08T11:00:00+00:00",
     "pnl_net": 2.5, "fees": 0.30, "funding": 0.0},
    {"strategy_type": "donchian_4h", "symbol": "ETHUSDT", "exit_at": "2026-11-01T00:00:00+00:00",
     "pnl_net": -4.0, "fees": 0.50, "funding": 0.05},
]


def test_collect_forward_test_martingale_soma_todos_os_trades_do_store(monkeypatch):
    monkeypatch.setattr(global_config, "STRATEGY", "martingale_hedge", raising=False)
    monkeypatch.setattr(global_config, "FORWARD_TEST_RESTART_AT", "", raising=False)
    store = _fake_store(_ROWS)
    bot = SimpleNamespace(trade_store=store, peak_equity=110.0)
    out = dashboard_data.collect_forward_test(bot, {"last_balance": 110.0, "unrealized_pnl": 0.0})
    assert store.calls == [None]
    assert out["trades"] == 4
    assert out["net_usd"] == pytest.approx(2.0)
    assert out["fees_usd"] == pytest.approx(1.10)
    assert out["funding_usd"] == pytest.approx(0.04)
    assert out["start"] == "2026-06-01T10:00:00+00:00"
    assert out["restart"] is None


def test_drawdown_card_uses_the_martingale_stop_peak_not_the_legacy_one(monkeypatch):
    """Conta 1 em 15/12: bot.peak_equity legado $11.243,71 (nunca zerado) vs pico do stop $9.278,20 (zerado no stop):
    a queda atual e o banner de Risco têm de falar do mesmo pico do card do stop, senão "17,8%" falso contra 15,2% de folga."""
    monkeypatch.setattr(global_config, "STRATEGY", "martingale_hedge", raising=False)
    monkeypatch.setattr(global_config, "FORWARD_TEST_RESTART_AT", "", raising=False)
    rows = [{"strategy_type": "martingale_hedge", "symbol": "ADAUSDT", "exit_at": "2026-12-01T10:00:00+00:00", "pnl_net": 1900.0},
            {"strategy_type": "martingale_hedge", "symbol": "ADAUSDT", "exit_at": "2026-12-10T10:00:00+00:00", "pnl_net": -2100.0}]
    summary = {"last_balance": 9240.0, "unrealized_pnl": 0.0}
    bot = SimpleNamespace(trade_store=_fake_store(rows), peak_equity=11243.71, martingale=SimpleNamespace(peak=9278.20))
    out = dashboard_data.collect_forward_test(bot, summary)
    assert out["peak_equity"] == pytest.approx(9278.20)                  # nem o legado nem o topo da curva realizada
    assert out["drawdown_pct"] == pytest.approx((9278.20 - 9240.0) / 9278.20 * 100)
    worker = SimpleNamespace(trade_store=_fake_store(rows), peak_equity=11243.71, _state={"martingale_peak_equity": 9278.20})
    assert dashboard_data.collect_forward_test(worker, summary)["peak_equity"] == pytest.approx(9278.20)
    legacy = SimpleNamespace(trade_store=_fake_store(rows), peak_equity=11243.71)   # fora do martingale: como antes
    assert dashboard_data.collect_forward_test(legacy, summary)["peak_equity"] == pytest.approx(11340.0)   # topo da curva realizada (9.440 + 1.900)


def test_collect_forward_test_donchian_mantem_filtro_de_estrategia_e_janela(monkeypatch):
    monkeypatch.setattr(global_config, "STRATEGY", "donchian_4h", raising=False)
    monkeypatch.setattr(global_config, "FORWARD_TEST_RESTART_AT", "", raising=False)
    store = _fake_store(_ROWS)
    bot = SimpleNamespace(trade_store=store, peak_equity=110.0)
    out = dashboard_data.collect_forward_test(bot, {"last_balance": 110.0, "unrealized_pnl": 0.0})
    assert store.calls == ["donchian_4h"]
    assert out["trades"] == 1
    assert out["net_usd"] == pytest.approx(-4.0)
    assert out["start"] == "2026-10-24T23:43:07+00:00"


# ---------- /api/pnl_report: card "Análise do P&L de futuros" (réplica da Bitget) ----------


_PNL_ROWS = [
    # 02/11 23:30 UTC = 20:30 BRT → dia 2026-11-02 em BRT, 2026-11-02 em UTC
    {"symbol": "ADAUSDT", "side": "LONG", "exit_at": "2026-11-02T23:30:00+00:00", "pnl_net": 3.0, "fees": 0.2, "funding": 0.0, "qty": 10, "entry_price": 0.5, "exit_price": 0.53, "close_reason": "TP"},
    # 03/11 01:00 UTC = 02/11 22:00 BRT → dia 2026-11-02 em BRT (virada de dia muda o bucket)
    {"symbol": "ADAUSDT", "side": "LONG", "exit_at": "2026-11-03T01:00:00+00:00", "pnl_net": -1.0, "fees": 0.1, "funding": -0.05, "qty": 10, "entry_price": 0.5, "exit_price": 0.49, "close_reason": "stop"},
    {"symbol": "ETHUSDT", "side": "SHORT", "exit_at": "2026-11-05T12:00:00+00:00", "pnl_net": -4.0, "fees": 0.5, "funding": 0.0, "qty": 0.1, "entry_price": 2000, "exit_price": 2040, "close_reason": "stop"},
    # fora do período pedido (antes): entra só no "acumulado" e na equity inicial
    {"symbol": "BTCUSDT", "side": "LONG", "exit_at": "2026-10-20T12:00:00+00:00", "pnl_net": 10.0, "fees": 1.0, "funding": 0.0, "qty": 0.001, "entry_price": 60000, "exit_price": 70000, "close_reason": "TP"},
]


def _pnl_bot(exchange=None, rows=_PNL_ROWS):
    store = SimpleNamespace(closed_trades=lambda strategy_type=None, limit=2000: [dict(r) for r in rows])
    return SimpleNamespace(trade_store=store, initial_capital=100.0, exchange=exchange)


@pytest.fixture
def _brt(monkeypatch):
    monkeypatch.setattr(global_config, "DAILY_PNL_TZ_OFFSET_HOURS", -3.0, raising=False)
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)


def test_pnl_report_aggregates_period_in_utc_day(_brt):
    from trading_bot.web.pnl_report import build_report

    out = build_report(_pnl_bot(), "2026-11-01", "2026-11-07")
    t = out["totals"]
    assert (t["profit"], t["loss"], t["net"], t["trades"], t["wins"]) == (3.0, -5.0, -2.0, 3, 1)
    assert t["fees"] == pytest.approx(0.8) and t["funding"] == pytest.approx(-0.05)
    assert (t["best"], t["worst"]) == (3.0, -4.0)
    # equity inicial = capital 100 + 10 do trade anterior; % = −2 / 110
    assert t["start_equity"] == 110.0 and t["pct"] == pytest.approx(-2 / 110 * 100, rel=1e-4)
    # dia UTC (como na Bitget), mesmo com o bot em BRT: o trade de 03/11 01:00 UTC fica em 03/11
    assert [(d["day"], d["net"], d["trades"]) for d in out["daily"]] == [("2026-11-02", 3.0, 1), ("2026-11-03", -1.0, 1), ("2026-11-05", -4.0, 1)]
    # sem income da exchange, o extrato da conta é zero dia a dia (calendário/acumulado) e a tabela por símbolo fica vazia
    assert out["calendar"][:2] == [{"day": "2026-11-01", "net": 0.0}, {"day": "2026-11-02", "net": 0.0}]
    assert len(out["calendar"]) == len(out["cumulative"]) == 7 and all(c["value"] == 0.0 for c in out["cumulative"])
    assert out["period"] == {"usd": 0.0, "pct": None, "start_equity": None}
    assert out["by_symbol"] == []   # por símbolo vem do mesmo extrato do calendário (taxas por par batem com o total)
    assert [tr["symbol"] for tr in out["trades"]] == ["ETHUSDT", "ADAUSDT", "ADAUSDT"]  # saída desc
    # Análise de trading: N lucro / N perda, long : short, índice de P&L = 3 / |−5|
    assert (t["losses"], t["long"], t["short"]) == (2, 2, 1) and t["profit_factor"] == pytest.approx(0.6)


def test_pnl_report_without_exchange_or_store_is_empty_but_ok(_brt):
    from trading_bot.web.pnl_report import build_report

    out = build_report(SimpleNamespace(), None, None)
    assert out["totals"]["trades"] == 0 and out["daily"] == [] and out["trades"] == []
    assert out["income"] == [] and out["income_ok"] is False
    assert out["reference"] == {"BTCUSDT": []} and out["account"]["ok"] is False
    assert out["series"] == [] and out["funding_daily"] == [] and out["totals"]["profit_factor"] is None
    assert out["from"] <= out["to"] == out["today"]


def test_pnl_report_income_failure_keeps_page_alive(_brt):
    from trading_bot.web.pnl_report import build_report

    def boom(**kw):
        raise RuntimeError("binance down")

    ex = SimpleNamespace(get_income_history=boom, get_account_info=lambda: {"wallet_balance": 55.5, "unrealized_pnl": -1.25})
    out = build_report(_pnl_bot(ex), "2026-11-01", "2026-11-07")
    assert out["income_ok"] is False and out["income"] == []
    assert out["account"] == {"ok": True, "equity": 54.25, "unrealized": -1.25}  # saldo = wallet + não realizado


def test_pnl_report_income_and_reference_from_binance(_brt):
    from trading_bot.web import pnl_report

    pnl_report._memo.clear()
    income = [
        {"time": 1793664000000, "incomeType": "FUNDING_FEE", "symbol": "ADAUSDT", "income": "-0.01"},  # 03/11 00:00 UTC
        {"time": 1793664000000, "incomeType": "COMMISSION", "symbol": "ADAUSDT", "income": "-0.2"},
        {"time": 1700000000000, "incomeType": "TRANSFER", "symbol": "", "income": "100"},  # fora da janela
    ]
    # 31/10 fica fora do período (o 1º dia dentro é a base do %); a vela aberta de hoje entra como qualquer outra
    klines = [[1793404800000, 0, 0, 0, "90", 0], [1793491200000, 0, 0, 0, "100", 0], [1793577600000, 0, 0, 0, "110", 0]]
    calls = []
    ex = SimpleNamespace(
        get_income_history=lambda **kw: income,
        get_account_info=lambda: {"wallet_balance": 10.0},
        get_klines_raw=lambda sym, interval, limit: calls.append((sym, interval, limit)) or klines,
    )
    out = pnl_report.build_report(_pnl_bot(ex), "2026-11-01", "2026-11-07")
    assert out["income_ok"] is True and len(out["income"]) == 2
    assert out["income_totals"] == {"REALIZED_PNL": 0.0, "COMMISSION": -0.2, "FUNDING_FEE": -0.01, "TRANSFER": 0.0}
    assert calls == [("BTCUSDT", "1d", 8)]
    assert [(r["day"], r["pct"]) for r in out["reference"]["BTCUSDT"]] == [("2026-11-01", 0.0), ("2026-11-02", 10.0)]
    # funding por dia UTC (como na Bitget), não pelo dia de trading BRT (seria 02/11)
    assert out["funding_daily"] == [{"day": "2026-11-03", "amount": -0.01}]
    # cache de 30-60s: a mesma exchange no mesmo período não bate de novo na API
    pnl_report.build_report(_pnl_bot(ex), "2026-11-01", "2026-11-07")
    assert len(calls) == 1


def test_pnl_report_income_floors_on_pnl_since(_brt, monkeypatch):
    # Reset de banca no meio do período: a aba lista e soma só o que veio depois do piso.
    from trading_bot.web.pnl_report import build_report

    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "2026-11-03T12:00:00Z", raising=False)
    income = [
        {"time": 1793664000000, "incomeType": "REALIZED_PNL", "symbol": "ADAUSDT", "income": "50.9"},  # 03/11 00:00 UTC
        {"time": 1793750400000, "incomeType": "REALIZED_PNL", "symbol": "BNBUSDT", "income": "1.5"},  # 04/11 00:00 UTC
    ]
    seen = []

    def fake_income(**kw):
        seen.append(kw["start_time"])
        return [i for i in income if i["time"] >= kw["start_time"]]

    ex = SimpleNamespace(get_income_history=fake_income, get_account_info=lambda: {})
    out = build_report(_pnl_bot(ex), "2026-11-01", "2026-11-07")
    assert seen == [1793707200000]
    assert [i["symbol"] for i in out["income"]] == ["BNBUSDT"]
    assert out["income_totals"]["REALIZED_PNL"] == 1.5


def test_pnl_report_series_last_snapshot_per_utc_day(_brt, monkeypatch):
    # "P&L total" / "Tendência de ativos": 1 ponto por dia UTC = último snapshot do dia,
    # equity = wallet + não realizado (sem cap simulado), realizado acumulado só entra no testnet simulado.
    from trading_bot.web import pnl_report
    from trading_bot.web.pnl_report import build_report

    # "hoje" fixo: a janela de snapshots é min(período, hoje−29d); com a data real o snapshot de 20/10
    # saía da janela a partir de 19/11 e a % do período caía no 1º snapshot (101.0) em vez do de 20/10
    class _FixedNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 7, 12, 0, 0, tzinfo=tz)

    monkeypatch.setattr(pnl_report, "datetime", _FixedNow)

    snaps = [
        {"timestamp": "2026-11-02T10:00:00+00:00", "balance": 100.0, "pnl_unrealized": 1.0},
        {"timestamp": "2026-11-02T23:00:00+00:00", "balance": 103.0, "pnl_unrealized": -0.5},   # último de 02/11 UTC, vence
        {"timestamp": "2026-11-03T02:59:00+00:00", "balance": 104.0, "pnl_unrealized": 0.25},   # 23:59 BRT de 02/11, mas 03/11 em UTC
        {"timestamp": "2026-11-05T12:00:00+00:00", "balance": 99.0, "pnl_unrealized": 0.0},
        {"timestamp": "2026-10-20T12:00:00+00:00", "balance": 50.0, "pnl_unrealized": 0.0},     # fora do período
    ]
    asked = []
    store = SimpleNamespace(closed_trades=lambda strategy_type=None, limit=2000: [dict(r) for r in _PNL_ROWS],
                            recent_equity=lambda limit: asked.append(limit) or snaps)
    out = build_report(SimpleNamespace(trade_store=store, initial_capital=100.0), "2026-11-01", "2026-11-07")
    assert [(p["day"], p["equity"], p["unrealized"]) for p in out["series"]] == [("2026-11-02", 102.5, -0.5), ("2026-11-03", 104.25, 0.25), ("2026-11-05", 99.0, 0.0)]
    # snapshots cobrem a união do período com a janela de 30d de hoje (que ancora o 7d/30d)
    wide_days = (date.fromisoformat(out["today"]) - min(date(2026, 11, 1), date.fromisoformat(out["today"]) - timedelta(days=29))).days + 1
    assert asked == [(wide_days + 2) * 144]
    # Análise da conta não usa snapshot: sem income o P&L é zero; a % usa a equity do último snapshot antes do período (20/10)
    assert all(d["net"] == 0.0 for d in out["calendar"])
    assert out["period"] == {"usd": 0.0, "pct": 0.0, "start_equity": 50.0}


def _snap(ts, balance, unreal=0.0):
    return {"timestamp": ts, "balance": balance, "pnl_unrealized": unreal}


def _inc(ts_ms, kind, amount):
    return {"time": ts_ms, "incomeType": kind, "symbol": "" if kind == "TRANSFER" else "ADAUSDT", "income": str(amount)}


def _account_bot(snaps, income, wallet=None, unreal=0.0, rows=()):
    from trading_bot.web import pnl_report

    pnl_report._memo.clear()
    store = SimpleNamespace(closed_trades=lambda strategy_type=None, limit=2000: [dict(r) for r in rows], recent_equity=lambda limit: snaps)
    ex = SimpleNamespace(get_income_history=lambda **kw: [i for i in income if i["time"] >= kw["start_time"]])
    if wallet is not None:
        ex.get_account_info = lambda: {"wallet_balance": wallet, "unrealized_pnl": unreal}
    return SimpleNamespace(trade_store=store, initial_capital=0.0, exchange=ex)


def test_pnl_report_account_day_is_income_sum_per_utc_day(_brt):
    # Caso real de 16-18/11 (app da Bitget): P&L do dia = realizado + taxas + funding do extrato; depósito de $60 em 17/11
    # não é lucro e o não realizado em aberto na virada não entra (o Δequity dava 17: +0,52 / 18: +1,21)
    from trading_bot.web.pnl_report import build_report

    snaps = [_snap("2026-11-16T19:39:00+00:00", 90.5), _snap("2026-11-16T23:50:00+00:00", 90.0, 1.0), _snap("2026-11-17T23:50:00+00:00", 151.75)]
    income = [_inc(1794816000000, "COMMISSION", -0.0246),                                             # 16/11 08:00 UTC: só a taxa de abertura
              _inc(1794916800000, "TRANSFER", 60.0),                                                 # 17/11 12:00 UTC: depósito
              _inc(1794920400000, "REALIZED_PNL", 1.1704), _inc(1794920400000, "COMMISSION", -0.1863),  # 17/11 13:00 UTC
              _inc(1795003200000, "REALIZED_PNL", 0.8), _inc(1795003200000, "COMMISSION", -0.0332),  # 18/11 12:00 UTC
              _inc(1795003200000, "FUNDING_FEE", -0.01)]
    out = build_report(_account_bot(snaps, income), "2026-11-15", "2026-11-18")
    assert [(d["day"], d["net"]) for d in out["calendar"]] == [("2026-11-15", 0.0), ("2026-11-16", -0.0246), ("2026-11-17", 0.9841), ("2026-11-18", 0.7568)]
    assert out["period"] == {"usd": 1.7163, "pct": pytest.approx(1.7163 / 90.5 * 100, rel=1e-4), "start_equity": 90.5}
    assert [(c["day"], c["value"]) for c in out["cumulative"]] == [("2026-11-15", 0.0), ("2026-11-16", -0.0246), ("2026-11-17", 0.9595), ("2026-11-18", 1.7163)]
    assert out["income_totals"]["TRANSFER"] == 60.0 and out["funding_daily"] == [{"day": "2026-11-18", "amount": -0.01}]


def test_pnl_report_today_is_partial_income_and_windows_anchor_on_utc_today(_brt):
    from trading_bot.web.pnl_report import build_report

    today = datetime.now(timezone.utc).date()
    yday = (today - timedelta(days=1)).isoformat()
    snaps = [_snap(f"{yday}T23:50:00+00:00", 100.0), _snap(f"{today.isoformat()}T00:10:00+00:00", 100.4)]
    day_ms = int(datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
    income = [_inc(day_ms - 3600000, "REALIZED_PNL", 1.0), _inc(day_ms, "REALIZED_PNL", 2.5), _inc(day_ms, "FUNDING_FEE", -0.01)]  # ontem 23:00 UTC / hoje 00:00 UTC
    out = build_report(_account_bot(snaps, income, wallet=102.0, unreal=0.5), None, None, days=7)
    assert out["today"] == today.isoformat()
    # Tendência de ativos: hoje usa a equity ao vivo, não o snapshot de 00:10
    assert out["series"][-1] == {"day": out["today"], "equity": 102.5, "unrealized": 0.5, "at": out["series"][-1]["at"]}
    # hoje = parcial do dia UTC pelo extrato; % sobre a equity do último snapshot antes de hoje
    assert out["today_pnl"] == {"usd": 2.49, "pct": 2.49, "start_equity": 100.0}
    assert out["windows"]["d7"]["usd"] == 3.49 and out["windows"]["d30"]["usd"] == 3.49
    assert out["calendar"][-1] == {"day": out["today"], "net": 2.49}


def test_pnl_report_account_respects_pnl_since_floor(_brt, monkeypatch):
    from trading_bot.web.pnl_report import build_report

    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "2026-11-16T12:00:00Z", raising=False)
    snaps = [_snap("2026-11-15T23:50:00+00:00", 50.0), _snap("2026-11-16T10:00:00+00:00", 80.0), _snap("2026-11-16T23:50:00+00:00", 85.0)]
    income = [_inc(1794819960000, "REALIZED_PNL", 30.0),   # 16/11 09:06 UTC: antes do piso, a exchange nem devolve
              _inc(1794840000000, "REALIZED_PNL", 1.0)]    # 16/11 14:40 UTC: depois do piso
    out = build_report(_account_bot(snaps, income), "2026-11-15", "2026-11-17")
    assert [p["day"] for p in out["series"]] == ["2026-11-16"] and out["series"][0]["equity"] == 85.0
    # 15/11 some (antes do piso); 16/11 = só o income depois do piso
    assert out["calendar"] == [{"day": "2026-11-16", "net": 1.0}, {"day": "2026-11-17", "net": 0.0}]


def test_profit_factor_pure():
    from trading_bot.web.pnl_report import profit_factor

    assert profit_factor([3.0, -1.0, -4.0]) == pytest.approx(0.6)
    assert profit_factor([3.0, 2.0]) is None and profit_factor([]) is None
    assert profit_factor([-2.0]) == 0.0


def test_pnl_report_route_requires_auth_and_ignores_bad_dates(_brt):
    from trading_bot.web.app import create_app

    bot = _make_bot()
    bot.trade_store = _pnl_bot().trade_store
    app, _ = create_app(bot)
    client = _logged(app)
    assert app.test_client().get("/api/pnl_report").status_code == 401
    r = client.get("/api/pnl_report?from=lixo&to=2026-11-07")
    assert r.status_code == 200
    body = r.get_json()
    assert body["to"] == "2026-11-07" and body["from"] == "2026-10-09"  # default 30d
    assert body["totals"]["trades"] == 4  # 30d pega o trade de 20/10 também


def test_pnl_report_days_preset_anchors_on_bot_trading_day(_brt):
    from trading_bot.web.pnl_report import build_report

    out = build_report(_pnl_bot(), None, None, days="30")
    assert out["to"] == out["today"] and out["from"] == (__import__("datetime").date.fromisoformat(out["today"]) - __import__("datetime").timedelta(days=29)).isoformat()
    assert build_report(_pnl_bot(), None, None, days="lixo")["from"] == out["from"]  # default 30d


# ---------- cotação USD/BRL (trading_bot/web/fx.py) ----------


def _fx_response(price="5.508", status=200):
    """Resposta da 1ª fonte (ticker USDT/BRL da Binance); status != 200 levanta em raise_for_status como o requests."""
    body = {"symbol": "USDTBRL", "price": price} if status == 200 else {"code": -1003, "msg": "Too many requests"}
    return _resp(body, status)


def _resp(body, status=200):
    def raise_for_status():
        if status != 200:
            raise requests.HTTPError(f"{status} Error")

    return SimpleNamespace(status_code=status, json=lambda: body, raise_for_status=raise_for_status)


def _mock_get(monkeypatch, by_url, calls=None):
    """requests.get que responde por URL (valor pode ser Exception) e registra (url, timeout)."""
    from trading_bot.web import fx

    def get(url, timeout):
        if calls is not None:
            calls.append((url, timeout))
        out = by_url[url]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(fx.requests, "get", get)


def test_fx_fetches_and_caches(monkeypatch, caplog):
    from trading_bot.web import fx

    calls = []
    clock = {"t": 1000.0}
    monkeypatch.setattr(fx.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(fx, "_now_iso", lambda: "2026-11-27T14:20:43+00:00")
    monkeypatch.setattr(fx.requests, "get", lambda url, timeout: calls.append(timeout) or _fx_response())
    with caplog.at_level("INFO", logger="trading_bot.web.fx"):
        out = fx.usd_brl()
    assert out == {"usd_brl": 5.508, "source": "binance", "pair": "USDT/BRL", "fetched_at": "2026-11-27T14:20:43+00:00"}
    fx_msgs = lambda: [r.getMessage() for r in caplog.records if r.name == "trading_bot.web.fx"]  # noqa: E731
    assert fx_msgs() == [
        "Cotação dólar/BRL via binance: USDT/BRL = 5.5080 (2026-11-27T14:20:43+00:00)"
    ]
    clock["t"] += fx.TTL_INTRADAY - 1
    with caplog.at_level("INFO", logger="trading_bot.web.fx"):
        assert fx.usd_brl() is out and calls == [fx.TIMEOUT]  # dentro do TTL de 60 s não vai à rede
    assert len(fx_msgs()) == 1  # cache hit não loga
    clock["t"] += 2
    monkeypatch.setattr(fx.requests, "get", lambda url, timeout: calls.append(timeout) or _fx_response("5.61"))
    assert fx.usd_brl()["usd_brl"] == 5.61 and len(calls) == 2  # TTL vencido: cotação nova


def test_fx_sources_fallback_in_order(monkeypatch):
    """Ticker da Binance falha → usa a Bitget (horário vem do ticker); chave ausente/exceção pulam pra próxima
    até as fontes USD (awesomeapi) e diárias (er-api, com TTL de 10 min)."""
    from trading_bot.web import fx

    bn, bg, aw, er, fr = (u for _, u, _, _, _ in fx.SOURCES)
    calls = []
    bitget = _resp({"code": "00000", "data": [{"symbol": "USDTBRL", "lastPr": "5.5729", "ts": "1795788420323"}]})
    _mock_get(monkeypatch, {bn: _fx_response(status=429), bg: bitget}, calls)
    assert fx.usd_brl() == {"usd_brl": 5.5729, "source": "bitget", "pair": "USDT/BRL", "fetched_at": "2026-11-27T14:07:00+00:00"}
    assert [u for u, _ in calls] == [bn, bg] and all(t == fx.TIMEOUT for _, t in calls)

    monkeypatch.setitem(fx._cache, "next_at", 0.0)
    _mock_get(monkeypatch, {bn: _resp({"code": -1121}), bg: TimeoutError("lento"),
                            aw: _resp({"USDBRL": {"bid": "5.5394", "timestamp": "1795788194", "create_date": "2026-11-27 11:03:14"}})})
    assert fx.usd_brl() == {"usd_brl": 5.5394, "source": "awesomeapi", "pair": "USD/BRL", "fetched_at": "2026-11-27T14:03:14+00:00"}

    clock = {"t": 5000.0}
    monkeypatch.setattr(fx.time, "monotonic", lambda: clock["t"])
    monkeypatch.setitem(fx._cache, "next_at", 0.0)
    _mock_get(monkeypatch, {bn: ConnectionError(), bg: ConnectionError(), aw: _fx_response(status=429),
                            er: _resp({"rates": {"BRL": 5.5046}, "time_last_update_unix": 1794182551})})
    assert fx.usd_brl() == {"usd_brl": 5.5046, "source": "er-api", "pair": "USD/BRL", "fetched_at": "2026-11-09T00:02:31+00:00"}
    assert fx._cache["next_at"] == clock["t"] + fx.TTL_DAILY  # fonte diária: cache de 10 min


def test_fx_failure_returns_none_then_last_known(monkeypatch):
    from trading_bot.web import fx

    assert fx.usd_brl()["usd_brl"] is None  # conftest: HTTP falha e nada em cache
    monkeypatch.setitem(fx._cache, "next_at", 0.0)
    monkeypatch.setattr(fx.requests, "get", lambda url, timeout: _fx_response("5.6"))
    assert fx.usd_brl()["usd_brl"] == 5.6
    monkeypatch.setitem(fx._cache, "next_at", 0.0)

    calls = []
    monkeypatch.setattr(fx.requests, "get", lambda url, timeout: calls.append(url) or _fx_response(status=429))
    assert fx.usd_brl()["usd_brl"] == 5.6  # todas falham: mantém o último valor conhecido
    assert calls == [u for _, u, _, _, _ in fx.SOURCES]  # tentou todas as fontes, em ordem
    assert fx.usd_brl()["usd_brl"] == 5.6 and len(calls) == len(fx.SOURCES)  # retry negativo: 60s sem ir à rede


@pytest.mark.parametrize("equity,expected", [(306.0, 1), (89.0, None), (6500.0, 8), (7200.0, 9), (10500.0, 12), (None, None)])
def test_collect_martingale_sheet_row_for_equity(equity, expected):
    bot = _make_bot()
    bot.martingale = SimpleNamespace(ladder=lambda positions, eq: {"legs": [], "pairs": {"ADAUSDT": {}}})
    out = dashboard_data.collect_martingale(bot, [], {"last_balance": equity})
    sheet = out["sheet"]
    assert sheet["current"] == expected
    assert [r[1] for r in sheet["rows"]] == [90, 300, 500, 1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000, 10000]
    assert sheet["rows"][1][8] == 2 and sheet["rows"][8][6:9] == (1020, True, 11)
    assert sheet["rows"][0][3:9] == (5, 5, 20, 300, True, 1) and sheet["rows"][4][3:9] == (9, 9, 20, 540, True, 9)
    assert all(r[3] >= 5 and r[4] >= 5 for r in sheet["rows"])  # mínimo de ordem da Bitget ($5 notional)
    assert sheet["rows"][12][3:9] == (28, 28, 20, 1680, True, 12)
    assert "ADA" in sheet["green"] and "AVAX" in sheet["green"] and "DOGE" in sheet["red"]
    assert {r[2] for r in sheet["rows"]} == {"Basic Strategy"}


def test_api_live_exposes_sheet_scores_from_cache(monkeypatch):
    from trading_bot.web.app import create_app

    score = {"color": "red", "vol_pct": 5.2, "adx": 38.0, "max_move_pct": 9.0, "volume_usd": 90e6,
             "reasons": ["adx 38 (>35)"], "updated_at": "2026-11-09T12:00:00+00:00"}
    monkeypatch.setattr(dashboard_data, "_score_cache",
                        SimpleNamespace(get=lambda: {"scores": {"ADAUSDT": score}, "updated_at": "2026-11-09T12:00:00+00:00"}))
    bot = _make_bot()
    bot.martingale = SimpleNamespace(ladder=lambda positions, eq: {"legs": [], "pairs": {"ADAUSDT": {}}})
    app, _ = create_app(bot)
    sheet = _logged(app).get("/api/live").get_json()["martingale"]["sheet"]
    assert sheet["scores"] == {"ADAUSDT": score} and sheet["scores_updated_at"] == "2026-11-09T12:00:00+00:00"
    assert "ADA" in sheet["green"]


def test_rank_pairs_orders_by_color_then_score_with_sheet_reds_last():
    def sc(color, vol, adx, mv, volu=100e6):
        return {"color": color, "vol_pct": vol, "adx": adx, "max_move_pct": mv, "volume_usd": volu}
    scores = {
        "AAAUSDT": sc("yellow", 5.5, 10.0, 3.0),
        "BBBUSDT": sc("green", 4.0, 20.0, 8.0),      # verde pior score que CCC
        "CCCUSDT": sc("green", 1.0, 10.0, 2.0),
        "DDDUSDT": sc("red", 9.0, 40.0, 30.0),
        "EEEUSDT": {"color": "unknown"},
        "DOGEUSDT": sc("green", 0.5, 5.0, 1.0),     # vermelha fixa da planilha: melhor número, mas vai pro fim
        "FFFUSDT": sc("green", 1.0, 10.0, 2.0, volu=2.5e6),  # volume abaixo do piso (5M) penaliza
    }
    assert dashboard_data.rank_pairs(scores) == ["CCCUSDT", "BBBUSDT", "FFFUSDT", "AAAUSDT", "DDDUSDT", "EEEUSDT", "DOGEUSDT"]
    assert dashboard_data.rank_score(scores["CCCUSDT"]) == pytest.approx(1.0 / 5 + 10 / 25 + 2.0 / 10.5)  # move_green = 1,5 × 7
    assert dashboard_data.rank_score(scores["FFFUSDT"]) == pytest.approx(dashboard_data.rank_score(scores["CCCUSDT"]) + 2.0)
    assert dashboard_data.rank_score({"color": "unknown"}) is None


def test_sheet_ranking_excludes_symbols_missing_on_the_account(monkeypatch):
    # demo da Bitget sem AAVE/ARB: o worker persistiu em missing_symbols e o painel não os lista nem oferece pra vaga
    monkeypatch.setattr(dashboard_data, "_score_cache", SimpleNamespace(get=lambda: {
        "scores": {"AAVEUSDT": {"color": "green", "vol_pct": 2, "adx": 15, "max_move_pct": 5, "volume_usd": 1e8, "reasons": []}},
        "updated_at": None}))
    bot = _make_bot()
    bot.exchange = SimpleNamespace(missing_symbols={"AAVEUSDT", "ARBUSDT"})
    ranking = dashboard_data.collect_sheet(bot, 300.0, set(), with_scores=True)["ranking"]
    assert len(ranking) == 34 and {r["symbol"] for r in ranking}.isdisjoint({"AAVEUSDT", "ARBUSDT"})
    assert [r["rank"] for r in ranking] == list(range(1, 35))


def test_sheet_coins_show_only_symbols_tradable_on_the_account(monkeypatch):
    # dono: "as moedas da planilha precisam ser transacionadas na Bitget" — missing_symbols (conta respondeu 40034)
    # e a lista pública de contratos filtram as pills; as removidas vão em `unavailable` pra UI explicar o sumiço
    monkeypatch.setattr(dashboard_data, "_score_cache", SimpleNamespace(get=lambda: {"scores": {}, "updated_at": None}))
    bot = _make_bot()
    from trading_bot.services.martingale_pair_score import COINTECH2U_GREEN
    listed = {c + "USDT" for c in COINTECH2U_GREEN + dashboard_data.COINTECH2U_RED} - {"APTUSDT"}
    bot.exchange = SimpleNamespace(missing_symbols={"ARBUSDT"}, available_symbols=lambda: listed)
    sheet = dashboard_data.collect_sheet(bot, 300.0, set(), with_scores=True)
    assert sheet["unavailable"] == ["APT", "ARB"]
    assert {"APT", "ARB"}.isdisjoint(sheet["green"] + sheet["red"]) and len(sheet["green"] + sheet["red"]) == 34   # 36 da planilha (sem tickers: fallback) − 2 indisponíveis
    assert {r["symbol"] for r in sheet["ranking"]}.isdisjoint({"APTUSDT", "ARBUSDT"})
    # exchange sem available_symbols (Binance/OKX) ou lista vazia (falha de rede): só missing filtra
    bot.exchange = SimpleNamespace(missing_symbols={"ARBUSDT"})
    assert dashboard_data.collect_sheet(bot, 300.0, set(), with_scores=True)["unavailable"] == ["ARB"]
    bot.exchange = SimpleNamespace(missing_symbols=set(), available_symbols=lambda: set())
    assert dashboard_data.collect_sheet(bot, 300.0, set(), with_scores=True)["unavailable"] == []
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "não negociáveis nesta conta/ambiente" in js and "sh.unavailable" in js


def test_api_live_exposes_sheet_ranking(monkeypatch):
    from trading_bot.web.app import create_app

    def sc(color, vol, adx, mv):
        return {"color": color, "vol_pct": vol, "adx": adx, "max_move_pct": mv, "volume_usd": 100e6, "reasons": []}
    monkeypatch.setattr(dashboard_data, "_score_cache", SimpleNamespace(get=lambda: {
        "scores": {"ADAUSDT": sc("red", 6, 40, 30), "TRXUSDT": sc("yellow", 3, 21, 14), "BNBUSDT": sc("green", 2, 15, 5)},
        "updated_at": "2026-11-09T12:00:00+00:00"}))
    bot = _make_bot()
    bot.martingale = SimpleNamespace(ladder=lambda positions, eq: {"legs": [], "pairs": {"ADAUSDT": {}, "TRXUSDT": {}}})
    app, _ = create_app(bot)
    ranking = _logged(app).get("/api/live").get_json()["martingale"]["sheet"]["ranking"]
    assert len(ranking) == 36 and [r["rank"] for r in ranking] == list(range(1, 37))   # 36 da planilha (sem tickers: fallback)
    assert [r["symbol"] for r in ranking[:3]] == ["BNBUSDT", "TRXUSDT", "ADAUSDT"]
    assert ranking[0] == {"symbol": "BNBUSDT", "rank": 1, "color": "green", "score": pytest.approx(2 / 5 + 15 / 25 + 5 / 10.5),
                          "active": False, "sheet_red": False}
    assert ranking[1]["active"] and ranking[2]["active"]
    assert ranking[3]["color"] == "unknown" and ranking[3]["score"] is None and not ranking[3]["sheet_red"]
    assert all(r["sheet_red"] for r in ranking[-8:]) and {r["symbol"] for r in ranking[-8:]} == {c + "USDT" for c in dashboard_data.COINTECH2U_RED}


def test_pair_scores_builds_cache_once_from_bot_exchange(monkeypatch):
    monkeypatch.setattr(dashboard_data, "_score_cache", None)
    bot = _make_bot()
    bot.exchange = SimpleNamespace()  # sem get_klines_raw: nenhuma thread, scores vazios
    assert dashboard_data._pair_scores(bot) == {"scores": {}, "updated_at": None}
    cache = dashboard_data._score_cache
    symbols = cache.symbols()   # universo relido a cada rodada; sem tickers = moedas da planilha
    assert len(symbols) == 36 and "1000PEPEUSDT" in symbols and symbols[0] == "ADAUSDT"
    dashboard_data._pair_scores(bot)
    assert dashboard_data._score_cache is cache


def test_index_has_cointech2u_sheet_card_and_hidden_cards():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    assert 'id="sheet-card" hidden' in html and "Estratégia — Perfis" in html and "CoinTech2u" not in html
    assert 'id="eng-card"' in html and 'id="trades-card"' in html
    for i in ("tile-last-bar", "tile-next-bar", "rdist-card", "cal-sub"):
        assert f'id="{i}"' in html


def test_live_and_pnl_report_expose_fx(_brt, monkeypatch):
    from trading_bot.web import fx
    from trading_bot.web.app import create_app

    monkeypatch.setattr(fx.requests, "get", lambda url, timeout: _fx_response("5.5"))
    bot = _make_bot()
    bot.trade_store = _pnl_bot().trade_store
    app, _ = create_app(bot)
    client = _logged(app)
    for path in ("/api/live", "/api/pnl_report"):
        body = client.get(path).get_json()
        assert body["fx"]["usd_brl"] == 5.5 and body["fx"]["fetched_at"], path


def test_js_formatters_treat_rounded_zero_as_neutral():
    """fmt.money (USD/BRL)/pct/r e cls() derivam sinal/cor do valor ARREDONDADO: −0,001 vira "$0,00" sem sinal e sem classe."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "const sgn = (v, d = 2) => Math.abs(v) < 0.5 * 10 ** -d ? 0 : Math.sign(v);" in js
    assert "const s = sgn(v), sign = s < 0 ? '−' : (signed && s > 0 ? '+' : '');" in js
    assert "const b = usd * fxRate(), s = sgn(b), sign = s < 0 ? '−' : (signed && s > 0 ? '+' : '')" in js
    assert "const z = sgn(v, d), s = z < 0 ? '−' : (signed && z > 0 ? '+' : '')" in js
    assert "const clsN = (v) => { const z = sgn(v); return z > 0 ? 'pos' : z < 0 ? 'neg' : ''; };" in js
    assert "const cls = (v) => clsN(fmt.cur(v));" in js
    assert "v < 0 ? '−'" not in js.split("const clsN")[0].split("const fmt")[1]


def test_snapshot_martingale_legs_carry_exit_marks_in_price(monkeypatch):
    """Barra de saída: cada perna traz alvo, empate (média ± taker ida e volta), próximo degrau
    e stop (folga até o piso ÷ exposição líquida do par) em PREÇO, conferidos à mão."""
    from trading_bot.core import martingale as mg
    for k, v in dict(MARTINGALE_TP_PERCENT=1.0, MARTINGALE_STEP_PERCENT=2.0, MARTINGALE_MAX_LEVELS=9,
                     MARTINGALE_STOP_LOSS_USDT=100.0, SIMULATED_BALANCE_USD=0.0).items():
        monkeypatch.setattr(global_config, k, v, raising=False)
    live = [{"symbol": "ADAUSDT", "side": "LONG", "entry_price": 0.174, "quantity": 2000.0, "mark_price": 0.17, "unrealized_pnl": -8.0},
            {"symbol": "ADAUSDT", "side": "SHORT", "entry_price": 0.172, "quantity": 500.0, "mark_price": 0.17, "unrealized_pnl": 1.0}]
    bot = _make_bot(last_known_balance=300.0,
                    known_positions={f"ADAUSDT_{p['side']}": {k: p[k] for k in ("symbol", "side", "entry_price", "quantity")} for p in live})
    bot.exchange = SimpleNamespace(get_open_positions=lambda **kw: live)
    bot.commission_rates = {"taker_rate": 0.0005}
    runner = mg.MartingaleRunner(bot)
    runner.peak = 300.0
    runner.pairs = {"ADAUSDT": mg.PairPlan("ADAUSDT", {}, {
        "LONG": mg.Leg("ADAUSDT", "LONG", level=3, last_fill=0.17), "SHORT": mg.Leg("ADAUSDT", "SHORT", level=1, last_fill=0.172)})}
    bot.martingale = runner
    legs = {leg["side"]: leg for leg in dashboard_data.collect_snapshot(bot)["martingale"]["legs"]}
    long, short = legs["LONG"], legs["SHORT"]
    assert long["mark_price"] == 0.17 and long["avg_price"] == 0.174
    assert long["tp_price"] == pytest.approx(0.17574)            # 0,174 × 1,01
    assert long["breakeven_price"] == pytest.approx(0.174174)    # 0,174 × (1 + 2×0,0005)
    assert long["next_add_price"] == pytest.approx(0.1666)       # último fill 0,170 × 0,98
    assert long["stop_price"] == pytest.approx(0.17 - 100.0 / 1500.0)   # folga $100 (300−200) ÷ (2000−500) un
    assert short["tp_price"] == pytest.approx(0.17028) and short["breakeven_price"] == pytest.approx(0.171828)
    assert short["next_add_price"] == pytest.approx(0.17544)
    assert short["stop_price"] is None                           # LONG maior: subida não leva ao piso


def test_max_drawdown_is_worst_floating_dd_since_reset(monkeypatch):
    # Card "Drawdown do pico": pior (pico acumulado − equity), % sobre o pico, hora do fundo.
    ts = [f"2026-11-14T0{i}:00:00+00:00" for i in range(5)]
    pts = [{"timestamp": t, "equity": e} for t, e in zip(ts, [90, 95, 60, 80, 70])]
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "", raising=False)
    out = dashboard_data.max_drawdown(pts)
    assert out == {"usd": 35.0, "pct": pytest.approx(36.84, abs=0.01), "at": ts[2]}
    assert dashboard_data.max_drawdown(pts[:2]) is None          # só subiu: sem drawdown
    # piso do reset de banca: o pico de 95 (antes do reset) não conta
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "2026-11-14T03:00:00Z", raising=False)
    assert dashboard_data.max_drawdown(pts) == {"usd": 10.0, "pct": 12.5, "at": ts[4]}
    # a chave viaja no /api/history junto com a curva
    assert "max_drawdown" in dashboard_data.collect_history(_make_bot())
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert 'id="st-dd-w"' in html


def test_navigation_one_name_per_page_title_tabbar_and_compact_balance():
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    shell = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    mobile = open("trading_bot/web/static/css/mobile.css", encoding="utf-8").read()
    nav = html.split('<nav class="nav" id="nav">')[1].split("</nav>")[0]
    tabbar = html.split('<nav class="tabbar"')[1].split("</nav>")[0]
    # um nome só por página: a barra inferior do celular repete o rótulo do menu lateral
    side = dict(re.findall(r'data-page="([^"]+)" title="[^"]*">.*?<span>([^<]+)</span></a>', nav))
    bottom = re.findall(r'<a href="#([^"]+)" data-page="[^"]+">([^<]+)</a>', tabbar)
    assert bottom == [("overview", "Início"), ("pnl", "P&amp;L"), ("sheet", "Estratégia"), ("market", "Mercado")]
    assert all(side[page] == label for page, label in bottom)
    assert "Dashboard</span>" not in html and "Par ativo" not in html and ">Geral<" not in html
    # as páginas que não cabem na barra abrem pelo "Mais" (a mesma gaveta do ☰), que fica marcado quando a página atual é uma delas
    assert '<button type="button" id="tab-more" aria-controls="sidebar" aria-expanded="false"' in tabbar and ">Mais</button>" in tabbar
    # Mesa: o "Mais" abre a gaveta; o ☰ do topo também, exceto no desktop, onde recolhe/expande o trilho de ícones
    assert "$('tab-more').addEventListener('click', () => setSidebar(!document.body.classList.contains('nav-open')));" in js
    assert "$('sidebar-toggle').addEventListener('click', () => { if (sideDesk.matches) setFolded(!isFolded()); else setSidebar(!document.body.classList.contains('nav-open')); });" in js
    assert "$('tab-more').classList.toggle('on', !$$('.tabbar a').some(a => a.dataset.page === name));" in js
    assert ".tabbar a, .tabbar button { flex:1;" in mobile and ".tabbar a.on, .tabbar button.on {" in shell
    # "Posições" não é página: saiu do menu; o link direto para o card continua valendo e marca o item da página
    assert 'href="#overview/legs-card"' not in html and "data-target=" not in nav
    assert "(a.dataset.target || '') === navTarget);" in js and "const inPage = !!rawTarget && !!$(rawTarget)" in js
    # cada página com o seu nome: título da aba e cabeçalho (o Início mantém a manchete)
    assert '<h2 class="headline-t" id="page-title">Sua banca, em foco.</h2>' in html
    assert "document.title = `${label} · ${BASE_TITLE}`;" in js and "$('page-title').textContent = name === PAGES[0] ? HEADLINE : label;" in js
    # cards de saldo completos só no Início; nas outras páginas, faixa de uma linha (e só saldo + hoje no celular)
    sub = 'body[data-page-now]:not([data-page-now="overview"]) .kpis-top'
    assert "document.body.dataset.pageNow = name;" in js
    assert sub + " :is(.kpi-ic, .kpi-s, .kpi-d, .brl, .info) { display:none; }" in shell
    assert "@media (max-width: 600px) { " + sub + " .kpi:nth-of-type(n+3) { display:none; } }" in shell
    # as moedas saíram do Dashboard: são o seletor de par da página Mercado; o gráfico do par fica no Dashboard de toda conta do martingale
    market = html.split('<div class="page" data-page="market"')[1].split('<div class="page"')[0]
    assert '<div class="asset-row mk-pairs" role="tablist"' in market and 'id="mini-assets"' not in html and "$('mini-assets')" not in js
    mini = js.split("function renderMini(")[1].split("function renderWatch(")[0]
    assert "const syms = mk.pairs," in mini and '<button type="button" class="asset${on ? \' on\' : \'\'}" role="tab" data-sym="${esc(sym)}"' in mini
    # sem moeda em operação o card fica com o aviso no lugar do gráfico (não some nem cai numa lista padrão)
    assert "$('ov-chart-card').hidden = !mgOf(state.live).legs;" in js and 'id="ov-chart-empty"' in html
    assert "if (!ov.sym || $('ov-chart-card').hidden) return;" in js
    assert "ovFetchMini(); mk.miniTimer = setInterval(ovFetchMini, 60000);" in js and "...watchSyms(), ...mk.pairs, 'BTCUSDT', ...watchSyms({})]" in js


def test_components_mobile_cards_empty_columns_legend_calendar_and_wording():
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    asst = open("trading_bot/web/static/js/assistant.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    shell = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    # posições no celular: lista de cartões (sem rolagem lateral), cada número com o seu rótulo
    hold_js = js.split("function renderHold(")[1].split("function renderActivity(")[0]
    assert hold_js.count('data-l="Resultado"') == 2 and hold_js.count('data-l="Retorno"') == 2 and hold_js.count('data-l="Valor"') == 2
    cards = shell.split("@media (max-width: 600px) {\n    .hold-table, .hold-table tbody, .hold-table tr, .hold-table td { display:block; }".replace("\n", "\r\n" if "\r\n" in shell else "\n"))[1]
    assert ".hold-table thead { display:none; }" in cards and '.hold-table tr.hold-g { grid-template-areas:"coin coin side tgl" "pnl roe val val";' in cards
    assert ".hold-table td[data-l]::before { content:attr(data-l);" in cards
    # Operações: R, MFE e MAE somem quando nenhuma operação tem o dado (as posições das colunas batem com o CSS)
    head = html.split('id="trades-table"')[1].split("</thead>")[0]
    ths = re.findall(r"<th [^>]*>(?:<button>)?([^<]+)", head)
    assert len(ths) == 13 and ths[6] == "R" and ths[10:12] == ["MFE", "MAE"]
    assert "$('trades-table').classList.toggle('no-r', !hasR); $('trades-table').classList.toggle('no-exc', !hasExc);" in js
    assert ("#trades-table.no-r :is(th, td):nth-child(7), #trades-table.no-exc :is(th, td):nth-child(11), "
            "#trades-table.no-exc :is(th, td):nth-child(12) { display:none; }") in shell
    # Resumo de ontem: a frase que enumera pares vira selos (sem innerHTML com texto do servidor)
    report = asst.split("async function loadReport(")[1].split("// alertas reais")[0]
    assert "function pairList(line)" in asst and "ul.className = 'report-pairs';" in report and "innerHTML = '<h3>" not in report
    assert ".report-pairs li {" in css
    # Simulações: cenários com cores de série (não as de status), legenda visível, referência neutra tracejada
    sim = js.split("function renderSim(")[1].split("function simVisible(")[0]
    assert "colors = [cssv('--ring-2'), cssv('--ring-1'), cssv('--ring-3')]" in sim and "p.warn" not in sim and "p.good" not in sim
    assert "borderColor: p.dim, backgroundColor: p.dim, borderWidth: 1.5, borderDash: [6, 4]" in sim
    assert '<p class="legend" id="sim-legend"></p>' in html and "$('sim-legend').innerHTML = " in sim and ".sw-dash {" in css
    # prazos em anos e meses, nunca "~1892 dias"
    assert "const dz = (n) => n === 0 ? 'Já alcançado' : isNum(n) ? span(n) : 'Não alcança';" in sim
    assert "} dias`" not in sim and "kpi('4. Tempo reinvestindo até lá (sem depositar)', dz(req.days_to_target)," in sim and "${span(eta)} no ritmo atual" in sim
    # progresso neutro não usa o amarelo de "atenção"
    assert ".sim-goal:not(.ok) .kpi-bar i" not in shell and ".kpi-bar i { display:block; height:100%; width:0; border-radius:4px; background:var(--brand-gradient);" in shell
    # Calendário: no mínimo 14 semanas, com os dias da semana, ao lado dos totais; subtítulo diz o que ele conta
    cal = html.split('id="cal-card"')[1].split("</details>")[0]
    assert cal.index('class="cal-body"') < cal.index('class="cal-side"') < cal.index('id="calendar"') < cal.index('class="cal-agg"') < cal.index('id="cal-table"')
    assert "const CAL_MIN_WEEKS = 14;" in js and "minStart.setUTCDate(minStart.getUTCDate() - (CAL_MIN_WEEKS * 7 - 1));" in js
    assert "grid-template-rows:repeat(7, 18px); grid-template-columns:30px; grid-auto-columns:18px;" in css and ".cal-body { display:flex; flex-wrap:wrap;" in css
    assert "'operações fechadas pelo robô, um quadrado por dia (o extrato da conta fica em \"P&L diário\") · '" in js
    # plural de verdade em vez de "palavra(s)"
    py = open("trading_bot/web/simulation.py", encoding="utf-8").read() + open("trading_bot/ai/daily_report.py", encoding="utf-8").read()
    for lazy in ("operação(ões)", "posição(ões)", "moeda(s)", "dia(s)", "ciclo(s)", "faixa(s)", "conta(s)", "rodada(s)", "lançamento(s)", "stop(s)", "fechada(s)", "aberta(s)"):
        assert all(lazy not in src for src in (js, asst, html, py)), lazy
    assert "const pl = (n, one, many) => `${n} ${Number(n) === 1 ? one : many}`;" in js
    assert "{{ accounts|length }} {{ 'conta' if accounts|length == 1 else 'contas' }}" in html
    # termos em português na tela (a sigla fica só na explicação); LONG/SHORT seguem como na corretora
    assert "<button type=\"button\">Retorno <small>sobre a margem</small></button>" in html and ">ROE <" not in html
    assert "ROI total" not in html and html.count("Retorno total") == 2 and "['Retorno total', roi, pal.warn, 2]" in js and "`ROE ${" not in js
    assert ".replace(/Take Profit/gi, 'Alvo de lucro').replace(/Stop Loss/gi, 'Stop de perda')" in js
    assert "`TP ${" not in js and "alvo (TP)" not in js


def test_visual_consistency_fonts_live_test_limit_calendar_and_mobile_header():
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    app_src = open("trading_bot/web/app.py", encoding="utf-8").read()
    # 1) o canvas só usa fontes que o site carrega: família inexistente cai na serifada do navegador
    families = set(re.findall(r"@font-face \{ font-family:'([^']+)'", css))
    assert {"IBM Plex Sans Condensed", "IBM Plex Mono"} <= families and "JetBrains" not in js and "Jakarta" not in js
    # Mesa usa IBM Plex; Órbita só carrega Hanken Grotesk (orbita.css): o canvas segue o layout do <html>
    orbita_css = open("trading_bot/web/static/css/orbita.css", encoding="utf-8").read()
    assert "Hanken Grotesk" in set(re.findall(r"@font-face \{ font-family:'([^']+)'", orbita_css))
    assert """const MONO = ORBITA ? "'Hanken Grotesk', system-ui, sans-serif" : "'IBM Plex Mono', ui-monospace, monospace", SANS = ORBITA ? MONO : "'IBM Plex Sans Condensed', system-ui, sans-serif";""" in js
    assert "titleFont: { family: SANS, size: 11 }, bodyFont: { family: MONO, size: 11 } });" in js
    assert """document.fonts.load(`12px ${MONO.split(',')[0]}`).then(() => Object.values(charts).forEach(""" in js   # redesenha quando a fonte chega
    # 2) "Teste ao vivo" usa o limite de queda real da conta (o mesmo do painel de risco)
    assert 'data["forward_test"] = forward_test.with_dd_limit(data.get("forward_test"), stop["limit_pct"], stop["floor_usd"])' in app_src
    assert 'a maior queda ficar abaixo de <span id="ft-lim">20%</span>.' in html
    assert "limTxt = isNum(lim) ? fmt.flat(lim) + '%' : '—'" in js and "$('ft-lim').textContent = limTxt;" in js
    # 4) o Calendário diz o fuso que de fato usa (0 = UTC, igual à análise do P&L); nada de "BRT" fixo
    assert "em BRT" not in js and "em BRT" not in html
    assert "(!tz ? 'dia UTC (como na corretora)' : tz === -3 ? 'dia no horário de Brasília (UTC−3)' :" in js
    live_fn = js.split("const s = l.summary || {}, ft = l.forward_test || {}, h = l.health, e = l.engine, pos = l.positions || [];")[1]
    assert live_fn.index("fmt.tzOffset = Number(l.tz_offset_hours) || 0;") < live_fn.index("renderEngine(e, pos);")   # fuso antes de quem o usa
    # 5) ganho é verde também no Calendário (células e legenda)
    assert ".cal i.pos { border-color:transparent; background:var(--good); }" in css
    assert ".sw-pos { width:10px; height:10px; border-radius:2px; background:var(--good); }" in css
    assert "verde para dia de ganho, vermelho para dia de perda" in html
    # 3) celular: linha 1 = menu, título, estado e avatar; os selos descem inteiros para a linha 2 (nada cortado) e o
    #    relógio divide essa linha com eles e com o seletor de conta, em vez de ficar sozinho numa terceira
    mobile = css.split("@media (max-width: 760px) {")[1].split(".top-title { font-size:18px; }")[0]
    assert ".top-id { display:contents; }" in mobile and "overflow-x:auto" not in mobile
    assert 'header.top::after { content:""; order:4; flex-basis:100%; height:0; }' in mobile
    assert ".profile { order:3; margin-left:auto; }" in mobile and ".top-id > .chip:not(#ctx-chip), .top-id > .tag { order:5; margin-top:8px; }" in mobile
    assert ".acct { order:6; flex:1 1 150px; min-width:0; margin-top:8px; } .clock { order:7; margin-left:auto; margin-top:8px; }" in mobile
    shell = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert "@media (max-width: 760px) { .acct .acct-sel { flex:1; min-width:0; max-width:none; min-height:40px; text-overflow:ellipsis; } }" in shell
    assert "@media (max-width: 480px) { .top:has(.acct) .clock { display:none; } }" in shell


def test_info_buttons_open_a_popover_instead_of_a_native_title():
    # O "i" de informação é um botão de verdade (mouse, teclado e toque) que abre um balão; nada de title nativo, que
    # só aparece parando o mouse e não existe no celular. Todo card tem o seu, inclusive os novos (Resumo, Risco...).
    from trading_bot.web.app import create_app
    tpl = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    shell = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert ('{% macro info(text, tip=\'\') %}<button type="button" class="info" aria-label="Mais informações" aria-expanded="false"'
            ' data-info="{{ text }}"{% if tip %} data-tip="{{ tip }}"{% endif %}>i</button>{% endmacro %}') in tpl
    # todo título de card leva o botão (ficam de fora só a manchete da página e um título só para leitor de tela)
    bare = [h for h in re.findall(r"<h2[^>]*>.*?</h2>", tpl.split('<template id="app-tpl">')[0], flags=re.S) if "{{ info(" not in h]
    assert bare == ['<h2 class="headline-t" id="page-title">Sua banca, em foco.</h2>', '<h2 id="ov-chart-h" class="sr-only">Gráfico do par</h2>']
    for hid in ("sum-h", "risk-h", "report-h", "eq-h", "ft-h"):   # os componentes novos também
        assert re.search(r'<h2 id="%s">[^<{]+\{\{ info\("' % hid, tpl), hid
    texts = re.findall(r'\{\{ info\("([^"]*)"(?:, .*?)?\) \}\}', tpl)   # 2º argumento opcional: a dica do tutorial (data-tip)
    assert len(texts) == tpl.count("{{ info(") >= 47 and all(40 <= len(t) <= 320 and t.endswith(".") for t in texts)
    # cards de saldo e itens do painel de risco: o texto saiu do title do bloco e foi para o botão ao lado do rótulo
    assert not re.search(r'<(?:article class="kpi"|div class="risk-i")[^>]*\btitle=', tpl)
    assert tpl.count('<span class="kpi-l">') == len(re.findall(r'<span class="kpi-l">[^<{]+\{\{ info\(', tpl)) >= 11
    # página servida: cada botão sai com o texto escapado dentro de data-info
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    served = re.findall(r'<button type="button" class="info" aria-label="Mais informações" aria-expanded="false" data-info="([^"]*)"(?: data-tip="[^"]*")?>i</button>', html)
    assert len(served) == html.count('class="info"') >= 30 and all(t and "{{" not in t and "<" not in t for t in served)
    tips = re.findall(r'class="info"[^>]* data-tip="([^"]*)">i</button>', html)   # a dica sai pronta (variáveis do template resolvidas)
    assert len(tips) >= 6 and all(t and "{{" not in t and "tip_" not in t and "<" not in t for t in tips)
    assert "{{ info(" not in html and "macro info" not in html
    # sem o "i" decorativo de antes (pseudo-elemento que não recebia foco nem toque)
    assert "h2::after" not in css and ".kpi-l::after" not in shell
    assert ".info::after { content:\"\"; position:absolute; inset:-9px; border-radius:50%; }" in css   # área de toque maior que a marca
    assert ".info:hover, .info:focus-visible, .info[aria-expanded=\"true\"]" in css and ".info-pop { position:fixed; z-index:95;" in css
    # um balão só, role=tooltip, ligado ao botão por aria-describedby
    assert "infoPop.id = 'info-pop'; infoPop.className = 'info-pop'; infoPop.setAttribute('role', 'tooltip'); infoPop.hidden = true;" in js
    assert "infoPop.textContent = btn.dataset.info || '';" in js   # textContent: o texto nunca vira HTML
    assert "btn.setAttribute('aria-describedby', 'info-pop'); btn.setAttribute('aria-expanded', String(infoPinned));" in js
    assert "if (name) b.setAttribute('aria-label', 'Mais informações: ' + name);" in js
    block = js.split('// ───────── Botão "i" de informação ─────────')[1].split("// ───────── Resumo (linguagem simples)")[0]
    # clique/toque fixa e não abre/fecha o card recolhível (<summary>); clique fora fecha
    assert "if (b) { e.preventDefault(); e.stopPropagation(); if (infoBtn === b && infoPinned) infoHide(); else infoShow(b, true); }" in block
    assert "else if (infoBtn && !e.target.closest('#info-pop')) infoHide();" in block
    assert "if (e.pointerType !== 'mouse') return;" in block                      # hover só com mouse (no toque vale o clique)
    assert "b.matches(':focus-visible')" in block and "if (e.key === 'Tab') infoHide();" in block
    assert "infoMute = true; b.focus(); infoMute = false;" in block               # Esc fecha e devolve o foco sem reabrir
    assert "if (!infoBtn.offsetParent || r.bottom < 0 || r.top > vh) { infoHide(); return; }" in block   # botão sumiu da tela
    assert "up = r.bottom + 10 + h > vh - 8 && r.top - 10 - h > 8;" in block      # sem espaço embaixo: abre para cima
    assert "window.addEventListener('scroll', () => { if (infoBtn) infoPlace(); }, { passive: true, capture: true });" in block
    # o título do card Perpétuo troca só o texto: reescrever o <h2> inteiro apagaria o botão
    assert "$('mk-h').firstChild.nodeValue = `${d.symbol} perpétuo`;" in js and "$('mk-h').textContent" not in js


def test_summary_block_uses_the_real_stop_and_the_risk_panel_levels(tmp_path):
    # Resumo em linguagem simples (Simples | Completo): o limite de queda é o stop de portfólio REAL da conta, e o
    # semáforo é o pior nível das barras do painel de risco, sempre com número e limite ao lado.
    import json
    from trading_bot.web import accounts
    from trading_bot.services.strategy_profiles import profile_row
    # 1) runner do martingale neste processo: o piso vem dele
    runner = accounts.portfolio_stop(None, SimpleNamespace(), {"summary": {"last_balance": 10462.0},
                                                               "martingale": {"portfolio_stop_equity": 8488.0, "peak_equity": 10610.0}})
    assert runner == {"effective": True, "rule": "pct", "limit_usd": 2122.0, "floor_usd": 8488.0, "peak_usd": 10610.0, "limit_pct": 20.0, "room_usd": 1974.0}
    # 2) conta com worker: pico gravado pelo worker + perfil da conta (mesma conta do runner / do preview de perfil)
    d = tmp_path / "acc"
    d.mkdir()
    (d / "bot_state.demo.json").write_text(json.dumps({"martingale_peak_equity": 10000.0}), encoding="utf-8")
    worker = accounts.WorkerAccount(MagicMock(), str(d), account_id=7)
    live = {"summary": {"last_balance": 9000.0}, "martingale": None}
    store = SimpleNamespace(account_profile=lambda aid: "moderate")
    assert accounts.portfolio_stop(store, worker, live) == {
        "effective": True, "rule": "pct", "limit_usd": 2500.0, "floor_usd": 7500.0, "peak_usd": 10000.0, "limit_pct": 25.0, "room_usd": 1500.0}
    store.account_profile = lambda aid: "aggressive"   # stop em $ da planilha (linha do pico)
    usd = profile_row("aggressive", 10000.0)["stop_usdt"]
    assert usd > 0 and accounts.portfolio_stop(store, worker, live)["floor_usd"] == 10000.0 - usd
    # 3) sem como afirmar o piso: nada (a frase "se o limite for atingido" some em vez de prometer um número errado)
    assert accounts.portfolio_stop(store, SimpleNamespace(readonly=True), live) is None            # conta só-leitura
    assert accounts.portfolio_stop(store, worker, {"summary": {"last_balance": 0.0}}) is None      # sem saldo
    def broken(aid):
        raise RuntimeError("platform.db fora")
    assert accounts.portfolio_stop(SimpleNamespace(account_profile=broken), worker, live) is None  # perfil ilegível
    (d / "bot_state.demo.json").write_text(json.dumps({"donchian_peak_equity": 10000.0}), encoding="utf-8")
    assert accounts.portfolio_stop(store, accounts.WorkerAccount(MagicMock(), str(d), account_id=7), live) is None   # worker sem pico de martingale
    app_src = open("trading_bot/web/app.py", encoding="utf-8").read()
    assert 'data["stop"] = accounts.portfolio_stop(app.config["PLATFORM"], bot, data)' in app_src   # viaja no /api/live e no snapshot
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    # o resumo fica em destaque logo abaixo do saldo, antes do cartão do robô e fora da página (só no Início; no celular vai
    # para a tela Risco)
    assert html.index('class="kpis kpis-top"') < html.index('id="sum-card"') < html.index('id="bot-st"') < html.index('<div class="page" data-page="overview">')
    assert "html:not([data-app]) body[data-page-now]:not([data-page-now=\"overview\"]) #sum-card { display:none; }" in css
    card = html.split('id="sum-card"')[1].split("</section>")[0]
    assert 'data-view-set="simple" aria-pressed="false"' in card and 'data-view-set="full" aria-pressed="false"' in card
    for el in ("sum-robot-t", "sum-verdict-t", "sum-verdict-d", "sum-level-t", "sum-lines", "sum-coin", "sum-best", "sum-week", "sum-act"):
        assert f'id="{el}"' in card, el
    assert 'id="sum-more"' not in html and "sum-more" not in js   # sem "Ver painel completo": o seletor Simples | Completo já faz isso
    facts = card.split('id="sum-facts"')[1]
    assert facts.index('id="sum-risk"') < facts.index('id="sum-coin"') < facts.index('id="sum-best"') < facts.index('id="sum-week"')   # risco primeiro
    # painel de risco e resumo usam o mesmo limite (o stop real quando o servidor informa) e os mesmos níveis
    assert "const st = stopOf(state.live, ft)" in js and "stop = stopOf(l, ft)" in js
    assert "riskLv[id] = level || '';" in js and "const lv = (id) => ({ hot: 2, warn: 1 }[riskLv[id]] || 0), items = [], rows = [];" in js
    assert "items.sort((a, b) => b[0] - a[0]);" in js                    # vale o pior
    assert "const level = stale ? ['off', 'Sem atualização', '?'] : !stop && !worst ? ['off', '—', '?'] : SUM_LEVELS[worst];" in js   # dado velho ou sem stop: cinza, nunca verde
    assert "['ok', 'Dentro do esperado', '✓']" in js and "seguro" not in js.split("function renderSummary()")[1].split("setInterval(")[0]
    # no quadro, cada item do risco vira rótulo e número (na cor do nível); quanto falta e em que saldo o robô para usam os
    # termos do stopSay (o mesmo texto do celular, da Órbita e da Mesa); a frase segue no celular
    assert "`O robô para se o saldo cair a ${fmt.money(st.floor_usd)}`" in js and "rows.push(['Falta para o stop', esc(fmt.money(stop.room_usd))]" in js
    assert "rows.push(['Queda desde o maior saldo', tone(lv('rk-dd-m')" in js and "(stale ? '' : sumRows(rows))" in js
    # o que fazer só aparece quando há: "tudo em ordem" já diz que não há nada
    assert "$('sum-act').hidden = !acts.length;" in js and "Nada a fazer agora" not in js and "acts.push(`${note.head}: veja o aviso no topo da página.`)" in js
    # o cartão do robô (status + Controle rápido) é preenchido a cada resumo: sem essa chamada ele fica oculto
    assert "renderBotStatus(hasBot ? botStatus(s, {" in js.split("function renderSummary()")[1].split("setInterval(")[0]
    # seletor: preferência por usuário; cliente começa no Simples, admin no Completo; card pedido pelo menu abre no Completo
    assert "const VIEW_KEY = 'tradingbot-view:' + (document.body.dataset.userId || '0');" in js
    assert "let viewPref = document.body.dataset.role === 'admin' ? 'full' : 'simple';" in js
    assert "if (name === 'overview') setView(target ? 'full' : viewPref, false);" in js
    # Simples mantém os botões essenciais do Controle rápido (o mesmo card, sem duplicar): ele mora no cartão do robô, fora da
    # página, então a grade inteira some; dos controles somem os parâmetros e o modo defensivo (vira selo quando ativo).
    # Observador e conta sem robô seguem sem controles (o #ctl-card fica oculto pelo main.js). Os primeiros passos do
    # cliente sem conta (#start-card) continuam na visão Simples.
    hide = css.split('body[data-view="simple"] .page[data-page="overview"] > :not(#report-card):not(#start-card),')[1].split("{ display:none !important; }")[0]
    for sel in ('#ctl-card .ctl-kv', '#ctl-defensive'):
        assert sel in hide, sel
    assert not any(b in hide for b in ("#ctl-pause", "#ctl-resume", "#ctl-start-coin", ".ctl-close", "#bot-st"))
    assert html.count('id="ctl-card"') == 1 and "$('ctl-def-tag').hidden = !brk.active;" in js
    bot = html.split('id="bot-st"')[1].split('<div class="page" data-page="overview"')[0]
    assert 'id="ctl-card"' in bot and 'data-action="pause"' in bot and 'data-action="close_all"' in bot
    mesa = open("trading_bot/web/static/css/mesa.css", encoding="utf-8").read()
    assert 'body[data-view="simple"] .page[data-page="overview"] .ov-grid { display:none; }' not in mesa


def test_chart_events_mark_restarts_and_closing_bursts(tmp_path, monkeypatch):
    # Marcadores do gráfico do saldo: reinícios do robô (restart.log) e rajadas de fechamentos (4+ em sequência,
    # cada um a até 3 min do anterior) explicam as quedas bruscas da curva.
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc)

    def closed(sec, net, why="Take Profit"):
        return {"symbol": "BTCUSDT", "exit_time": (t0 + timedelta(seconds=sec)).isoformat(), "pnl_net": net, "close_reason": why}

    trades = [closed(-7200, 3.0), closed(-7100, 2.0),                                   # 2 fechamentos: ciclo normal, não é rajada
              closed(0, -30.0, "Stop de portfólio"), closed(20, -25.5, "Stop de portfólio"), closed(150, -10.0, "Stop de portfólio"),
              closed(300, 4.0), closed(460, -1.0, "Manual"),                            # 5 encadeados (cada gap ≤ 180 s)
              closed(900, 1.0), closed(905, 1.0), closed(910, 1.0),                     # 3 juntos: abaixo do mínimo
              {"symbol": "ETHUSDT", "timestamp": t0.isoformat()}]                       # ainda aberto: sem exit_time
    store = SimpleNamespace(recent_trades=lambda limit=500: list(reversed(trades)))     # a ordem de leitura não importa
    d = tmp_path / "acc"
    d.mkdir()
    (d / "restart.log").write_text(
        "[2026-12-01 14:36:00] Iniciando bot (backoff=5s)\n"
        "[2026-12-01 14:36:09] Bot saiu code=1\n"                                       # saída não é início
        "linha sem data\n"
        "[2026-12-02 03:00:05] Iniciando bot (backoff=10s)\n", encoding="utf-8")
    worker = SimpleNamespace(trade_store=store, runtime_dir=str(d), readonly=False)
    ev = dashboard_data.collect_chart_events(worker)
    def local(s):   # o log usa a hora local da VM
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").astimezone(timezone.utc).isoformat()
    assert ev["restarts"] == [local("2026-12-01 14:36:00"), local("2026-12-02 03:00:05")]
    assert ev["close_bursts"] == [{"t": t0.isoformat(), "t_end": (t0 + timedelta(seconds=460)).isoformat(), "count": 5,
                                   "net": -62.5, "reason": "Stop de portfólio"}]
    assert dashboard_data.CLOSE_BURST_MIN == 4 and dashboard_data.CLOSE_BURST_GAP_S == 180
    # conta só-leitura não tem robô (nem pasta): nada a marcar; o robô deste processo lê o restart.log do RUNTIME_DIR
    assert dashboard_data.collect_chart_events(SimpleNamespace(readonly=True, trade_store=None)) == {"restarts": [], "close_bursts": []}
    monkeypatch.setattr(global_config, "RUNTIME_DIR", str(d), raising=False)
    assert len(dashboard_data.collect_chart_events(_make_bot())["restarts"]) == 2
    monkeypatch.setattr(global_config, "RUNTIME_DIR", str(tmp_path / "vazio"), raising=False)
    assert dashboard_data.collect_history(_make_bot())["chart_events"] == {"restarts": [], "close_bursts": []}   # viaja no /api/history


def test_equity_chart_marks_trade_entries_and_exits_not_restarts():
    """Gráfico "Desempenho da carteira": marca entrada (vazada) e saída (verde/vermelha, rótulo "PAR ±$") de QUALQUER
    estratégia (antes só donchian_4h, nada no martingale); reinícios do robô e rajadas não são mais desenhados."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert "renderEquity(hs.portfolio_history || [], hs.recent_trades || []);" in js
    assert "t.exit_time && t.strategy_type === 'donchian_4h'" not in js
    assert "exits = tradeMarks(trades, pts, 'exit_time'), entries = tradeMarks(trades, pts, 'timestamp')" in js
    assert "charts.eq.data.datasets = [dsExits, dsEntries, dsLine];" in js and "plugins: [tradeLabels]" in js
    assert "`${coinBase(m.t.symbol)} ${m.t.side} · ${exit ? `saída · ${fmt.money(m.t.pnl_net, { signed: true })}` : 'entrada'}`" in js
    assert "evLines" not in js and "Robô reiniciou" not in js
    legend = html.split('id="drawdown-chart"')[1].split("</p>")[0]
    assert '<span id="lg-entry" hidden><i class="sw sw-ring"></i>Entrada</span>' in legend
    assert '<span id="lg-win" hidden><i class="sw sw-dot sw-good"></i>Saída com ganho</span>' in legend
    assert '<span id="lg-loss" hidden><i class="sw sw-dot sw-bad"></i>Saída com perda</span>' in legend
    assert "reiniciou" not in html.split('id="eq-card"')[1].split("</section>")[0]
    assert ".sw-ring {" in css and ".sw-dot.sw-good" in css and ".sw-tri" not in css


def test_pnl_details_and_income_tabs_paginate_client_side():
    """Abas "Detalhes" e "Financiamento e Transações": 10 linhas por página, pager "‹ Anterior · página X de Y · Próxima ›"
    (escondido com 1 página), volta à página 1 ao trocar aba/período ou quando a lista muda de tamanho."""
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    for tab in ("details", "income"):
        pager = html.split(f'id="pnl-{tab}-pager"')[1].split("</div>")[0]
        assert f'id="pnl-{tab}-prev">‹ Anterior<' in pager and f'id="pnl-{tab}-next">Próxima ›<' in pager and f'id="pnl-{tab}-page"' in pager
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "const PNL_PAGE = 10;" in js
    assert "if (pnlState.len[tab] !== rows.length) { pnlState.len[tab] = rows.length; pnlState.page[tab] = 1; }" in js
    assert "$(`pnl-${tab}-pager`).hidden = pages <= 1; $(`pnl-${tab}-page`).textContent = `página ${page} de ${pages}`;" in js
    assert "pnlPaginate('details', [...(p.trades || [])].sort(byKey(pnlState.trKey, pnlState.trDir)))" in js and "pnlPaginate('income', list.sort(byKey(pnlState.inKey, pnlState.inDir)))" in js
    assert "pnlState.tab = b.dataset.tab; pnlState.page = {};" in js


def test_klines_endpoint_serves_exchange_candles_for_chart():
    """/api/klines: velas da exchange do bot (get_klines_raw, formato Binance-like) como {t,o,h,l,c,v};
    exige auth, valida símbolo/intervalo; o modal do gráfico usa Lightweight Charts (versão pinada) em vez do iframe."""
    from trading_bot.web.app import create_app
    raw = [[1_700_000_000_000, "0.50", "0.52", "0.49", "0.51", "1234.5", 1_700_000_059_999, "0", 0, "0", "0", "0"]]
    bot = _make_bot()
    bot.exchange = SimpleNamespace(get_klines_raw=MagicMock(return_value=raw))
    app, _ = create_app(bot)
    client = _logged(app)
    assert app.test_client().get("/api/klines?symbol=ADAUSDT").status_code == 401
    r = client.get("/api/klines?symbol=adausdt&limit=5000")
    assert r.status_code == 200
    assert r.get_json() == {"symbol": "ADAUSDT", "interval": "1m",
                            "candles": [{"t": 1_700_000_000, "o": 0.5, "h": 0.52, "l": 0.49, "c": 0.51, "v": 1234.5}]}
    bot.exchange.get_klines_raw.assert_called_once_with("ADAUSDT", "1m", 1000)
    assert client.get("/api/klines?symbol=ADA/USDT").status_code == 400
    assert client.get("/api/klines?symbol=ADAUSDT&interval=2m").status_code == 400
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert "static_url('vendor/lightweight-charts-4.2.3.standalone.production.js')" in html
    assert 'id="chart-box"' in html and "chart-frame" not in html
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "fetch(`/api/klines?symbol=${encodeURIComponent(cg.sym)}&interval=1m&limit=300`" in js
    assert "try { chartSync(); }" in js and "if (cg) { clearInterval(cg.timer); cg.api.remove(); cg = null;" in js


# ---------- Plataforma › Contas (fase 2, PR B) ----------


class _FakeExchange:
    """Cliente só-leitura fake (o que ReadOnlyAccount/collect_* chamam), sem rede."""

    def __init__(self, creds, environment="demo"):
        self.creds = creds
        self.environment = environment
        self.calls = 0

    def _fetch_account(self):
        return {"wallet": 95.0, "available": 80.0, "unrealized": 1.5, "margin_balance": 96.5, "initial_margin": 15.0}

    def get_account_info(self):
        return {"wallet_balance": 95.0, "available_balance": 80.0, "unrealized_pnl": 1.5, "margin_balance": 96.5, "total_initial_margin": 15.0}

    def get_open_positions(self, force_refresh=False):
        self.calls += 1
        return [{"symbol": "ADAUSDT", "side": "LONG", "quantity": 100.0, "entry_price": 0.5, "mark_price": 0.51,
                 "unrealized_pnl": 1.0, "leverage": 10, "liquidation_price": 0.45, "margin": 5.0}]

    def invalidate_positions_cache(self):
        pass

    def get_daily_pnl_from_binance(self):
        return {"total": 0.4, "realized_pnl": 0.5, "funding_fee": -0.05, "commission": -0.05}

    def get_cumulative_income_from_binance(self, start_ms=0):
        return {"funding_fee": -0.1, "commission": -0.2}

    def get_fills(self, symbol=None, start_ms=None, end_ms=None, limit=500):
        return [{"time": end_ms - 3600000, "symbol": "ADAUSDT", "side": "sell", "action": "close", "position_side": "LONG",
                 "price": 0.52, "qty": 100.0, "notional": 52.0, "fee": -0.031, "fee_coin": "USDT", "profit": 2.0, "role": "taker",
                 "order_id": "o1", "trade_id": "t1"}]

    def get_income_history(self, **kw):
        day_ms = int(datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        return [i for i in (_inc(day_ms - 86400000 * 40, "REALIZED_PNL", 9.0),                      # fora dos 30 dias
                            _inc(day_ms - 86400000 * 3, "REALIZED_PNL", -1.5), _inc(day_ms - 86400000 * 3, "COMMISSION", -0.05),
                            _inc(day_ms + 3600000, "REALIZED_PNL", 2.0), _inc(day_ms + 3600000, "COMMISSION", -0.031),
                            _inc(day_ms + 3600000, "FUNDING_FEE", -0.01), _inc(day_ms + 7200000, "TRANSFER", 50.0))
                if i["time"] >= kw["start_time"]]


_FAKE_KEYS = {"api_key": "bg_fake_key_AB12", "api_secret": "fake-secret", "passphrase": "fake-pass"}
_FAKE_NEW = {**_FAKE_KEYS, "cpf": "529.982.247-25"}   # POST /api/accounts exige CPF


def _app_with_secret(monkeypatch):
    from trading_bot.web import accounts as acc_mod
    from trading_bot.web.app import create_app
    monkeypatch.setattr(global_config, "PLATFORM_SECRET", "segredo-de-teste", raising=False)
    monkeypatch.setattr(global_config, "BITGET_API_KEY", "k1", raising=False)
    monkeypatch.setattr(global_config, "BITGET_API_SECRET", "s1", raising=False)
    monkeypatch.setattr(global_config, "BITGET_PASSPHRASE", "p1", raising=False)
    monkeypatch.setattr(global_config, "EXCHANGE", "bitget", raising=False)
    made = []
    monkeypatch.setattr(acc_mod, "exchange_client", lambda exchange, creds, environment="demo", runtime_dir=None: made.append(_FakeExchange(creds, environment)) or made[-1])
    app, _ = create_app(_make_bot())
    return app, made


def test_platform_accounts_migration_public_rows_and_key_replacement(tmp_path):
    """Banco da fase 1 ganha active/last_check_*; linha pública nunca traz secret/passphrase, só os 4 últimos da key."""
    import sqlite3
    from trading_bot.web.platform import PlatformStore
    db = tmp_path / "p.db"
    first = PlatformStore(str(db), secret="s")
    uid = first.create_user("admin", "secret")
    aid = first.create_account(uid, "bitget", "principal", **_FAKE_KEYS)
    con = sqlite3.connect(db)
    con.executescript("ALTER TABLE accounts RENAME TO accounts_old;"
                      "CREATE TABLE accounts AS SELECT id, user_id, exchange, label, api_key_enc, api_secret_enc, passphrase_enc, created_at FROM accounts_old;"
                      "DROP TABLE accounts_old;")
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")   # migra as colunas novas
    acc = store.account(aid)
    assert acc["active"] is True and acc["has_keys"] is True and acc["key_last4"] == "AB12" and acc["owner"] == "admin"
    assert acc["environment"] == "demo" and store._environment_added is True
    store.set_account_environment(aid, "prod")
    assert store.account(aid)["environment"] == "prod"
    with pytest.raises(ValueError):
        store.set_account_environment(aid, "staging")
    assert PlatformStore(str(db), secret="s")._environment_added is False
    assert not {"api_key_enc", "api_secret_enc", "passphrase_enc", "api_key"} & set(acc)
    store.record_account_check(aid, False, "apikey inválida")
    assert store.account(aid)["last_check_ok"] is False and store.account(aid)["last_check_msg"] == "apikey inválida"
    store.set_account_keys(aid, "nova_key_ZZ99", "s2", "p2")
    acc = store.account(aid)
    assert acc["key_last4"] == "ZZ99" and acc["last_check_ok"] is None and store.account_credentials(aid)["api_secret"] == "s2"
    store.set_account_label(aid, "renomeada")
    store.set_account_active(aid, False)
    assert store.account(aid)["label"] == "renomeada" and store.account(aid)["active"] is False
    assert [a["id"] for a in store.all_accounts()] == [aid]


def test_accounts_api_crud_ownership_test_connection_and_no_secret_leak(monkeypatch):
    from trading_bot.web import accounts as acc_mod
    app, made = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    uid = store.create_user("maria", "senha-forte")
    admin, maria = app.test_client(), app.test_client()
    _login(admin)
    _login(maria, user="maria", pw="senha-forte")
    assert admin.post("/api/accounts", json={}).status_code == 400   # CSRF
    assert _post(admin, "/api/accounts", {"label": "x", "api_key": "k"}).status_code == 400   # chaves incompletas
    assert _post(admin, "/api/accounts", {"exchange": "okx", **_FAKE_NEW}).status_code == 400
    # admin cria conta para a maria
    r = _post(admin, "/api/accounts", {"label": "Bitget da Maria", "user_id": uid, **_FAKE_NEW})
    assert r.status_code == 201
    acc = r.get_json()["account"]
    aid = acc["id"]
    assert acc["owner"] == "maria" and acc["key_last4"] == "AB12" and "api_secret" not in acc and "fake-secret" not in r.data.decode()
    # user comum só vê as próprias; admin vê todas com o dono; checagem ok na criação já ligou o marcador do worker
    mine = maria.get("/api/accounts").get_json()["accounts"]
    assert [a["id"] for a in mine] == [aid] and mine[0]["has_bot"] is True and mine[0]["worker_enabled"] is True
    everything = admin.get("/api/accounts").get_json()["accounts"]
    assert [(a["id"], a["owner"], a["has_bot"]) for a in everything] == [(1, "admin", True), (aid, "maria", True)]
    # a conta do bot deste processo mostra o ambiente do processo (BITGET_DEMO), não a coluna do banco
    monkeypatch.setattr(acc_mod.config, "BITGET_DEMO", True, raising=False)
    assert admin.get("/api/accounts").get_json()["accounts"][0]["environment"] == "demo"
    html = admin.get("/").data.decode()   # seletor do topo e badge seguem a mesma regra
    assert 'data-acct-env="demo"' in html and '<option value="1"' in html and 'data-env="demo">' in html.split('<option value="1"')[1].split("</option>")[0]
    monkeypatch.setattr(acc_mod.config, "BITGET_DEMO", False, raising=False)
    assert 'data-acct-env="prod"' in admin.get("/").data.decode()
    assert admin.get("/api/accounts").get_json()["accounts"][0]["environment"] == "prod"
    # maria não mexe na conta 1 (do admin); mexe na dela
    assert _post(maria, "/api/accounts/1/label", {"label": "hack"}).status_code == 404
    assert _post(maria, f"/api/accounts/{aid}/label", {"label": "Minha Bitget"}).get_json()["account"]["label"] == "Minha Bitget"
    assert _post(maria, f"/api/accounts/{aid}/label", {"label": ""}).status_code == 400
    # testar conexão: read-only fake; resultado gravado como última checagem
    r = _post(maria, f"/api/accounts/{aid}/test", {})
    assert r.status_code == 200 and r.get_json()["ok"] is True and r.get_json()["positions"] == 1 and r.get_json()["equity"] == 96.5
    assert made[-1].creds == _FAKE_KEYS and r.get_json()["account"]["last_check_ok"] is True
    # erro da corretora volta como mensagem, sem a chave
    monkeypatch.setattr(acc_mod, "exchange_client", lambda exchange, creds, environment="demo", runtime_dir=None: (_ for _ in ()).throw(ConnectionError("Não foi possível conectar à Bitget: apikey inválida")))
    r = _post(maria, f"/api/accounts/{aid}/test", {})
    assert r.get_json()["ok"] is False and "apikey inválida" in r.get_json()["error"] and "bg_fake" not in r.data.decode()
    assert r.get_json()["account"]["last_check_ok"] is False
    # substituir chaves: só os 4 últimos mudam na resposta; checagem zera
    r = _post(maria, f"/api/accounts/{aid}/keys", {"api_key": "outra_key_CD34", "api_secret": "s2", "passphrase": "p2"})
    assert r.get_json()["account"]["key_last4"] == "CD34" and r.get_json()["account"]["last_check_ok"] is None
    assert _post(maria, f"/api/accounts/{aid}/keys", {"api_key": "só-key"}).status_code == 400
    # desativar: some de /api/me e das rotas de dados; a conta do bot não desativa
    assert _post(admin, "/api/accounts/1/active", {"active": False}).status_code == 400
    assert _post(maria, f"/api/accounts/{aid}/active", {"active": False}).status_code == 200
    assert maria.get("/api/me").get_json()["accounts"][0]["active"] is False
    assert maria.get(f"/api/live?account={aid}").status_code == 404
    assert _post(maria, f"/api/accounts/{aid}/active", {"active": True}).status_code == 200


def test_account_without_bot_serves_readonly_snapshot_and_blocks_controls(monkeypatch):
    """Conta cadastrada sem bot neste processo: /api/live, /api/summary e /api/fills leem da exchange com as
    chaves da conta (handle só-leitura, cache de posições); Pausar/Retomar/Fechar respondem 409."""
    from trading_bot.web import accounts as acc_mod
    app, made = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    uid = store.create_user("maria", "senha-forte")
    aid = store.create_account(uid, "bitget", "da maria", **_FAKE_KEYS)
    empty = store.create_account(uid, "bitget", "sem chaves")
    client = app.test_client()
    _login(client, user="maria", pw="senha-forte")
    html = client.get("/").data.decode()
    assert 'id="acct-sel"' in html and 'data-has-bot="0"' in html and html.split('id="acct-sel"')[1].split("</select>")[0].count("<option") == 2
    live = client.get("/api/live").get_json()   # default: 1ª conta ativa da maria (sem bot) → só-leitura
    assert len(made) == 1 and made[0].creds == _FAKE_KEYS
    assert live["summary"]["running"] is False and live["summary"]["unrealized_pnl"] == 1.5
    assert [p["symbol"] for p in live["positions"]] == ["ADAUSDT"] and live["positions"][0]["mark_price"] == 0.51
    assert live["martingale"] is None
    assert client.get(f"/api/summary?account={aid}").status_code == 200
    assert len(made) == 1 and made[0].calls <= 3   # handle reaproveitado; posições em cache de 5 s
    assert client.get(f"/api/fills?account={aid}").status_code == 200
    assert client.get(f"/api/live?account={empty}").status_code == 404   # sem chaves: nada a ler
    for path in ("/api/control/pause", "/api/control/resume", "/api/control/close_all"):
        assert _post(client, f"{path}?account={aid}", {}).status_code == 409
    assert _post(client, f"/api/positions/ADAUSDT/close?account={aid}", {"confirm": "ADAUSDT"}).status_code == 409
    # trocar as chaves descarta o handle: o próximo poll cria outro cliente com as chaves novas
    _post(client, f"/api/accounts/{aid}/keys", {"api_key": "outra_key_CD34", "api_secret": "s2", "passphrase": "p2"})
    client.get(f"/api/live?account={aid}")
    assert len(made) == 3 and made[-1].creds["api_key"] == "outra_key_CD34"   # a do meio é a checagem de saque
    assert acc_mod.probe("bitget", {"api_key": "", "api_secret": "", "passphrase": ""})["ok"] is False


def test_readonly_account_pnl_report_and_fills_come_from_exchange(monkeypatch, _brt):
    """Conta sem bot: /api/pnl_report usa o extrato da corretora como fonte de trades (hoje/7d/30d, por símbolo,
    fechamentos) e ignora o piso PNL_SINCE_UTC do bot; /api/fills lê os fills com as chaves da conta."""
    from trading_bot.web import pnl_report
    pnl_report._memo.clear()
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "2030-01-01T00:00:00Z", raising=False)   # piso do bot: não vale aqui
    app, made = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    aid = store.create_account(store.create_user("maria", "senha-forte"), "bitget", "da maria", **_FAKE_KEYS)
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    p = maria.get(f"/api/pnl_report?account={aid}").get_json()
    assert p["income_ok"] is True and p["today_pnl"]["usd"] == pytest.approx(1.959)
    assert p["windows"]["d7"]["usd"] == pytest.approx(0.409) and p["windows"]["d30"]["usd"] == pytest.approx(0.409)
    assert p["today_pnl"]["pct"] == pytest.approx(1.959 / 96.5 * 100, rel=1e-3)   # sem snapshot: % sobre a equity ao vivo
    assert p["by_symbol"] == [{"symbol": "ADAUSDT", "net": 0.409, "trades": 2, "wins": 1, "fees": 0.081, "funding": -0.01, "win_rate": 50.0}]
    assert p["totals"]["trades"] == 2 and p["totals"]["net"] == 0.5 and p["totals"]["best"] == 2.0
    assert [t["pnl_net"] for t in p["trades"]] == [2.0, -1.5] and p["trades"][0]["qty"] is None
    assert p["income_totals"]["TRANSFER"] == 50.0 and len(p["calendar"]) == 30
    f = maria.get(f"/api/fills?account={aid}").get_json()
    assert f["total"] == 1 and f["fills"][0]["symbol"] == "ADAUSDT" and f["fills"][0]["bot_trade_id"] is None and f["profit_total"] == 2.0
    # a conta do bot (com TradeStore) continua respeitando o piso: nada do extrato entra
    admin = app.test_client()
    _login(admin)
    assert admin.get("/api/pnl_report").get_json()["today_pnl"]["usd"] == 0.0


def test_socket_connect_only_for_owner_of_the_bot_account(monkeypatch):
    """Eventos do socket são broadcast do bot deste processo: usuário sem conta com bot não conecta (fica no polling)."""
    from trading_bot.web.app import create_app
    app, socketio = create_app(_make_bot())
    store = app.config["PLATFORM"]
    store.create_user("maria", "senha-forte")
    admin, maria = app.test_client(), app.test_client()
    _login(admin)
    _login(maria, user="maria", pw="senha-forte")
    assert socketio.test_client(app, flask_test_client=admin).is_connected()
    assert not socketio.test_client(app, flask_test_client=maria).is_connected()


def test_bitget_connection_with_platform_credentials_skips_boot_probe(monkeypatch):
    from trading_bot.infra import bitget_client as bg
    monkeypatch.setattr(bg.config, "BITGET_API_KEY", "env-key", raising=False)
    monkeypatch.setattr(bg.config, "BITGET_DEMO", False, raising=False)
    monkeypatch.setattr(bg.requests.Session, "request", lambda self, *a, **k: (_ for _ in ()).throw(AssertionError("sem rede no construtor")))
    c = bg.BitgetConnection(credentials={"api_key": "acct-key", "api_secret": "acct-secret", "passphrase": "acct-pass"})
    assert c.api_key == "acct-key" and c.passphrase == "acct-pass" and c.demo is False
    # ambiente por conta: `demo` explícito vence o BITGET_DEMO do processo; None segue o processo
    assert bg.BitgetConnection(credentials={"api_key": "k", "api_secret": "s", "passphrase": "p"}, demo=True).demo is True
    assert bg.BitgetConnection(credentials={"api_key": "k", "api_secret": "s", "passphrase": "p"}, demo=None).demo is False


# ---------- Plataforma › ambiente por conta + cache por conta (fase 2b, PR C) ----------


def test_seed_sets_bot_account_environment_from_process(monkeypatch, tmp_path):
    """Conta 1 (bot) nasce no ambiente do processo (BITGET_DEMO); num banco antigo a coluna migra e o seed ajusta."""
    import sqlite3
    from trading_bot.web.platform import PlatformStore
    cfg = SimpleNamespace(DASHBOARD_USERNAME="admin", DASHBOARD_PASSWORD="secret", EXCHANGE="bitget", BITGET_DEMO=False,
                          BITGET_API_KEY="k", BITGET_API_SECRET="s", BITGET_PASSPHRASE="p")
    db = tmp_path / "p.db"
    store = PlatformStore(str(db), secret="s")
    seeded = store.seed_from_env(cfg)
    assert store.account(seeded["account_id"])["environment"] == "prod"
    # banco da fase 2 (sem a coluna) com a conta já criada: ALTER + seed põem a conta do bot no ambiente do processo
    con = sqlite3.connect(db)
    con.executescript("ALTER TABLE accounts RENAME TO o;"
                      "CREATE TABLE accounts AS SELECT id, user_id, exchange, label, api_key_enc, api_secret_enc, passphrase_enc, created_at, active FROM o;"
                      "DROP TABLE o;")
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")
    assert store.account(1)["environment"] == "demo"   # default da coluna, antes do seed
    store.seed_from_env(cfg)
    assert store.account(1)["environment"] == "prod"
    cfg.BITGET_DEMO = True
    store.seed_from_env(cfg)   # coluna já existia: o seed não mexe mais (idempotente)
    assert store.account(1)["environment"] == "prod"


def test_account_environment_api_probe_and_handle_use_account_environment(monkeypatch):
    from trading_bot.web import accounts as acc_mod
    app, made = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    store.create_user("maria", "senha-forte")
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    _accept_terms(maria)
    assert _post(maria, "/api/accounts", {"label": "x", "environment": "staging", **_FAKE_NEW}).status_code == 400
    r = _post(maria, "/api/accounts", {"label": "Bitget real", "environment": "prod", **_FAKE_NEW})
    aid = r.get_json()["account"]["id"]
    assert r.get_json()["account"]["environment"] == "prod"
    store.create_account(store.user_by_name("maria")["id"], "bitget", "Bitget demo", **_FAKE_KEYS)   # 2 contas → seletor no topo
    html = maria.get("/").data.decode()
    # a opção traz só o nome; o ambiente vai no badge #acct-env dentro do mesmo controle (main.js lê data-env)
    assert 'data-env="prod">Bitget real</option>' in html and 'data-env="demo">Bitget demo</option>' in html and 'id="acct-env"' in html
    # Testar conexão e o handle só-leitura criam o cliente no ambiente DA CONTA
    _post(maria, f"/api/accounts/{aid}/test", {})
    assert made[-1].environment == "prod"
    maria.get(f"/api/live?account={aid}")
    assert made[-1].environment == "prod"
    # trocar o ambiente zera a checagem, descarta o handle e o próximo poll usa demo
    r = _post(maria, f"/api/accounts/{aid}/environment", {"environment": "demo"})
    assert r.status_code == 200 and r.get_json()["account"]["environment"] == "demo" and r.get_json()["account"]["last_check_ok"] is None
    maria.get(f"/api/live?account={aid}")
    assert made[-1].environment == "demo"
    assert _post(maria, f"/api/accounts/{aid}/environment", {"environment": "x"}).status_code == 400
    # a conta do bot segue o processo: não troca pelo painel
    admin = app.test_client()
    _login(admin)
    assert _post(admin, "/api/accounts/1/environment", {"environment": "prod"}).status_code == 400
    assert acc_mod.probe("bitget", _FAKE_KEYS, "prod")["ok"] is True and made[-1].environment == "prod"


def test_binance_summary_is_cached_per_account_and_rate_limits_failures(monkeypatch):
    """Duas contas (dois objetos exchange) têm caches independentes; conta com falha não é chamada de novo antes de 5 s."""
    from trading_bot.web import data as dash
    calls = {"a": 0, "b": 0}

    def ex(name, fail=False):
        def info():
            calls[name] += 1
            if fail:
                raise ConnectionError("fora")
            return {"wallet_balance": 10.0 if name == "a" else 20.0, "unrealized_pnl": 0.0}
        return SimpleNamespace(get_daily_pnl_from_binance=lambda: {"total": 1.0}, get_account_info=info)
    t = [1000.0]
    monkeypatch.setattr(dash.time, "monotonic", lambda: t[0])
    dash._binance_cache.clear()
    a, b = ex("a"), ex("b", fail=True)
    assert dash._binance_summary(a, None)["wallet_balance"] == 10.0
    assert "wallet_balance" not in dash._binance_summary(b, None)
    assert dash._binance_summary(a, None)["wallet_balance"] == 10.0 and calls == {"a": 1, "b": 1}   # cada conta no seu cache
    dash._binance_summary(b, None)
    assert calls["b"] == 1                      # falha: gap mínimo de 5 s, sem martelar a API
    t[0] += 6
    dash._binance_summary(b, None)
    assert calls["b"] == 2 and calls["a"] == 1  # b tenta de novo; a ainda dentro dos 15 s
    t[0] += 20
    dash._binance_summary(a, None)
    assert calls["a"] == 2 and id(b) not in dash._binance_cache   # entradas velhas são descartadas


def test_burst_of_live_polls_hits_exchange_once_per_account(monkeypatch):
    """Rajada de /api/live (celular acordando, 22/12/26): N threads com cache frio = 1 chamada por endpoint na corretora,
    não N (eram 429 e "Connection pool is full", que também derrubavam o tick do monitor)."""
    import threading
    import time as _time
    from trading_bot.web import data as dash
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "", raising=False)
    calls = {"daily": 0, "info": 0, "income": 0}

    def slow(name, value):
        def f(**kw):
            calls[name] += 1
            _time.sleep(0.05)   # janela para as outras threads chegarem com o cache ainda frio
            return value
        return f
    ex = SimpleNamespace(get_daily_pnl_from_binance=slow("daily", {"total": 1.0}),
                         get_account_info=slow("info", {"wallet_balance": 10.0, "unrealized_pnl": 0.0}),
                         get_income_history=slow("income", [_inc(1_500, "REALIZED_PNL", 2.0)]))
    dash._binance_cache.clear()
    dash._income_cache.clear()
    start, results = threading.Barrier(20), []

    def poll():
        start.wait()
        results.append((dash._binance_summary(ex, None)["wallet_balance"], dash.income_since(ex, 1_000)))
    threads = [threading.Thread(target=poll) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == {"daily": 1, "info": 1, "income": 1}
    assert len(results) == 20 and all(w == 10.0 and rows and rows[0]["value"] == 2.0 for w, rows in results)


def test_failed_account_fetch_is_not_shown_or_cached_as_zero_balance(monkeypatch):
    """Client devolve zeros + `error` quando a Bitget falha: o painel trata como falha (cai no último saldo conhecido do
    bot, gap mínimo de 5 s), não como saldo $0 cacheado por 15 s."""
    from trading_bot.infra.bitget_client import BitgetConnection
    from trading_bot.web import data as dash
    from trading_bot.web import pnl_report
    conn = BitgetConnection.__new__(BitgetConnection)
    conn._fetch_account = lambda: (_ for _ in ()).throw(RuntimeError("429 Too Many Requests"))
    info = conn.get_account_info()
    assert info["wallet_balance"] == 0 and "429" in info["error"]   # trading segue recebendo zeros como antes
    ex = SimpleNamespace(get_daily_pnl_from_binance=lambda: {"total": 1.0}, get_account_info=conn.get_account_info)
    t = [1000.0]
    monkeypatch.setattr(dash.time, "monotonic", lambda: t[0])
    dash._binance_cache.clear()
    b = dash._binance_summary(ex, None)
    assert "wallet_balance" not in b and "available" not in b and dash._binance_cache[id(ex)]["ok"] is False
    assert pnl_report._account(ex)["ok"] is False
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)
    bot = _make_bot(last_known_balance=77.0)
    bot.exchange = ex
    t[0] += 1   # ainda no gap: o card mostra o último saldo do bot, não $0
    assert dashboard_data.collect_summary(bot)["last_balance"] == 77.0

def test_platform_store_reads_are_thread_safe(tmp_path):
    """Flask atende em threads com UMA conexão sqlite: leituras paralelas sem lock devolviam None (401 aleatório)."""
    import threading
    from trading_bot.web.platform import PlatformStore
    store = PlatformStore(str(tmp_path / "p.db"), secret="s")
    uid = store.create_user("admin", "secret")
    store.create_account(uid, "bitget", "a", api_key="k", api_secret="s", passphrase="p")
    misses = []

    def worker():
        for _ in range(200):
            if store.user(uid) is None or not store.accounts_for(uid) or store.user_by_name("admin") is None:
                misses.append(1)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not misses


def test_pnl_details_table_headers_are_sortable():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    thead = client.get("/").data.decode().split('id="pnl-trades"')[1].split("</thead>")[0]
    for k in ("exit_at", "symbol", "side", "qty", "entry_price", "exit_price", "pnl_net", "fees", "close_reason"):
        assert f'data-sort="{k}"' in thead and thead.count('<button>') == 9, k
    assert 'data-sort="exit_at" aria-sort="descending"' in thead
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "sort(byKey(pnlState.trKey, pnlState.trDir))" in js and "#pnl-trades th[data-sort]" in js


def test_pnl_income_table_has_filters_and_sortable_headers():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    tab = html.split('data-tab="income" hidden>')[1].split("</thead>")[0]
    for t in ("all", "REALIZED_PNL", "COMMISSION", "FUNDING_FEE", "TRANSFER"):
        assert f'data-type="{t}"' in tab, t
    assert 'id="pnl-income-sym"' in tab
    thead = tab.split('id="pnl-income"')[1]
    for k in ("time", "type", "symbol", "amount"):
        assert f'data-sort="{k}"' in thead, k
    assert thead.count("<button>") == 4 and 'data-sort="time" aria-sort="descending"' in thead
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "sort(byKey(pnlState.inKey, pnlState.inDir))" in js and "#pnl-income th[data-sort]" in js
    assert "k === 'time'" in js and "'type']" in js  # byKey ordena a data por timestamp e Tipo como texto


# ---------- /api/simulation: página Trading › Simulações ----------


def test_simulation_route_requires_store_and_returns_scenarios(tmp_path, monkeypatch):
    from trading_bot.core.trade_store import TradeStore
    from trading_bot.web.app import create_app
    monkeypatch.setattr(global_config, "MARTINGALE_STOP_LOSS_USDT", 180.0, raising=False)
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "", raising=False)
    bot = _make_bot(last_known_balance=325.0)
    app, _ = create_app(bot)
    client = app.test_client()
    assert client.get("/api/simulation").status_code == 401
    _login(client)
    r = client.get("/api/simulation")   # bot sem TradeStore → 400 com mensagem
    assert r.status_code == 400 and "sem trades" in r.get_json()["error"]
    store = TradeStore(str(tmp_path / "t.db"))
    for i in range(20):
        day = f"2026-11-{i + 1:02d}"
        store.record_open({"timestamp": f"{day}T01:00:00+00:00", "symbol": "ADAUSDT", "signal": "BUY", "side": "LONG", "qty": 10.0,
                           "value": 6.0, "entry_price": 0.6, "stop_loss": 0.55, "take_profit": 0.65, "strategy_name": "primary",
                           "strategy_type": "martingale_hedge", "double_first": False, "ai_consultive": {}})
        store.record_close(symbol="ADAUSDT", side="LONG", entry_price=0.6, exit_price=0.61, exit_at=f"{day}T05:00:00+00:00",
                           pnl_gross=1.05, pnl_net=1.0, fees=0.05, close_reason="tp", strategy_name="primary")
    bot.trade_store = store
    d = client.get("/api/simulation?target_brl=6000&fx=6&days=30&capital=320").get_json()
    assert d["ok"] and d["stats"]["sample_days"] == 20 and d["capital"] == 320.0 and d["fx"] == 6.0
    assert d["target"]["daily_usd"] == pytest.approx(33.33, abs=0.01) and [s["key"] for s in d["scenarios"]] == ["conservative", "observed", "optimistic"]
    assert d["required"]["capital"] == pytest.approx(10000.0, rel=1e-3) and d["risks"]["stop_usd"] == 180.0
    assert d["sheet"]["today_row"]["label"] == "300" and d["sheet"]["target_row"]["label"] == "10.000" and d["sheet"]["steps_up"] == 11
    assert client.get("/api/simulation?target_daily=50&fx=6").get_json()["target"]["daily_usd"] == 50.0   # override
    assert client.get("/api/simulation?fx=abc").status_code == 400
    # página e menu
    html = client.get("/").data.decode()
    assert re.search(r'<a class="nav-item" href="#sim" data-page="sim" title="Simulações"><svg[^>]*>.*?</svg><span>Simulações</span></a>', html)
    for i in ("sim-form", "sim-brl", "sim-fx", "sim-days", "sim-capital", "sim-reserve", "sim-kpis", "sim-chart", "sim-table", "sim-recs", "sim-actions", "sim-plan-btn"):
        assert f'id="{i}"' in html, i
    # barra de ações: Simular (primário, submit → Enter em qualquer campo simula) e Criar plano lado a lado
    assert re.search(r'<div class="sim-actions" id="sim-actions">\s*<span class="sim-derived">.*?</span>\s*<button class="btn btn-primary btn-xs" type="submit">Simular</button>\s*<button class="btn btn-quiet btn-xs" type="button" id="sim-plan-btn"', html)
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "function fetchSim(" in js and "simVisible(name === 'sim')" in js
    # resposta em passos + bloco de progresso "Rumo ao capital necessário" (estado verde é só JS: capital ≥ necessário)
    for txt in ("você precisa ganhar", "O bot ganha hoje por dia", "Capital necessário na corretora", "Tempo reinvestindo até lá",
                "Ciclos por dia necessários", 'id="sim-goal"', "Rumo ao capital necessário", "Capital atingido",
                'id="sim-sheet"', "Faixa da estratégia para a meta", "fora do plano da estratégia", "pl(sh.steps_up, 'faixa', 'faixas')} acima"):
        assert txt in js, txt
    assert "Precisa ganhar por dia" in html and "Tempo reinvestindo</th>" in html
    assert 'title="Folga acima do capital necessário, protege a banca"' in html and "com reserva de segurança" in js and "reserve_pct: d.reserve_pct" in js
    assert d["reserve_pct"] == 20.0 and d["required"]["reserve_floor"] == pytest.approx(10000 * 1.2 + 1680, rel=1e-3)
    assert client.get("/api/simulation?target_brl=6000&fx=6&capital=320&reserve=0").get_json()["required"]["reserve_floor"] == pytest.approx(11680, rel=1e-3)


# ---------- /api/plan: plano de saque criado a partir da simulação ----------


def _martingale_store(tmp_path, days=20):
    from trading_bot.core.trade_store import TradeStore
    store = TradeStore(str(tmp_path / "plan.db"))
    for i in range(days):
        day = f"2026-11-{i + 1:02d}"
        store.record_open({"timestamp": f"{day}T01:00:00+00:00", "symbol": "ADAUSDT", "signal": "BUY", "side": "LONG", "qty": 10.0,
                           "value": 6.0, "entry_price": 0.6, "stop_loss": 0.55, "take_profit": 0.65, "strategy_name": "primary",
                           "strategy_type": "martingale_hedge", "double_first": False, "ai_consultive": {}})
        store.record_close(symbol="ADAUSDT", side="LONG", entry_price=0.6, exit_price=0.61, exit_at=f"{day}T05:00:00+00:00",
                           pnl_gross=1.05, pnl_net=1.0, fees=0.05, close_reason="tp", strategy_name="primary")
    return store


def test_plan_lifecycle_progress_reached_ready_withdraw_delete(tmp_path, monkeypatch):
    from trading_bot.web.app import create_app
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "", raising=False)
    # equity = o que o bot reporta (em testnet o summary deriva o saldo do TradeStore; aqui o foco é o plano)
    monkeypatch.setattr("trading_bot.web.app.collect_summary", lambda b: {"last_balance": b.last_known_balance})
    bot = _make_bot(last_known_balance=320.0)
    bot.trade_store = _martingale_store(tmp_path)
    bot.telegram = MagicMock()
    app, _ = create_app(bot)
    client = app.test_client()
    assert client.get("/api/plan").status_code == 401
    _login(client)
    client.get("/")   # o token CSRF nasce no render da página
    hdr = {"X-CSRF-Token": _csrf(client)}
    assert client.get("/api/plan").get_json() == {"ok": True, "plan": None}
    assert client.post("/api/plan", json={"daily_target_usd": 33.33}).status_code == 400          # sem CSRF
    assert client.post("/api/plan", json={"daily_target_usd": 33.33}, headers=hdr).status_code == 400   # payload incompleto
    # reserva 0% pra isolar o ciclo; o piso ainda inclui o stop da faixa da planilha (10.000 → $1.680; 9.000 → $1.440)
    payload = {"monthly_target_brl": 6000, "fx": 6.0, "days_per_month": 30, "daily_target_usd": 33.33, "monthly_target_usd": 1000.0,
               "required_capital_usd": 10000.0, "reserve_pct": 0}
    assert client.post("/api/plan", json={**payload, "required_capital_usd": 0}, headers=hdr).status_code == 400
    assert client.post("/api/plan", json={**payload, "reserve_pct": 150}, headers=hdr).status_code == 400
    d = client.post("/api/plan", json=payload, headers=hdr).get_json()
    p = d["plan"]
    assert p["status"] == "active" and p["required_capital_usd"] == 10000.0 and p["monthly_target_brl"] == 6000.0 and p["withdrawals"] == []
    assert p["reserve_pct"] == 0.0
    st = p["state"]   # equity 320 < piso 11.680; taxa observada = 1/(320-20) = 0,333%/dia (mesma da simulação)
    assert st["reserve_floor_usd"] == 11680.0 and st["reserve_stop_usd"] == 1680.0
    assert st["equity"] == 320.0 and st["reached"] is False and st["progress_pct"] == 2.74 and st["remaining_usd"] == 11360.0
    assert st["daily_pct"] == pytest.approx(0.3333, abs=1e-3) and 1050 < st["days_left"] < 1150 and st["eta_date"]
    assert st["withdrawable_usd"] == 0.0 and st["ready_to_withdraw"] is False and st["next_withdraw_eta_days"] > st["days_left"]
    bot.telegram.send_message.assert_not_called()
    # criar de novo substitui (um plano ativo por conta)
    d2 = client.post("/api/plan", json={**payload, "required_capital_usd": 9000.0}, headers=hdr).get_json()
    assert d2["plan"]["id"] != p["id"] and d2["plan"]["required_capital_usd"] == 9000.0
    # equity acima do piso (9.000 + stop 1.440 = 10.440): vira reached (uma vez), avisa no Telegram uma vez, ainda não dá pra sacar a meta
    bot.last_known_balance = 10490.0
    g = client.get("/api/plan").get_json()["plan"]
    assert g["status"] == "reached" and g["reached_at"] and g["state"]["reached"] and g["state"]["days_left"] == 0
    assert g["state"]["withdrawable_usd"] == 50.0 and g["state"]["ready_to_withdraw"] is False and g["state"]["next_withdraw_eta_days"] > 0
    reached_at = g["reached_at"]
    assert client.get("/api/plan").get_json()["plan"]["reached_at"] == reached_at
    assert bot.telegram.send_message.call_count == 1 and "atingida" in bot.telegram.send_message.call_args[0][0]
    # pronto pra sacar: excedente acima do piso ≥ meta mensal
    bot.last_known_balance = 11540.0
    g = client.get("/api/plan").get_json()["plan"]
    assert g["state"]["ready_to_withdraw"] is True and g["state"]["withdrawable_usd"] == 1100.0 and g["state"]["next_withdraw_eta_days"] == 0
    client.get("/api/plan")
    assert bot.telegram.send_message.call_count == 2 and "sacar" in bot.telegram.send_message.call_args[0][0]
    # registrar saque zera o ciclo (last_withdraw_at, histórico, aviso rearmado)
    assert client.post("/api/plan/withdraw", json={"amount_usd": -1}, headers=hdr).status_code == 400
    bot.last_known_balance = 10540.0   # o saque saiu da corretora
    w = client.post("/api/plan/withdraw", json={"amount_usd": 1000, "at": "2026-11-26T12:00:00+00:00"}, headers=hdr).get_json()["plan"]
    assert w["last_withdraw_at"] == "2026-11-26T12:00:00+00:00" and w["withdrawals"] == [{"at": "2026-11-26T12:00:00+00:00", "amount_usd": 1000.0}]
    assert w["status"] == "reached" and w["state"]["ready_to_withdraw"] is False and w["notified_ready"] == 0
    bot.last_known_balance = 11540.0
    client.get("/api/plan")
    assert bot.telegram.send_message.call_count == 3   # novo ciclo, novo aviso
    # cancelar
    assert client.delete("/api/plan").status_code == 400   # sem CSRF
    assert client.delete("/api/plan", headers=hdr).get_json() == {"ok": True, "plan": None}
    assert client.get("/api/plan").get_json()["plan"] is None
    assert client.post("/api/plan/withdraw", json={"amount_usd": 1}, headers=hdr).status_code == 404


def test_plan_without_store_has_no_rate_but_still_tracks_equity(tmp_path, monkeypatch):
    from trading_bot.web.app import create_app
    monkeypatch.setattr("trading_bot.web.app.collect_summary", lambda b: {"last_balance": b.last_known_balance})
    bot = _make_bot(last_known_balance=500.0)   # conta sem TradeStore (ex.: só-leitura): sem taxa, sem ETA
    app, _ = create_app(bot)
    client = app.test_client()
    _login(client)
    client.get("/")
    hdr = {"X-CSRF-Token": _csrf(client)}
    d = client.post("/api/plan", json={"days_per_month": 30, "daily_target_usd": 10, "monthly_target_usd": 300, "required_capital_usd": 1000},
                    headers=hdr).get_json()
    st = d["plan"]["state"]   # sem reserve_pct no payload → 20% por padrão: piso 1000 × 1,2 + stop 480 (faixa 1.000) = 1.680
    assert d["plan"]["reserve_pct"] == 20.0 and st["reserve_floor_usd"] == 1680.0
    assert st["equity"] == 500.0 and st["progress_pct"] == pytest.approx(29.76) and st["days_left"] is None and st["eta_date"] is None and st["daily_pct"] == 0


def test_reserve_floor_helper():
    from trading_bot.web.plan import plan_state, reserve_floor, sheet_stop_usdt
    assert reserve_floor(1000.0, 0, sheet_stop_usdt(1000.0)) == 1480.0          # reserva 0: capital + stop da faixa 1.000
    assert reserve_floor(1000.0, 20, sheet_stop_usdt(1000.0)) == 1680.0         # 20% de folga
    assert sheet_stop_usdt(50.0) == 0.0 and reserve_floor(50.0, 20, sheet_stop_usdt(50.0)) == 60.0   # abaixo da 1ª faixa: sem stop
    assert sheet_stop_usdt(None) == 0.0
    # perfis em %: stop = % do capital necessário (pico) em vez da coluna da planilha
    assert sheet_stop_usdt(1000.0, "conservative") == 150.0 and sheet_stop_usdt(1000.0, "moderate") == 250.0
    plan = {"required_capital_usd": 1000.0, "monthly_target_usd": 300.0, "reserve_pct": 20}
    assert plan_state(plan, 1500.0, 0.01, profile="conservative")["reserve_floor_usd"] == 1350.0
    assert plan_state(plan, 1500.0, 0.01)["reserve_floor_usd"] == 1680.0


def test_strategy_profile_column_defaults_to_aggressive_and_migrates_old_db(tmp_path):
    import sqlite3
    from trading_bot.web.platform import PlatformStore
    db = tmp_path / "p.db"
    con = sqlite3.connect(str(db))   # banco antigo: accounts sem a coluna
    con.executescript("""CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
        display_name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE accounts (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, exchange TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
        api_key_enc TEXT NOT NULL DEFAULT '', api_secret_enc TEXT NOT NULL DEFAULT '', passphrase_enc TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
        INSERT INTO users VALUES (1, 'admin', 'x', '', '2026-01-01'); INSERT INTO accounts (id, user_id, exchange, created_at) VALUES (1, 1, 'bitget', '2026-01-01');""")
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")
    assert store.account_profile(1) == "aggressive" and store.account(1)["strategy_profile"] == "aggressive"
    assert store.account(1)["strategy_profile_auto"] is False   # conta antiga já escolheu: a banca não mexe nela
    store.set_account_profile(1, "moderate")
    assert PlatformStore(str(db), secret="s").account_profile(1) == "moderate"   # idempotente e persistido
    with pytest.raises(ValueError):
        store.set_account_profile(1, "yolo")
    with pytest.raises(KeyError):
        store.account_profile(99)


def test_new_account_profile_follows_equity_until_user_picks(monkeypatch):
    """Conta nova nasce auto: probe (96,5) → moderate; test com 5000 → aggressive; escolha manual desliga o automático."""
    from trading_bot.web import accounts as acc_mod
    app, made = _app_with_secret(monkeypatch)
    uid = app.config["PLATFORM"].create_user("maria", "senha-forte")
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    _accept_terms(maria)
    acc = _post(maria, "/api/accounts", {"label": "nova", "user_id": uid, **_FAKE_NEW}).get_json()["account"]
    aid = acc["id"]
    assert acc["strategy_profile"] == "moderate" and acc["strategy_profile_auto"] is True and acc["last_check_ok"] is True
    monkeypatch.setattr(acc_mod, "probe", lambda *a, **k: {"ok": True, "equity": 5000.0, "available": 1.0, "positions": 0})
    assert _post(maria, f"/api/accounts/{aid}/test", {}).get_json()["account"]["strategy_profile"] == "aggressive"
    r = maria.get(f"/api/accounts/{aid}/profile").get_json()
    assert r["profile"] == "aggressive" and r["auto"] is True
    r = _post(maria, f"/api/accounts/{aid}/profile", {"profile": "conservative"}).get_json()
    assert r["profile"] == "conservative" and r["auto"] is False
    monkeypatch.setattr(acc_mod, "probe", lambda *a, **k: {"ok": True, "equity": 500.0, "available": 1.0, "positions": 0})
    assert _post(maria, f"/api/accounts/{aid}/test", {}).get_json()["account"]["strategy_profile"] == "conservative"
    monkeypatch.setattr(acc_mod, "probe", lambda *a, **k: {"ok": False, "error": "apikey inválida"})
    aid2 = _post(maria, "/api/accounts", {"label": "sem banca", **_FAKE_NEW}).get_json()["account"]
    # regra nova (dono, 27/12/26): conta criada sem saldo conhecido nasce no Moderado (antes ficava no Agressivo, cujo stop de
    # $300 não dispara se ela receber pouco depois); segue automática e a checagem com saldo decide pela banca
    assert aid2["strategy_profile"] == "moderate" and aid2["strategy_profile_auto"] is True
    monkeypatch.setattr(acc_mod, "probe", lambda *a, **k: {"ok": True, "equity": 0.0, "available": 0.0, "positions": 0})
    empty = _post(maria, "/api/accounts", {"label": "zerada", **_FAKE_NEW}).get_json()["account"]
    assert empty["strategy_profile"] == "moderate" and empty["strategy_profile_auto"] is True
    monkeypatch.setattr(acc_mod, "probe", lambda *a, **k: {"ok": True, "equity": 2000.0, "available": 1.0, "positions": 0})
    assert _post(maria, f"/api/accounts/{empty['id']}/test", {}).get_json()["account"]["strategy_profile"] == "aggressive"
    html = maria.get("/").data.decode()
    assert 'data-profile-auto="0"' in html and 'id="profile-auto"' in html
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "Perfil definido automaticamente pela banca" in js and "Perfil escolhido por você." in js and "O perfil inicial sai da banca" in js


def test_new_account_default_does_not_touch_existing_accounts(monkeypatch, tmp_path):
    """Banco já populado: reabrir (deploy/reinício), criar conta nova e testar conexão sem saldo não mudam perfil nem modo
    das contas de antes; a conta 1 semeada pelo .env segue no agressivo."""
    from trading_bot.web import accounts as acc_mod
    from trading_bot.web.platform import PlatformStore
    app, _ = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    uid = store.create_user("maria", "senha-forte")
    auto = store.create_account(uid, "bitget", "automática", **_FAKE_KEYS)       # nasceu na regra antiga: aggressive, auto=1
    for i, key in enumerate(("aggressive", "moderate", "conservative")):
        store.set_account_profile(store.create_account(uid, "bitget", f"manual {i}", **_FAKE_KEYS), key)

    def snap(s):
        return {a["id"]: (a["strategy_profile"], a["strategy_profile_auto"]) for a in s.all_accounts()}
    before = snap(store)
    assert before[1][0] == "aggressive" and before[auto] == ("aggressive", True)
    path = store._conn.execute("PRAGMA database_list").fetchone()["file"]
    assert snap(PlatformStore(path, secret="s")) == before                 # reabrir roda as migrações de novo
    admin = app.test_client()
    _login(admin)
    for result in ({"ok": False, "error": "fora do ar"}, {"ok": True, "equity": 0.0, "available": 0.0, "positions": 0}):
        monkeypatch.setattr(acc_mod, "probe", lambda *a, _r=result, **k: _r)
        for aid in [i for i in before if i != 1]:
            assert _post(admin, f"/api/accounts/{aid}/test", {}).status_code == 200
        new = _post(admin, "/api/accounts", {"label": "nova", "user_id": uid, **_FAKE_NEW}).get_json()["account"]
        assert new["strategy_profile"] == "moderate"
        assert {i: v for i, v in snap(store).items() if i in before} == before


def test_profile_route_owner_ok_observer_403_invalid_400(monkeypatch, tmp_path):
    app, maria, aid, plain, _, _ = _worker_account(monkeypatch, tmp_path)
    r = maria.get(f"/api/accounts/{aid}/profile")
    assert r.status_code == 200 and r.get_json()["profile"] == "aggressive" and set(r.get_json()["profiles"]) == {"conservative", "moderate", "aggressive"}
    assert _post(maria, f"/api/accounts/{aid}/profile", {"profile": "yolo"}).status_code == 400
    assert maria.post(f"/api/accounts/{aid}/profile", json={"profile": "moderate"}).status_code == 400   # sem CSRF
    r = _post(maria, f"/api/accounts/{aid}/profile", {"profile": "conservative"})
    assert r.status_code == 200 and r.get_json()["profile"] == "conservative"
    assert app.config["PLATFORM"].account_profile(aid) == "conservative"
    admin = app.test_client()
    _login(admin)
    assert admin.get(f"/api/accounts/{aid}/profile").get_json()["profile"] == "conservative"   # observador lê
    assert _post(admin, f"/api/accounts/{aid}/profile", {"profile": "moderate"}).status_code == 403   # mas não troca
    assert _post(admin, "/api/accounts/1/profile", {"profile": "moderate"}).status_code == 200    # a própria conta sim
    joao = app.test_client()
    app.config["PLATFORM"].create_user("joao", "senha-forte")
    _login(joao, "joao", "senha-forte")
    assert joao.get(f"/api/accounts/{aid}/profile").status_code == 404                           # conta invisível
    html = maria.get("/").data.decode()
    assert 'data-profile="conservative"' in html and 'id="profile-cards"' in html and 'id="profile-tag"' in html
    live = maria.get(f"/api/live?account={aid}").get_json()
    assert [p["key"] for p in live["sheet"]["profiles"]] == ["conservative", "moderate", "aggressive"]
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "/profile`" in js and "Vale para as próximas entradas; o stop muda agora." in js and 'disabled title="somente visualização"' in js and "Usar este perfil" in js and "Em uso nesta conta" in js


def test_blocked_coins_column_migrates_old_db_validates_and_persists(tmp_path):
    import sqlite3
    from trading_bot.web.platform import PlatformStore
    db = tmp_path / "p.db"
    first = PlatformStore(str(db), secret="s")
    uid = first.create_user("admin", "secret")
    aid = first.create_account(uid, "bitget", "principal", **_FAKE_KEYS)
    con = sqlite3.connect(db)   # banco de antes da página Moedas: accounts sem a coluna
    con.execute("ALTER TABLE accounts DROP COLUMN blocked_coins")
    con.execute("ALTER TABLE accounts DROP COLUMN blocked_all")
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")
    assert store.account_blocked(aid) == [] and store.account_blocked_all(aid) is False   # padrão: tudo liberado, marca desligada
    from trading_bot.services.martingale_pair_score import COINTECH2U_GREEN
    assert store.set_account_blocked(aid, ["trx", "ADAUSDT"], COINTECH2U_GREEN) == ["ADA", "TRX"]
    assert PlatformStore(str(db), secret="s").account_blocked(aid) == ["ADA", "TRX"]
    for bad in (["DOGE"], ["BTC"], "ADA", None):
        with pytest.raises(ValueError):
            store.set_account_blocked(aid, bad, COINTECH2U_GREEN)
    assert store.account_blocked(aid) == ["ADA", "TRX"]                       # recusa não apaga a lista
    assert store.set_account_blocked(aid, COINTECH2U_GREEN, COINTECH2U_GREEN) == sorted(COINTECH2U_GREEN)   # todas: sem teto
    assert store.set_account_blocked(aid, ["ADA"], COINTECH2U_GREEN, True) == ["ADA"] and store.account_blocked_all(aid) is True
    assert store.set_account_blocked(aid, []) == [] and store.account_blocked(aid) == [] and store.account_blocked_all(aid) is False
    assert "blocked_coins" not in store.account(aid) and "blocked_all" not in store.account(aid)   # sai só pela rota própria
    with pytest.raises(KeyError):
        store.account_blocked(99)
    with pytest.raises(KeyError):
        store.account_blocked_all(99)


def test_blocklist_route_owner_saves_observer_403_invalid_400_and_live_carries_it(monkeypatch, tmp_path):
    """Página Moedas: o dono bloqueia moedas da conta dele; admin observa e não grava; moeda fora da estratégia ou
    sem teto (todas bloqueáveis); /api/live devolve `blocked_coins` para o painel marcar as posições."""
    app, maria, aid, plain, _, _ = _worker_account(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    r = maria.get(f"/api/accounts/{aid}/blocklist")
    d = r.get_json()
    assert r.status_code == 200 and d["blocked"] == [] and d["all"] is False and "max_blocked" not in d and len(d["coins"]) == 28   # sem tickers: as 28 verdes da planilha
    assert d["can_edit"] is True and d["has_bot"] is True and "DOGE" in d["avoided"] and d["scores_updated_at"] is None
    assert "BCH" in [c["coin"] for c in d["coins"]]                                                        # blacklist vazia desde 15/12/26
    assert d["coins"][0] == {"coin": "1INCH", "color": "unknown", "reasons": [], "rank": None}   # sem runner: sem avaliação, alfabética
    assert _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": ["DOGE"]}).status_code == 400        # a estratégia já não opera
    assert _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": "ADA"}).status_code == 400
    assert _post(maria, f"/api/accounts/{aid}/blocklist", {}).status_code == 400
    every = [c["coin"] for c in d["coins"]]                                                               # "Bloquear todas": as 28, sem teto
    r = _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": every})
    assert r.status_code == 200 and r.get_json()["blocked"] == sorted(every) and store.account_blocked(aid) == sorted(every)
    # marca "bloquear todas, inclusive as novas": liga com "Bloquear todas", vai pro /api/live; liberar uma desliga
    assert _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": every, "all": "sim"}).status_code == 400
    r = _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": every, "all": True})
    assert r.get_json()["all"] is True and store.account_blocked_all(aid) is True
    assert maria.get(f"/api/live?account={aid}").get_json()["blocked_all"] is True
    r = _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": [c for c in every if c != "ADA"], "all": False})   # liberou ADA
    assert r.get_json()["all"] is False and "ADA" not in r.get_json()["blocked"] and store.account_blocked_all(aid) is False
    assert _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": []}).status_code == 200
    assert maria.post(f"/api/accounts/{aid}/blocklist", json={"blocked": ["ADA"]}).status_code == 400      # sem CSRF
    assert store.account_blocked(aid) == []
    r = _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": ["trx", "ADAUSDT"]})
    assert r.status_code == 200 and r.get_json()["blocked"] == ["ADA", "TRX"] and store.account_blocked(aid) == ["ADA", "TRX"]
    assert maria.get(f"/api/live?account={aid}").get_json()["blocked_coins"] == ["ADA", "TRX"]
    assert store.account_blocked(plain) == []                                                              # por conta: a outra não muda
    d = _post(maria, f"/api/accounts/{plain}/blocklist", {"blocked": ["BNB"]}).get_json()
    assert d["blocked"] == ["BNB"] and d["has_bot"] is False                                               # sem robô: fica salvo
    assert "blocked_coins" not in maria.get(f"/api/live?account={plain}").get_json()                       # só-leitura: nada a marcar
    admin = app.test_client()
    _login(admin)
    d = admin.get(f"/api/accounts/{aid}/blocklist").get_json()
    assert d["blocked"] == ["ADA", "TRX"] and d["can_edit"] is False                                       # observador lê
    assert _post(admin, f"/api/accounts/{aid}/blocklist", {"blocked": []}).status_code == 403              # mas não grava
    assert _post(admin, "/api/accounts/1/blocklist", {"blocked": ["XRP"]}).get_json()["blocked"] == ["XRP"]   # a própria conta sim
    assert admin.get("/api/live").get_json()["blocked_coins"] == ["XRP"]
    joao = app.test_client()
    store.create_user("joao", "senha-forte")
    _login(joao, "joao", "senha-forte")
    assert joao.get(f"/api/accounts/{aid}/blocklist").status_code == 404                                   # conta invisível
    assert _post(joao, f"/api/accounts/{aid}/blocklist", {"blocked": []}).status_code == 404
    # com o runner de um bot deste processo, a lista ganha a avaliação e a preferência (ranking) do robô
    sc = {"ADAUSDT": {"color": "red", "vol_pct": 9.0, "adx": 40.0, "max_move_pct": 30.0, "volume_usd": 2e8, "reasons": ["adx 40 (>35)"]},
          "TRXUSDT": {"color": "green", "vol_pct": 2.0, "adx": 15.0, "max_move_pct": 5.0, "volume_usd": 2e8, "reasons": []}}
    app.config["BOTS"][1].martingale = SimpleNamespace(score_cache=SimpleNamespace(get=lambda: {"scores": sc, "updated_at": "2026-12-08T10:00:00+00:00"}))
    d = maria.get(f"/api/accounts/{aid}/blocklist").get_json()
    by = {c["coin"]: c for c in d["coins"]}
    assert by["TRX"] == {"coin": "TRX", "color": "green", "reasons": [], "rank": 1}
    assert by["ADA"] == {"coin": "ADA", "color": "red", "reasons": ["adx 40 (>35)"], "rank": 2} and by["BNB"]["rank"] is None
    assert d["scores_updated_at"] == "2026-12-08T10:00:00+00:00"
    # runner sem cache próprio (start recusado, ex. banca zerada): a rota usa o cache local da Planilha, não fica sem nota;
    # moeda bloqueada mantém o rank dela (o robô só a pula na vaga livre)
    monkeypatch.setattr(dashboard_data, "_score_cache", SimpleNamespace(get=lambda: {"scores": sc, "updated_at": "2026-12-09T10:00:00+00:00"}))
    app.config["BOTS"][1].martingale = SimpleNamespace(score_cache=None)
    assert _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": ["TRX"]}).status_code == 200
    d = maria.get(f"/api/accounts/{aid}/blocklist").get_json()
    by = {c["coin"]: c for c in d["coins"]}
    assert (by["TRX"]["rank"], by["ADA"]["rank"], by["BNB"]["rank"], d["scores_updated_at"]) == (1, 2, None, "2026-12-09T10:00:00+00:00")
    html = maria.get("/").data.decode()
    assert 'href="#coins" data-page="coins" title="Moedas"' in html and 'id="coins-list"' in html and 'id="coins-q"' in html and 'data-cf="off">Bloqueadas' in html
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "/blocklist`" in js and "Salvar a escolha de moedas?" in js and "max_blocked" not in js
    assert "Todas bloqueadas, inclusive moedas que entrarem depois. O robô não abre ciclos novos." in js and 'id="coins-none" hidden>Bloquear todas</button>' in html
    assert "Somente visualização: só o dono da conta escolhe as moedas." in js and "coinsVisible(name === 'coins');" in js
    assert '<span class="badge warn">bloqueada</span>' in js and "blocked_coins" in js


def test_start_coin_new_account_needs_choice_blocks_play_validates_and_swaps_only_without_positions(monkeypatch, tmp_path):
    """Moeda inicial: worker sem par no state e sem escolha → aviso (needed) e play recusado; moeda fora do universo → 400;
    escolha válida grava por conta; troca recusada com posição aberta na moeda atual ou com o robô ligado; invisível 404."""
    import json
    from trading_bot.web import accounts as acc_mod
    monkeypatch.setattr(acc_mod, "STATE_TTL_S", -1.0)   # relê o bot_state do worker a cada acesso
    app, maria, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    r = maria.get(f"/api/accounts/{aid}/start_coins")
    st = r.get_json()
    assert r.status_code == 200 and st["needed"] is True and st["chosen"] is None and st["pairs"] == [] and st["paused"] is True
    assert st["slots"] >= 1 and "ADA" in [c["coin"] for c in st["coins"]]
    assert maria.get(f"/api/live?account={aid}").get_json()["start_coin"]["needed"] is True
    r = _post(maria, f"/api/control/resume?account={aid}", {})
    assert r.status_code == 409 and "moeda inicial" in r.get_json()["error"]
    assert _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": ["DOGE"]}).status_code == 400   # fora do universo
    assert _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": []}).status_code == 400
    assert _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": "ADA"}).status_code == 400
    assert maria.post(f"/api/accounts/{aid}/start_coins", json={"coins": ["ADA"]}).status_code == 400   # sem CSRF
    assert store.account_start_coins(aid) is None
    r = _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": ["adausdt"]})
    assert r.status_code == 200 and r.get_json()["chosen"] == ["ADA"] and r.get_json()["needed"] is False
    assert store.account_start_coins(aid) == ["ADA"] and store.account_start_coins(plain) is None      # por conta
    r = _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": ["TRX"]})                          # ADA LONG aberta no state
    assert r.status_code == 409 and "ADA" in r.get_json()["error"] and store.account_start_coins(aid) == ["ADA"]
    state = json.loads((d / "bot_state.prod.mainnet.json").read_text())
    state.update(known_positions={}, paused=False, martingale_pairs=["ADAUSDT"])
    (d / "bot_state.prod.mainnet.json").write_text(json.dumps(state))
    assert _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": ["TRX"]}).status_code == 409    # robô ligado
    state["paused"] = True
    (d / "bot_state.prod.mainnet.json").write_text(json.dumps(state))
    late = _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": ["TRX"]})                       # state atrasado, mas a corretora mostra a ADA
    assert late.status_code == 409 and "ADA" in late.get_json()["error"]
    monkeypatch.setattr(_FakeExchange, "get_open_positions", lambda self, *a, **k: [])
    monkeypatch.setattr(acc_mod, "POSITIONS_TTL_S", -1.0)
    assert _post(maria, f"/api/accounts/{aid}/start_coins", {"coins": ["TRX"]}).get_json()["chosen"] == ["TRX"]
    assert _post(maria, f"/api/accounts/{plain}/start_coins", {"coins": ["TRX"]}).status_code == 409   # sem robô
    joao = app.test_client()
    store.create_user("joao", "senha-forte")
    _login(joao, "joao", "senha-forte")
    assert _post(joao, f"/api/accounts/{aid}/start_coins", {"coins": ["ADA"]}).status_code == 404
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "/start_coins`" in js and "Escolha a moeda inicial" in js and "Trocar moeda inicial" in js


def test_worker_with_the_slot_reserved_by_a_swap_does_not_ask_for_the_start_coin(monkeypatch, tmp_path):
    """Conta com worker, sem par e sem moeda inicial: o runner iniciado diz se espera a escolha. Troca com a vaga reservada
    não espera (o play funciona); conta nova, worker que recusou iniciar e state antigo continuam pedindo a moeda."""
    from trading_bot.web import accounts as acc_mod
    monkeypatch.setattr(acc_mod, "STATE_TTL_S", -1.0)
    app, maria, aid, _, d, _ = _worker_account(monkeypatch, tmp_path)
    needed = lambda: maria.get(f"/api/live?account={aid}").get_json()["start_coin"]["needed"]   # noqa: E731
    for view, want in (({}, True), ({"enabled": True, "awaiting_start": True}, True), ({"enabled": False, "awaiting_start": False}, True),
                       ({"enabled": True, "awaiting_start": False}, False)):
        _edit_state(d, martingale_pairs=[], martingale_swaps={"ADAUSDT": "ETHUSDT"}, martingale_view={**_worker_view(), **view})
        assert needed() is want, view
        assert _post(maria, f"/api/control/resume?account={aid}", {}).status_code == (409 if want else 200)


def test_start_coins_column_migrates_old_db_as_not_chosen(tmp_path):
    import sqlite3
    from trading_bot.services.martingale_pair_score import COINTECH2U_GREEN
    from trading_bot.web.platform import PlatformStore
    db = tmp_path / "p.db"
    first = PlatformStore(str(db), secret="s")
    aid = first.create_account(first.create_user("admin", "secret"), "bitget", "principal", **_FAKE_KEYS)
    con = sqlite3.connect(db)   # banco de antes da moeda inicial
    con.execute("ALTER TABLE accounts DROP COLUMN start_coins")
    con.commit()
    con.close()
    store = PlatformStore(str(db), secret="s")
    assert store.account_start_coins(aid) is None
    with pytest.raises(ValueError):
        store.set_account_start_coins(aid, ["ADA", "TRX"], COINTECH2U_GREEN, slots=1)   # acima das vagas da faixa
    assert store.set_account_start_coins(aid, ["trx", "ADA"], COINTECH2U_GREEN, slots=2) == ["ADA", "TRX"]
    assert PlatformStore(str(db), secret="s").account_start_coins(aid) == ["ADA", "TRX"]


def test_profile_preview_flags_switch_whose_stop_floor_is_above_equity(monkeypatch, tmp_path):
    """Piso do perfil novo com o pico atual (state 160) vs equity da exchange (95 + 1,5): conservador 15% → 136 > 96,5
    fecharia tudo; pico 100 → piso 85, folga 11,5; chave inválida 400; conta invisível 404; só-leitura sem pico → None."""
    import json
    from trading_bot.web import accounts as acc_mod
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)   # equity = wallet + não-realizado
    app, maria, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    r = maria.get(f"/api/accounts/{aid}/profile/preview?profile=conservative")
    pv = r.get_json()
    assert r.status_code == 200 and pv["would_stop"] is True and pv["profile"] == "conservative"
    assert (pv["peak_usd"], pv["equity_usd"], pv["stop_floor_usd"], pv["room_usd"]) == (160.0, pytest.approx(96.5), pytest.approx(136.0), pytest.approx(-39.5))
    pv = maria.get(f"/api/accounts/{aid}/profile/preview?profile=aggressive").get_json()   # 160 − 300 < 0: o stop nunca dispara
    assert pv["would_stop"] is pv["stop_floor_usd"] is pv["room_usd"] is None and "$300,00" in pv["refused"]
    assert maria.get(f"/api/accounts/{aid}/profile/preview?profile=yolo").status_code == 400
    assert maria.get(f"/api/accounts/{aid}/profile/preview").status_code == 400
    monkeypatch.setattr(acc_mod, "STATE_TTL_S", 0.0)
    state = json.loads((d / "bot_state.prod.mainnet.json").read_text())
    state["martingale_peak_equity"] = 100.0
    (d / "bot_state.prod.mainnet.json").write_text(json.dumps(state))
    pv = maria.get(f"/api/accounts/{aid}/profile/preview?profile=conservative").get_json()
    assert pv["would_stop"] is False and pv["stop_floor_usd"] == pytest.approx(85.0) and pv["room_usd"] == pytest.approx(11.5)
    pv = maria.get(f"/api/accounts/{plain}/profile/preview?profile=moderate").get_json()
    assert pv["would_stop"] is None and pv["stop_floor_usd"] is None and pv["peak_usd"] is None and pv["equity_usd"] == pytest.approx(96.5)
    joao = app.test_client()
    app.config["PLATFORM"].create_user("joao", "senha-forte")
    _login(joao, "joao", "senha-forte")
    assert joao.get(f"/api/accounts/{aid}/profile/preview?profile=moderate").status_code == 404
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "/profile/preview?profile=" in js and "Trocar agora FECHA TODAS as posições no próximo ciclo. Trocar mesmo assim?" in js
    assert "O robô passa a parar se o saldo cair a ${fmt.money(pv.stop_floor_usd)} (faltam ${fmt.money(pv.room_usd)})" in js and "if (pv.refused) { formModal(" in js


def test_profile_change_that_would_leave_the_account_without_stop_is_refused(monkeypatch, tmp_path):
    """Pico 160 × stop $300 do agressivo: 409 e nada gravado. Conta que JÁ está nele segue com tudo o mais editável."""
    monkeypatch.setattr(global_config, "SIMULATED_BALANCE_USD", 0.0, raising=False)
    app, maria, aid, _, _, made = _worker_account(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    store.set_account_profile(aid, "aggressive")   # conta já irregular, escolha antiga do dono
    before = store.account(aid)
    assert _post(maria, f"/api/accounts/{aid}/profile", {"profile": "aggressive"}).status_code == 200   # repetir não muda nada
    assert _post(maria, f"/api/accounts/{aid}/blocklist", {"blocked": ["ADA"]}).status_code == 200
    assert _post(maria, f"/api/accounts/{aid}/label", {"label": before["label"]}).status_code == 200
    assert _post(maria, f"/api/accounts/{aid}/test", {}).get_json()["account"]["strategy_profile"] == "aggressive"
    assert maria.get(f"/api/live?account={aid}").get_json()["stop"]["effective"] is False   # e o aviso continua
    assert _post(maria, f"/api/accounts/{aid}/profile", {"profile": "moderate"}).status_code == 200      # sair dele pode
    r = _post(maria, f"/api/accounts/{aid}/profile", {"profile": "aggressive"})                          # voltar não
    assert r.status_code == 409 and "$300,00" in r.get_json()["error"] and "$160,00" in r.get_json()["error"]
    assert store.account_profile(aid) == "moderate"
    assert _post(maria, f"/api/accounts/{aid}/profile", {"profile": "conservative"}).status_code == 200


def test_plan_state_withdrawable_only_above_reserve_floor():
    from trading_bot.web.plan import plan_state
    plan = {"required_capital_usd": 1000.0, "monthly_target_usd": 300.0, "reserve_pct": 20}   # piso 1.680
    low = plan_state(plan, equity=1500.0, daily_pct=0.01)   # acima do capital, abaixo do piso
    assert low["reached"] is False and low["withdrawable_usd"] == 0.0 and low["ready_to_withdraw"] is False and low["remaining_usd"] == 180.0
    assert low["days_left"] > 0 and low["next_withdraw_eta_days"] > low["days_left"]
    high = plan_state(plan, equity=2000.0, daily_pct=0.01)
    assert high["reached"] is True and high["withdrawable_usd"] == 320.0 and high["ready_to_withdraw"] is True and high["next_withdraw_eta_days"] == 0
    assert plan_state({**plan, "reserve_pct": None}, equity=2000.0, daily_pct=0.0)["reserve_pct"] == 20.0   # linha antiga sem coluna → padrão


def test_plan_ui_elements_present():
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").data.decode()
    for i in ("plan-banner", "plan-card", "plan-alert", "plan-kpis", "plan-withdrawals", "plan-cancel", "sim-plan-btn"):
        assert f'id="{i}"' in html, i
    assert "Criar plano com esta simulação" in html and "Cancelar plano" in html and "Meu plano" in html
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    for txt in ("function fetchPlan(", "function renderPlan(", "/api/plan/withdraw", "apiPost('/api/plan', null, 'DELETE')", "Registrar saque",
                "Pronto para sacar", 'href="#sim/plan-card">Ver plano', "Reserva atingida em", "Reserva: capital", "Próximo saque", "Saque liberado", "Ritmo atual não permite estimar",
                "o excedente pode ser sacado a qualquer momento", "Rumo ao capital necessário", "sim-plan-btn"):
        assert txt in js, txt


# ---------- Análise do P&L › aba Taxas (/api/fees) ----------


def _fees_exchange(account_ok=True):
    from datetime import datetime, timezone
    ex = SimpleNamespace(
        get_commission_rates=lambda symbol="BTCUSDT": {"maker_rate": 0.0002, "taker_rate": 0.0006},
        get_funding_rate=lambda symbol, force_refresh=False: {"rate_percent": 0.0125, "next_funding_time": datetime(2026, 11, 27, 16, 0, tzinfo=timezone.utc)})
    if account_ok:
        ex.get_account_fee_rates = lambda symbol: {"maker_rate": 0.00014, "taker_rate": 0.00042}
    else:
        def boom(symbol):
            raise RuntimeError("40001 trade-rate indisponível")
        ex.get_account_fee_rates = boom
    return ex


def test_fees_route_requires_auth_and_lists_account_rates_per_active_pair(monkeypatch):
    """/api/fees: maker/taker EFETIVOS da conta (Bitget /api/v2/common/trade-rate) + funding por par operado
    (TRADING_PAIRS/MARTINGALE_PAIRS ∪ posições abertas); sem o endpoint da conta, cai na taxa padrão do contrato."""
    from trading_bot.web import fees
    from trading_bot.web.app import create_app
    fees._memo.clear()
    monkeypatch.setattr(global_config, "TRADING_PAIRS", ["adausdt"], raising=False)
    monkeypatch.setattr(global_config, "MARTINGALE_PAIRS", ["ADAUSDT"], raising=False)
    bot = _make_bot(known_positions={"XRPUSDT_LONG": {}})
    bot.trade_store = _pnl_bot().trade_store
    bot.exchange = _fees_exchange()
    app, _ = create_app(bot)
    client = _logged(app)
    assert app.test_client().get("/api/fees").status_code == 401
    body = client.get("/api/fees").get_json()
    assert body["ok"] is True and body["warning"] is None and body["updated_at"]
    assert [(r["symbol"], r["maker_pct"], r["taker_pct"], r["fee_source"], r["funding_pct"], r["next_funding"]) for r in body["rows"]] == [
        ("ADAUSDT", pytest.approx(0.014), pytest.approx(0.042), "conta", 0.0125, "2026-11-27T16:00:00+00:00"),
        ("XRPUSDT", pytest.approx(0.014), pytest.approx(0.042), "conta", 0.0125, "2026-11-27T16:00:00+00:00")]
    # endpoint da conta falhou: taxa padrão do contrato, rotulada
    fees._memo.clear()
    out = fees.build_fees(SimpleNamespace(exchange=_fees_exchange(account_ok=False)), ["ADAUSDT"])
    assert out["ok"] is True and (out["rows"][0]["maker_pct"], out["rows"][0]["fee_source"]) == (pytest.approx(0.02), "contrato")


def test_fees_cache_5min_and_fail_open_keeps_last_value_with_warning(monkeypatch, caplog):
    from trading_bot.web import fees
    fees._memo.clear()
    ex = _fees_exchange()
    calls = []
    ex.get_funding_rate = lambda symbol, force_refresh=False: calls.append(symbol) or {"rate_percent": 0.01, "next_funding_time": None}
    bot = SimpleNamespace(exchange=ex)
    with caplog.at_level("INFO", logger="trading_bot.web.fees"):
        first = fees.build_fees(bot, ["ADAUSDT"])
        assert fees.build_fees(bot, ["ADAUSDT"])["rows"] == first["rows"] and calls == ["ADAUSDT"]  # 2ª chamada vem do cache
    msgs = [r.getMessage() for r in caplog.records if r.name == "trading_bot.web.fees"]
    assert len(msgs) == 1 and msgs[0].startswith("Taxas de ADAUSDT via conta: maker ") and "| funding 0.0100%" in msgs[0]  # cache hit não loga
    # exchange cai depois do TTL: devolve a última linha conhecida, marcada, com aviso; nunca levanta
    fees._memo[(id(ex), "ADAUSDT")] = (float("-inf"), first["rows"][0], ex)
    def boom(*a, **k):
        raise RuntimeError("bitget down")
    ex.get_commission_rates = ex.get_funding_rate = ex.get_account_fee_rates = boom
    out = fees.build_fees(bot, ["ADAUSDT", "NEWUSDT"])
    assert out["ok"] is False and "último valor" in out["warning"]
    assert out["rows"][0] == {**first["rows"][0], "stale": True}
    assert out["rows"][1]["symbol"] == "NEWUSDT" and out["rows"][1]["stale"] is True and out["rows"][1]["maker_pct"] is None
    # conta sem exchange: lista vazia, sem erro
    fees._memo.clear()
    assert fees.build_fees(SimpleNamespace(), [])["rows"] == []


def test_fees_tab_in_template_fetches_on_open_and_every_5min_while_visible():
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert '<button class="chip" role="tab" data-tab="fees">Taxas</button>' in html
    pane = html.split('<div class="pnl-tab" data-tab="fees" hidden>')[1].split('</details>')[0]
    assert 'id="pnl-fees"' in pane and 'id="pnl-fees-sub"' in pane and 'id="pnl-fees-eff"' in pane
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "const FEES_MS = 300000;" in js and "if (pnlState.tab === 'fees' && !document.hidden) fetchFees();" in js
    assert "if (pnlState.tab === 'fees') fetchFees();" in js and "await fetch('/api/fees', { credentials: 'include' })" in js
    assert "FEE_SOURCE = { conta: ['l', 'Efetiva da conta'], contrato: ['u', 'Padrão do contrato'] }" in js


# ---------- Fase 3: WorkerAccount (conta com runtime/accounts/N) ----------


def _worker_account(monkeypatch, tmp_path, *, state=True, trades=True):
    """App + conta da maria com worker (runtime/accounts/N com bot_state + trades.db fabricados) e uma conta sem worker."""
    import json
    from trading_bot.core.trade_store import TradeStore
    monkeypatch.setattr(global_config, "RUNTIME_DIR", str(tmp_path / "rt"), raising=False)
    monkeypatch.setattr(global_config, "PNL_SINCE_UTC", "", raising=False)
    app, made = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    uid = store.create_user("maria", "senha-forte")
    aid = store.create_account(uid, "bitget", "com worker", environment="prod", **_FAKE_KEYS)   # demo não consome crédito
    plain = store.create_account(uid, "bitget", "sem worker", **_FAKE_KEYS)
    # contas criadas há 45 dias: o extrato "desde o início" do _FakeExchange fica determinístico (inclui os 9.0 de 40 dias atrás)
    with store._conn:
        store._conn.execute("UPDATE accounts SET created_at = ? WHERE id IN (?, ?)",
                            ((datetime.now(timezone.utc) - timedelta(days=45)).isoformat(), aid, plain))
    d = tmp_path / "rt" / "accounts" / str(aid)
    d.mkdir(parents=True)
    if state:
        (d / "bot_state.prod.mainnet.json").write_text(json.dumps({
            "paused": True, "initial_capital": 150.0, "total_pnl": 3.0, "closed_trades_count": 2,
            "martingale_peak_equity": 160.0, "start_time": "2026-11-28T10:00:00+00:00",
            "martingale_legs": {"ADAUSDT": {"LONG": {"level": 3, "qty": 100.0}, "SHORT": {"level": 0, "qty": 0.0}}},
            "known_positions": {"ADAUSDT_LONG": {"symbol": "ADAUSDT", "side": "LONG", "entry_price": 0.5, "quantity": 100.0,
                                                 "strategy_name": "martingale_hedge", "strategy_type": "martingale_hedge"}},
        }))
    else:
        (d / "worker.enabled").write_text("")
    if trades:
        ts = TradeStore(str(d / "trades.prod.mainnet.db"))
        now = datetime.now(timezone.utc)
        for i, (pnl, reason) in enumerate(((1.2, "Take Profit"), (-0.4, "Manual (dashboard)"))):
            ts.record_open({"opened_at": (now - timedelta(hours=3 + i)).isoformat(), "symbol": "ADAUSDT", "side": "LONG",
                            "entry_price": 0.5, "qty": 100.0, "strategy_name": "martingale_hedge"})
            ts.record_close(symbol="ADAUSDT", side="LONG", entry_price=0.5, exit_price=0.51, exit_at=(now - timedelta(hours=1 + i)).isoformat(),
                            pnl_gross=pnl, pnl_net=pnl, fees=0.0, close_reason=reason, strategy_name="martingale_hedge")
        ts.close()
    client = app.test_client()
    _login(client, user="maria", pw="senha-forte")
    return app, client, aid, plain, d, made


def test_worker_account_reads_state_and_trades_from_worker_files(monkeypatch, tmp_path):
    """Conta com runtime/accounts/N: paused/posições/capital do bot_state.*.json, trades do trades.*.db do worker,
    saldo/mark price da exchange com as chaves da conta; has_bot=1 liga os controles no painel. Conta 1 inalterada."""
    from trading_bot.web import accounts as acc_mod
    app, client, aid, plain, d, made = _worker_account(monkeypatch, tmp_path)
    live = client.get(f"/api/live?account={aid}").get_json()
    s = live["summary"]
    assert s["paused"] is True and s["running"] is False and s["closed_trades"] == 2
    # capital exibido = wallet (95) − extrato desde o created_at (9.409), não os 150 do bot_state; P&L total = extrato + não realizado
    assert s["initial_capital"] == pytest.approx(85.591) and s["total_pnl"] == pytest.approx(s["last_balance"] - 85.591)
    assert s["since_start"]["net"] == pytest.approx(9.409) and s["since_start"]["commission"] == pytest.approx(-0.081)
    assert s["funding_fee_total"] == pytest.approx(-0.01) and s["roi_percent"] == pytest.approx(s["total_pnl"] / 85.591 * 100, abs=1e-3)
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()   # KPI "Desde o início" lê o extrato, DB só como fallback
    assert "const ss = s.since_start, net = netOf(s, ft);" in js and "const netOf = (s, ft) => s.since_start ? s.since_start.net : ft.net_usd;" in js
    assert [(p["symbol"], p["strategy_name"], p["mark_price"]) for p in live["positions"]] == [("ADAUSDT", "martingale_hedge", 0.51)]
    assert len(made) == 1 and made[0].creds == _FAKE_KEYS
    assert isinstance(app.config["HANDLES"][aid], acc_mod.WorkerAccount) and app.config["HANDLES"][aid].peak_equity == 160.0
    (d / "trading_bot.prod.mainnet.log").write_text("x")   # log fresco = worker rodando
    monkeypatch.setattr(acc_mod, "STATE_TTL_S", 0.0)
    assert client.get(f"/api/summary?account={aid}").get_json()["running"] is True
    p = client.get(f"/api/pnl_report?account={aid}").get_json()
    assert p["totals"]["trades"] == 2 and p["totals"]["net"] == pytest.approx(0.8) and sorted(t["pnl_net"] for t in p["trades"]) == [-0.4, 1.2]
    assert {a["id"]: a["has_bot"] for a in client.get("/api/me").get_json()["accounts"]} == {aid: True, plain: False}
    html = client.get("/").data.decode()
    assert f'<option value="{aid}" data-has-bot="1"' in html and f'<option value="{plain}" data-has-bot="0"' in html
    assert client.get(f"/api/live?account={plain}").get_json()["summary"]["paused"] is False   # só-leitura, como antes
    # trocar ambiente é aceito: o marcador (se houver) cai e o worker religa no ambiente novo após a próxima checagem ok
    assert _post(client, f"/api/accounts/{aid}/environment", {"environment": "prod"}).status_code == 200
    admin = app.test_client()
    _login(admin)
    assert _post(admin, "/api/control/pause", {}).get_json() == {"ok": True, "paused": True} and app.config["BOT"].paused is True


def test_kpi_row_and_credits_tile_in_worker_account_without_martingale(monkeypatch, tmp_path):
    """Conta com worker: /api/live NÃO traz snapshot do martingale (o WorkerAccount não tem runner — o bot_state só guarda
    martingale_legs/peak), mas traz credits e as posições. O main.js move #status pra #ring-stats em qualquer conta
    (antes só com `m`, e a linha de KPIs + card Créditos ficavam perdidos no fim da página), esconde o tile do stop fora do
    martingale (tests/js/test_account_cards.js cobre os cartões) e usa os pares com posição aberta no seletor do gráfico quando não há m.pairs."""
    app, client, aid, plain, d, made = _worker_account(monkeypatch, tmp_path)
    live = client.get(f"/api/live?account={aid}").get_json()
    assert live["martingale"] is None and live["credits"]["level"] in ("ok", "warn", "bad", "exempt")
    assert [p["symbol"] for p in live["positions"]] == ["ADAUSDT"]
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    mg = js.split("function renderMartingale(")[1].split("\n    }\n")[0]
    assert mg.index("rc.appendChild(st)") < mg.index("pageEmpties();") < mg.index("if (!m) return;")   # linha de KPIs antes do early return
    assert "$('tile-stop').hidden = !m" in mg
    ap = js.split("const activePairs = ")[1].split("\n")[0]
    assert "mgOf(l).pairs" in ap and "(l.positions || []).map(p => p.symbol)" in ap
    assert "t.hidden = !c || c.level === 'exempt'; if (t.hidden) return;" in js   # tile Créditos só p/ conta que consome crédito (worker inclusive); isenta oculta


def _worker_view(**params):
    return {"base_notional": 5.0, "peak_equity": 160.0, "draining": [],
            "params": {"step_percent": 1.0, "multiplier": 2.0, "tp_percent": 2.0, "max_levels": 9, "portfolio_stop_percent": 20.0,
                       "double_first": False, "stop_loss_usdt": 0.0, "taker_rate": 0.0006, **params}}


def _edit_state(d, **fields):
    import json
    p = d / "bot_state.prod.mainnet.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), **fields}))


def test_live_ladder_for_worker_old_state_stale_leg_and_readonly(monkeypatch, tmp_path):
    """Card Posições abertas em conta fora do processo: `ladder` com a conta do runner a partir do bot_state do worker;
    state antigo, perna que andou ou conta só leitura mostram a posição com degrau/alvo None. `martingale` segue None."""
    from trading_bot.web import accounts as acc_mod
    app, client, aid, plain, d, made = _worker_account(monkeypatch, tmp_path)
    monkeypatch.setattr(acc_mod, "STATE_TTL_S", 0.0)
    url = f"/api/live?account={aid}"
    assert client.get(url).get_json()["ladder"] is None               # outra estratégia: tabela agrupada, como antes
    monkeypatch.setattr(global_config, "STRATEGY", "martingale_hedge")
    legs = lambda live: {row["side"]: row for row in live["ladder"]["legs"]}   # noqa: E731
    old = client.get(url).get_json()                                  # state antigo, sem martingale_view
    assert old["martingale"] is None and legs(old)["LONG"]["quantity"] and legs(old)["LONG"]["tp_price"] is None
    live_qty = legs(old)["LONG"]["quantity"]
    saved = {"ADAUSDT": {"LONG": {"level": 3, "last_fill": 0.49, "qty": live_qty}, "SHORT": {"level": 0, "last_fill": 0.0, "qty": 0.0}}}
    _edit_state(d, martingale_view=_worker_view(), martingale_legs=saved)
    live = client.get(url).get_json()
    long, short = legs(live)["LONG"], legs(live)["SHORT"]
    assert live["martingale"] is None and (long["level"], long["max_levels"]) == (3, 9) and long["mark_price"] == 0.51
    assert long["next_add_price"] == pytest.approx(0.49 * 0.99) and long["tp_price"] == pytest.approx(long["avg_price"] * 1.02)
    assert long["tp_pnl_usd"] > 0 > long["next_add_pnl_usd"] and short["quantity"] is None and short["level"] == 0
    calls, real = [], _FakeExchange.get_open_positions
    monkeypatch.setattr(_FakeExchange, "get_open_positions", lambda self, *a, **k: calls.append(1) or real(self, *a, **k))
    client.get(url)
    assert len(calls) <= 2                                             # a Bitget não tem cache: a escada não multiplica chamadas
    saved["ADAUSDT"]["LONG"]["qty"] = live_qty / 2                     # adição depois do último save: degrau salvo não vale
    _edit_state(d, martingale_legs=saved)
    moved = legs(client.get(url).get_json())["LONG"]
    assert moved["level"] is None and moved["next_add_price"] is None and moved["tp_price"] == pytest.approx(long["tp_price"])
    _edit_state(d, known_positions={}, martingale_legs={"ADAUSDT": {"LONG": {"level": 0, "qty": 0.0}, "SHORT": {"level": 0, "qty": 0.0}}})
    late = client.get(url).get_json()                                  # corretora já tem a posição, o arquivo não: aparece mesmo assim
    assert [(p["symbol"], p["side"]) for p in late["positions"]] == [("ADAUSDT", "LONG")]
    assert legs(late)["LONG"]["quantity"] == live_qty and legs(late)["LONG"]["level"] is None
    _edit_state(d, martingale_view={"params": {"tp_percent": "x"}})    # snapshot ilegível não derruba o /api/live
    broken = legs(client.get(url).get_json())["LONG"]
    assert broken["quantity"] and broken["tp_price"] is None
    ro = client.get(f"/api/live?account={plain}").get_json()
    assert ro["martingale"] is None and [(r["symbol"], r["side"], r["level"], r["tp_price"]) for r in ro["ladder"]["legs"]] == [("ADAUSDT", "LONG", None, None)]


def test_pulse_and_pair_chart_in_every_martingale_account(monkeypatch, tmp_path):
    """Pulso e gráfico do par na conta com worker: o servidor entrega a escada (`ladder`) e os trades DELA, sem emprestar da
    conta 1, e só a quem vê a conta; o main.js mostra os dois cartões com `martingale` ou `ladder`."""
    app, client, aid, plain, d, made = _worker_account(monkeypatch, tmp_path)
    monkeypatch.setattr(global_config, "STRATEGY", "martingale_hedge")
    admin, other = app.test_client(), app.test_client()
    _login(admin)
    app.config["PLATFORM"].create_user("joao", "senha-forte")
    _login(other, "joao", "senha-forte")
    trades = lambda c, acc: c.get(f"/api/history?account={acc}").get_json()["recent_trades"]   # noqa: E731
    own = trades(client, aid)
    assert own and {t["symbol"] for t in own} == {"ADAUSDT"} and trades(admin, aid) == own != trades(admin, 1)
    assert client.get(f"/api/live?account={aid}").get_json()["ladder"]["pairs"].keys() == {"ADAUSDT"}
    assert trades(client, plain) == []                                 # sem robô: vazio, não os trades de outra conta
    for acc in (aid, plain):
        assert other.get(f"/api/history?account={acc}").status_code == other.get(f"/api/live?account={acc}").status_code == 404
    assert client.get("/api/history?account=1").status_code == 404
    assert _post(admin, "/api/control/drain?account=%d" % aid, {"symbol": "ADAUSDT", "on": True}).status_code == 403
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "renderMartingale(l.martingale || l.ladder," in js and "$('ov-chart-card').hidden = !mgOf(state.live).legs;" in js


def test_swap_route_on_worker_account(monkeypatch, tmp_path):
    """Trocar na conta com worker: vira o comando `swap` com destino; a recusa do worker volta com o motivo (400) e sem resposta é 504.
    Moeda que já fechou, com a troca pendente no bot_state, ainda aceita mudar e cancelar."""
    from trading_bot.web import accounts as acc_mod
    app, maria, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    monkeypatch.setattr(acc_mod, "STATE_TTL_S", -1.0)   # sempre relê (o relógio do Windows anda de 15 em 15 ms)
    url, drain, body, sent = f"/api/control/swap?account={aid}", f"/api/control/drain?account={aid}", {"symbol": "ADAUSDT", "to": "eth"}, []

    def worker(answer):
        monkeypatch.setattr(acc_mod.control_file, "append_command", lambda rd, cmd, **kw: sent.append((cmd, kw)) or "x")
        monkeypatch.setattr(acc_mod.control_file, "find_ack", lambda *a: answer)
    worker({"id": "x", "ok": True, "error": ""})
    _edit_state(d, martingale_view={**_worker_view(), "draining": ["ADAUSDT"]})
    assert _post(maria, url, body).get_json() == {"ok": True, "symbol": "ADAUSDT", "to": "ETHUSDT", "draining": ["ADAUSDT"]}
    assert sent == [("swap", {"symbol": "ADAUSDT", "to": "ETHUSDT"})]
    assert _post(maria, url, {"symbol": "XRPUSDT", "to": "ETH"}).status_code == 400 and len(sent) == 1         # nem enfileira
    assert maria.post(url, json=body).status_code == 400 and _post(maria, f"/api/control/swap?account={plain}", body).status_code == 409
    admin = app.test_client()
    _login(admin)
    assert _post(admin, url, body).status_code == 403 and len(sent) == 1
    swaps = [{"from": "XRPUSDT", "to": "ETHUSDT", "wait": "está bloqueada na página Moedas"}]
    _edit_state(d, martingale_swaps={"XRPUSDT": "ETHUSDT"}, martingale_view={**_worker_view(), "swaps": swaps})
    with monkeypatch.context() as mp:                                                                         # o painel lê a troca do worker
        mp.setattr(global_config, "STRATEGY", "martingale_hedge")
        assert maria.get(f"/api/live?account={aid}").get_json()["ladder"]["swaps"] == swaps
    assert _post(maria, url, {"symbol": "XRPUSDT", "to": "LTC"}).status_code == 200
    assert _post(maria, drain, {"symbol": "XRPUSDT", "on": True}).status_code == 400
    assert _post(maria, drain, {"symbol": "XRPUSDT", "on": False}).status_code == 200
    assert [c for c, _ in sent] == ["swap", "swap", "undrain"]
    worker({"id": "x", "ok": False, "error": "não dá para trocar por ETH: está bloqueada na página Moedas"})
    r = _post(maria, url, body)
    assert r.status_code == 400 and "bloqueada" in r.get_json()["error"]
    monkeypatch.setattr(acc_mod, "ACK_TIMEOUT_S", 0.0)
    worker(None)
    assert _post(maria, url, body).status_code == 504


def test_drain_route_on_worker_account(monkeypatch, tmp_path):
    """Dono (não admin) drena na conta com worker: vira comando no control.json; par fora da escada nem enfileira;
    recusa do worker → 400; sem resposta → 504; admin em conta alheia → 403; conta sem robô → 409; sem CSRF → 400."""
    from trading_bot.web import accounts as acc_mod
    app, maria, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    url, body = f"/api/control/drain?account={aid}", {"symbol": "adausdt", "on": True}
    sent = []

    def worker(answer):
        def append(runtime_dir, cmd, **kw):
            sent.append((runtime_dir, cmd, kw))
            return "x"
        monkeypatch.setattr(acc_mod.control_file, "append_command", append)
        monkeypatch.setattr(acc_mod.control_file, "find_ack", lambda *a: answer)
    worker({"id": "x", "ok": True, "error": ""})
    _edit_state(d, martingale_view={**_worker_view(), "draining": ["ADAUSDT"]})
    assert _post(maria, url, body).get_json() == {"ok": True, "symbol": "ADAUSDT", "on": True, "draining": ["ADAUSDT"]}
    assert _post(maria, url, {"symbol": "ADAUSDT", "on": False}).status_code == 200
    assert sent == [(str(d), "drain", {"symbol": "ADAUSDT"}), (str(d), "undrain", {"symbol": "ADAUSDT"})]
    assert _post(maria, url, {"symbol": "XRPUSDT", "on": True}).status_code == 400
    assert maria.post(url, json=body).status_code == 400                                     # sem CSRF
    assert _post(maria, f"/api/control/drain?account={plain}", body).status_code == 409
    admin = app.test_client()
    _login(admin)
    assert _post(admin, url, body).status_code == 403 and len(sent) == 2
    worker({"id": "x", "ok": False, "error": "ADAUSDT está na blacklist"})
    r = _post(maria, url, {"symbol": "ADAUSDT", "on": False})
    assert r.status_code == 400 and "blacklist" in r.get_json()["error"]
    monkeypatch.setattr(acc_mod, "ACK_TIMEOUT_S", 0.0)
    worker(None)
    assert _post(maria, url, body).status_code == 504


def test_admin_clients_endpoint_one_row_per_account_and_user_403(monkeypatch, tmp_path):
    """GET /api/admin/clients (só admin): uma linha por conta ativa com os números do painel. 7 dias e Desde o início
    vêm do extrato da corretora (income desde o created_at da conta), não do banco de trades; cliente sem o método → None;
    drawdown/nível de conta só-leitura → None. Cache de 10 s por processo."""
    app, maria, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    assert maria.get("/api/admin/clients").status_code == 403
    admin = app.test_client()
    _login(admin)
    r = admin.get("/api/admin/clients")
    assert r.status_code == 200
    body = r.get_json()
    rows = {c["id"]: c for c in body["clients"]}
    assert set(rows) == {1, aid, plain} and body["updated_at"]
    keys = {"id", "label", "owner", "user_id", "environment", "has_bot", "readonly", "status", "equity", "pnl_today", "pnl_7d",
            "pnl_total", "drawdown_pct", "positions", "max_level", "credits"}
    assert all(keys <= set(c) for c in rows.values())
    bot = rows[1]
    assert (bot["owner"], bot["has_bot"], bot["readonly"], bot["status"]) == ("admin", True, False, "rodando") and isinstance(bot["equity"], float)
    assert bot["pnl_7d"] is None and bot["pnl_total"] is None   # bot fake sem exchange.get_income_history → "—"
    w = rows[aid]
    assert (w["owner"], w["has_bot"], w["readonly"], w["status"], w["environment"]) == ("maria", True, False, "pausado", "prod")
    # extrato (-1.5 -0.05 +2.0 -0.031 -0.01 = 0.409; TRANSFER fora), não os 0.8 do trades.db do worker
    assert w["pnl_7d"] == pytest.approx(0.409) and w["pnl_total"] == pytest.approx(9.409)
    assert w["positions"] == 1 and w["max_level"] == 3 and w["credits"] == 0.0
    ro = rows[plain]
    assert (ro["readonly"], ro["status"], ro["positions"]) == (True, "só leitura", 1) and isinstance(ro["equity"], float)
    assert ro["pnl_7d"] == pytest.approx(0.409) and ro["pnl_total"] == pytest.approx(9.409)   # só-leitura: mesmo extrato
    assert ro["drawdown_pct"] is None and ro["max_level"] is None


def test_worker_marker_lifecycle_admin_route_and_worker_state(monkeypatch, tmp_path):
    """Checagem ok cria worker.enabled (conta ≠ 1); desativar/trocar ambiente remove; /worker é só admin (403);
    /api/admin/clients traz worker_state por conta e a capacidade do servidor."""
    from trading_bot.web import accounts as acc_mod
    from trading_bot.web import worker_supervisor as sup
    app, made = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    uid = store.create_user("maria", "senha-forte")
    admin, maria = app.test_client(), app.test_client()
    _login(admin)
    _login(maria, user="maria", pw="senha-forte")
    monkeypatch.setattr(acc_mod, "probe", lambda *a, **k: {"ok": False, "error": "apikey inválida"})
    _accept_terms(maria)
    aid = _post(maria, "/api/accounts", {"label": "nova", **_FAKE_NEW}).get_json()["account"]["id"]
    marker = tmp_path / "rt" / "accounts" / str(aid) / "worker.enabled"
    assert not marker.exists()
    monkeypatch.setattr(acc_mod, "probe", lambda *a, **k: {"ok": True, "equity": 96.5, "available": 1.0, "positions": 0})
    assert _post(maria, f"/api/accounts/{aid}/test", {}).get_json()["ok"] is True and marker.exists()
    assert not (tmp_path / "rt" / "accounts" / "1" / "worker.enabled").exists()   # conta do processo nunca ganha marcador
    # desativar remove o marcador (antes era 400 por "bot rodando"); reativar não recria sozinho
    assert _post(maria, f"/api/accounts/{aid}/active", {"active": False}).status_code == 200 and not marker.exists()
    assert _post(maria, f"/api/accounts/{aid}/active", {"active": True}).status_code == 200 and not marker.exists()
    assert _post(admin, "/api/accounts/1/active", {"active": False}).status_code == 400
    # rota admin liga/desliga; usuário comum 403; conta 1 recusada
    assert _post(maria, f"/api/accounts/{aid}/worker", {"enabled": True}).status_code == 403 and not marker.exists()
    assert _post(admin, f"/api/accounts/{aid}/worker", {"enabled": True}).get_json() == {"ok": True, "worker_enabled": True} and marker.exists()
    assert admin.get("/api/accounts").get_json()["accounts"][1]["worker_enabled"] is True
    assert _post(admin, "/api/accounts/1/worker", {"enabled": True}).status_code == 400
    assert _post(admin, "/api/accounts/999/worker", {"enabled": True}).status_code == 404
    # trocar ambiente desliga o worker (religa na próxima checagem ok)
    assert _post(maria, f"/api/accounts/{aid}/environment", {"environment": "prod"}).status_code == 200 and not marker.exists()
    assert _post(maria, f"/api/accounts/{aid}/test", {}).status_code == 200 and marker.exists()
    # Clientes: worker_state + capacidade (screen falso: só a conta 2 viva; teto 2)
    monkeypatch.setattr(sup, "running_workers", lambda run=None: {aid})
    monkeypatch.setattr(sup.config, "MAX_WORKERS", 2, raising=False)
    other = store.create_account(uid, "bitget", "outra", **_FAKE_KEYS)
    store.record_account_check(other, True, "")
    sup.set_marker(other, True)
    body = admin.get("/api/admin/clients").get_json()
    rows = {c["id"]: c["worker_state"] for c in body["clients"]}
    assert rows == {1: "running", aid: "running", other: "starting"} and body["workers"] == {"running": 1, "max": 2}
    assert _post(admin, f"/api/accounts/{other}/worker", {"enabled": False}).status_code == 200
    monkeypatch.setattr(sup, "running_workers", lambda run=None: {aid, 77})
    import time as _t
    monkeypatch.setattr(_t, "monotonic", lambda: _t.time() + 1e6)   # fura o cache de 10 s da rota
    rows = {c["id"]: c["worker_state"] for c in admin.get("/api/admin/clients").get_json()["clients"]}
    assert rows[other] == "disabled"
    sup.set_marker(other, True)
    monkeypatch.setattr(_t, "monotonic", lambda: _t.time() + 2e6)
    body = admin.get("/api/admin/clients").get_json()
    assert {c["id"]: c["worker_state"] for c in body["clients"]}[other] == "queued_full" and body["workers"] == {"running": 2, "max": 2}
    js = admin.get("/static/js/main.js").data.decode()
    assert "fila: servidor cheio" in js and "neste servidor" in js and "/api/accounts/${id}/worker" in js


def test_admin_observes_other_users_account_but_controls_are_403(monkeypatch, tmp_path):
    """Admin vê a conta de terceiros (seletor + rotas de leitura), mas pausa/retoma/fecha/drena só o dono: 403.
    O HTML traz a página Clientes, o aviso de observador e o dono em cada opção do seletor."""
    app, maria, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    admin = app.test_client()
    _login(admin)
    live = admin.get(f"/api/live?account={aid}")
    assert live.status_code == 200 and live.get_json()["summary"]["paused"] is True and "credits" in live.get_json()
    assert admin.get(f"/api/summary?account={plain}").status_code == 200
    for path in (f"/api/control/pause?account={aid}", f"/api/control/resume?account={aid}", f"/api/control/close_all?account={aid}"):
        assert _post(admin, path, {}).status_code == 403, path
    assert _post(admin, f"/api/positions/ADAUSDT/close?account={aid}", {"confirm": "ADAUSDT"}).status_code == 403
    assert _post(admin, f"/api/control/drain?account={aid}", {"symbol": "ADAUSDT", "on": True}).status_code == 403
    assert _post(admin, "/api/control/pause", {}).status_code == 200   # a própria conta segue controlável
    assert _post(maria, f"/api/control/pause?account={aid}", {}).status_code == 200   # e o dono também
    html = admin.get("/").data.decode()
    assert 'href="#clients" data-page="clients"' in html and 'id="clients-table"' in html and 'id="observer-tag"' in html
    assert f'<option value="{aid}" data-has-bot="1" data-proc="0" data-owner="{app.config["PLATFORM"].user_by_name("maria")["id"]}" data-owner-name="maria"' in html
    assert '<option value="1" data-has-bot="1" data-proc="1" data-owner="1"' in html and "com worker (maria)" in html
    assert 'data-page="clients"' not in maria.get("/").data.decode()   # usuário comum: sem Clientes
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "/api/admin/clients" in js and "Somente visualização · Conta de" in js and "accountIsProc()" in js
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert "body.observer [data-action]" in css and "body.observer #buy-credits-btn" in css


def test_worker_panel_payload_is_its_own_and_never_carries_account_1(monkeypatch, tmp_path):
    """Saúde da banca, Controle rápido e Moedas da estratégia na conta com worker: pico, stop, parâmetros e pares DELA; da
    conta do processo só vem a avaliação pública das moedas. Cliente que pede conta alheia recebe 404, admin vê todas."""
    import json
    app, client, aid, plain, d, made = _worker_account(monkeypatch, tmp_path)
    monkeypatch.setattr(global_config, "STRATEGY", "martingale_hedge")
    app.config["PLATFORM"].set_account_profile(aid, "moderate")
    _edit_state(d, martingale_view=_worker_view(leverage=7, first_order_usdt=5.5), martingale_pairs=["ADAUSDT"])
    score = {"color": "green", "vol_pct": 2.0, "adx": 15.0, "max_move_pct": 5.0, "volume_usd": 9e7, "reasons": []}
    app.config["BOT"].martingale = SimpleNamespace(
        ladder=lambda positions, eq: {"legs": [], "pairs": {"SEGREDOUSDT": {}}, "peak_equity": 77777.0, "portfolio_stop_equity": 66666.0,
                                      "params": {"stop_loss_usdt": 0.0, "first_order_usdt": 55555.0}},
        score_cache=SimpleNamespace(get=lambda: {"scores": {"ADAUSDT": score, "SEGREDOUSDT": score}, "updated_at": "2026-12-24T09:00:00+00:00"}))
    admin, other = app.test_client(), app.test_client()
    _login(admin)
    app.config["PLATFORM"].create_user("joao", "senha-forte")
    _login(other, "joao", "senha-forte")
    assert "SEGREDO" in admin.get("/api/live?account=1").get_data(as_text=True)
    for path in ("/api/live", "/api/snapshot"):
        for acc in (1, aid, plain):
            assert other.get(f"{path}?account={acc}").status_code == 404
        assert client.get(f"{path}?account=1").status_code == 404
        for acc in (aid, plain):
            body = client.get(f"{path}?account={acc}").get_data(as_text=True)
            assert not [x for x in ("SEGREDO", "77777", "66666", "55555") if x in body]
    live = client.get(f"/api/live?account={aid}").get_json()
    eq, stop = live["summary"]["last_balance"], live["stop"]
    assert stop["peak_usd"] == 160.0 and stop["floor_usd"] == 120.0 and stop["limit_pct"] == 25.0   # pico do worker, 25% do perfil
    assert stop["room_usd"] == pytest.approx(eq - 120.0, abs=0.01) and live["forward_test"]["drawdown_pct"] == pytest.approx((160 - eq) / 1.6, abs=0.01)
    assert (live["ladder"]["params"]["leverage"], live["ladder"]["params"]["first_order_usdt"]) == (7, 5.5)
    assert live["sheet"]["scores"] == {"ADAUSDT": score} and [x["symbol"] for x in live["sheet"]["ranking"] if x["active"]] == ["ADAUSDT"]
    ro = client.get(f"/api/live?account={plain}").get_json()
    assert ro["stop"] is None and ro["ladder"]["legs"]                 # sem robô: escada só com posições e stop sem dado ("—")
    seen = admin.get(f"/api/live?account={aid}").get_json()             # admin observa os mesmos números
    assert seen["stop"] == stop and json.dumps(seen["ladder"]["params"]) == json.dumps(live["ladder"]["params"])


def test_worker_account_pause_resume_write_control_and_plain_account_still_409(monkeypatch, tmp_path):
    import json
    from trading_bot.core import control_file as cf
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, state=False, trades=False)
    assert client.get(f"/api/summary?account={aid}").get_json()["paused"] is True   # sem state ainda: worker nasce pausado
    cf.write_control(str(d), new_cycles=False)
    app.config["PLATFORM"].set_account_start_coins(aid, ["ADA"], ["ADA"], 1)   # sem moeda inicial o play é recusado
    assert _post(client, f"/api/control/resume?account={aid}", {}).get_json() == {"ok": True, "paused": False}
    assert json.loads((d / cf.CONTROL_FILE).read_text()) == {"new_cycles": False, "paused": False}   # merge: new_cycles preservado
    assert _post(client, f"/api/control/pause?account={aid}", {}).status_code == 200
    assert cf.read_control(str(d))["paused"] is True
    for path in ("/api/control/pause", "/api/control/resume", "/api/control/close_all"):
        assert _post(client, f"{path}?account={plain}", {}).status_code == 409
    # Controle rápido em toda conta com robô; observador só lê os parâmetros (botões fora por body.observer, 403 no servidor)
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "$('ctl-card').hidden = !accountHasBot();" in js


def test_worker_account_close_commands_wait_for_ack(monkeypatch, tmp_path):
    """close_position/close_all viram comando no control.json e esperam o ack: ok → 200; erro do worker → 500 com a
    mensagem; sem resposta → 500 'não respondeu' (comando fica na fila)."""
    import threading
    import time
    from trading_bot.core import control_file as cf
    from trading_bot.web import accounts as acc_mod
    monkeypatch.setattr(acc_mod, "ACK_TIMEOUT_S", 0.3)
    monkeypatch.setattr(acc_mod, "ACK_POLL_S", 0.02)
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)

    def fake_worker(ok, error=""):
        def run():
            for _ in range(100):
                cmds = cf.read_control(str(d))["commands"]
                if cmds:
                    cf.write_ack(str(d), [{"id": cmds[0]["id"], "ok": ok, "error": error, "at": "t"}])
                    cf.consume_commands(str(d), [cmds[0]["id"]])
                    return
                time.sleep(0.01)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t

    r = _post(client, f"/api/positions/ADAUSDT/close?account={aid}", {"confirm": "ADAUSDT", "side": "LONG"})
    assert r.status_code == 500 and "não respondeu" in r.get_json()["error"]
    pending = cf.read_control(str(d))["commands"]
    assert [(c["cmd"], c["symbol"], c["side"], c["reason"]) for c in pending] == [("close_position", "ADAUSDT", "LONG", "Manual (dashboard)")]
    cf.consume_commands(str(d), [pending[0]["id"]])
    worker = fake_worker(True)
    assert _post(client, f"/api/positions/ADAUSDT/close?account={aid}", {"confirm": "ADAUSDT"}).get_json()["ok"] is True
    worker.join(timeout=2)   # a rota volta no ack; o worker (como bot._apply_control_file) só tira o comando da fila depois
    assert cf.read_control(str(d))["commands"] == []
    fake_worker(False, "ADAUSDT não tem posição aberta")
    r = _post(client, f"/api/control/close_all?account={aid}", {"reason": "teste"})
    assert r.status_code == 500 and r.get_json()["error"] == "ADAUSDT não tem posição aberta"


def test_market_mini_endpoint_uses_public_api_once_per_symbol(monkeypatch):
    """/api/market/mini: 1 chamada de tickers + 1 de velas 4h por símbolo; símbolo inválido é ignorado; cache de 60s."""
    from trading_bot.web import market
    from trading_bot.web.app import create_app
    calls = []

    def fake_get(path, params):
        calls.append(path)
        if path.endswith("/tickers"):
            return [{"symbol": "ADAUSDT", "lastPr": "0.5", "change24h": "0.0123"}]
        return [[str(1700000000000 + i * 14400000), "1", "1", "1", str(0.4 + i / 100), "10"] for i in range(5)]
    monkeypatch.setattr(market, "_get", fake_get)
    market._cache.clear()
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    d = client.get("/api/market/mini?symbols=ADAUSDT,bnbusdt,bad!,ADAUSDT").get_json()
    assert d["ok"] and set(d["symbols"]) == {"ADAUSDT", "BNBUSDT"}
    ada = d["symbols"]["ADAUSDT"]
    assert ada["last"] == 0.5 and ada["change_24h_pct"] == pytest.approx(1.23) and ada["spark"] == pytest.approx([0.4, 0.41, 0.42, 0.43, 0.44])
    assert d["symbols"]["BNBUSDT"]["last"] is None
    assert d["btc_trend"] is None   # 5 velas não cobrem 24h de 5m: sem selo
    assert calls.count("/api/v2/mix/market/tickers") == 1 and calls.count("/api/v2/mix/market/candles") == 3   # + 1 do selo do BTC
    client.get("/api/market/mini?symbols=ADAUSDT,BNBUSDT")
    assert len(calls) == 4   # cache
    assert client.get("/api/market/mini?symbols=").get_json()["symbols"] == {}
    many = ",".join(f"S{i}USDT" for i in range(13))   # teto = 12 pares (máximo da planilha)
    assert market.MINI_MAX == 12 and len(client.get(f"/api/market/mini?symbols={many}").get_json()["symbols"]) == 12


@pytest.mark.parametrize("ch1, ch24, want", [
    (0.2, 2.0, "alta"), (-0.4, 1.5, "alta"), (-0.6, 1.5, "lateral"),   # 1h forte contra derruba pra lateral
    (-0.2, -2.0, "queda"), (0.4, -1.5, "queda"), (0.6, -1.5, "lateral"),
    (0.0, 1.0, "lateral"), (0.0, -1.0, "lateral"), (3.0, 0.5, "lateral"), (None, 2.0, None)])
def test_classify_trend(ch1, ch24, want):
    from trading_bot.web.market import classify_trend
    assert classify_trend(ch1, ch24) == want


def test_fetch_btc_trend_from_5m_candles(monkeypatch):
    """1h = último fechamento vs 12 velas atrás; 24h = vs 288 atrás; 1 chamada só (cache de 60s)."""
    from trading_bot.web import market
    calls = []
    closes = [100.0] * 276 + [101.0] * 12 + [102.01]   # 289 velas: 24h +2,01%, 1h +1%

    def fake_get(path, params):
        calls.append(params["granularity"])
        return [[str(1700000000000 + i * 300000), "1", "1", "1", str(c), "1"] for i, c in enumerate(closes)][::-1]
    monkeypatch.setattr(market, "_get", fake_get)
    market._cache.clear()
    d = market.fetch_btc_trend()
    assert d["trend"] == "alta" and d["change_1h_pct"] == pytest.approx(1.0) and d["change_24h_pct"] == pytest.approx(2.01)
    assert market.fetch_btc_trend() is d and calls == ["5m"]


def test_overview_grid_cards_and_ids():
    """Visão geral = grade de 12 colunas da referência: 4 tiles (saldo/hoje/investido/disponível), desempenho + alocação,
    mini-cards, gráfico + controle rápido, watchlist + saúde/pulso, posições, atividade recente + de trading; as seções
    detalhadas (escadas, resumo, performance) seguem abaixo. Os ids que o main.js lê existem uma vez."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    app.config["PLATFORM"].set_layout(1, "mesa")   # estrutura da Mesa; o padrão é Órbita
    _login(client)
    html = client.get("/").data.decode()
    ov = html.split('<div class="page" data-page="overview"')[1].split('<div class="page"')[0]
    assert ov.index('id="ring-stats"') < ov.index('<div class="ov-grid">')   # linha de KPIs (drawdown/posições/desde o início/stop) acima da grade
    grid = ov.split('<div class="ov-grid">')[1].split('id="status"')[0]
    # hierarquia: o que se age primeiro (folga até o stop, depois as posições), depois carteira, mercado e atividade; moedas da
    # estratégia por último, como referência; teste ao vivo e performance seguem fora da grade. O Controle rápido fica no
    # cartão do robô, logo abaixo do saldo (o saldo segue sendo a primeira coisa da página) e antes das posições
    assert html.index('class="kpis kpis-top"') < html.index('id="bot-st"') < html.index('id="ctl-card"') < html.index('<div class="page" data-page="overview"') < html.index('<div class="ov-grid">')
    assert 'id="ctl-card"' not in grid
    order = ["gauge-card", "hold-card", "legs-card", "eq-card", "ring-card", "ov-chart-card", "pulse-card", "act-card", "tact-card", "watch-card"]
    assert ov.index('id="ring-stats"') < ov.index('<div class="ov-grid">') < ov.index('id="status"') < ov.index('id="ft-card"') < ov.index('id="eqperf-row"')
    idx = [grid.index(f'id="{i}"') for i in order]
    assert idx == sorted(idx)
    for i in order + ["ctl-card", "kpi-avail", "ov-sym", "ov-tf", "ov-expand", "ov-price", "ov-chart", "ctl-pause", "ctl-resume", "ctl-close", "bot-st-coins", "ctl-first", "ctl-stop", "ctl-band", "ctl-cycles", "ctl-lev",
                      "watch-table", "gauge-arc", "gauge-v", "gauge-legend", "pulse", "hold-table", "hold-total", "act-list", "tact-chart", "tact-days", "ring-list"]:
        assert html.count(f'id="{i}"') == 1, i
    assert 'data-action="pause"' in grid and 'data-action="close_all"' in grid   # mesmos handlers dos botões das pernas
    assert [m for m in re.findall(r'data-tf="([^"]+)"', grid)] == ["1m", "15m", "1h", "4h", "1d"] and "seg-ro" not in grid   # 1m nas pills; Novos ciclos é campo, não segmento
    ctl = html.split('id="ctl-card"')[1].split("</section>")[0]
    assert 'data-action="pause"' in ctl and 'data-action="close_all"' in ctl and 'id="ctl-pair"' not in ctl   # moedas: só nos fatos do status
    assert not any(w in t for t in (grid, ctl) for w in ("Buy", "Comprar ", "Vender"))   # controle rápido nunca manda ordem manual
    assert html.index('id="ring-stats"') < html.index('id="legs-card"') < html.index('id="eqperf-row"')
    kpis = html.split('class="kpis kpis-top"')[1].split("</section>")[0]
    # 4 visíveis (saldo, hoje, desde o início, disponível); margem (agora no painel de risco), não realizado e funding ficam ocultos
    assert kpis.count("<article") == 7 and kpis.count("<article class=\"kpi\" hidden") == 3
    assert [m for m in re.findall(r'<span class="kpi-l">([^<]+)<button ', kpis.split('<article class="kpi" hidden')[0])] == ["Saldo total", "Resultado de hoje", "Desde o início"]
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    for fn in ("renderOverview(", "renderHold(", "renderCtl(", "renderGauge(", "renderPulse(", "renderActivity(", "renderTact(", "renderWatch(", "renderMini(", "ovFetchChart("):
        assert "function " + fn in js, fn
    assert "/api/market/mini?symbols=" in js and "'30d': 30 * 864e5" in js
    # mini-cards = todo par com posição aberta (pernas do martingale), até 12; nunca um top 3 completado pelo ranking
    mini = js.split("const miniSyms = ")[1].split("\n")[0]
    assert ".legs" in mini and "quantity > 0" in mini and "slice(0, 12)" in mini and "rankedPairs" not in mini
    # atividade recente lista só o que o robô fez na conta: trades, cobranças de crédito e PIX pendente; recarga fica no extrato
    act = js.split("function renderActivity(")[1].split("function renderTact(")[0]
    assert "if (e.kind !== 'topup') ev.push(" in act and "Recarga de créditos" not in act and "'Cobrança de créditos'" in act and "PIX aguardando pagamento" in act


def test_overview_positions_table_paginates_four_rows():
    """Posições (visão geral): uma linha por PAR (LONG + SHORT = hedge, pernas no clique), pager de 12 pares
    (POS_PAGE_SIZE) com "a–b de n", botões com aria-label/disabled nas pontas, filtro/busca/ordenação voltam à
    página 1 e trocar de página só re-renderiza (sem fetch)."""
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    hold = client.get("/").data.decode().split('id="hold-card"')[1].split("</section>")[0]
    assert 'id="hold-pager"' in hold and 'id="hold-prev"' in hold and 'id="hold-next"' in hold and 'id="hold-page"' in hold
    assert hold.count('aria-label="Página anterior"') == 1 and hold.count('aria-label="Próxima página"') == 1
    js = client.get("/static/js/main.js").data.decode()
    assert "const POS_PAGE_SIZE = 12;" in js
    hold_js = js.split("function renderHold(")[1].split("function renderActivity(")[0]
    assert "rows.slice(start, start + POS_PAGE_SIZE)" in hold_js and 'data-hold="${esc(g.symbol)}"' in hold_js and "holdOpen.has(g.symbol)" in hold_js
    # sem campos vazios repetidos: stop/TP só quando a posição tem; sem nenhum, um aviso único (#hold-note); sem a tag da estratégia
    assert "p.custom_stop_loss > 0 ? `stop ${fmt.price(p.custom_stop_loss)}` : ''" in hold_js and "note.hidden = !pos.length || pos.some(hasLevels);" in hold_js
    assert "esc(p.strategy_type)" not in js and "(preço ${fmt.pct(p.unrealized_pnl_percent)})" in hold_js   # variação do preço rotulada, ROE na coluna própria
    assert "`${start + 1}–${Math.min(start + POS_PAGE_SIZE, rows.length)} de ${rows.length}`" in hold_js
    assert "$('hold-prev').disabled = page <= 1; $('hold-next').disabled = page >= pages;" in hold_js
    assert "renderHold(((state.live || {}).positions) || [])" in hold_js.split("const holdPage = ")[1]   # sem fetch
    tv_js = js.split("function tableView(")[1].split("const watchFilter")[0]
    handlers = tv_js.split("const render = ")[1].split("\n", 1)[1]
    assert "const render = () => { v.page = 1; delete steadyIds[key]; cfg.render(); };" in tv_js and "cfg.render();" not in handlers


def test_defensive_route_sets_bot_flag_and_live_carries_breaker():
    from trading_bot.web.app import create_app
    bot = _make_bot(paused=False)
    bot.breaker = {"active": False, "manual": False, "until": None, "reason": "", "drop_15m": 0.3, "drop_1h": 1.1, "price": 90000.0, "last_events": []}
    app, _ = create_app(bot)
    client = app.test_client()
    _login(client)
    r = _post(client, "/api/control/defensive", {"on": True})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "defensive": True} and bot.defensive is True
    assert _post(client, "/api/control/defensive", {"on": False}).status_code == 200 and bot.defensive is False
    assert client.get("/api/live").get_json()["breaker"]["drop_15m"] == 0.3
    html = client.get("/").data.decode()
    assert 'id="ctl-defensive" data-action="defensive"' in html and "Modo defensivo" in html and 'id="clients-def-all"' in html
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "'● defensivo'" in js and "/api/control/defensive" in js and "state.live.breaker" in js and "data-def=" in js
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert ".seg-b.defensive.on" in css


def test_defensive_worker_account_writes_control_admin_allowed_on_any_account_plain_409(monkeypatch, tmp_path):
    import json
    from trading_bot.core import control_file as cf
    app, maria, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    state = json.loads((d / "bot_state.prod.mainnet.json").read_text())
    state["breaker"] = {"active": True, "manual": False, "until": "2026-12-04T23:49:00+00:00", "reason": "BTC caiu 4.3% em 15 min",
                        "drop_15m": 4.3, "drop_1h": 6.0, "price": 88000.0, "last_events": [{"ts": "2026-12-04T22:49:00+00:00", "kind": "trip", "reason": "BTC caiu 4.3% em 15 min"}]}
    (d / "bot_state.prod.mainnet.json").write_text(json.dumps(state))
    live = maria.get(f"/api/live?account={aid}").get_json()
    assert live["breaker"]["active"] is True and live["breaker"]["reason"] == "BTC caiu 4.3% em 15 min"
    assert _post(maria, f"/api/control/defensive?account={aid}", {"on": True}).get_json() == {"ok": True, "defensive": True}
    assert cf.read_control(str(d))["defensive"] is True
    admin = app.test_client()
    _login(admin)
    assert _post(admin, f"/api/control/pause?account={aid}", {}).status_code == 403          # pausa segue só do dono
    assert _post(admin, f"/api/control/defensive?account={aid}", {"on": False}).status_code == 200   # freio: admin em qualquer conta
    assert cf.read_control(str(d))["defensive"] is False
    assert _post(maria, f"/api/control/defensive?account={plain}", {"on": True}).status_code == 409
    rows = {c["id"]: c for c in admin.get("/api/admin/clients").get_json()["clients"]}
    assert rows[aid]["defensive"] is True and rows[plain]["defensive"] is None


@pytest.mark.parametrize("sym, ok", [("龙虾USDT", True), ("ADAUSDT", True), ("BTC/../xUSDT", False), ("A,BUSDT", False),
                                     ("A.BUSDT", False), ("A BUSDT", False), ("A_BUSDT", False), ("ADAUSDT\n", False)])
def test_chart_symbol_check_accepts_non_ascii_base_and_rejects_separators(sym, ok):
    # perpétuo cripto com nome chinês da Bitget (22/12/26): mesmo formato do pair_blocklist; vai como query param
    from trading_bot.web import klines, market
    assert bool(klines._SYMBOL.match(sym)) is ok and bool(market.SYMBOL_RE.match(sym)) is ok


@pytest.mark.parametrize("field", ["auto_rotate", "target_order"])
def test_account_switch_route_needs_owner_and_2fa_to_turn_on_and_nothing_to_turn_off(monkeypatch, tmp_path, field):
    """Troca automática e ordem pronta no alvo: padrão desligada; ligar exige 2FA ativo e código certo; desligar não pede código; observador 403,
    conta de terceiro 404 e invisível; conta sem robô 409."""
    import pyotp
    app, maria, aid, plain, _, _ = _worker_account(monkeypatch, tmp_path)
    store, url, secret = app.config["PLATFORM"], f"/api/accounts/{aid}/{field}", pyotp.random_base32()
    state = lambda: maria.get(f"/api/accounts/{aid}/blocklist").get_json()[field]   # noqa: E731
    assert state() is False
    r = _post(maria, url, {"on": True})
    assert r.status_code == 403 and r.get_json()["error"] == "ative o 2FA primeiro" and state() is False
    store.enable_totp(store.account(aid)["user_id"], secret, [])

    def post(client, path, on, code=""):
        return client.post(path, json={"on": on}, headers={"X-CSRF-Token": _csrf(client), "X-2FA-Code": code})
    for code in ("", "000000", "abc"):
        r = post(maria, url, True, code)
        assert r.status_code == 403 and r.get_json()["need_2fa"] is True and state() is False
    assert maria.post(url, json={"on": True}, headers={"X-2FA-Code": pyotp.TOTP(secret).now()}).status_code == 400   # sem CSRF
    assert post(maria, f"/api/accounts/{plain}/{field}", True, pyotp.TOTP(secret).now()).status_code == 409      # sem robô
    for bad in ("sim", 1, None):
        assert post(maria, url, bad, pyotp.TOTP(secret).now()).status_code == 400
    for body in ([1], "on", 123, None):                                                                              # corpo que não é objeto
        assert _post(maria, url, body).status_code == 400
    r = post(maria, url, True, pyotp.TOTP(secret).now())
    assert r.status_code == 200 and r.get_json() == {"ok": True, "on": True} and state() is True
    read = {f: getattr(store, f"account_{f}") for f in ("auto_rotate", "target_order")}
    assert read[field](plain) is False and [f for f in read if read[f](aid)] == [field]                              # por conta e por chave
    admin = app.test_client()
    _login(admin)
    assert admin.get(f"/api/accounts/{aid}/blocklist").get_json()["can_edit"] is False
    assert _post(admin, url, {"on": False}).status_code == 403 and _post(admin, url, {"on": True}).status_code == 403
    store.create_user("joao", "senha-forte")
    joao = app.test_client()
    _login(joao, "joao", "senha-forte")
    assert _post(joao, url, {"on": False}).status_code == 404
    assert app.test_client().post(url, json={"on": False}).status_code == 401
    assert read[field](aid) is True
    assert _post(maria, url, {"on": False}).status_code == 200 and state() is False                                  # desligar: sem código


@pytest.mark.parametrize("field", ["auto_rotate", "target_order"])
def test_account_switch_column_is_added_to_an_old_database(tmp_path, field):
    import sqlite3
    from trading_bot.web.platform import PlatformStore
    db = str(tmp_path / "platform.db")
    store = PlatformStore(db, secret="s")
    aid = store.create_account(store.create_user("maria", "senha-forte"), "bitget", "c", environment="demo", **_FAKE_KEYS)
    store._conn.close()
    with sqlite3.connect(db) as conn:
        conn.execute(f"ALTER TABLE accounts DROP COLUMN {field}")
    store = PlatformStore(db, secret="s")
    assert getattr(store, f"account_{field}")(aid) is False
    getattr(store, f"set_account_{field}")(aid, True)
    assert getattr(store, f"account_{field}")(aid) is True


def test_live_carries_the_switch_cards_of_the_worker(monkeypatch, tmp_path):
    """Conta com worker: os cartões leem `rotation` e `target_order` do martingale_view gravado no bot_state."""
    import json
    app, maria, aid, _, _, _ = _worker_account(monkeypatch, tmp_path)
    path = tmp_path / "rt" / "accounts" / str(aid) / "bot_state.prod.mainnet.json"
    rot = {"on": True, "coin": "ADAUSDT", "view": None, "log": []}
    target = {"on": True, "supported": True, "stats": {"fills": 2}, "live": [{"symbol": "ADAUSDT", "side": "LONG", "price": 1.01}]}
    path.write_text(json.dumps({**json.loads(path.read_text()), "martingale_view": {"rotation": rot, "target_order": target, "draining": ["ADAUSDT"]}}))
    monkeypatch.setattr(global_config, "STRATEGY", "martingale_hedge", raising=False)
    ladder = maria.get(f"/api/live?account={aid}").get_json()["ladder"]
    assert ladder["rotation"] == rot and ladder["target_order"] == target
