"""Relatórios e caches do painel por conta: um admin (bot do processo) e dois usuários com worker."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_dashboard import _dashboard_config, _FakeExchange, _login, _make_bot  # noqa: F401  (fixture autouse + helpers)
from trading_bot.core.config import config
from trading_bot.core.trade_store import TradeStore
from trading_bot.web import accounts, credits, data, fees, fills, pnl_report

WHO = {"admin": "MRKADM", "ana": "MRKANA", "bia": "MRKBIA"}   # marcador = moeda que só essa conta opera


class _Exchange(_FakeExchange):
    """O _FakeExchange com o marcador da conta como par em posições, fills e extrato."""

    def __init__(self, mark):
        super().__init__({})
        self.sym = mark + "USDT"

    def get_open_positions(self, force_refresh=False):
        return [{**p, "symbol": self.sym} for p in super().get_open_positions()]

    def get_fills(self, **kw):
        return [{**f, "symbol": self.sym} for f in super().get_fills(**kw)]

    def get_income_history(self, start_time=0, **kw):
        return [{**i, "symbol": self.sym} for i in super().get_income_history(start_time=start_time)]

    def get_commission_rates(self, symbol):
        return {"maker_rate": 0.0002, "taker_rate": 0.0006}

    def get_funding_rate(self, symbol):
        return {"rate_percent": 0.01}


def _store(path, sym):
    store, now = TradeStore(str(path)), datetime.now(timezone.utc)
    store.record_open({"timestamp": (now - timedelta(hours=30)).isoformat(), "symbol": sym, "side": "LONG", "qty": 1.0, "entry_price": 1.0,
                       "strategy_name": "martingale_hedge", "strategy_type": "martingale_hedge"})
    store.record_close(symbol=sym, side="LONG", entry_price=1.0, exit_price=2.0, exit_at=(now - timedelta(hours=26)).isoformat(),
                       pnl_gross=1.0, pnl_net=1.0, fees=0.0, close_reason="tp", strategy_name="martingale_hedge")
    return store


@pytest.fixture
def world(monkeypatch, tmp_path):
    from trading_bot.web.app import create_app
    for mod, name in ((data, "_binance_cache"), (data, "_income_cache"), (fees, "_memo"), (fills, "_cache"), (pnl_report, "_memo"),
                      (credits, "_last_settle"), (credits, "_last_level")):
        monkeypatch.setattr(mod, name, {})
    for key, value in {"PLATFORM_SECRET": "s", "EXCHANGE": "bitget", "STRATEGY": "martingale_hedge", "PNL_SINCE_UTC": "", "TRADING_PAIRS": [],
                       "MARTINGALE_PAIRS": [WHO["admin"] + "USDT"], "MARTINGALE_STOP_LOSS_USDT": 4321.0}.items():
        monkeypatch.setattr(config, key, value, raising=False)
    monkeypatch.setattr(accounts, "exchange_client", lambda ex, creds, env="demo", rd=None: _Exchange(creds["api_key"]))
    bot = _make_bot()
    bot.exchange, bot.trade_store = _Exchange(WHO["admin"]), _store(tmp_path / "adm.db", WHO["admin"] + "USDT")
    app, _ = create_app(bot)
    platform, clients, ids = app.config["PLATFORM"], {}, {"admin": 1}
    for who, mark in WHO.items():
        if who != "admin":
            ids[who] = platform.create_account(platform.create_user(who, "senha-forte"), "bitget", "conta", api_key=mark, api_secret="s", passphrase="p")
            d = tmp_path / "rt" / "accounts" / str(ids[who])
            d.mkdir(parents=True)
            (d / "bot_state.demo.json").write_text(json.dumps({"martingale_pairs": [mark + "USDT"]}), encoding="utf-8")
            _store(d / "trades.demo.db", mark + "USDT").close()
        clients[who] = app.test_client()
        _login(clients[who], user=who, pw="secret" if who == "admin" else "senha-forte")
    return SimpleNamespace(app=app, ids=ids, **clients)


def _marks(resp):
    return {who for who, mark in WHO.items() if mark in resp.get_data(as_text=True)}


@pytest.mark.parametrize("fmt", ["", "?format=csv"])
@pytest.mark.parametrize("first, second", [("admin", "ana"), ("ana", "admin"), ("ana", "bia"), ("bia", "ana")])
def test_fills_cache_is_per_account(world, first, second, fmt):
    for who in (first, second):
        r = getattr(world, who).get("/api/fills" + fmt)
        assert r.status_code == 200 and _marks(r) == {who}


def test_get_routes_follow_the_session_account(world):
    paths = [str(r) for r in world.app.url_map.iter_rules() if "GET" in r.methods and "<" not in str(r) and str(r) != "/login"]
    for who in ("admin", "bia"):
        for path in paths:
            getattr(world, who).get(path)
    seen = {path: _marks(world.ana.get(path)) for path in paths}
    assert {path: marks for path, marks in seen.items() if marks - {"ana"}} == {}
    # controle: as rotas de dados responderam mesmo com o conteúdo da conta
    assert {p for p, marks in seen.items() if marks} >= {"/api/snapshot", "/api/live", "/api/history", "/api/fills", "/api/pnl_report", "/api/fees"}


def test_worker_account_uses_its_own_pairs_and_stop(world):
    """Pares da aba Taxas = os do worker; sem pico gravado o stop da simulação é desconhecido."""
    assert [r["symbol"] for r in world.ana.get("/api/fees").get_json()["rows"]] == [WHO["ana"] + "USDT"]
    assert world.ana.get("/api/simulation?fx=5&capital=100").get_json()["risks"]["stop_usd"] == 0
    assert world.admin.get("/api/simulation?fx=5&capital=100").get_json()["risks"]["stop_usd"] == 4321.0
    ana = world.app.config["HANDLES"][world.ids["ana"]]
    ana.exchange.get_open_positions = lambda: []
    ana._positions_at = float("-inf")
    assert fees.active_symbols(ana) == [WHO["ana"] + "USDT"]   # sem posição aberta a aba não fica vazia


def test_exchange_caches_keep_the_client_alive():
    """Cache por id(exchange) guarda a referência do cliente."""
    import gc
    import weakref
    from trading_bot.services import martingale_pair_score as ps
    ex = _Exchange("X")
    ex.get_all_tickers_24h = lambda: {}
    ref = weakref.ref(ex)
    fees.build_fees(SimpleNamespace(exchange=ex), ["ADAUSDT"])
    ps.strategy_universe(ex)
    key = id(ex)
    del ex
    gc.collect()
    assert ref() is not None and fees._memo.pop((key, "ADAUSDT"))[2] is ref() and ps._universe_cache.pop(key)[2] is ref()
