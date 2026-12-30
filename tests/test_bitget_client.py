"""BitgetConnection com HTTP mockado (session.request): assinatura, símbolo demo, passo de qty,
posições em hedge, ordens LONG/SHORT abrir e fechar, symbol_info, candles, bills e fills."""

import base64
import datetime
import hashlib
import hmac
import json
import time
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest

from trading_bot.core.config import config
from trading_bot.infra import bitget_client as bg
from trading_bot.infra.bitget_client import BitgetConnection, floor_qty

ADA = {"symbol": "ADAUSDT", "minTradeNum": "1", "sizeMultiplier": "1", "volumePlace": "0", "pricePlace": "4",
       "priceEndStep": "1", "minTradeUSDT": "5", "makerFeeRate": "0.0002", "takerFeeRate": "0.0006", "maxLever": "75",
       "symbolStatus": "normal", "symbolType": "perpetual"}
BNB = {"symbol": "BNBUSDT", "minTradeNum": "0.01", "sizeMultiplier": "0.01", "volumePlace": "2", "pricePlace": "2",
       "priceEndStep": "1", "minTradeUSDT": "5", "makerFeeRate": "0.0002", "takerFeeRate": "0.0006", "maxLever": "75",
       "symbolStatus": "normal", "symbolType": "perpetual"}
DELIVERY = {**ADA, "symbol": "BTCUSDT1231", "symbolType": "delivery"}
ACCOUNTS = [{"marginCoin": "USDT", "accountEquity": "299", "unrealizedPL": "-1.5", "available": "250.25",
             "crossedMargin": "50", "locked": "0"}]


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeHttp:
    """Roteia (MÉTODO, path) → payload ou função(query, body) → payload. Guarda as chamadas."""

    def __init__(self):
        self.routes = {
            ("GET", "/api/v2/mix/account/accounts"): {"code": "00000", "data": ACCOUNTS},
            ("GET", "/api/v2/mix/market/contracts"): {"code": "00000", "data": [ADA, BNB, DELIVERY]},
            ("GET", "/api/v2/mix/market/ticker"): {"code": "00000", "data": [{"lastPr": "0.5", "ts": "1700000000000"}]},
        }
        self.calls = []

    def __call__(self, method, url, data=None, headers=None, timeout=None):
        u = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(u.query).items()}
        body = json.loads(data) if data else None
        self.calls.append({"method": method, "path": u.path, "query": query, "body": body, "headers": headers})
        route = self.routes.get((method, u.path))
        if route is None:
            return _Resp({"code": "40404", "msg": f"sem rota {method} {u.path}", "data": None})
        return _Resp(route(query, body) if callable(route) else route)


def _make(monkeypatch, demo=False, runtime_dir=None):
    if runtime_dir is not None:   # missing_symbols.json nasce em config.RUNTIME_DIR; nunca no runtime/ real
        monkeypatch.setattr(config, "RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setattr(config, "BITGET_API_KEY", "key", raising=False)
    monkeypatch.setattr(config, "BITGET_API_SECRET", "secret", raising=False)
    monkeypatch.setattr(config, "BITGET_PASSPHRASE", "pass", raising=False)
    monkeypatch.setattr(config, "BITGET_DEMO", demo, raising=False)
    monkeypatch.setattr(config, "SIMULATED_BALANCE_USD", 0.0)
    http = FakeHttp()
    monkeypatch.setattr(bg.requests.Session, "request", lambda self, *a, **k: http(*a, **k))
    c = BitgetConnection()
    c.http = http
    return c


@pytest.fixture
def conn(monkeypatch, tmp_path):
    return _make(monkeypatch, runtime_dir=tmp_path)


# ---- assinatura / headers ----
def test_private_request_is_signed_per_bitget_v2(conn):
    conn._request("GET", "/api/v2/mix/account/accounts", {"productType": "USDT-FUTURES"})
    h = conn.http.calls[-1]["headers"]
    assert h["ACCESS-KEY"] == "key" and h["ACCESS-PASSPHRASE"] == "pass" and h["locale"] == "en-US"
    assert "paptrading" not in h
    ts = h["ACCESS-TIMESTAMP"]
    assert ts.isdigit() and len(ts) == 13
    expected = base64.b64encode(hmac.new(b"secret", f"{ts}GET/api/v2/mix/account/accounts?productType=USDT-FUTURES".encode(),
                                         hashlib.sha256).digest()).decode()
    assert h["ACCESS-SIGN"] == expected


def test_post_signs_compact_json_body(conn):
    conn.http.routes[("POST", "/api/v2/mix/account/set-margin-mode")] = {"code": "00000", "data": {}}
    conn.http.routes[("POST", "/api/v2/mix/account/set-leverage")] = {"code": "00000", "data": {}}
    assert conn.set_leverage("ADAUSDT", 20) is True
    call = conn.http.calls[-1]
    assert call["body"] == {"symbol": "ADAUSDT", "productType": "USDT-FUTURES", "marginCoin": "USDT", "leverage": "20"}
    assert "holdSide" not in call["body"]  # cross: holdSide não se aplica
    assert conn.http.calls[-2]["body"]["marginMode"] == "crossed"
    ts = call["headers"]["ACCESS-TIMESTAMP"]
    raw = json.dumps(call["body"], separators=(",", ":"))
    expected = base64.b64encode(hmac.new(b"secret", f"{ts}POST/api/v2/mix/account/set-leverage{raw}".encode(),
                                         hashlib.sha256).digest()).decode()
    assert call["headers"]["ACCESS-SIGN"] == expected


def test_public_request_has_no_auth_headers_and_api_error_raises(conn):
    conn.get_symbol_ticker("ADAUSDT")
    assert "ACCESS-SIGN" not in conn.http.calls[-1]["headers"]
    with pytest.raises(bg.BitgetApiError) as exc:
        conn._request("GET", "/api/v2/nao/existe")
    assert exc.value.code == "40404"


# ---- demo ----
def test_demo_sends_paptrading_only_on_private_calls_and_keeps_prod_symbols(monkeypatch):
    c = _make(monkeypatch, demo=True)
    assert c.http.calls[-1]["headers"]["paptrading"] == "1"
    assert c.http.calls[-1]["query"]["productType"] == "USDT-FUTURES"
    assert c.to_bitget("ADAUSDT") == "ADAUSDT" and c.from_bitget("ADAUSDT") == "ADAUSDT"
    c.get_symbol_ticker("BTCUSDT")
    assert "paptrading" not in c.http.calls[-1]["headers"]  # público com o header → vazio/40034 ao vivo
    assert c.http.calls[-1]["query"] == {"symbol": "BTCUSDT", "productType": "USDT-FUTURES"}


# ---- conversões ----
def test_floor_qty_on_size_multiplier_and_min():
    assert floor_qty(34.7, ADA) == Decimal("34")
    assert floor_qty(0.9, ADA) == 0                      # abaixo do minTradeNum
    assert floor_qty(0.03, BNB) == Decimal("0.03")       # 0.03/0.01 = 2.9999… em binário não pode cair
    assert floor_qty(0.0199, BNB) == Decimal("0.01")
    assert floor_qty(0.005, BNB) == 0


# ---- symbol info / exchange info ----
def test_symbol_info_exposes_bitget_steps_as_binance_fields(conn):
    info = conn.get_symbol_info("ADAUSDT")
    assert info["minQty"] == 1.0 and info["minNotional"] == 5.0 and info["stepSize"] == 1.0
    assert info["quantityPrecision"] == 0 and info["pricePrecision"] == 4 and info["tickSize"] == pytest.approx(0.0001)
    assert info["maxLeverage"] == 75
    bnb = conn.get_symbol_info("BNBUSDT")
    assert bnb["quantityPrecision"] == 2 and bnb["tickSize"] == pytest.approx(0.01)
    assert conn.get_symbol_info("NAOEXISTEUSDT") == {}
    # contratos vêm do cache: só 1 GET de contracts para as 3 consultas
    assert sum(c["path"] == "/api/v2/mix/market/contracts" for c in conn.http.calls) == 1


def test_exchange_info_lists_only_perpetuals(conn):
    syms = {s["symbol"]: s for s in conn.get_exchange_info()["symbols"]}
    assert set(syms) == {"ADAUSDT", "BNBUSDT"}
    assert syms["ADAUSDT"]["status"] == "TRADING" and syms["ADAUSDT"]["contractType"] == "PERPETUAL"
    assert syms["ADAUSDT"]["baseAsset"] == "ADA"


def test_all_tickers_24h_is_one_public_call_in_binance_shape(conn):
    conn.http.routes[("GET", "/api/v2/mix/market/tickers")] = {"code": "00000", "data": [
        {"symbol": "ADAUSDT", "usdtVolume": "12345678.9", "quoteVolume": "1"}, {"symbol": "BNBUSDT", "quoteVolume": "7"}]}
    assert conn.get_all_tickers_24h() == {"ADAUSDT": {"quoteVolume": 12345678.9}, "BNBUSDT": {"quoteVolume": 7.0}}
    call = conn.http.calls[-1]
    assert call["query"] == {"productType": "USDT-FUTURES"} and "ACCESS-SIGN" not in call["headers"]
    del conn.http.routes[("GET", "/api/v2/mix/market/tickers")]
    assert conn.get_all_tickers_24h() == {}                               # erro: vazio, quem chama usa a planilha


def test_rwa_symbols_come_from_the_contracts_cache(conn):
    assert conn.rwa_symbols() == set()
    conn._contracts["TSLAUSDT"] = {**ADA, "symbol": "TSLAUSDT", "isRwa": "YES"}
    assert conn.rwa_symbols() == {"TSLAUSDT"} and sum(c["path"] == "/api/v2/mix/market/contracts" for c in conn.http.calls) == 1


def _contract_calls(c):
    return sum(x["path"].endswith("/contracts") for x in c.http.calls)


@pytest.mark.parametrize("broken", [{"code": "429", "msg": "Too many requests"}, {"code": "00000", "data": []}])
def test_failed_contract_renewal_keeps_the_old_list_and_waits(conn, monkeypatch, broken):
    now = [1e6]
    monkeypatch.setattr(bg.time, "monotonic", lambda: now[0])
    assert conn.available_symbols() == {"ADAUSDT", "BNBUSDT"} and conn.contracts_ready(renew=False)
    good, n = conn.http.routes[("GET", "/api/v2/mix/market/contracts")], _contract_calls(conn)
    conn.http.routes[("GET", "/api/v2/mix/market/contracts")] = broken
    now[0] += bg.CONTRACTS_TTL_S + 1
    assert not conn.contracts_ready(renew=False) and _contract_calls(conn) == n            # só diz que venceu, não consulta
    for _ in range(30):
        assert conn.get_symbol_info("ADAUSDT")["minQty"] == 1.0 and conn.get_symbol_info("NAOEXISTEUSDT") == {}
    assert _contract_calls(conn) == n + 1 and conn.contracts_ready(renew=True)
    now[0] += bg.CONTRACTS_RETRY_S + 1
    conn.http.routes[("GET", "/api/v2/mix/market/contracts")] = good
    assert conn.available_symbols() == {"ADAUSDT", "BNBUSDT"} and _contract_calls(conn) == n + 2


def test_no_contract_list_at_all_is_one_query_except_for_orders(conn):
    """Primeira carga falhando: uma consulta, não uma por moeda. A ordem tenta na hora e nunca sai sem a especificação."""
    good = conn.http.routes[("GET", "/api/v2/mix/market/contracts")]
    conn.http.routes[("GET", "/api/v2/mix/market/contracts")] = {"code": "429", "msg": "Too many requests"}
    assert [conn.get_symbol_info(s) for s in ("ADAUSDT", "BNBUSDT", "TRXUSDT")] == [{}, {}, {}]
    assert conn.contracts_ready(renew=True) is False and _contract_calls(conn) == 1
    assert conn.place_market_order("ADAUSDT", "BUY", "LONG", 30) is None
    assert "indisponível" in str(conn.last_order_error) and _contract_calls(conn) == 2
    assert not any(x["path"].endswith("/place-order") for x in conn.http.calls)
    conn.http.routes[("GET", "/api/v2/mix/market/contracts")] = good
    conn.place_market_order("ADAUSDT", "BUY", "LONG", 30)
    assert any(x["path"].endswith("/place-order") for x in conn.http.calls) and conn.get_symbol_info("BNBUSDT")


def test_demo_available_symbols_is_the_signed_demo_contract_list(monkeypatch, tmp_path):
    """Demo: a rota de contratos assinada (paptrading) lista só os contratos do simulador; specs seguem do mainnet."""
    c = _make(monkeypatch, demo=True, runtime_dir=tmp_path)
    mainnet = {"code": "00000", "data": [ADA, BNB, DELIVERY]}
    c.http.routes[("GET", "/api/v2/mix/market/contracts")] = (
        lambda q, b: {"code": "00000", "data": [ADA]} if "ACCESS-SIGN" in c.http.calls[-1]["headers"] else mainnet)
    assert c.available_symbols() == {"ADAUSDT"} and c.get_symbol_info("BNBUSDT")["minQty"] == 0.01
    signed = [x for x in c.http.calls if x["path"].endswith("/contracts") and "ACCESS-SIGN" in x["headers"]]
    assert len(signed) == 1 and signed[0]["headers"]["paptrading"] == "1"
    c.available_symbols()
    assert sum(x["path"].endswith("/contracts") for x in c.http.calls) == 2   # as duas listas em cache


def test_demo_contract_list_failure_falls_back_to_mainnet_and_backs_off(monkeypatch, tmp_path):
    c = _make(monkeypatch, demo=True, runtime_dir=tmp_path)
    mainnet = {"code": "00000", "data": [ADA, BNB]}
    c.http.routes[("GET", "/api/v2/mix/market/contracts")] = (
        lambda q, b: {"code": "40009", "msg": "sign error"} if "ACCESS-SIGN" in c.http.calls[-1]["headers"] else mainnet)
    assert c.available_symbols() == {"ADAUSDT", "BNBUSDT"}                 # como antes: lista do mainnet
    c.available_symbols()
    assert sum("ACCESS-SIGN" in x["headers"] for x in c.http.calls if x["path"].endswith("/contracts")) == 1   # não martela


def test_mainnet_available_symbols_never_asks_the_demo_list(conn):
    assert conn.available_symbols() == {"ADAUSDT", "BNBUSDT"}
    assert not any("ACCESS-SIGN" in x["headers"] for x in conn.http.calls if x["path"].endswith("/contracts"))


# ---- conta / posições ----
def test_account_balance_and_info(conn):
    assert conn.get_account_balance() == 300.5 and conn.get_available_balance() == 250.25
    assert conn.get_account_info() == {"wallet_balance": 300.5, "available_balance": 250.25, "unrealized_pnl": -1.5,
                                       "margin_balance": 299.0, "total_initial_margin": 50.0}


def test_account_balance_flags_read_failure_apart_from_real_zero_balance(conn):
    """0.0 por falha de API e 0.0 de saldo real: só a falha deixa account_read_error (o martingale loga o motivo)."""
    conn.http.routes[("GET", "/api/v2/mix/account/accounts")] = {"code": "00000", "data": [{**ACCOUNTS[0], "accountEquity": "0",
                                                                                           "unrealizedPL": "0"}]}
    assert conn.get_account_balance() == 0.0 and conn.account_read_error is None
    conn.http.routes[("GET", "/api/v2/mix/account/accounts")] = {"code": "429", "msg": "Too Many Requests"}
    assert conn.get_account_balance() == 0.0 and "429" in conn.account_read_error
    conn.http.routes[("GET", "/api/v2/mix/account/accounts")] = {"code": "00000", "data": ACCOUNTS}
    assert conn.get_account_balance() == 300.5 and conn.account_read_error is None


def test_account_info_carries_maintenance_margin_only_when_bitget_reports_risk_rate(conn):
    """crossedRiskRate = margem de manutenção ÷ equity da conta em margem cruzada: vira `maintenance_margin` (base da
    "distância até a liquidação" do painel). Sem o campo na resposta, a chave não existe (nada inventado)."""
    assert "maintenance_margin" not in conn.get_account_info()
    conn.http.routes[("GET", "/api/v2/mix/account/accounts")] = {"code": "00000", "data": [{**ACCOUNTS[0], "crossedRiskRate": "0.04"}]}
    info = conn.get_account_info()
    assert info["maintenance_margin"] == pytest.approx(299.0 * 0.04) and info["margin_balance"] == 299.0
    conn.http.routes[("GET", "/api/v2/mix/account/accounts")] = {"code": "00000", "data": [{**ACCOUNTS[0], "crossedRiskRate": ""}]}
    assert "maintenance_margin" not in conn.get_account_info()


def test_open_positions_in_hedge_mode(conn):
    conn.http.routes[("GET", "/api/v2/mix/position/all-position")] = {"code": "00000", "data": [
        {"symbol": "ADAUSDT", "holdSide": "long", "total": "30", "openPriceAvg": "0.49", "markPrice": "0.5",
         "unrealizedPL": "0.3", "leverage": "20", "liquidationPrice": "0.4671", "marginSize": "0.735"},
        {"symbol": "ADAUSDT", "holdSide": "short", "total": "10", "openPriceAvg": "0.51", "markPrice": "0.5",
         "unrealizedPL": "0.1", "leverage": "20"},
        {"symbol": "BNBUSDT", "holdSide": "long", "total": "0", "openPriceAvg": "", "markPrice": "", "unrealizedPL": "",
         "leverage": "20"},
    ]}
    pos = conn.get_open_positions(force_refresh=True)
    assert [(p["symbol"], p["side"], p["quantity"]) for p in pos] == [("ADAUSDT", "LONG", 30.0), ("ADAUSDT", "SHORT", 10.0)]
    assert pos[0]["entry_price"] == 0.49 and pos[0]["unrealized_pnl"] == 0.3 and pos[0]["leverage"] == 20
    assert pos[0]["liquidation_price"] == 0.4671 and pos[0]["margin"] == 0.735
    assert pos[1]["liquidation_price"] is None and pos[1]["margin"] is None   # campo ausente/vazio → None
    assert conn.http.calls[-1]["query"] == {"productType": "USDT-FUTURES", "marginCoin": "USDT"}


def test_open_positions_propagates_api_error(conn):
    with pytest.raises(bg.BitgetApiError):
        conn.get_open_positions()


def test_private_40034_marks_symbol_missing_but_public_does_not(conn):
    # demo não tem todos os contratos da lista pública (mainnet): margin-mode/ordem respondem 40034
    conn.http.routes[("POST", "/api/v2/mix/account/set-margin-mode")] = {"code": "40034", "msg": "Parameter AAVEUSDT does not exist", "data": None}
    conn.set_leverage("AAVEUSDT", 20)
    assert conn.missing_symbols == {"AAVEUSDT"}
    conn.http.routes[("GET", "/api/v2/mix/market/candles")] = {"code": "40034", "msg": "Parameter 1000PEPEUSDT does not exist", "data": None}
    conn.get_klines_raw("1000PEPEUSDT", "1d", limit=5)
    assert conn.missing_symbols == {"AAVEUSDT"}


def test_private_40940_low_liquidity_marks_symbol_missing(conn):
    # demo da Bitget: par em "low-liquidity period, max leverage 3x" recusa toda chamada na alavancagem do bot
    conn.http.routes[("POST", "/api/v2/mix/account/set-margin-mode")] = {"code": "40940", "msg": "The current trading pair is in a low-liquidity period. The maximum available leverage is 3x.", "data": None}
    conn.set_leverage("DOTUSDT", 20)
    assert conn.missing_symbols == {"DOTUSDT"}


def test_missing_symbols_persist_per_environment_and_reload_on_boot(conn, monkeypatch, tmp_path):
    conn.http.routes[("POST", "/api/v2/mix/account/set-margin-mode")] = {"code": "40034", "msg": "Parameter AAVEUSDT does not exist", "data": None}
    conn.set_leverage("AAVEUSDT", 20)
    conn.set_leverage("AAVEUSDT", 20)   # repetição não reescreve
    path = tmp_path / bg.MISSING_FILE
    assert json.loads(path.read_text()) == {"prod": ["AAVEUSDT"]} and not (tmp_path / (bg.MISSING_FILE + ".tmp")).exists()
    assert _make(monkeypatch, runtime_dir=tmp_path).missing_symbols == {"AAVEUSDT"}        # restart no mesmo ambiente
    assert _make(monkeypatch, demo=True, runtime_dir=tmp_path).missing_symbols == set()    # outro ambiente não herda
    path.write_text("{lixo")
    assert _make(monkeypatch, runtime_dir=tmp_path).missing_symbols == set()               # arquivo inválido = vazio, sem levantar


def test_readonly_client_reads_worker_runtime_dir_but_never_main_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "RUNTIME_DIR", str(tmp_path / "main"))
    worker = tmp_path / "accounts" / "2"
    worker.mkdir(parents=True)
    (worker / bg.MISSING_FILE).write_text(json.dumps({"demo": ["ARBUSDT", "OPUSDT"], "prod": ["XUSDT"]}))
    (tmp_path / "main").mkdir()
    (tmp_path / "main" / bg.MISSING_FILE).write_text(json.dumps({"demo": ["AAVEUSDT"]}))
    creds = {"api_key": "k", "api_secret": "s", "passphrase": "p"}
    assert BitgetConnection(credentials=creds, demo=True, runtime_dir=str(worker)).missing_symbols == {"ARBUSDT", "OPUSDT"}
    assert BitgetConnection(credentials=creds, demo=True).missing_symbols == set()   # só-leitura sem worker: nada do processo principal


def test_set_hedge_mode_posts_hedge_mode(conn):
    conn.http.routes[("POST", "/api/v2/mix/account/set-position-mode")] = {"code": "00000", "data": {"posMode": "hedge_mode"}}
    assert conn.set_hedge_mode() is True
    assert conn.http.calls[-1]["body"] == {"productType": "USDT-FUTURES", "posMode": "hedge_mode"}
    conn.http.routes[("POST", "/api/v2/mix/account/set-position-mode")] = {"code": "40xxx", "msg": "position exists"}
    assert conn.set_hedge_mode() is False


def test_set_hedge_mode_records_only_the_permission_error(conn, monkeypatch):
    monkeypatch.setattr(bg, "setup_permission_error", None)
    conn.http.routes[("POST", "/api/v2/mix/account/set-position-mode")] = {"code": "40xxx", "msg": "position exists"}
    assert conn.set_hedge_mode() is False and bg.setup_permission_error is None
    conn.http.routes[("POST", "/api/v2/mix/account/set-position-mode")] = {
        "code": "40014", "msg": "Incorrect permissions, need future pos write permissions"}
    assert conn.set_hedge_mode() is False and "code=40014" in bg.setup_permission_error


# ---- checagem da chave (web/accounts.probe) com o cliente de verdade e HTTP fake ----
@pytest.mark.parametrize("authorities, ok", [
    (["coor", "cpor"], False),                    # só leitura em futuros: o caso da conta 3 em 22/12/26
    (["coow", "cpor"], False),                    # ordens sim, posições não: set-position-mode daria 40014
    (["coow", "cpow", "stow"], True),
    (None, True),                                 # rota de permissões falhou: não barra (fail-open)
])
def test_probe_requires_futures_write_authorities(conn, authorities, ok):
    from trading_bot.web import accounts
    conn.http.routes[("GET", "/api/v2/mix/position/all-position")] = {"code": "00000", "data": []}
    if authorities is not None:
        conn.http.routes[("GET", "/api/v2/spot/account/info")] = {"code": "00000", "data": {"authorities": authorities}}
    r = accounts.probe("bitget", {"api_key": "k", "api_secret": "s", "passphrase": "p"}, "prod")
    assert r["ok"] is ok
    if not ok:
        assert r["error"] == bg.KEY_PERMISSION_MSG
    assert not [c for c in conn.http.calls if c["method"] == "POST"]   # checagem nunca manda ordem nem muda conta


# ---- ordens ----
def _order_routes(conn, price_avg="0.5", base_vol="34", profit="0", ok=True):
    conn.http.routes[("POST", "/api/v2/mix/order/place-order")] = (
        {"code": "00000", "data": {"orderId": "123", "clientOid": ""}} if ok
        else {"code": "40762", "msg": "The order size is greater than the max open size", "data": None})
    conn.http.routes[("GET", "/api/v2/mix/order/detail")] = {"code": "00000", "data": {
        "orderId": "123", "priceAvg": price_avg, "baseVolume": base_vol, "state": "filled", "totalProfits": profit,
        "fee": "-0.01"}}


def _last_post(conn):
    return [c for c in conn.http.calls if c["path"] == "/api/v2/mix/order/place-order" and c["method"] == "POST"][-1]


def test_open_long_sends_buy_open_in_coins(conn):
    _order_routes(conn)
    order = conn.place_market_order(symbol="ADAUSDT", side="BUY", position_side="LONG", quantity=34.7)
    assert _last_post(conn)["body"] == {"symbol": "ADAUSDT", "productType": "USDT-FUTURES", "marginMode": "crossed",
                                        "marginCoin": "USDT", "size": "34", "side": "buy", "tradeSide": "open",
                                        "orderType": "market"}
    assert order["orderId"] == "123" and order["avgPrice"] == "0.5" and order["executedQty"] == "34.0"
    assert order["positionSide"] == "LONG" and order["side"] == "BUY"
    assert conn.pop_realized_close("ADAUSDT", "LONG") is None   # abertura não gera P&L realizado


def test_close_long_is_side_buy_trade_side_close(conn):
    _order_routes(conn, price_avg="0.52", base_vol="30", profit="0.9")
    conn.http.routes[("GET", "/api/v2/mix/position/all-position")] = {"code": "00000", "data": [
        {"symbol": "ADAUSDT", "holdSide": "long", "total": "30", "openPriceAvg": "0.49", "markPrice": "0.52",
         "unrealizedPL": "0.9", "leverage": "20"}]}
    order = conn.close_position("ADAUSDT", "LONG")
    body = _last_post(conn)["body"]
    assert body["side"] == "buy" and body["tradeSide"] == "close" and body["size"] == "30"
    assert order["avgPrice"] == "0.52"
    realized = conn.pop_realized_close("ADAUSDT", "LONG", since_ms=int(time.time() * 1000) - 5000)
    assert realized == {"gross": 0.9, "exit_price": 0.52, "qty": 30.0}
    assert conn.pop_realized_close("ADAUSDT", "LONG") is None    # consumido uma vez


@pytest.mark.parametrize("refused", [False, True])
def test_close_sends_the_whole_position_when_the_contract_list_is_older_than_the_step(conn, refused):
    """Passo 1 na lista, posição de 10,5: arredondar deixaria 0,5 aberto. Recusado, vai no passo da lista, como antes."""
    _order_routes(conn, base_vol="10.5")
    ok = conn.http.routes[("POST", "/api/v2/mix/order/place-order")]
    conn.http.routes[("POST", "/api/v2/mix/order/place-order")] = (
        lambda q, b: {"code": "40808", "msg": "size"} if refused and b["size"] == "10.5" else ok)
    conn.http.routes[("GET", "/api/v2/mix/position/all-position")] = {"code": "00000", "data": [
        {"symbol": "ADAUSDT", "holdSide": "long", "total": "10.5", "openPriceAvg": "0.49", "markPrice": "0.52"}]}
    assert conn.close_position("ADAUSDT", "LONG")
    sizes = [x["body"]["size"] for x in conn.http.calls if x["path"].endswith("/place-order")]
    assert sizes == (["10.5", "10"] if refused else ["10.5"])
    conn.place_market_order("ADAUSDT", "SELL", "LONG", 10.5)   # fechamento parcial calculado pelo robô: segue no passo
    assert _last_post(conn)["body"]["size"] == "10"


def test_open_short_and_close_short_use_sell(conn):
    _order_routes(conn, base_vol="10")
    conn.place_market_order(symbol="ADAUSDT", side="SELL", position_side="SHORT", quantity=10)
    assert _last_post(conn)["body"]["side"] == "sell" and _last_post(conn)["body"]["tradeSide"] == "open"
    _order_routes(conn, price_avg="0.48", base_vol="10", profit="0.2")
    conn.http.routes[("GET", "/api/v2/mix/position/all-position")] = {"code": "00000", "data": [
        {"symbol": "ADAUSDT", "holdSide": "short", "total": "10", "openPriceAvg": "0.5", "markPrice": "0.48",
         "unrealizedPL": "0.2", "leverage": "20"}]}
    order = conn.close_position("ADAUSDT", "SHORT")
    assert _last_post(conn)["body"]["side"] == "sell" and _last_post(conn)["body"]["tradeSide"] == "close"
    assert order["avgPrice"] == "0.48"
    assert conn.pop_realized_close("ADAUSDT", "SHORT") == {"gross": 0.2, "exit_price": 0.48, "qty": 10.0}


def test_close_long_not_found_returns_none(conn):
    conn.http.routes[("GET", "/api/v2/mix/position/all-position")] = {"code": "00000", "data": []}
    assert conn.close_position("ADAUSDT", "LONG") is None


def test_rejected_order_returns_none(conn):
    _order_routes(conn, ok=False)
    assert conn.place_market_order(symbol="ADAUSDT", side="BUY", position_side="LONG", quantity=34) is None


def test_margin_rejection_is_told_apart_and_never_marks_the_symbol(conn):
    from trading_bot.core.martingale import is_margin_error
    order = dict(symbol="ADAUSDT", side="BUY", position_side="LONG", quantity=34)
    _order_routes(conn, ok=False)                              # 40762
    assert conn.place_market_order(**order) is None
    assert is_margin_error(conn.last_order_error) and conn.missing_symbols == set()
    _order_routes(conn)
    assert conn.place_market_order(**order) and conn.last_order_error is None


def test_unmark_missing_persists(monkeypatch, tmp_path):
    c = _make(monkeypatch, runtime_dir=tmp_path)
    c._mark_missing("AAVEUSDT")
    c._mark_missing("ARBUSDT")
    c.unmark_missing("AAVEUSDT")
    assert _make(monkeypatch, runtime_dir=tmp_path).missing_symbols == {"ARBUSDT"}


def test_qty_below_min_is_bumped_to_min_not_dropped(conn):
    _order_routes(conn, base_vol="0.01")
    conn.place_market_order(symbol="BNBUSDT", side="BUY", position_side="LONG", quantity=0.006)  # preço subiu após o start
    assert _last_post(conn)["body"]["size"] == "0.01"


def test_demo_order_uses_prod_symbol_and_usdt_margin(monkeypatch):
    c = _make(monkeypatch, demo=True)
    c.http.routes[("GET", "/api/v2/mix/market/contracts")] = {"code": "00000", "data": [
        {**ADA, "symbol": "BTCUSDT", "minTradeNum": "0.0001", "sizeMultiplier": "0.0001", "volumePlace": "4"}]}
    _order_routes(c, price_avg="100000", base_vol="0.0001")
    order = c.place_market_order(symbol="BTCUSDT", side="BUY", position_side="LONG", quantity=0.0001)
    body = _last_post(c)["body"]
    assert body["symbol"] == "BTCUSDT" and body["productType"] == "USDT-FUTURES" and body["marginCoin"] == "USDT"
    assert _last_post(c)["headers"]["paptrading"] == "1"
    assert order["symbol"] == "BTCUSDT"
    assert c.get_account_balance() == 300.5


def test_cancel_open_orders_batches_pending(conn):
    conn.http.routes[("GET", "/api/v2/mix/order/orders-pending")] = {"code": "00000", "data": {
        "entrustedList": [{"orderId": "1"}, {"orderId": "2"}], "endId": "2"}}
    conn.http.routes[("POST", "/api/v2/mix/order/batch-cancel-orders")] = {"code": "00000", "data": {"successList": []}}
    assert conn.cancel_open_orders("ADAUSDT") is True
    assert conn.http.calls[-1]["body"] == {"symbol": "ADAUSDT", "productType": "USDT-FUTURES", "marginCoin": "USDT",
                                           "orderIdList": [{"orderId": "1"}, {"orderId": "2"}]}


# ---- klines ----
def test_klines_raw_is_ascending_binance_like(conn):
    # Bitget: ascendente, [ts, o, h, l, c, baseVol, quoteVol]
    conn.http.routes[("GET", "/api/v2/mix/market/candles")] = {"code": "00000", "data": [
        ["1700003600000", "0.48", "0.50", "0.47", "0.50", "200000", "97000"],
        ["1700006400000", "0.50", "0.52", "0.49", "0.51", "100000", "50500"],
    ]}
    rows = conn.get_klines_raw("ADAUSDT", "1h", limit=2)
    assert conn.http.calls[-1]["query"] == {"symbol": "ADAUSDT", "productType": "USDT-FUTURES", "granularity": "1H", "limit": "2"}
    assert [r[0] for r in rows] == [1700003600000, 1700006400000]
    assert rows[0][1:6] == ["0.48", "0.50", "0.47", "0.50", "200000"]
    assert rows[0][6] == 1700003600000 + 3_600_000 - 1 and rows[0][7] == "97000"
    assert len(rows[0]) == 12


def test_klines_daily_maps_to_utc_and_caps_limit(conn):
    conn.http.routes[("GET", "/api/v2/mix/market/candles")] = {"code": "00000", "data": []}
    conn.get_klines_raw("ADAUSDT", "1d", limit=5000)
    assert conn.http.calls[-1]["query"]["granularity"] == "1Dutc" and conn.http.calls[-1]["query"]["limit"] == "1000"


def test_klines_raw_unknown_symbol_40034_returns_empty_without_error_log(conn, caplog):
    # símbolo no formato Binance (1000PEPEUSDT) não existe na Bitget: [] silencioso no scan de universo
    conn.http.routes[("GET", "/api/v2/mix/market/candles")] = {"code": "40034", "msg": "Parameter 1000PEPEUSDT does not exist", "data": None}
    with caplog.at_level("ERROR"):
        assert conn.get_klines_raw("1000PEPEUSDT", "1d", limit=5) == []
    assert not caplog.records


def test_get_klines_drops_open_candle(conn, monkeypatch):
    now_ms = 1700008000000   # 1700003600000 fecha em 1700007199999 (fechada); 1700006400000 ainda aberta
    monkeypatch.setattr(bg.time, "time", lambda: now_ms / 1000)
    conn.http.routes[("GET", "/api/v2/mix/market/candles")] = {"code": "00000", "data": [
        ["1700003600000", "0.48", "0.50", "0.47", "0.50", "200000", "97000"],
        ["1700006400000", "0.50", "0.52", "0.49", "0.51", "100000", "50500"],
    ]}
    assert conn.get_klines("ADAUSDT", "1h", limit=1) == [
        {"timestamp": 1700003600000, "open": 0.48, "high": 0.5, "low": 0.47, "close": 0.5, "volume": 200000.0}]


# ---- bills → income ----
BILLS = [
    {"billId": "3", "symbol": "ADAUSDT", "amount": "0.35", "fee": "-0.01", "businessType": "close_long", "coin": "USDT", "cTime": "1700000300000"},
    {"billId": "2", "symbol": "ADAUSDT", "amount": "-0.02", "fee": "0", "businessType": "contract_settle_fee", "coin": "USDT", "cTime": "1700000200000"},
    {"billId": "1", "symbol": "ADAUSDT", "amount": "0", "fee": "-0.01", "businessType": "open_long", "coin": "USDT", "cTime": "1700000100000"},
    {"billId": "0", "symbol": "", "amount": "100", "fee": "0", "businessType": "trans_from_exchange", "coin": "USDT", "cTime": "1700000000000"},
]


def test_income_history_maps_bills_ascending(conn, monkeypatch):
    monkeypatch.setattr(bg.time, "time", lambda: 1700000400.0)
    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = {"code": "00000", "data": {"bills": BILLS, "endId": "0"}}
    rows = conn.get_income_history(limit=100)
    assert [(r["incomeType"], r["income"], r["time"]) for r in rows] == [
        ("TRANSFER", "100", 1700000000000),   # depósito na conta de futuros: não é lucro, mas o P&L diário precisa descontar
        ("COMMISSION", "-0.01", 1700000100000), ("FUNDING_FEE", "-0.02", 1700000200000),
        ("REALIZED_PNL", "0.35", 1700000300000), ("COMMISSION", "-0.01", 1700000300000)]
    assert rows[1]["symbol"] == "ADAUSDT"
    pnl = conn.get_income_history(income_type="REALIZED_PNL", symbol="ADAUSDT", start_time=1700000000000)
    assert [r["income"] for r in pnl] == ["0.35"]
    q = conn.http.calls[-1]["query"]
    assert q["startTime"] == "1700000000000" and q["endTime"] == "1700000400000" and q["limit"] == "100"


@pytest.mark.parametrize("kind, amount, fee, want", [
    ("burst_long_loss_query", "-80.5", "-0.4", [("REALIZED_PNL", "-80.5"), ("COMMISSION", "-0.4")]),   # liquidação é perda
    ("burst_short_loss_query", "-12", "0", [("REALIZED_PNL", "-12")]),
    ("force_close_long", "-9", "-0.1", [("REALIZED_PNL", "-9"), ("COMMISSION", "-0.1")]),
    ("adl_close_short", "3", "0", [("REALIZED_PNL", "3")]),
    ("sell", "1.5", "-0.02", [("REALIZED_PNL", "1.5"), ("COMMISSION", "-0.02")]),                      # modo one-way
    ("buy", "0", "-0.02", [("COMMISSION", "-0.02")]),
    ("force_sell", "-7", "0", [("REALIZED_PNL", "-7")]),
    ("adl_buy_in_single_side_mode", "2", "0", [("REALIZED_PNL", "2")]),
    ("delivery_long", "4", "0", [("REALIZED_PNL", "4")]),
    ("open_short", "50", "-0.03", [("COMMISSION", "-0.03")]),                                          # abertura não realiza nada
    ("contract_margin_settle_fee", "-0.2", "0", [("FUNDING_FEE", "-0.2")]),
    ("append_margin", "-30", "0", []), ("reduce_margin", "30", "0", []),                               # margem da posição: o dinheiro não saiu
    ("bonus_issue", "5", "0", [("bonus_issue", "5")]),
    ("tipo_novo", "-1.10", "-0.20", [("tipo_novo", "-1.30")]), ("tipo_novo", "0", "", []),
    ("", "2", "0", [("unknown", "2")]),
    # a doc não diz o sinal do amount: vale a direção do nome do tipo, venha como vier
    ("trans_to_exchange", "40", "0", [("TRANSFER", "-40")]), ("trans_to_exchange", "-40", "0", [("TRANSFER", "-40")]),
    ("trans_to_otc", "7.5", "0", [("TRANSFER", "-7.5")]), ("trans_from_cross", "40", "0", [("TRANSFER", "40")]),
    ("risk_captital_user_transfer", "9", "0", [("risk_captital_user_transfer", "9")]),                 # fundo de seguro: não é saque nem depósito
])
def test_every_bill_type_is_counted_or_kept_visible(conn, monkeypatch, kind, amount, fee, want):
    monkeypatch.setattr(bg.time, "time", lambda: 1700000400.0)
    bill = dict(BILLS[0], businessType=kind, amount=amount, fee=fee, balance="321.5", coin="USDC")
    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = {"code": "00000", "data": {"bills": [bill], "endId": "0"}}
    rows = conn.get_income_history(start_time=1700000000000)
    assert [(r["incomeType"], r["income"]) for r in rows] == want
    assert all(r["balance"] == "321.5" and r["asset"] == "USDC" and r["tranId"] == "3" for r in rows)


def test_daily_pnl_counts_liquidation_and_leaves_other_types_out(conn, monkeypatch):
    from trading_bot.core import trade_store
    monkeypatch.setattr(bg.time, "time", lambda: 1700000400.0)
    monkeypatch.setattr(trade_store, "daily_pnl_start_ms", lambda: 1700000000000)
    extra = [dict(BILLS[0], billId="8", businessType="burst_long_loss_query", amount="-40", fee="0"),
             dict(BILLS[0], billId="9", businessType="bonus_issue", amount="5", fee="0")]
    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = {"code": "00000", "data": {"bills": extra + BILLS, "endId": "0"}}
    assert conn.get_daily_pnl_from_binance()["total"] == pytest.approx(0.31 - 40)


def test_bills_split_in_30_day_windows_and_paginate(conn, monkeypatch):
    now = 1700000000000 + 45 * 86_400_000
    monkeypatch.setattr(bg.time, "time", lambda: now / 1000)
    pages = []

    def route(query, _body):
        pages.append(query)
        if "idLessThan" in query:
            return {"code": "00000", "data": {"bills": [], "endId": ""}}
        return {"code": "00000", "data": {"bills": [dict(b, cTime=str(int(query["startTime"]) + 1)) for b in BILLS[:1] * 100],
                                          "endId": "x"}}

    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = route
    cum = conn.get_cumulative_income_from_binance(start_ms=1700000000000)
    assert cum["realized_pnl"] == pytest.approx(0.35 * 200) and cum["income_count"] == 400
    starts = [int(p["startTime"]) for p in pages if "idLessThan" not in p]
    assert starts == [1700000000000, 1700000000000 + 30 * 86_400_000]
    assert int(pages[-1]["endTime"]) == now and sum("idLessThan" in p for p in pages) == 2


def test_daily_pnl_sums(conn, monkeypatch):
    from trading_bot.core import trade_store
    monkeypatch.setattr(bg.time, "time", lambda: 1700000400.0)
    monkeypatch.setattr(trade_store, "daily_pnl_start_ms", lambda: 1700000000000)
    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = {"code": "00000", "data": {"bills": BILLS, "endId": "0"}}
    daily = conn.get_daily_pnl_from_binance()
    assert daily["realized_pnl"] == 0.35 and daily["funding_fee"] == -0.02 and daily["commission"] == pytest.approx(-0.02)
    assert daily["total"] == pytest.approx(0.31) and daily["income_count"] == 4
    # o dashboard decompõe o total nessas três parcelas: têm que fechar com ele
    assert daily["realized_pnl"] + daily["funding_fee"] + daily["commission"] == pytest.approx(daily["total"])


def test_income_history_fail_open_or_raise(conn):
    assert conn.get_income_history() == []
    with pytest.raises(bg.BitgetApiError):
        conn.get_income_history(raise_errors=True)


def test_account_trades_map_fills(conn):
    conn.http.routes[("GET", "/api/v2/mix/order/fills")] = {"code": "00000", "data": {"endId": "t1", "fillList": [
        {"tradeId": "t2", "orderId": "o2", "price": "0.51", "baseVolume": "30", "profit": "0.3",
         "feeDetail": [{"deduction": "no", "feeCoin": "USDT", "totalDeductionFee": "", "totalFee": "-0.01"}],
         "side": "buy", "tradeSide": "close", "tradeScope": "taker", "cTime": "1700000200000"},
        {"tradeId": "t1", "orderId": "o1", "price": "0.50", "baseVolume": "30", "profit": "0",
         "feeDetail": [{"deduction": "no", "feeCoin": "USDT", "totalDeductionFee": "", "totalFee": "-0.006"},
                       {"deduction": "yes", "feeCoin": "BGB", "totalDeductionFee": "0.1", "totalFee": "-0.004"}],
         "side": "buy", "tradeSide": "open", "tradeScope": "maker", "cTime": "1700000100000"},
    ]}}
    rows = conn.get_account_trades("ADAUSDT", 1700000000000, 1700000300000)
    assert [r["id"] for r in rows] == ["t1", "t2"]
    assert rows[0]["side"] == "BUY" and rows[0]["positionSide"] == "LONG" and rows[0]["maker"] is True
    assert rows[0]["commission"] == "0.01"  # soma das parcelas do feeDetail
    assert rows[1] == {"id": "t2", "orderId": "o2", "symbol": "ADAUSDT", "time": 1700000200000, "price": "0.51", "qty": "30",
                       "realizedPnl": "0.3", "commission": "0.01", "commissionAsset": "USDT", "side": "SELL",
                       "positionSide": "LONG", "maker": False}


@pytest.mark.parametrize("raw_side,trade_side,action,position_side,side", [
    ("buy", "open", "open", "LONG", "buy"),
    ("sell", "open", "open", "SHORT", "sell"),
    ("buy", "close", "close", "LONG", "sell"),
    ("sell", "close", "close", "SHORT", "buy"),
    ("buy", "burst_close_long", "close", "LONG", "sell"),      # liquidação total / parcial / ADL
    ("sell", "burst_close_short", "close", "SHORT", "buy"),
    ("buy", "reduce_close_long", "close", "LONG", "sell"),
    ("sell", "dte_sys_adl_close_short", "close", "SHORT", "buy"),
    ("sell", "burst_close_long", "close", "LONG", "sell"),     # o lado escrito no tradeSide vence o `side`
    ("buy", "burst_close_short", "close", "SHORT", "buy"),
    ("buy", "buy_single", "open", "LONG", "buy"),              # one-way: o robô não usa; segue como antes
    ("sell", "sell_single", "open", "SHORT", "sell"),
])
def test_fill_side_is_the_position_side_in_both_readers(conn, raw_side, trade_side, action, position_side, side):
    """Hedge: `side` da Bitget é a direção da POSIÇÃO; get_fills lia como direção da ordem e trocava todo fechamento."""
    conn.http.routes[("GET", "/api/v2/mix/order/fills")] = {"code": "00000", "data": {"endId": "t1", "fillList": [
        {"tradeId": "t1", "orderId": "o1", "symbol": "ADAUSDT", "price": "0.50", "baseVolume": "30",
         "side": raw_side, "tradeSide": trade_side, "cTime": "1700000100000"}]}}
    fill = conn.get_fills()[0]
    assert (fill["action"], fill["position_side"], fill["side"]) == (action, position_side, side)
    row = conn.get_account_trades("ADAUSDT", 1700000000000, 1700000300000)[0]
    assert (row["positionSide"], row["side"]) == (position_side, side.upper())


def test_account_trades_sem_fee_detail_fica_zero_sem_quebrar(conn):
    conn.http.routes[("GET", "/api/v2/mix/order/fills")] = {"code": "00000", "data": {"endId": "t1", "fillList": [
        {"tradeId": "t1", "orderId": "o1", "price": "0.50", "baseVolume": "30", "profit": "0",
         "side": "buy", "tradeSide": "open", "cTime": "1700000100000"}]}}
    rows = conn.get_account_trades("ADAUSDT", 1700000000000, 1700000300000)
    assert rows[0]["commission"] == "0.0" and rows[0]["commissionAsset"] == "USDT"


def test_reconciler_preenche_fees_do_trade_bitget_a_partir_dos_fills(conn):
    """ADA 17/11/26: DB gravava fees=0 e pnl_net bruto; a taxa real (entrada + saída) vem do feeDetail."""
    from types import SimpleNamespace
    from trading_bot.services.pnl_reconciler import reconcile_recent_pnl

    t0 = 1700000100000
    conn.http.routes[("GET", "/api/v2/mix/order/fills")] = {"code": "00000", "data": {"endId": "1001", "fillList": [
        {"tradeId": "1002", "orderId": "o2", "price": "0.1544", "baseVolume": "65", "profit": "0.0909",
         "feeDetail": [{"feeCoin": "USDT", "totalFee": "-0.018"}],
         "side": "buy", "tradeSide": "close", "tradeScope": "taker", "cTime": str(t0 + 60_000)},
        {"tradeId": "1001", "orderId": "o1", "price": "0.1529", "baseVolume": "65", "profit": "0",
         "feeDetail": [{"feeCoin": "USDT", "totalFee": "-0.018"}],
         "side": "buy", "tradeSide": "open", "tradeScope": "taker", "cTime": str(t0)},
    ]}}
    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = {"code": "00000", "data": {"bills": [], "endId": ""}}
    def iso(ms):
        return datetime.datetime.fromtimestamp(ms / 1000).isoformat()
    trade = {"id": 1, "symbol": "ADAUSDT", "side": "LONG", "opened_at": iso(t0 + 2000), "exit_at": iso(t0 + 61_000),
             "pnl_gross": 0.0975, "fees": 0.0, "funding": None, "pnl_net": 0.0975}
    updates = []
    store = SimpleNamespace(closed_trades_since=lambda lookback_hours=48.0: [dict(trade)], open_trades=lambda: [],
                            update_trade_pnl=lambda tid, **kw: updates.append(kw) or True)
    res = reconcile_recent_pnl(SimpleNamespace(trade_store=store, exchange=conn))
    assert res["corrected"] == 1
    assert updates[0]["fees"] == pytest.approx(0.036)
    assert updates[0]["pnl_net"] == pytest.approx(0.0909 - 0.036)


def test_commission_and_funding_rate(conn):
    assert conn.get_commission_rates("ADAUSDT")["taker_rate"] == 0.0006
    conn.http.routes[("GET", "/api/v2/mix/market/current-fund-rate")] = {"code": "00000", "data": [
        {"fundingRate": "0.0001", "nextUpdate": "1700000000000"}]}
    fr = conn.get_funding_rate("ADAUSDT")
    assert fr["long_pays"] and fr["favorable_side"] == "SHORT" and fr["next_funding_time"].year == 2023


def test_factory_picks_bitget_by_env(monkeypatch):
    from trading_bot.infra import exchange as factory
    monkeypatch.setattr(config, "EXCHANGE", "bitget", raising=False)
    monkeypatch.setattr(bg.BitgetConnection, "__init__", lambda self: None)
    assert isinstance(factory.create_exchange(), bg.BitgetConnection)


def test_config_validate_requires_bitget_credentials(monkeypatch, caplog):
    monkeypatch.setattr(config, "EXCHANGE", "bitget", raising=False)
    for k in ("BITGET_API_KEY", "BITGET_API_SECRET", "BITGET_PASSPHRASE"):
        monkeypatch.setattr(config, k, "", raising=False)
    config.validate()
    assert "BITGET_API_KEY" in caplog.text


def test_contracts_load_even_when_host_uptime_is_below_ttl(monkeypatch):
    """Host recém-ligado: monotonic() < TTL. Sentinela 0.0 fazia o cache vazio parecer fresco (CI falhava)."""
    monkeypatch.setattr(bg.time, "monotonic", lambda: 10.0)
    conn = _make(monkeypatch)
    assert {s["symbol"] for s in conn.get_exchange_info()["symbols"]} == {"ADAUSDT", "BNBUSDT"}


# ---- um dia de martingale: card Hoje, Análise da conta e Clientes somam o MESMO extrato ----
def _day_bills(n_rounds, day0):
    """n_rounds × (abertura: amount 0, fee −0,03; fechamento: amount +0,10, fee −0,01) + 1 funding de +0,01."""
    bills = []
    for i in range(n_rounds):
        t = day0 + 1000 + i * 100
        bills.append({"billId": str(2 * i + 1), "symbol": "ADAUSDT", "amount": "0", "fee": "-0.03", "businessType": "open_long", "coin": "USDT", "cTime": str(t)})
        bills.append({"billId": str(2 * i + 2), "symbol": "ADAUSDT", "amount": "0.1", "fee": "-0.01", "businessType": "close_long", "coin": "USDT", "cTime": str(t + 50)})
    bills.append({"billId": "999999", "symbol": "ADAUSDT", "amount": "0.01", "fee": "0", "businessType": FAKE_FUNDING, "coin": "USDT", "cTime": str(day0 + 5000)})
    return bills


FAKE_FUNDING = bg.FUNDING_TYPES[0]


def _bill_route(bills):
    """API da Bitget: mais novo primeiro, páginas de 100 por idLessThan, filtro startTime/endTime."""
    desc = sorted(bills, key=lambda b: -int(b["cTime"]))

    def route(q, _body):
        rows = [b for b in desc if int(q.get("startTime", 0)) <= int(b["cTime"]) <= int(q.get("endTime", 9e15))]
        if "idLessThan" in q:
            rows = rows[[b["billId"] for b in rows].index(q["idLessThan"]) + 1:]
        page = rows[:bg.PAGE]
        return {"code": "00000", "data": {"bills": page, "endId": page[-1]["billId"] if page else ""}}
    return route


@pytest.mark.parametrize("n_rounds", [3, 700])   # 700 rodadas = 1401 bills / ~2100 lançamentos: acima de qualquer limit
def test_card_analysis_and_clients_sum_the_same_day_statement(conn, monkeypatch, n_rounds):
    from trading_bot.core import trade_store
    from trading_bot.web import data as wdata
    from trading_bot.web import pnl_report
    day0 = 1700006400000   # 2023-11-15 00:00 UTC
    bills = _day_bills(n_rounds, day0)
    expected = round(sum(float(b["amount"]) + float(b["fee"]) for b in bills), 4)
    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = _bill_route(bills)
    monkeypatch.setattr(bg.time, "time", lambda: (day0 + 40_000_000) / 1000)
    monkeypatch.setattr(trade_store, "daily_pnl_start_ms", lambda now=None: day0)
    monkeypatch.setattr(pnl_report, "pnl_since_ms", lambda: None)
    monkeypatch.setattr(wdata, "pnl_since_ms", lambda: None)

    card = conn.get_daily_pnl_from_binance()                                   # card Hoje (tile + KPI), Telegram, bot
    income, ok = pnl_report._income(conn, "2023-11-15", "2023-11-15")         # Análise da conta / calendário
    analysis = pnl_report._account_daily(income, "2023-11-15", "2023-11-15", None)[0]["net"]
    clients = wdata.income_totals(wdata.income_since(conn, day0), day0)["net"]   # Clientes (Hoje/7 dias)
    report = pnl_report.account_day_pnl(conn, "2023-11-15")                    # relatório diário da IA

    assert ok and card["income_count"] == 3 * n_rounds + 1
    assert card["total"] == pytest.approx(expected) and analysis == pytest.approx(expected)
    assert clients == pytest.approx(expected) and report["net"] == pytest.approx(expected)
    assert card["commission"] == pytest.approx(-0.04 * n_rounds) and report["fees"] == pytest.approx(-0.04 * n_rounds)
    by_symbol = pnl_report._symbols_from_income(income)
    assert by_symbol[0]["fees"] == pytest.approx(0.04 * n_rounds) and by_symbol[0]["trades"] == n_rounds


def test_bills_with_start_time_keep_everything_beyond_limit(conn, monkeypatch):
    day0 = 1700006400000
    bills = _day_bills(60, day0)   # 121 bills > 100 → paginação; limit=50 não corta nada com start_time
    conn.http.routes[("GET", "/api/v2/mix/account/bill")] = _bill_route(bills)
    monkeypatch.setattr(bg.time, "time", lambda: (day0 + 40_000_000) / 1000)
    rows = conn.get_income_history(limit=50, start_time=day0)
    assert len(rows) == 181 and rows[0]["time"] <= rows[-1]["time"]
    assert rows[-1]["incomeType"] == "COMMISSION" and rows[-1]["time"] == day0 + 1000 + 59 * 100 + 50   # o mais novo fica
    assert len(conn.get_income_history(limit=50)) == 50   # sem start_time: os 50 mais novos
