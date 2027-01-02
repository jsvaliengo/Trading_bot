"""Ordem pronta no alvo (core/martingale_target.py + BitgetConnection): monitor, engine, ledger, state, runner e cliente de verdade
contra uma Bitget simulada no HTTP, com as regras da doc Place Order em hedge: a ordem limite de fechar ocupa a posição, e o
fechamento a mercado por cima dela é recusado, sai só na parte livre ou a cancela, conforme o caso."""
from __future__ import annotations

import json
import os
import random
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from trading_bot.core import bot as bot_module
from trading_bot.core import martingale as mg
from trading_bot.core import position_tracker, trade_ledger, trade_store
from trading_bot.core.bot import TradingBot
from trading_bot.core.config import config
from trading_bot.core.martingale_target import gap_pct
from trading_bot.core.trade_store import TradeStore
from trading_bot.execution import engine
from trading_bot.infra import bitget_client as bg
from trading_bot.infra.bitget_client import TARGET_OID, BitgetConnection
from trading_bot.services.pnl_reconciler import reconcile_recent_pnl

ADA, LONG, SHORT = "ADAUSDT", "ADAUSDT_LONG", "ADAUSDT_SHORT"
MAKER, TAKER, TICK_S = 0.0002, 0.0006, 3.0
RULES = ["cancela", "parte", "recusa"]   # fechamento a mercado com a posição ocupada por uma ordem limite


class Clock:
    t = 1_800_000_000.0

    def sleep(self, s):
        self.t += s


class Bitget:
    """`price(x)` anda o mercado: ordem limite que o preço ULTRAPASSA preenche inteira; só encostada, preenche `touch` dela."""

    def __init__(self, clock, balance=1000.0):
        self.clock, self.wallet, self.last, self.rule, self.touch = clock, balance, 100.0, "cancela", 0.0
        self.pos, self.orders, self.fills, self.calls, self.n = {}, {}, [], [], 0
        self.lost = set()         # caminhos em que a corretora processa e a resposta não chega
        self.down = set()         # caminhos em que o pedido nem chega
        self.busy = set()         # caminhos recusados por excesso de chamadas
        self.slow_cancel = 0      # consultas até o cancelamento valer
        self.min_close = 0.0      # US$ mínimo de um fechamento a mercado
        self.spread = 0.0         # distância entre comprador e vendedor no livro

    # ---- mercado
    def price(self, p):
        self.last = p
        for o in list(self.orders.values()):
            if o["state"] not in ("live", "partially_filled") or o["orderType"] != "limit":
                continue
            s, lim = 1 if o["posSide"] == "long" else -1, float(o["price"])
            left = o["size"] - o["baseVolume"]
            part = left if (p - lim) * s > 1e-9 else round(o["size"] * self.touch, 3) if abs(p - lim) <= 1e-9 else 0.0
            if part > 0:
                self._fill(o, min(part, left), lim, MAKER)

    def _fill(self, o, qty, px, rate):
        key = f"{o['symbol']}_{o['posSide'].upper()}"
        avg, held = self.pos.get(key, (0.0, 0.0))
        gross = 0.0
        if o["tradeSide"] == "open":
            self.pos[key] = mg.add_fill(avg, held, px, qty)
        else:
            assert qty <= held + 1e-9, "fechou mais do que havia"
            gross = (px - avg) * qty * (1 if o["posSide"] == "long" else -1)
            self.pos[key] = (avg, round(held - qty, 9))
            if held - qty <= 1e-9:
                del self.pos[key]
                for other in self.orders.values():   # posição zerada: as ordens de fechar dela caem
                    if other is not o and other["tradeSide"] == "close" and f"{other['symbol']}_{other['posSide'].upper()}" == key and other["state"] in ("live", "partially_filled"):
                        other["state"] = "canceled"
        fee = px * qty * rate
        self.wallet += gross - fee
        vol = o["baseVolume"] + qty
        o.update(priceAvg=(o["priceAvg"] * o["baseVolume"] + px * qty) / vol, baseVolume=round(vol, 9), fee=o["fee"] + fee,
                 totalProfits=o["totalProfits"] + gross, state="filled" if vol >= o["size"] - 1e-9 else "partially_filled")
        self.fills.append({"tradeId": str(len(self.fills) + 1), "orderId": o["orderId"], "symbol": o["symbol"], "price": str(px),
                           "baseVolume": str(qty), "profit": str(gross), "side": o["side"], "tradeSide": o["tradeSide"],
                           "cTime": str(int(self.clock.t * 1000)), "tradeScope": "maker" if rate == MAKER else "taker",
                           "feeDetail": [{"feeCoin": "USDT", "totalFee": str(-fee)}]})

    def live(self, ours=True):
        return [o for o in self.orders.values() if o["state"] in ("live", "partially_filled") and o["clientOid"].startswith(TARGET_OID) == ours]

    # ---- HTTP
    def __call__(self, _session, method, url, data=None, headers=None, timeout=None):
        u = urlparse(url)
        path, q, body = u.path.rsplit("/", 1)[1], {k: v[0] for k, v in parse_qs(u.query).items()}, json.loads(data) if data else {}
        self.calls.append((path, body or q))
        if path in self.down:
            raise requests.ConnectionError("sem rede")
        out = {"code": "429", "msg": "Too Many Requests"} if path in self.busy else getattr(self, "_" + path.replace("-", "_"))(q or body)
        if path in self.lost:
            raise requests.ConnectionError("resposta perdida")
        payload = out if isinstance(out, dict) and "code" in out else {"code": "00000", "data": out}
        return SimpleNamespace(json=lambda: json.loads(json.dumps(payload)))

    def _pnl(self, key):
        avg, qty = self.pos[key]
        return (self.last - avg) * qty * (1 if key.endswith("LONG") else -1)

    def _contracts(self, _q):
        return [{"symbol": s, "minTradeNum": "0.001", "sizeMultiplier": "0.001", "volumePlace": "3", "pricePlace": "2", "priceEndStep": "1",
                 "minTradeUSDT": "0.5", "makerFeeRate": str(MAKER), "takerFeeRate": str(TAKER), "maxLever": "75", "symbolStatus": "normal",
                 "symbolType": "perpetual"} for s in (ADA, "BTCUSDT")]

    def _ticker(self, _q):
        return [{"lastPr": str(self.last), "bidPr": str(round(self.last - self.spread, 4)), "askPr": str(self.last), "ts": str(int(self.clock.t * 1000))}]

    def _accounts(self, _q):
        upl = sum(self._pnl(k) for k in self.pos)
        return [{"marginCoin": "USDT", "accountEquity": str(self.wallet + upl), "unrealizedPL": str(upl), "available": str(self.wallet), "crossedMargin": "0", "locked": "0"}]

    def _all_position(self, _q):
        return [{"symbol": k.rsplit("_", 1)[0], "holdSide": k.rsplit("_", 1)[1].lower(), "total": str(qty), "openPriceAvg": str(avg),
                 "markPrice": str(self.last), "unrealizedPL": str(self._pnl(k)), "leverage": "20"} for k, (avg, qty) in self.pos.items()]

    def _place_order(self, b):
        self.n += 1
        o = {"orderId": str(self.n), "clientOid": b.get("clientOid") or f"x{self.n}", "symbol": b["symbol"], "size": float(b["size"]), "side": b["side"],
             "posSide": "long" if b["side"] == "buy" else "short", "tradeSide": b["tradeSide"], "orderType": b["orderType"], "price": b.get("price", ""),
             "state": "live", "baseVolume": 0.0, "priceAvg": 0.0, "fee": 0.0, "totalProfits": 0.0}
        key, s = f"{o['symbol']}_{o['posSide'].upper()}", 1 if o["posSide"] == "long" else -1
        if b["tradeSide"] == "close":
            held = self.pos.get(key, (0, 0.0))[1]
            if not held:
                return {"code": "22002", "msg": "No position to close"}
            busy = [x for x in self.live() + self.live(ours=False) if x["tradeSide"] == "close" and f"{x['symbol']}_{x['posSide'].upper()}" == key]
            pending = sum(x["size"] - x["baseVolume"] for x in busy)
            if o["size"] + pending > held + 1e-9:
                if b["orderType"] == "limit" or self.rule == "recusa" or (self.rule == "parte" and held - pending <= 1e-9):
                    return {"code": "40754", "msg": "insufficient position"}
                if self.rule == "cancela" and abs(pending - held) <= 1e-9:
                    for x in busy:
                        x["state"] = "canceled"
                else:
                    o["size"] = round(held - pending, 9)   # a doc: fecha só o que a ordem limite não ocupa, sem erro
            if b["orderType"] == "market" and o["size"] * self.last < self.min_close:
                return {"code": "45110", "msg": "less than the minimum amount"}
        self.orders[o["orderId"]] = o
        if b["orderType"] == "market":
            self._fill(o, o["size"], self.last, TAKER)
        else:
            assert b["force"] == "post_only" and b["tradeSide"] == "close"
            if (float(b["price"]) - self.last) * s <= 1e-9:
                o["state"] = "canceled"                    # executaria na hora: post_only sai sem preencher
        return {"orderId": o["orderId"], "clientOid": o["clientOid"]}

    def _find(self, b):
        return next((o for o in self.orders.values() if (b.get("orderId") and o["orderId"] == b["orderId"]) or (b.get("clientOid") and o["clientOid"] == b["clientOid"])), None)

    def _cancel_order(self, b):
        o = self._find(b)
        if not o or o["state"] in ("filled", "canceled"):
            return {"code": "22001", "msg": "No order to cancel"}
        if self.slow_cancel:
            o.setdefault("dying", self.slow_cancel)
        else:
            o["state"] = "canceled"
        return {"orderId": o["orderId"]}

    def _detail(self, q):
        o = self._find(q)
        if not o:
            return {"code": "40109", "msg": "The data of the order cannot be found"}
        if o.get("dying"):
            o["dying"] -= 1
            if not o["dying"] and o["state"] != "filled":
                o["state"] = "canceled"
        return {k: str(v) for k, v in o.items() if k != "dying"}

    def _orders_pending(self, q):
        rows = [o for o in self.orders.values() if o["state"] in ("live", "partially_filled") and o["state"] == q.get("status", o["state"]) and q.get("symbol", o["symbol"]) == o["symbol"]]
        return {"entrustedList": [{k: str(v) for k, v in o.items()} for o in rows] or None, "endId": None}

    def _batch_cancel_orders(self, b):
        for ref in b["orderIdList"]:
            o = self._find(ref)
            if o and o["state"] in ("live", "partially_filled"):
                o["state"] = "canceled"
        return {"successList": b["orderIdList"]}

    def _close_positions(self, b):
        key = f"{b['symbol']}_{b['holdSide'].upper()}"
        self.n += 1
        o = {"orderId": str(self.n), "clientOid": f"x{self.n}", "symbol": b["symbol"], "size": self.pos[key][1], "side": "buy" if b["holdSide"] == "long" else "sell",
             "posSide": b["holdSide"], "tradeSide": "close", "orderType": "market", "price": "", "state": "live", "baseVolume": 0.0, "priceAvg": 0.0, "fee": 0.0, "totalProfits": 0.0}
        self.orders[o["orderId"]] = o
        self._fill(o, o["size"], self.last, TAKER)
        return {"successList": [{"orderId": o["orderId"], "symbol": b["symbol"]}], "failureList": []}

    def _fills(self, q):
        rows = [f for f in self.fills if f["symbol"] == q["symbol"] and int(q["startTime"]) <= int(f["cTime"]) <= int(q["endTime"])]
        return {"fillList": rows[-100:], "endId": None}

    def _bill(self, _q):
        return {"bills": [], "endId": None}

    _set_position_mode = _set_margin_mode = _set_leverage = lambda self, _b: {}


@pytest.fixture
def world(monkeypatch, tmp_path):
    return build(monkeypatch, tmp_path)


def build(monkeypatch, tmp_path, on=True, balance=1000.0):
    clock = Clock()
    monkeypatch.setattr(time, "time", lambda: clock.t)
    monkeypatch.setattr(time, "monotonic", lambda: clock.t)
    monkeypatch.setattr(time, "sleep", clock.sleep)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.t, tz)

    for module in (bot_module, engine, position_tracker, trade_ledger, trade_store):
        monkeypatch.setattr(module, "datetime", FakeDatetime, raising=False)
    for name, value in dict(STRATEGY="martingale_hedge", MARTINGALE_AUTO_PAIRS=False, MARTINGALE_FOLLOW_SHEET=False, MARTINGALE_FIRST_ORDER_USDT=5.0,
                            MARTINGALE_FIRST_ORDER_IS_NOTIONAL=True, MARTINGALE_LEVERAGE=20, MARTINGALE_MAX_LEVELS=9, MARTINGALE_STEP_PERCENT=1.5,
                            MARTINGALE_TP_PERCENT=1.0, MARTINGALE_MULTIPLIER=2.0, MARTINGALE_STOP_LOSS_USDT=600.0, MARTINGALE_MIN_ADD_INTERVAL_SECONDS=0,
                            MARTINGALE_TARGET_ORDER_NEAR_PERCENT=0.3, MARTINGALE_TARGET_ORDER_WAIT_SECONDS=8.0, MARKET_BREAKER_ENABLED=False, MARTINGALE_DRAIN_PAIRS=[], PAIR_BLACKLIST=[],
                            TRADING_PAIRS=[], AUTO_SELECT_PAIRS=False, USE_BINANCE_STRATEGY=False, USE_TRAILING_STOP=False, TRADE_DB_PATH="",
                            SIMULATED_BALANCE_USD=0.0, STATE_FILE_PATH=str(tmp_path / "state.json"), RUNTIME_DIR=str(tmp_path)).items():
        monkeypatch.setattr(config, name, value)
    w = SimpleNamespace(clock=clock, ex=Bitget(clock, balance), tmp=tmp_path, on=on)
    monkeypatch.setattr(bg.requests.Session, "request", lambda s, *a, **k: w.ex(s, *a, **k))
    monkeypatch.setattr(mg, "_platform_store", lambda: SimpleNamespace(
        account_profile=lambda _i: "aggressive", account_blocked=lambda _i: [], account_blocked_all=lambda _i: False,
        account_start_coins=lambda _i: ["ADA"], account_auto_rotate=lambda _i: False, account_target_order=lambda _i: w.on))
    w.store = TradeStore(str(tmp_path / "trades.db"))
    boot(w)
    return w


def boot(w):
    """Processo novo: cliente, state do disco e start() do runner."""
    b = TradingBot.__new__(TradingBot)
    b._init_runtime_state()
    b.exchange = BitgetConnection(credentials={"api_key": "k", "api_secret": "s", "passphrase": "p"}, demo=False, runtime_dir=str(w.tmp))
    b.exchange._readonly = False   # aqui ele faz o papel do cliente do próprio robô, que escreve na corretora
    b.trade_store, b._state_file_path, b.paused, b.kill_switch = w.store, str(w.tmp / "state.json"), False, None
    b.telegram, b.risk_manager, b._resolve_strategy_context = MagicMock(), MagicMock(), lambda _s: {"name": "primary"}
    b.update_commission_rates = lambda: None
    b.commission_rates = {"maker_rate": MAKER, "taker_rate": TAKER}
    b._reload_strategy_profiles = b._sync_strategy_profiles_with_trading_pairs = lambda *a, **k: None
    b._sync_ws_subscriptions = lambda *a, **k: None
    b.get_taker_fee_rate = lambda: TAKER
    b._loaded_initial_capital = None
    if os.path.exists(b._state_file_path):
        b.load_state()
    b.setup_exchange()
    assert b.martingale.start()
    w.bot, w.r, w.conn = b, b.martingale, b.exchange
    return b


def tick(w, price=None, n=1):
    for _ in range(n):
        w.clock.sleep(TICK_S)
        if price is not None:
            w.ex.price(price)
        w.bot.monitor_positions()
        w.r.tick()


def rows(w):
    return [dict(r) for r in w.store._conn.execute("SELECT symbol || '_' || side AS leg, qty, pnl_gross, pnl_net, fees, exit_price, close_reason "
                                                   "FROM trades WHERE status='closed' ORDER BY id")]


@pytest.fixture
def no_wait(monkeypatch, world):
    """Sem a espera: o alvo batido que a ordem não pegou fecha a mercado no mesmo ciclo."""
    monkeypatch.setattr(config, "MARTINGALE_TARGET_ORDER_WAIT_SECONDS", 0.0)
    return world


def near(w, price=100.8):
    """Bases abertas a 100 e LONG a 0,2% do alvo (101), com a ordem parada lá."""
    tick(w, 100.0, 3)
    tick(w, price)
    assert [(o["posSide"], o["price"], o["state"]) for o in w.ex.live()] == [("long", "101.00", "live")]


def paths(w):
    return {p for p, _ in w.ex.calls}


# ───────────── o caminho feliz e o de hoje ─────────────
def test_order_waits_at_the_target_and_the_fill_is_booked_like_any_target_close(world):
    w = world
    near(w)
    qty = w.ex.pos[LONG][1]
    body = next(b for p, b in w.ex.calls if p == "place-order" and b.get("orderType") == "limit")
    assert {k: body[k] for k in ("side", "tradeSide", "force", "price", "size", "marginMode")} == {
        "side": "buy", "tradeSide": "close", "force": "post_only", "price": "101.00", "size": f"{qty:.3f}", "marginMode": "crossed"}
    n = len([1 for p, _ in w.ex.calls if p == "place-order"])
    tick(w, 101.05)                                                 # passou do alvo entre dois ticks: a ordem preencheu a 101
    (row,) = rows(w)
    assert row["leg"] == LONG and row["close_reason"] == "Martingale TP nível 1" and row["exit_price"] == pytest.approx(101.0)
    assert row["pnl_gross"] == pytest.approx(qty * 1.0) and row["fees"] == pytest.approx(qty * 100 * TAKER + qty * 101 * MAKER)
    assert w.bot.telegram.send_position_closed.call_count == 1
    assert not any("FECHADA PELA" in str(c) for c in w.bot.telegram.send_message.call_args_list)
    assert LONG in w.ex.pos and w.ex.pos[LONG][0] == 101.05         # a base nova abriu no mesmo ciclo
    assert len([1 for p, _ in w.ex.calls if p == "place-order"]) == n + 1   # só ela: nenhum fechamento a mercado
    st = w.r.targets.stats
    assert (st["fills"], st["market"]) == (1, 0) and st["saved"] == pytest.approx(qty * 101 * (TAKER - MAKER))
    assert st["missed"] == pytest.approx(qty * 0.05)                # hoje venderia a 101,05
    assert w.r.snapshot()["target_order"]["stats"]["fills"] == 1


def test_estimate_counts_the_price_that_came_back_as_gain(world):
    """Pavio: bateu no alvo e voltou antes de o robô olhar. Hoje ele não fecharia ali, então a estimativa soma a diferença."""
    w = world
    near(w)
    qty = w.ex.pos[LONG][1]
    w.ex.price(101.05)
    tick(w, 100.9)
    assert w.r.targets.stats["fills"] == 1 and w.r.targets.stats["missed"] == pytest.approx(-qty * 0.1)


@pytest.mark.parametrize("side, near_, past, missed", [("LONG", 100.8, 101.05, 0.03), ("SHORT", 99.2, 98.95, 0.05)])
def test_estimate_uses_the_book_side_a_market_close_would_get(world, side, near_, past, missed):
    w = world
    w.ex.spread = 0.02
    tick(w, 100.0, 3)
    tick(w, near_)
    qty = w.ex.pos[f"{ADA}_{side}"][1]
    tick(w, past)
    assert w.r.targets.stats["missed"] == pytest.approx(qty * missed)


def test_short_side_mirrors(world):
    w = world
    tick(w, 100.0, 3)
    tick(w, 99.2)
    assert [(o["posSide"], o["price"]) for o in w.ex.live()] == [("short", "99.00")]
    tick(w, 98.9)
    (row,) = rows(w)
    assert row["leg"] == SHORT and row["exit_price"] == pytest.approx(99.0) and row["pnl_gross"] > 0
    assert w.r.targets.stats["missed"] > 0


@pytest.mark.parametrize("rule", RULES)
def test_touch_without_fill_sells_at_market_in_the_same_tick_as_today(no_wait, rule):
    w = no_wait
    w.ex.rule = rule
    near(w)
    tick(w, 101.0)
    (row,) = rows(w)
    assert row["exit_price"] == pytest.approx(101.0) and row["fees"] == pytest.approx(row["qty"] * (100 + 101) * TAKER)
    assert not w.ex.live() and LONG not in w.ex.pos
    assert (w.r.targets.stats["fills"], w.r.targets.stats["market"]) == (0, 1)


@pytest.mark.parametrize("rule", RULES)
def test_partial_fill_plus_market_is_one_close_with_the_whole_size(no_wait, rule):
    w = no_wait
    w.ex.rule, w.ex.touch = rule, 0.4
    near(w)
    qty = w.ex.pos[LONG][1]
    tick(w, 101.0)
    (row,) = rows(w)
    part = round(qty * 0.4, 3)
    assert LONG not in w.ex.pos and not w.ex.live()
    assert row["pnl_gross"] == pytest.approx(qty * 1.0)
    assert row["fees"] == pytest.approx(qty * 100 * TAKER + 101 * (part * MAKER + (qty - part) * TAKER))
    tick(w)
    assert len(rows(w)) == 1 and w.ex.pos[LONG][0] == pytest.approx(101.0)


def test_partial_fill_between_two_ticks_keeps_the_rest_following_the_ladder(world):
    """Encostou no alvo entre dois ticks, preencheu parte e voltou: a ordem segue com o resto, e a rodada soma as duas partes."""
    w = world
    w.ex.touch = 0.4
    near(w)
    qty = w.ex.pos[LONG][1]
    part = round(qty * 0.4, 3)
    w.ex.price(101.0)
    tick(w, 100.9, 2)
    (o,) = w.ex.live()
    assert o["baseVolume"] == pytest.approx(part) and w.ex.pos[LONG][1] == pytest.approx(qty - part) and not rows(w)
    tick(w, 100.0, 15)                                              # foi embora: a ordem sai e a escada continua com o que sobrou
    leg = w.r.pairs[ADA].legs["LONG"]
    assert not w.ex.live() and leg.level == 1 and leg.qty == pytest.approx(qty - part)
    w.ex.touch = 0
    tick(w, 100.8)
    tick(w, 101.2)
    (row,) = rows(w)
    assert row["close_reason"] == "Martingale TP nível 1" and row["pnl_gross"] == pytest.approx(qty - part)
    reconcile_recent_pnl(w.bot)                                     # a conciliação periódica: a rodada toda, pelos fills
    (row,) = rows(w)
    assert row["pnl_gross"] == pytest.approx(qty, abs=1e-6) and row["fees"] == pytest.approx(qty * (100 * TAKER + 101 * MAKER), abs=1e-6)


def test_leftover_below_the_minimum_order_closes_as_a_whole_position(no_wait):
    w = no_wait
    w.ex.touch, w.ex.min_close = 0.9, 5.0
    near(w)
    tick(w, 101.0)
    assert LONG not in w.ex.pos and "close-positions" in paths(w) and len(rows(w)) == 1


# ───────────── a espera: alvo batido, ordem ainda sem preencher ─────────────
def waiting(w):
    """O preço encostou no alvo (101) e a ordem ainda não preencheu."""
    near(w)
    tick(w, 101.0)
    assert LONG in w.ex.pos and len(w.ex.live()) == 1 and not rows(w)
    return w.ex.pos[LONG][1]


def test_wait_lets_the_order_fill_and_pay_the_smaller_fee(world):
    w = world
    w.ex.spread = 0.02
    qty = waiting(w)
    tick(w, 101.0)
    tick(w, 101.05)
    (row,) = rows(w)
    assert row["exit_price"] == pytest.approx(101.0) and row["fees"] == pytest.approx(qty * 100.01 * TAKER + qty * 101 * MAKER, rel=1e-3)
    st = w.r.targets.stats
    assert (st["fills"], st["market"]) == (1, 0)
    assert st["missed"] == pytest.approx(-qty * 0.02)               # hoje teria vendido ao comprador (100,98) quando o alvo bateu
    tick(w, 101.0, 5)
    assert len(rows(w)) == 1 and w.ex.pos[LONG][1] > 0              # a espera não passa para a rodada nova


@pytest.mark.parametrize("rule", RULES)
@pytest.mark.parametrize("back", [101.0, 100.97])
def test_wait_ends_at_market_on_the_third_look_even_below_the_target(world, rule, back):
    w = world
    w.ex.rule = rule
    qty = waiting(w)
    tick(w, back, 2)
    assert not rows(w) and len(w.ex.live()) == 1
    tick(w, back)
    (row,) = rows(w)
    assert row["close_reason"] == "Martingale TP nível 1" and row["exit_price"] == pytest.approx(back) and row["qty"] == pytest.approx(qty)
    st = w.r.targets.stats
    assert (st["fills"], st["market"]) == (0, 1) and st["missed"] == pytest.approx(qty * (101.0 - back))   # o que a espera custou
    assert not w.ex.live() and LONG not in w.ex.pos
    tick(w, back, 6)
    assert len(rows(w)) == 1 and LONG in w.ex.pos


def test_wait_gives_up_when_the_price_turns_back(world):
    w = world
    waiting(w)
    tick(w, 100.9)                                                  # 0,1% para trás: não espera a 3ª olhada
    (row,) = rows(w)
    assert row["exit_price"] == pytest.approx(100.9) and not w.ex.live()


def test_partial_fill_during_the_wait_is_one_close(world):
    w = world
    w.ex.touch = 0.4
    near(w)
    qty = w.ex.pos[LONG][1]
    tick(w, 101.0)
    w.ex.touch = 0
    tick(w, 101.0, 3)
    (row,) = rows(w)
    part = round(qty * 0.4, 3)
    assert LONG not in w.ex.pos and not w.ex.live() and w.r.targets.stats["market"] == 1
    reconcile_recent_pnl(w.bot)
    (row,) = rows(w)
    assert row["pnl_gross"] == pytest.approx(qty, abs=1e-6)
    assert row["fees"] == pytest.approx(qty * 100 * TAKER + 101 * (part * MAKER + (qty - part) * TAKER), abs=1e-6)


@pytest.mark.parametrize("gone", ["a corretora tirou", "chave desligada", "tamanho mudou"])
def test_without_the_order_there_is_no_wait(world, gone):
    w = world
    qty = waiting(w)
    if gone == "a corretora tirou":
        w.ex.live()[0]["state"] = "canceled"
        w.conn.refresh_target_order(ADA, "LONG")
    elif gone == "chave desligada":
        w.on, w.r.targets.switch._read_at = False, float("-inf")
    else:
        w.ex.pos[LONG] = (w.ex.pos[LONG][0], round(qty * 2, 3))
    tick(w, 101.0)
    (row,) = rows(w)
    assert LONG not in w.ex.pos and not w.ex.live() and row["exit_price"] == pytest.approx(101.0)


@pytest.mark.parametrize("how", ["manual", "fechar tudo", "stop"])
def test_other_closes_do_not_wait(world, how):
    w = world
    waiting(w)
    if how == "manual":
        assert w.bot.close_position_manual(ADA, side="LONG") is True
    elif how == "fechar tudo":
        assert w.bot.execution_engine.close_all_for_daily_target("teste") == ""
    else:
        w.r.stop_usdt, w.r.stop_pct = 0.0, 5.0
        w.r._follow_sheet = lambda *a, **k: False
        w.r.peak = 5000.0
        tick(w, 101.0)
        assert w.bot.paused and w.ex.pos == {}
    assert LONG not in w.ex.pos and not w.ex.live()


def test_close_that_fails_after_the_wait_is_tried_again_for_a_while(world):
    w = world
    waiting(w)
    w.ex.down = {"cancel-order", "detail", "place-order"}
    tick(w, 100.97, 4)
    assert LONG in w.ex.pos and not rows(w)
    w.ex.down = set()
    tick(w, 100.97)                                                 # o alvo já tinha batido: fecha mesmo com o preço logo abaixo
    assert LONG not in w.ex.pos and len(rows(w)) == 1


@pytest.mark.parametrize("stopped", ["dormiu", "reiniciou"])
def test_old_wait_does_not_sell_after_the_robot_was_stopped(world, stopped):
    w = world
    waiting(w)
    w.clock.sleep(600)
    if stopped == "reiniciou":
        boot(w)
    tick(w, 100.5, 3)
    assert LONG in w.ex.pos and not rows(w) and len(w.ex.live()) == 1


def test_estimate_skips_a_price_that_cannot_be_read(world, monkeypatch):
    w = world
    waiting(w)
    read = w.conn.get_symbol_ticker
    monkeypatch.setattr(w.conn, "get_symbol_ticker", lambda s: read(s) if w.ex.pos.get(LONG) else 1 / 0)   # cai logo depois do fechamento
    tick(w, 101.0, 3)
    assert len(rows(w)) == 1 and w.r.targets.stats["market"] == 1 and w.r.targets.stats["missed"] == 0


def test_switch_off_sends_nothing_new(monkeypatch, tmp_path):
    w = build(monkeypatch, tmp_path, on=False)
    tick(w, 100.0, 3)
    for p in (100.8, 100.95, 101.0, 101.0, 100.0, 98.4, 97.0):
        tick(w, p)
    assert rows(w) and not any(b.get("orderType") == "limit" for _, b in w.ex.calls)
    assert not {"cancel-order", "close-positions", "batch-cancel-orders"} & paths(w)
    after_close = [q for p, q in w.ex.calls if p == "orders-pending"]
    assert len(after_close) == len(rows(w)) and not any("status" in q for q in after_close)   # só a limpeza de sempre, depois de fechar


# ───────────── a ordem some quando deixa de valer ─────────────
def test_order_leaves_when_the_price_goes_away_and_the_ladder_goes_on(world):
    w = world
    near(w)
    tick(w, 100.5)
    assert len(w.ex.live()) == 1                                    # 0,5% do alvo: ainda espera
    tick(w, 100.3)
    assert not w.ex.live() and not rows(w)
    tick(w, 98.4)
    leg = w.r.pairs[ADA].legs["LONG"]
    assert leg.level == 2 and w.ex.pos[LONG][1] == pytest.approx(leg.qty)
    tick(w, round(leg.avg * 1.01, 2) - 0.1)
    (o,) = w.ex.live()
    assert o["size"] == pytest.approx(leg.qty) and float(o["price"]) == pytest.approx(leg.avg * 1.01, abs=0.01) and float(o["price"]) >= leg.avg * 1.01 - 1e-9


@pytest.mark.parametrize("slow", [0, 2, 99])
def test_a_step_never_opens_over_a_resting_order(monkeypatch, world, slow):
    w = world
    near(w)
    monkeypatch.setattr(config, "MARTINGALE_STEP_PERCENT", 0.1)     # força o degrau com a ordem ainda parada
    w.r.pairs[ADA].legs["LONG"].last_fill = 101.5
    w.ex.slow_cancel, qty = slow, w.ex.pos[LONG][1]
    tick(w, 100.8)
    if slow == 99:                                                  # cancelamento sem confirmação: o degrau espera
        assert w.ex.pos[LONG][1] == qty
        w.ex.slow_cancel = 0
        for o in w.ex.live():
            o["dying"] = 0
        tick(w, 100.8)
    assert w.ex.pos[LONG][1] > qty
    assert all(o["size"] == pytest.approx(w.ex.pos[LONG][1]) for o in w.ex.live())


def test_closing_one_side_keeps_the_order_of_the_other(world):
    w = world
    near(w)
    w.bot.close_position_manual(ADA, side="SHORT")
    assert [o["posSide"] for o in w.ex.live()] == ["long"] and SHORT not in w.ex.pos


def test_turning_off_cancels_and_goes_back_to_market(world):
    w = world
    near(w)
    w.on = False
    w.clock.sleep(31)
    tick(w, 100.8)
    assert not w.ex.live() and w.conn.target_orders() == {}
    tick(w, 101.05)
    (row,) = rows(w)
    assert row["exit_price"] == pytest.approx(101.05)


# ───────────── nenhum outro fechamento fica preso na ordem ─────────────
@pytest.mark.parametrize("rule", RULES)
@pytest.mark.parametrize("how", ["stop", "manual", "fechar tudo", "stop com cancelamento lento"])
def test_every_other_close_gets_the_whole_position(world, rule, how):
    w = world
    near(w)
    w.ex.rule = rule
    if how.startswith("stop"):
        w.ex.slow_cancel = 2 if "lento" in how else 0
        w.r.stop_usdt, w.r.stop_pct = 0.0, 5.0
        w.r._follow_sheet = lambda *a, **k: False
        w.r.peak = 5000.0
        tick(w)
        tick(w)
        assert w.bot.paused and w.ex.pos == {}
        assert "FALHARAM" not in str(w.bot.telegram.send_message.call_args_list)
    elif how == "manual":
        assert w.bot.close_position_manual(ADA, side="LONG") is True
        assert LONG not in w.ex.pos
    else:
        assert w.bot.execution_engine.close_all_for_daily_target("teste") == "" and w.ex.pos == {}
    assert not w.ex.live()


def test_no_new_order_while_the_panel_is_closing_the_leg(world):
    w = world
    tick(w, 100.0, 3)
    w.bot.closing_keys.add(LONG)
    tick(w, 100.8)
    assert not w.ex.live()
    w.bot.closing_keys.discard(LONG)
    tick(w, 100.8)
    assert len(w.ex.live()) == 1


def test_manual_close_that_finds_the_order_already_filled_books_it_once(world):
    w = world
    near(w)
    w.ex.price(101.05)                                              # preencheu, e o robô ainda não viu
    assert LONG not in w.ex.pos
    assert w.bot.close_position_manual(ADA, side="LONG") is True
    assert rows(w)[0]["close_reason"] == "Martingale TP nível 1" and w.ex.calls[-1][0] != "place-order"
    tick(w, None, 2)
    assert [r["leg"] for r in rows(w)] == [LONG] and w.r.targets.stats["fills"] == 1


@pytest.mark.parametrize("rule", RULES)
def test_forgotten_order_does_not_leave_part_of_the_position_open(world, rule):
    """O registro se perdeu com a ordem viva e cobrindo só parte da perna: a Bitget fecharia o resto sem erro nenhum."""
    w = world
    near(w)
    w.conn._target_orders.clear()
    w.ex.live()[0]["size"] = round(w.ex.pos[LONG][1] / 2, 3)
    w.on, w.r.targets.armed, w.ex.rule = False, False, rule
    w.r.targets.switch.on = False
    tick(w, 101.0)
    assert LONG not in w.ex.pos and not w.ex.live()
    assert len(rows(w)) == 1 and rows(w)[0]["pnl_gross"] == pytest.approx(rows(w)[0]["qty"] * 1.0)


def test_orders_of_the_owner_are_never_touched_by_the_cleanup(world):
    w = world
    tick(w, 100.0, 3)
    w.ex._place_order({"symbol": ADA, "size": "0.010", "side": "buy", "tradeSide": "close", "orderType": "limit", "force": "post_only", "price": "130", "clientOid": "minha"})
    assert w.conn.cancel_forgotten_targets() == 0
    assert w.conn._forgotten_target(ADA, "LONG") is False and len(w.ex.live(ours=False)) == 1


# ───────────── corretora com problema ─────────────
def test_lost_answer_when_placing_is_found_by_its_own_id(world):
    w = world
    tick(w, 100.0, 3)
    w.ex.lost = {"place-order"}
    tick(w, 100.8)
    w.ex.lost = set()
    assert len(w.ex.live()) == 1 and w.conn.target_order(ADA, "LONG")["oid"] == ""
    tick(w, 100.8)
    assert len(w.ex.live()) == 1 and w.conn.target_order(ADA, "LONG")["state"] == "live"
    tick(w, 101.05)
    assert len(rows(w)) == 1 and w.r.targets.stats["fills"] == 1


def test_order_that_never_arrived_is_dropped_and_tried_again(world):
    w = world
    tick(w, 100.0, 3)
    w.ex.down = {"place-order"}
    tick(w, 100.8)
    w.ex.down = set()
    assert not w.ex.live() and w.conn.target_order(ADA, "LONG")
    tick(w, 100.8, 6)
    assert len(w.ex.live()) == 1


def test_no_network_at_the_target_neither_sells_twice_nor_forgets_the_order(world):
    w = world
    near(w)
    w.ex.down = {"cancel-order", "detail", "place-order"}
    tick(w, 101.0, 6)
    assert LONG in w.ex.pos and not rows(w) and len(w.ex.live()) == 1
    w.ex.down = set()
    tick(w, 101.0, 4)                                             # a rede voltou: ainda vale a espera da ordem
    assert LONG not in w.ex.pos and not w.ex.live() and len(rows(w)) == 1


def test_fill_that_cannot_be_checked_waits_and_keeps_the_real_result(world):
    w = world
    near(w)
    qty = w.ex.pos[LONG][1]
    w.ex.down = {"detail"}
    tick(w, 101.05, 3)
    assert not rows(w) and LONG not in w.ex.pos                     # nem registro com preço aproximado, nem base nova
    w.ex.down = set()
    tick(w, 101.3)
    (row,) = rows(w)
    assert row["close_reason"] == "Martingale TP nível 1" and row["exit_price"] == pytest.approx(101.0)
    assert row["pnl_gross"] == pytest.approx(qty) and w.ex.pos[LONG][0] == pytest.approx(101.3)


def test_order_that_stays_unreadable_falls_back_to_the_usual_confirmation(world):
    w = world
    near(w)
    w.ex.down = {"detail", "cancel-order"}
    tick(w, 101.05, 14)                                             # passou de FILLED_S: fecha pelos fills, como qualquer fechamento por fora
    assert [r["leg"] for r in rows(w)] == [LONG]
    assert LONG not in w.ex.pos                                     # sem confirmar o fim da ordem, a base nova espera
    w.ex.down = set()
    tick(w, 101.05)
    assert LONG in w.ex.pos and w.conn.target_orders() == {} and len(rows(w)) == 1


def test_partial_fill_that_cannot_be_read_still_books_the_whole_leg(world):
    w = world
    w.ex.touch = 0.4
    near(w)
    qty = w.ex.pos[LONG][1]
    w.ex.down = {"detail"}
    tick(w, 101.0)
    (row,) = rows(w)
    assert LONG not in w.ex.pos and row["pnl_gross"] == pytest.approx(qty * 1.0)


def test_too_many_requests_is_not_read_as_order_gone(world):
    w = world
    near(w)
    w.ex.busy = {"cancel-order", "detail", "orders-pending"}
    order = w.conn.release_target_order(ADA, "LONG")
    assert order["state"] == "sent" and w.conn.target_order(ADA, "LONG") and len(w.ex.live()) == 1
    w.ex.busy = {"cancel-order", "detail"}                          # a lista de pendentes responde, e a ordem está nela
    assert w.conn.release_target_order(ADA, "LONG")["state"] == "sent" and len(w.ex.live()) == 1
    w.ex.busy = set()
    assert w.conn.release_target_order(ADA, "LONG")["state"] == "canceled" and not w.ex.live()


# ───────────── restart ─────────────
def test_restart_keeps_the_order_and_recognizes_a_fill_made_meanwhile(world):
    w = world
    near(w)
    saved = json.load(open(w.tmp / "state.json", encoding="utf-8"))["martingale_target_orders"]
    assert saved["on"] is True and list(saved["orders"]) == [LONG]
    boot(w)
    tick(w, 100.8)
    assert len(w.ex.live()) == 1                                    # a mesma, sem duplicar
    boot(w)
    w.ex.price(101.05)                                              # preencheu com o robô parado
    tick(w, 101.05, 2)
    (row,) = rows(w)
    assert row["leg"] == LONG and row["exit_price"] == pytest.approx(101.0)


def test_restart_cancels_an_order_the_state_never_saw(world):
    w = world
    near(w)
    path = w.tmp / "state.json"
    state = json.load(open(path, encoding="utf-8"))
    state["martingale_target_orders"]["orders"] = {}
    path.write_text(json.dumps(state), encoding="utf-8")
    old = w.ex.live()[0]
    boot(w)
    tick(w, 100.8)
    assert old["state"] == "canceled" and len(w.ex.live()) == 1


def test_old_state_and_broken_hooks_never_stop_the_tick(world, monkeypatch):
    w = world
    near(w)
    monkeypatch.setattr(w.conn, "target_order", lambda *_a: 1 / 0)
    tick(w, 100.9)
    monkeypatch.undo()


def test_exchange_without_the_feature_keeps_working():
    r = SimpleNamespace(bot=SimpleNamespace(exchange=object()), pairs={})
    from trading_bot.core.martingale_target import TargetOrders
    t = TargetOrders(r, lambda: SimpleNamespace(account_target_order=lambda _i: True), 1)
    t.sync()
    t.follow(ADA, SimpleNamespace(side="LONG", qty=1.0), 1.0, 100.9, 101.0)
    assert t.clear(ADA, "LONG") and t.settle({LONG: {"symbol": ADA, "side": "LONG"}}) == [] and not t.armed
    assert t.payload()["on"] is True and t.payload()["supported"] is False and t.state()["orders"] == {}


def test_gap():
    assert gap_pct(100.0, "LONG", 101.0) == pytest.approx(1.0) and gap_pct(100.0, "SHORT", 99.0) == pytest.approx(1.0)
    assert gap_pct(102.0, "LONG", 101.0) < 0


# ───────────── preços, falhas e reinícios ao acaso ─────────────
@pytest.mark.parametrize("on, wait", [(False, 8.0), (True, 0.0), (True, 8.0)])
@pytest.mark.parametrize("seed", range(6))
def test_a_reached_target_always_closes(monkeypatch, tmp_path, seed, on, wait):
    """Bateu no alvo, a perna fecha naquele ciclo, e nunca abaixo do alvo. Com a espera, em até 3 ciclos, mesmo que o preço volte."""
    w = build(monkeypatch, tmp_path, on=on, balance=100_000.0)
    monkeypatch.setattr(config, "MARTINGALE_MAX_LEVELS", 5)
    monkeypatch.setattr(config, "MARTINGALE_TARGET_ORDER_WAIT_SECONDS", wait)
    rnd, p, since, waits = random.Random(seed), 100.0, {}, 0
    for i in range(500):
        p = round(p * (1 + rnd.gauss(0, 0.0022)), 1 if seed % 2 else 2)   # passo grosso: o preço para em cima do alvo mais vezes
        tick(w, p)
        for key in list(since):
            if since[key][1] != w.ex.pos.get(key):
                del since[key]
        for key, (avg, qty) in w.ex.pos.items():
            side = key.rsplit("_", 1)[1]
            if key in since or mg.tp_hit(p, side, mg.tp_price(avg, side, 1.0)):
                first, _ = since.setdefault(key, (i, (avg, qty)))
                waits += 1
                assert on and wait and i - first < 3
    closes = rows(w)
    assert len(closes) > 5 and all(r["close_reason"].startswith("Martingale TP") for r in closes)
    if not wait or not on:
        assert not waits
        for r in closes:
            entry = r["exit_price"] - r["pnl_gross"] / r["qty"] * (1 if r["leg"] == LONG else -1)
            assert r["pnl_gross"] / r["qty"] >= entry * 0.01 - 1e-6
    assert all(r["pnl_gross"] > 0 for r in closes) and (w.r.targets.stats["fills"] > 0) is on


@pytest.mark.parametrize("seed", range(24))
def test_random_market_never_loses_track_of_a_position(monkeypatch, tmp_path, seed):
    rnd = random.Random(seed)
    w = build(monkeypatch, tmp_path, balance=100_000.0)
    w.ex.rule = RULES[seed % 3]
    monkeypatch.setattr(config, "MARTINGALE_TARGET_ORDER_WAIT_SECONDS", 8.0 if seed % 4 else 0.0)
    monkeypatch.setattr(config, "MARTINGALE_MAX_LEVELS", 5)
    p = 100.0
    for i in range(700):
        p = round(max(20.0, p * (1 + rnd.gauss(0, 0.0022))), 2)
        w.ex.touch = rnd.choice([0, 0, 0.3, 1.0])
        w.ex.slow_cancel = rnd.choice([0, 0, 0, 1, 2])
        bad = rnd.random()
        w.ex.lost = {rnd.choice(["place-order", "cancel-order"])} if bad < 0.02 else set()
        w.ex.down = {rnd.choice(["detail", "cancel-order", "orders-pending", "fills"])} if 0.02 <= bad < 0.05 else set()
        w.ex.price(round(p * (1 + rnd.gauss(0, 0.0015)), 2))          # entre dois ticks o preço também anda
        tick(w, p)
        if rnd.random() < 0.01:
            boot(w)
        if rnd.random() < 0.005:
            w.on = not w.on
        held = {k: q for k, (_, q) in w.ex.pos.items()}
        for o in w.ex.live():                                       # no máximo uma por perna, e nunca maior que ela
            assert o["size"] - o["baseVolume"] <= held[f"{o['symbol']}_{o['posSide'].upper()}"] + 1e-9
        assert len({o["posSide"] for o in w.ex.live()}) == len(w.ex.live())
    w.ex.lost, w.ex.down, w.ex.touch, w.ex.slow_cancel, w.on = set(), set(), 0, 0, False
    w.clock.sleep(700)
    tick(w, p, 8)
    assert not w.ex.live() and w.conn.target_orders() == {}
    legs = w.r.pairs[ADA].legs
    for key, (avg, qty) in w.ex.pos.items():                        # o que o robô acha que tem é o que há na corretora
        assert legs[key.rsplit("_", 1)[1]].qty == pytest.approx(qty) and legs[key.rsplit("_", 1)[1]].avg == pytest.approx(avg)
    closes = len([1 for r in rows(w)])
    real = len(_round_trips(w.ex.fills))
    assert closes == real and closes > 5                            # cada rodada fechada registrada uma vez
    reconcile_recent_pnl(w.bot)
    booked, paid = sum(r["pnl_gross"] for r in rows(w)), sum(_round_trips(w.ex.fills))
    assert booked == pytest.approx(paid, abs=0.011)                 # a conciliação não mexe em diferença de até um centavo


def _round_trips(fills):
    """Ganho bruto de cada rodada inteira (da base até zerar), pelos fills da corretora."""
    open_, gross, out = {}, {}, []
    for f in fills:
        key, q = f["side"], float(f["baseVolume"])
        open_[key] = round(open_.get(key, 0.0) + (q if f["tradeSide"] == "open" else -q), 9)
        gross[key] = gross.get(key, 0.0) + float(f["profit"])
        if open_[key] <= 1e-9:
            out.append(gross.pop(key))
    return out
