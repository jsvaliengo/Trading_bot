"""Leitura de posições vazia (ou sem um lado) com sucesso e a posição viva na corretora: o robô não pode largar nem
dobrar a posição, e fechamento de verdade segue reconhecido. Usa monitor, engine, ledger, state e runner de verdade."""
from __future__ import annotations

import importlib
import inspect
import json
import os
import random
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from trading_bot.core import bot as bot_module
from trading_bot.core import martingale as mg
from trading_bot.core import position_tracker
from trading_bot.core.bot import TradingBot
from trading_bot.core.config import config
from trading_bot.core.trade_store import TradeStore
from trading_bot.infra.bitget_client import BitgetApiError
from trading_bot.services.pnl_reconciler import leg_closed
from trading_bot.web.data import collect_positions

TICK_S = 3.0
FEE = 0.0006


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def sleep(self, s):
        self.t += s


class Exchange:
    """Corretora em hedge com fills. `blind(chave)` esconde posições só da LEITURA; a posição e os fills são reais."""
    account_read_error = None

    def __init__(self, clock, balance=1000.0, symbols=("ADA", "BNB", "TRX", "XRP")):
        self.clock, self.wallet = clock, balance
        self.prices = {s + "USDT": 100.0 for s in symbols}
        self.pos, self.fills, self.orders, self.realized, self.missing_symbols = {}, [], [], {}, set()
        self.blind = lambda _key: False
        self.fills_error = None
        self.fills_calls = 0
        self.runner = None
        self.doubled = []         # base aberta em cima de posição viva
        self.last_order_error = None
        self.false_gone = lambda _key: False   # 22002 com a posição viva
        self.refuse = lambda _key: False   # ordem de fechar recusada (falta de resposta, limite), sem dizer que a posição não existe

    # ---- posição real
    def _fill(self, sym, side, opening, qty, own=True):
        key, px = f"{sym}_{side}", self.prices[sym]
        avg, held = self.pos.get(key, (0.0, 0.0))
        gross = 0.0
        if opening:
            self.pos[key] = mg.add_fill(avg, held, px, qty)
        else:
            gross = (px - avg) * qty * (1 if side == "LONG" else -1)
            self.pos[key] = (avg, held - qty)
            if held - qty <= 1e-9:
                del self.pos[key]
            if own:
                self.realized[key] = {"gross": gross, "exit_price": px, "qty": qty}
        self.wallet += gross - px * qty * FEE
        self.fills.append({"id": len(self.fills), "symbol": sym, "time": int(self.clock.t * 1000), "price": px, "qty": str(qty),
                           "realizedPnl": gross, "commission": px * qty * FEE, "positionSide": side,
                           "side": "BUY" if opening == (side == "LONG") else "SELL"})
        return {"orderId": len(self.fills), "avgPrice": str(px), "executedQty": str(qty)}

    def close_outside(self, key):
        """Fechou sem ordem do robô: dono no app, liquidação."""
        sym, side = key.rsplit("_", 1)
        self._fill(sym, side, False, self.pos[key][1], own=False)

    # ---- API que o robô usa
    def _pnl(self, key):
        (avg, qty), sym = self.pos[key], key.rsplit("_", 1)[0]
        return (self.prices[sym] - avg) * qty * (1 if key.endswith("LONG") else -1)

    def get_open_positions(self, force_refresh=False):
        return [{"symbol": k.rsplit("_", 1)[0], "side": k.rsplit("_", 1)[1], "entry_price": avg, "quantity": qty,
                 "unrealized_pnl": self._pnl(k), "mark_price": self.prices[k.rsplit("_", 1)[0]]}
                for k, (avg, qty) in list(self.pos.items()) if not self.blind(k)]

    def get_account_trades(self, symbol, start_time, end_time, limit=1000):
        self.fills_calls += 1
        if self.fills_error:
            raise self.fills_error
        return [dict(f) for f in self.fills if f["symbol"] == symbol and start_time <= f["time"] <= end_time]

    def get_income_history(self, income_type=None, limit=100, symbol=None, start_time=None, raise_errors=False):
        if income_type != "REALIZED_PNL":
            return []
        return [{"incomeType": "REALIZED_PNL", "symbol": f["symbol"], "time": f["time"], "income": str(f["realizedPnl"])}
                for f in self.fills if f["symbol"] == symbol and f["time"] >= start_time and f["realizedPnl"]]

    def pop_realized_close(self, symbol, side, since_ms=None):
        return self.realized.pop(f"{symbol}_{side}", None)

    def place_market_order(self, symbol, side, position_side, quantity, whole=False):
        key = f"{symbol}_{position_side}"
        opening = (side == "BUY") == (position_side == "LONG")
        self.whole = whole
        self.last_order_error = None if opening else BitgetApiError("429", "Too many requests", "/order") if self.refuse(key) \
            else None if key in self.pos and not self.false_gone(key) else BitgetApiError("22002", "No position to close", "/order")
        if self.last_order_error:
            return None
        self.orders.append((int(self.clock.t), key, "open" if opening else "close", quantity))
        if opening and key in self.pos and self.runner.pairs[symbol].legs[position_side].level == 0:
            self.doubled.append(key)
        return self._fill(symbol, position_side, opening, quantity)

    def close_position(self, symbol, side):      # como a Bitget: lê as posições antes de fechar
        for p in self.get_open_positions(force_refresh=True):
            if (p["symbol"], p["side"]) == (symbol, side):
                return self.place_market_order(symbol, "SELL" if side == "LONG" else "BUY", side, p["quantity"])
        return None

    def get_account_balance(self, force_refresh=False):
        return self.wallet

    get_available_balance = get_account_balance

    def get_account_info(self):
        pnl = sum(self._pnl(k) for k in self.pos)
        return {"wallet_balance": self.wallet, "unrealized_pnl": pnl, "margin_balance": self.wallet + pnl}

    def get_symbol_info(self, _s):
        return {"minNotional": 0.5, "quantityPrecision": 4, "pricePrecision": 4, "stepSize": 0.0001}

    def get_symbol_ticker(self, s):
        return {"price": str(self.prices[s])}

    def get_current_price(self, s):
        return self.prices[s]

    def get_daily_pnl_from_binance(self, force_refresh=False):
        return {"total": 0.0}

    def set_hedge_mode(self):
        return True

    def set_leverage(self, *_a):
        return True

    def cancel_open_orders(self, _s):
        return True


@pytest.fixture
def world(monkeypatch, tmp_path):
    return build_world(monkeypatch, tmp_path)


def build_world(monkeypatch, tmp_path, pairs=("ADA",), auto=False, balance=1000.0):
    clock = Clock()
    monkeypatch.setattr(time, "time", lambda: clock.t)
    monkeypatch.setattr(time, "monotonic", lambda: clock.t)
    monkeypatch.setattr(time, "sleep", clock.sleep)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.t, tz)

    monkeypatch.setattr(bot_module, "datetime", FakeDatetime)
    monkeypatch.setattr(position_tracker, "datetime", FakeDatetime)
    for name, value in dict(STRATEGY="martingale_hedge", MARTINGALE_AUTO_PAIRS=auto, MARTINGALE_FOLLOW_SHEET=False,
                            MARTINGALE_FIRST_ORDER_USDT=5.0, MARTINGALE_FIRST_ORDER_IS_NOTIONAL=True, MARTINGALE_LEVERAGE=20,
                            MARTINGALE_MAX_LEVELS=9, MARTINGALE_STEP_PERCENT=1.5, MARTINGALE_TP_PERCENT=1.0, MARTINGALE_MULTIPLIER=2.0,
                            MARTINGALE_STOP_LOSS_USDT=600.0, MARTINGALE_MIN_ADD_INTERVAL_SECONDS=60, MARKET_BREAKER_ENABLED=False,
                            MARTINGALE_DRAIN_PAIRS=[], PAIR_BLACKLIST=[], TRADING_PAIRS=[], AUTO_SELECT_PAIRS=False,
                            USE_BINANCE_STRATEGY=False, USE_TRAILING_STOP=False, TRADE_DB_PATH="", SIMULATED_BALANCE_USD=0.0,
                            STATE_FILE_PATH=str(tmp_path / "state.json")).items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(mg, "_platform_store", lambda: SimpleNamespace(
        account_profile=lambda _i: "aggressive", account_blocked=lambda _i: [], account_blocked_all=lambda _i: False,
        account_start_coins=lambda _i: list(pairs)))
    monkeypatch.setattr(mg, "strategy_universe", lambda _ex: ["ADA", "BNB", "TRX", "XRP"])
    w = SimpleNamespace(clock=clock, ex=Exchange(clock, balance), tmp=tmp_path)
    w.store = TradeStore(str(tmp_path / "trades.db"))
    boot(w)
    return w


def boot(w):
    """Processo novo: state do disco, setup da corretora e start() do runner."""
    b = TradingBot.__new__(TradingBot)
    b._init_runtime_state()
    b.exchange, b.trade_store, b._state_file_path, b.paused, b.kill_switch = w.ex, w.store, str(w.tmp / "state.json"), False, None
    b.telegram, b.risk_manager, b._resolve_strategy_context = MagicMock(), MagicMock(), lambda _s: {"name": "primary"}
    b.update_commission_rates = lambda: None
    b._reload_strategy_profiles = b._sync_strategy_profiles_with_trading_pairs = lambda *a, **k: None
    b._sync_ws_subscriptions = lambda *a, **k: None
    b.get_taker_fee_rate = lambda: FEE
    b._loaded_initial_capital = None
    if os.path.exists(b._state_file_path):
        b.load_state()
    b.setup_exchange()
    assert b.martingale.start()
    w.bot, w.r, w.ex.runner = b, b.martingale, b.martingale
    return b


def tick(w, n=1):
    for _ in range(n):
        w.clock.sleep(TICK_S)
        w.bot.monitor_positions()
        w.r.tick()


def closed(w):
    return w.store._conn.execute("SELECT symbol || '_' || side, pnl_gross, close_reason FROM trades WHERE status='closed' ORDER BY id").fetchall()


ALL = lambda _k: True                             # noqa: E731
KEYS = ["ADAUSDT_LONG", "ADAUSDT_SHORT"]


# ───────────── leitura vazia com a posição viva ─────────────
@pytest.mark.parametrize("state", ["normal", "drenando", "trocar pendente", "pausado", "sem crédito"])
@pytest.mark.parametrize("blind", [ALL, lambda k: k == "ADAUSDT_LONG"], ids=["tudo vazio", "falta um lado"])
@pytest.mark.parametrize("reads", [1, 2, 20])
def test_live_position_survives_empty_reads(world, state, blind, reads):
    w = world
    tick(w)
    assert sorted(w.ex.pos) == KEYS
    if state == "drenando":
        mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    elif state == "trocar pendente":
        mg.set_pair_swap(w.bot, "ADAUSDT", "BNBUSDT", "teste")
    elif state == "pausado":
        w.bot.paused = True
    elif state == "sem crédito":
        w.bot.allow_new_cycles = False
    before, orders = dict(w.ex.pos), len(w.ex.orders)
    w.ex.blind = blind
    tick(w, reads)
    w.ex.blind = lambda _k: False
    tick(w)
    assert list(w.r.pairs) == ["ADAUSDT"] and w.ex.pos == before and len(w.ex.orders) == orders
    assert [leg.level for leg in w.r.pairs["ADAUSDT"].legs.values()] == [1, 1]
    assert closed(w) == []                                       # nada registrado, nada a cobrar de créditos
    w.ex.prices["ADAUSDT"] = 101.2                               # e o alvo segue valendo
    tick(w)
    assert "ADAUSDT_LONG" not in w.ex.pos and [c[0] for c in closed(w)] == ["ADAUSDT_LONG"]


def test_empty_read_only_in_the_runner_or_only_in_the_monitor(world):
    w = world
    tick(w)
    mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    for monitor_blind, runner_blind in ((True, False), (False, True)) * 3:
        w.clock.sleep(TICK_S)
        w.ex.blind = lambda _k, b=monitor_blind: b
        w.bot.monitor_positions()
        w.ex.blind = lambda _k, b=runner_blind: b
        w.r.tick()
    assert list(w.r.pairs) == ["ADAUSDT"] and len(w.ex.orders) == 2 and closed(w) == []


@pytest.mark.parametrize("same_qty", [False, True])
def test_previous_cycle_close_is_not_proof_for_the_new_base(world, same_qty):
    """Alvo (ou Fechar no painel, com a base nova do mesmo tamanho), base nova e leitura vazia em seguida, com o fill da base ainda fora da consulta."""
    w = world
    tick(w)
    if same_qty:
        assert w.bot.close_position_manual("ADAUSDT", side="LONG")
    else:
        w.ex.prices["ADAUSDT"] = 101.2
    tick(w, 1 if same_qty else 2)                                # LONG fechada e reaberta
    assert len(closed(w)) == 1 and "ADAUSDT_LONG" in w.ex.pos
    reopened = w.ex.fills.pop()
    assert (reopened["positionSide"], reopened["side"]) == ("LONG", "BUY")
    orders, w.ex.blind = len(w.ex.orders), ALL
    tick(w, 3)
    assert len(w.ex.orders) == orders and len(closed(w)) == 1 and w.ex.doubled == []


def test_partial_manual_reduction_is_not_a_close(world):
    w = world
    tick(w)
    w.ex._fill("ADAUSDT", "LONG", False, round(w.ex.pos["ADAUSDT_LONG"][1] * 0.4, 4), own=False)
    w.ex.blind = ALL
    tick(w, 5)
    assert closed(w) == [] and "ADAUSDT_LONG" in w.bot.known_positions


# ───────────── fechamento de verdade ─────────────
def test_target_close_reopens_on_the_next_tick_without_asking_for_fills(world):
    w = world
    tick(w)
    w.ex.prices["ADAUSDT"] = 101.2
    tick(w)
    assert "ADAUSDT_LONG" not in w.ex.pos
    tick(w)
    assert "ADAUSDT_LONG" in w.ex.pos and w.ex.fills_calls == 0


def test_manual_close_on_the_panel_reopens_on_the_next_tick(world):
    w = world
    tick(w)
    assert w.bot.close_position_manual("ADAUSDT", side="LONG")
    tick(w)
    assert "ADAUSDT_LONG" in w.ex.pos and w.ex.fills_calls == 0
    assert [(c[0], c[2]) for c in closed(w)] == [("ADAUSDT_LONG", "Manual (dashboard)")]


@pytest.mark.parametrize("draining", [False, True])
def test_close_in_the_exchange_app_is_recognized_on_the_next_tick(world, draining):
    w = world
    tick(w)
    w.ex.prices["ADAUSDT"] = 100.5
    if draining:
        mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    for key in KEYS:
        w.ex.close_outside(key)
    tick(w)
    assert sorted(c[0] for c in closed(w)) == KEYS and w.ex.fills_calls == 1    # 1 consulta para os dois lados
    tick(w)                                                                     # drenada zerada sai no tick seguinte
    assert (list(w.r.pairs), sorted(w.ex.pos)) == (([], []) if draining else (["ADAUSDT"], KEYS))


def test_liquidation_of_every_position_is_recognized(world):
    w = world
    tick(w)
    w.ex.prices["ADAUSDT"] = 90.0
    w.bot.paused = True
    for key in KEYS:
        w.ex.close_outside(key)
    tick(w)
    assert len(closed(w)) == 2 and w.bot.known_positions == {}
    assert all(leg.level == 0 for leg in w.r.pairs["ADAUSDT"].legs.values())


def test_failed_confirmation_keeps_the_position_and_does_not_hammer(world):
    w = world
    tick(w)
    w.ex.close_outside("ADAUSDT_LONG")
    w.ex.fills_error = ConnectionError("429")
    tick(w, 400)                                                 # 20 min, além do aviso
    assert closed(w) == [] and "ADAUSDT_LONG" in w.bot.known_positions
    assert w.ex.fills_calls <= 5 + 400 * TICK_S / bot_module.CLOSE_CONFIRM_FAIL_S
    w.ex.fills_error = None
    tick(w, int(bot_module.CLOSE_CONFIRM_FAIL_S / TICK_S) + 1)
    assert [c[0] for c in closed(w)] == ["ADAUSDT_LONG"]


def test_slow_confirmation_stops_at_the_budget(world):
    w = world
    w.bot.known_positions = {f"{s}USDT_LONG": {"symbol": f"{s}USDT", "side": "LONG", "entry_price": 1.0, "quantity": 1.0,
                                               "last_seen": datetime.fromtimestamp(w.clock.t)} for s in ("ADA", "BNB", "TRX", "XRP")}

    def slow(**_kw):
        w.ex.fills_calls += 1
        w.clock.sleep(20.5)                                      # 2 tentativas no timeout de 10 s
        raise TimeoutError

    w.ex.get_account_trades = slow
    w.bot.monitor_positions()
    assert w.ex.fills_calls == 1 and len(w.bot.known_positions) == 4


def test_one_slow_symbol_does_not_hold_the_others(world):
    """ADA no timeout: BNB e TRX fechadas no app são reconhecidas logo, e o tick não vive parado esperando a ADA."""
    w = world
    w.ex.prices.update(ADAUSDT=1.0, BNBUSDT=1.0, TRXUSDT=1.0)
    w.bot.known_positions = {f"{s}USDT_LONG": {"symbol": f"{s}USDT", "side": "LONG", "entry_price": 1.0, "quantity": 1.0,
                                               "last_seen": datetime.fromtimestamp(w.clock.t)} for s in ("ADA", "BNB", "TRX")}
    for s in ("BNB", "TRX"):
        w.ex.fills.append({"id": s, "symbol": f"{s}USDT", "time": int(w.clock.t * 1000) + 1, "price": 1.0, "qty": "1.0", "realizedPnl": 0.0,
                           "commission": 0.0, "positionSide": "LONG", "side": "SELL"})
    real, stalled = w.ex.get_account_trades, []

    def slow(symbol, **kw):
        if symbol == "ADAUSDT":
            stalled.append(20.5)
            w.clock.sleep(20.5)                                  # 2 tentativas no timeout de 10 s
            raise TimeoutError
        return real(symbol=symbol, **kw)

    w.ex.get_account_trades = slow
    start = w.clock.t
    for i in range(400):
        w.clock.sleep(TICK_S)
        w.bot.monitor_positions()
        if i == 1:
            assert list(w.bot.known_positions) == ["ADAUSDT_LONG"]
    assert len(stalled) > 2 and sum(stalled) / (w.clock.t - start) < 0.12


# ───────────── cegueira longa: a perna fica presa, avisa uma vez e o dono tem saída ─────────────
def _alerts(w):
    return [c.args[0] for c in w.bot.telegram.send_message.call_args_list if "não mostra esta posição" in c.args[0]]


@pytest.mark.parametrize("minutes", [11, 60])
@pytest.mark.parametrize("draining", [False, True])
def test_long_blindness_never_orders_nor_releases_the_pair(world, minutes, draining):
    w = world
    tick(w)
    if draining:
        mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    before, w.ex.blind = dict(w.ex.pos), ALL
    tick(w, int(minutes * 60 / TICK_S))
    assert w.ex.pos == before and len(w.ex.orders) == 2 and closed(w) == [] and list(w.r.pairs) == ["ADAUSDT"]
    assert len(_alerts(w)) == 2                                  # uma por perna, não por ciclo
    assert [p["unconfirmed"] for p in collect_positions(w.bot)] == [True, True]
    w.bot.save_state()
    boot(w)                                                      # reiniciar no meio não avisa de novo
    tick(w, int(660 / TICK_S))
    assert _alerts(w) == [] and len(w.ex.orders) == 2
    w.ex.blind = lambda _k: False
    tick(w)
    assert w.ex.pos == before and [leg.level for leg in w.r.pairs["ADAUSDT"].legs.values()] == [1, 1]
    assert [p["unconfirmed"] for p in collect_positions(w.bot)] == [False, False]
    w.ex.blind = ALL                                             # sumiu de novo: o prazo recomeça do zero
    tick(w, int(540 / TICK_S))
    assert _alerts(w) == []
    tick(w, int(120 / TICK_S))
    assert len(_alerts(w)) == 2 and len(w.ex.orders) == 2


def test_stuck_leg_is_released_by_a_close_in_the_app(world):
    w = world
    tick(w)
    w.ex.blind = ALL
    tick(w, int(660 / TICK_S))
    w.ex.close_outside("ADAUSDT_LONG")
    tick(w, 3)
    assert [c[0] for c in closed(w)] == ["ADAUSDT_LONG"]


def test_stuck_leg_is_released_by_a_close_on_the_panel(world):
    w = world
    tick(w)
    w.ex.blind = ALL
    tick(w, int(660 / TICK_S))
    w.ex.fills_error = ConnectionError("429")
    calls = w.ex.fills_calls
    while w.ex.fills_calls == calls:                             # a consulta de fills acabou de falhar e está em espera
        tick(w)
    w.ex.fills_error = None
    w.ex.prices["ADAUSDT"] = 100.5
    assert w.bot.close_position_manual("ADAUSDT", side="LONG")
    assert "ADAUSDT_LONG" not in w.ex.pos
    tick(w)
    (key, gross, _reason), = closed(w)
    assert key == "ADAUSDT_LONG" and gross == pytest.approx(w.ex.fills[2]["realizedPnl"])


def test_panel_close_out_of_the_read_includes_the_step_just_bought(world):
    w = world
    tick(w, 25)
    w.ex.prices["ADAUSDT"] = 98.4                                # degrau comprado depois da leitura do monitor
    tick(w)
    assert w.ex.pos["ADAUSDT_LONG"][1] > w.bot.known_positions["ADAUSDT_LONG"]["quantity"]
    w.ex.blind = ALL
    tick(w, 2)
    whole = w.r.pairs["ADAUSDT"].legs["LONG"].qty
    w.r.pairs["ADAUSDT"].legs["LONG"].qty -= 1e-15               # soma de floats: cortada no passo do contrato perderia um pedaço
    assert w.bot.close_position_manual("ADAUSDT", side="LONG") and "ADAUSDT_LONG" not in w.ex.pos
    assert w.ex.orders[-1][3] == round(whole, 8) and w.ex.whole
    tick(w)
    assert "ADAUSDT_LONG" in [c[0] for c in closed(w)]


def test_panel_close_of_a_position_that_is_really_gone_releases_it_without_inventing_pnl(world):
    w = world
    tick(w)
    mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    w.ex.pos.clear()                                             # sumiu e os fills não dizem nada
    tick(w, 5)
    w.ex.refuse = ALL
    assert w.bot.close_position_manual("ADAUSDT", side="LONG") is False      # recusa qualquer: segue presa
    w.ex.refuse = lambda _k: False
    tick(w, 20)
    assert sorted(w.bot.known_positions) == KEYS
    for side in ("LONG", "SHORT"):
        assert "não há posição" in w.bot.close_position_manual("ADAUSDT", side=side)
    w.ex.fills_error = ConnectionError("429")
    tick(w, int(bot_module.CLOSE_CONFIRM_GONE_S / TICK_S) + 10)  # sem resposta dos fills não larga, nem depois do prazo
    assert sorted(w.bot.known_positions) == KEYS
    w.ex.fills_error = None
    tick(w, int(bot_module.CLOSE_CONFIRM_FAIL_S / TICK_S) + 2)
    assert w.bot.known_positions == {} and closed(w) == [] and w.r.pairs == {}
    with pytest.raises(LookupError):
        w.bot.close_position_manual("ADAUSDT", side="LONG")


@pytest.mark.parametrize("late_s", [0, 45])
def test_panel_click_right_after_the_close_in_the_app_records_the_real_pnl(world, late_s):
    """A corretora responde 22002 porque a posição acabou de fechar: o fill (às vezes atrasado) ainda registra o resultado."""
    w = world
    tick(w)
    w.ex.prices["ADAUSDT"] = 100.6
    w.ex.close_outside("ADAUSDT_LONG")
    fill = w.ex.fills[-1]
    if late_s:
        w.ex.fills.pop()
    assert "não há posição" in w.bot.close_position_manual("ADAUSDT", side="LONG")
    if late_s:
        tick(w, int(late_s / TICK_S))
        assert "ADAUSDT_LONG" in w.bot.known_positions
        w.ex.fills.append(fill)
    tick(w, 3)
    (key, gross, _reason), = closed(w)
    assert key == "ADAUSDT_LONG" and gross == pytest.approx(fill["realizedPnl"])
    assert sorted(f"{t['symbol']}_{t['side']}" for t in w.store.open_trades()) == sorted(w.ex.pos)


@pytest.mark.parametrize("module,name", [("bitget_client", "BitgetConnection"), ("okx_client", "OkxConnection"), ("binance_client", "BinanceConnection")])
def test_every_exchange_takes_the_order_sent_for_a_leg_out_of_the_read(module, name):
    client = getattr(importlib.import_module(f"trading_bot.infra.{module}"), name)
    inspect.signature(client.place_market_order).bind(None, symbol="A", side="SELL", position_side="LONG", quantity=1.0, whole=True)


def test_double_click_out_of_the_read_records_one_close(world):
    w = world
    tick(w)
    w.ex.blind = ALL
    tick(w)
    w.ex.prices["ADAUSDT"] = 100.6
    assert "0.05" in w.bot.close_position_manual("ADAUSDT", side="LONG")      # aviso: pode restar uma parte
    assert "não há posição" in w.bot.close_position_manual("ADAUSDT", side="LONG")   # 2º clique: 22002
    tick(w, 20)
    (key, gross, _reason), = closed(w)
    assert key == "ADAUSDT_LONG" and gross == pytest.approx(w.ex.fills[2]["realizedPnl"])


def test_false_no_position_answer_does_not_release_a_live_leg(world):
    w = world
    tick(w)
    w.ex.blind = w.ex.false_gone = ALL
    w.bot.close_position_manual("ADAUSDT", side="LONG")
    tick(w, 20)                                                  # 60 s de cegueira
    w.ex.blind = w.ex.false_gone = lambda _k: False
    tick(w, 3)
    assert w.ex.doubled == [] and len(w.ex.orders) == 2 and closed(w) == [] and sorted(w.ex.pos) == KEYS
    assert not w.bot.awaiting_close({"symbol": "ADAUSDT", "side": "LONG"})


def test_accepted_order_cancels_an_earlier_no_position_answer(world):
    """22002 falso e depois a ordem entra, com resto por o dono ter aumentado: o resto não pode ser largado pelo prazo."""
    w = world
    tick(w)
    w.ex.blind = w.ex.false_gone = ALL
    tick(w, 20)
    w.bot.close_position_manual("ADAUSDT", side="LONG")
    w.ex.false_gone = lambda _k: False
    w.ex._fill("ADAUSDT", "LONG", True, 0.03, own=False)
    assert "pode restar" in w.bot.close_position_manual("ADAUSDT", side="LONG")
    tick(w, int(bot_module.CLOSE_CONFIRM_GONE_S / TICK_S) + 5)
    assert "ADAUSDT_LONG" in w.bot.known_positions and w.ex.doubled == []


def test_close_out_of_the_read_never_sends_a_zero_size(world):
    w = world
    w.ex.blind = ALL
    tick(w)
    for leg in w.r.pairs["ADAUSDT"].legs.values():
        leg.reset()                                              # escada zerada por um stop
        leg.last_add_ts = w.clock.t
    assert w.bot.close_position_manual("ADAUSDT", side="LONG") and w.ex.orders[-1][3] == pytest.approx(0.05)


def test_insisting_on_the_panel_does_not_postpone_the_release(world):
    w = world
    tick(w)
    w.bot.paused = True
    w.ex.pos.clear()
    for _ in range(int(bot_module.CLOSE_CONFIRM_GONE_S / TICK_S) + 4):
        tick(w)
        if "ADAUSDT_LONG" in w.bot.known_positions:
            w.bot.close_position_manual("ADAUSDT", side="LONG")
    assert "ADAUSDT_LONG" not in w.bot.known_positions and closed(w) == []


def test_no_position_answer_is_forgotten_when_the_leg_is_seen_again(world):
    w = world
    tick(w)
    w.bot.known_positions["ADAUSDT_LONG"]["no_position_at"] = 0.0
    tick(w)
    w.ex.blind = ALL
    tick(w, 20)
    assert sorted(w.bot.known_positions) == KEYS and len(w.ex.orders) == 2


def test_part_left_after_a_close_out_of_the_read_stays_tracked(world):
    """O dono aumentou por fora durante a cegueira: o painel fecha o que conhece, e o resto não vira fechamento nem base nova."""
    w = world
    tick(w)
    w.ex.blind = ALL
    tick(w, 20)
    w.ex._fill("ADAUSDT", "LONG", True, 0.03, own=False)
    assert "pode restar" in w.bot.close_position_manual("ADAUSDT", side="LONG")
    tick(w, 20)
    assert closed(w) == [] and w.ex.doubled == [] and w.ex.pos["ADAUSDT_LONG"][1] == pytest.approx(0.03)
    w.ex.blind = lambda _k: False
    tick(w)
    assert w.bot.known_positions["ADAUSDT_LONG"]["quantity"] == pytest.approx(0.03)


@pytest.mark.parametrize("days,dropped", [(5.9, False), (6.1, True)])
def test_only_a_leg_last_seen_before_the_fills_window_is_dropped(world, days, dropped):
    w = world
    tick(w)
    w.bot.paused = True
    w.ex.pos.clear()
    w.bot.save_state()
    w.clock.sleep(days * 86400)
    windows, real = [], w.ex.get_account_trades
    w.ex.get_account_trades = lambda symbol, start_time, end_time: windows.append(end_time - start_time) or real(symbol, start_time, end_time)
    boot(w)
    w.bot.paused = True
    tick(w, int(590 / TICK_S))
    assert sorted(w.bot.known_positions) == KEYS                 # nem a antiga sai na 1ª leitura vazia
    tick(w, 10)
    assert (w.bot.known_positions == {}) is dropped and closed(w) == []
    assert max(windows) <= 6 * 86400 * 1000


# ───────────── quais fills provam o fechamento ─────────────
@pytest.mark.parametrize("share", [0.5, 0.6, 0.9])
@pytest.mark.parametrize("robot_off", [False, True])
def test_partial_reduction_already_read_is_not_proof_of_a_close(world, share, robot_off):
    w = world
    tick(w)
    if robot_off:
        w.bot.save_state()
    w.ex._fill("ADAUSDT", "LONG", False, round(w.ex.pos["ADAUSDT_LONG"][1] * share, 4), own=False)
    w.clock.sleep(0.01)
    if robot_off:
        boot(w)
    tick(w)                                                      # a leitura mostra a quantidade nova
    orders, w.ex.blind = len(w.ex.orders), ALL
    tick(w, 10)
    assert closed(w) == [] and len(w.ex.orders) == orders and w.ex.doubled == []
    w.ex.close_outside("ADAUSDT_LONG")                           # e o fechamento do resto vale
    tick(w, 3)
    assert [c[0] for c in closed(w)] == ["ADAUSDT_LONG"]


def test_close_during_the_read_that_showed_the_reduction_is_recognized(world):
    """A resposta com a quantidade menor demorou 300 ms; o resto fechou 200 ms antes de ela chegar."""
    w = world
    tick(w, 20)
    w.ex._fill("ADAUSDT", "LONG", False, 0.03, own=False)
    w.clock.sleep(0.01)
    real = w.ex.get_open_positions

    def slow(force_refresh=False):
        rows = real()
        w.clock.sleep(0.1)
        w.ex.close_outside("ADAUSDT_LONG")
        w.clock.sleep(0.2)
        return rows

    w.ex.get_open_positions = slow
    w.bot.monitor_positions()
    w.ex.get_open_positions = real
    tick(w)
    assert [c[0] for c in closed(w)] == ["ADAUSDT_LONG"]


def test_reduce_add_and_close_between_two_reads_is_a_close(world):
    w = world
    tick(w, 20)
    for opening, qty in ((False, 0.02), (True, 0.03), (False, 0.06)):
        w.clock.sleep(0.5)
        w.ex._fill("ADAUSDT", "LONG", opening, qty, own=False)
    assert "ADAUSDT_LONG" not in w.ex.pos
    tick(w)
    assert [c[0] for c in closed(w)] == ["ADAUSDT_LONG"]
    tick(w)
    assert sorted(f"{t['symbol']}_{t['side']}" for t in w.store.open_trades()) == sorted(w.ex.pos) == KEYS


def test_close_that_a_late_read_still_showed_as_open_is_recognized(world):
    """A leitura mostrou a posição até 20 s depois do fill de fechamento."""
    w = world
    tick(w, 20)
    late = w.ex.get_open_positions()
    w.ex.close_outside("ADAUSDT_LONG")
    w.clock.sleep(20)
    w.ex.get_open_positions, real = lambda force_refresh=False: late, w.ex.get_open_positions
    w.bot.monitor_positions()
    w.ex.get_open_positions = real
    tick(w)
    assert [c[0] for c in closed(w)] == ["ADAUSDT_LONG"]


@pytest.mark.parametrize("rows,expected", [
    ([("SELL", 10, 200)], True),
    ([("SELL", 4, 200), ("SELL", 6, 210)], True),
    ([("SELL", 9, 200)], False),
    ([("SELL", 10, 200), ("BUY", 10, 210)], False),              # fechou e reabriu
    ([("SELL", 10, 200), ("BUY", 5, 210), ("SELL", 5, 220)], True),
    ([("BUY", 10, 200), ("SELL", 10, 210)], False),              # aumentou e voltou ao que era
    ([("BUY", 6, 90), ("SELL", 10, 200)], True),                 # adição já lida na quantidade
    ([("BUY", 6, 90), ("SELL", 16, 200)], True),                 # adição que a leitura não trazia
    ([("SELL", 10, 40)], False),                                 # antes da janela
    ([("SELL", 10, 90)], True),                                  # leitura atrasada
])
def test_leg_closed(rows, expected):
    fills = [{"time": t, "qty": str(q), "side": side, "positionSide": "LONG"} for side, q, t in rows]
    other = [{"time": 200, "qty": "10", "side": "BUY", "positionSide": "SHORT"}]
    assert leg_closed(fills + other, "LONG", 10.0, 50, 100) is expected
    mirror = [{**f, "positionSide": "SHORT", "side": "SELL" if f["side"] == "BUY" else "BUY"} for f in fills]
    assert leg_closed(mirror, "SHORT", 10.0, 50, 100) is expected


# ───────────── guardas ─────────────
def test_key_being_closed_by_the_robot_is_not_checked_nor_recorded_twice(world):
    w = world
    tick(w)
    w.bot.closing_keys.add("ADAUSDT_LONG")
    w.ex.close_outside("ADAUSDT_LONG")
    w.bot.monitor_positions()
    assert w.ex.fills_calls == 0 and closed(w) == []
    w.bot.closing_keys.clear()
    real = w.ex.get_account_trades

    def close_starts_meanwhile(**kw):
        w.bot.closing_keys.add("ADAUSDT_LONG")
        return real(**kw)

    w.ex.get_account_trades = close_starts_meanwhile
    w.bot.monitor_positions()
    assert w.ex.fills_calls == 1 and closed(w) == [] and "ADAUSDT_LONG" in w.bot.known_positions


def test_unseen_leg_holds_the_slot_even_with_the_ladder_at_zero(monkeypatch, tmp_path):
    """Escada zerada (state sem as pernas) e posição viva fora da leitura: nem o dreno nem o ranking soltam o par."""
    w = build_world(monkeypatch, tmp_path, auto=True, balance=100.0)
    tick(w)
    w.ex.blind = ALL
    for leg in w.r.pairs["ADAUSDT"].legs.values():
        leg.reset()
    _rank(w, BNB="green", ADA="red")
    w.r.pairs["ADAUSDT"].since = 0.0
    tick(w, 2)
    assert list(w.r.pairs) == ["ADAUSDT"]
    mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    tick(w, 2)
    assert list(w.r.pairs) == ["ADAUSDT"] and len(w.ex.orders) == 2


# ───────────── reinício, stop de portfólio, fechar tudo ─────────────
def test_restart_during_the_empty_read(world):
    w = world
    tick(w)
    mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    w.ex.blind = ALL
    tick(w)
    w.bot.save_state()
    boot(w)
    tick(w, 3)
    assert list(w.r.pairs) == ["ADAUSDT"] and len(w.ex.orders) == 2
    w.ex.blind = lambda _k: False
    tick(w)
    assert [leg.level for leg in w.r.pairs["ADAUSDT"].legs.values()] == [1, 1] and closed(w) == []


def test_closed_while_the_robot_was_off_is_recorded_with_the_real_fill(world):
    w = world
    tick(w)
    w.bot.save_state()
    w.clock.sleep(3600)
    w.ex.prices["ADAUSDT"] = 100.4
    w.ex.close_outside("ADAUSDT_LONG")
    boot(w)
    tick(w)
    (key, gross, _reason), = closed(w)
    assert key == "ADAUSDT_LONG" and gross == pytest.approx(w.ex.fills[2]["realizedPnl"])


def test_portfolio_stop_with_a_leg_out_of_the_read_keeps_trying(world, monkeypatch):
    w = world
    monkeypatch.setattr(mg, "TRANSFER_CONFIRM_SECONDS", 0.0)
    tick(w)
    w.ex.wallet = 300.0                                          # cai $700 do pico: stop de $600
    w.ex.blind = w.ex.refuse = lambda k: k == "ADAUSDT_LONG"
    tick(w, 3)
    assert sorted(w.ex.pos) == ["ADAUSDT_LONG"] and w.bot.paused and w.r.stops == 0
    w.ex.blind = w.ex.refuse = lambda _k: False
    tick(w)
    assert w.ex.pos == {} and w.r.stops == 1 and w.bot.paused and not w.r._stop_pending


@pytest.mark.parametrize("blind", [ALL, lambda k: k == "ADAUSDT_LONG"], ids=["dois lados", "um lado"])
def test_portfolio_stop_closes_the_legs_out_of_the_read_at_once(world, monkeypatch, blind):
    w = world
    monkeypatch.setattr(mg, "TRANSFER_CONFIRM_SECONDS", 0.0)
    tick(w)
    w.ex.prices["ADAUSDT"] = 99.5
    w.ex.wallet, w.ex.blind = 300.0, blind
    tick(w, 2)
    assert w.ex.pos == {} and w.r.stops == 1 and w.bot.paused and not w.r._stop_pending
    tick(w, 20)
    assert w.bot.known_positions == {} and w.store.open_trades() == [] and len(closed(w)) == 2
    real = {f"ADAUSDT_{f['positionSide']}": pytest.approx(f["realizedPnl"]) for f in w.ex.fills[2:]}
    assert {c[0]: c[1] for c in closed(w)} == real


def test_portfolio_stop_does_not_take_a_false_no_position_answer_as_closed(world, monkeypatch):
    w = world
    monkeypatch.setattr(mg, "TRANSFER_CONFIRM_SECONDS", 0.0)
    tick(w)
    peak = w.r.peak
    w.ex.wallet, w.ex.blind, w.ex.false_gone = 300.0, ALL, ALL
    tick(w, 30)
    assert sorted(w.ex.pos) == KEYS and w.r._stop_pending and w.r.stops == 0 and w.bot.paused and w.r.peak == peak
    assert [leg.level for leg in w.r.pairs["ADAUSDT"].legs.values()] == [1, 1]
    w.ex.blind = w.ex.false_gone = lambda _k: False              # a leitura volta: fecha as duas e termina
    tick(w, 2)
    last = w.bot.telegram.send_message.call_args.args[0]
    assert w.ex.pos == {} and w.r.stops == 1 and not w.r._stop_pending and len(closed(w)) == 2 and "restou alguma parte" in last


@pytest.mark.parametrize("fills_known", [True, False])
def test_portfolio_stop_ends_when_the_positions_are_really_gone(world, monkeypatch, fills_known):
    """Com fill termina logo; sem fill nenhum, quando o prazo larga as pernas. Nunca em laço eterno."""
    w = world
    monkeypatch.setattr(mg, "TRANSFER_CONFIRM_SECONDS", 0.0)
    tick(w)
    w.ex.wallet = 300.0
    if fills_known:
        real = w.ex.place_market_order
        w.ex.place_market_order = lambda **k: [w.ex.close_outside(x) for x in list(w.ex.pos)] and None or real(**k)   # fecham no app antes da ordem
        w.ex.blind = ALL
    else:
        w.ex.pos.clear()
    tick(w, 1)
    assert w.r._stop_pending and w.r.stops == 0
    tick(w, 3)
    assert (w.r.stops == 1) is fills_known
    tick(w, int(bot_module.CLOSE_CONFIRM_GONE_S / TICK_S) + 5)
    orders = len(w.ex.orders)
    tick(w, 5)
    assert w.r.stops == 1 and not w.r._stop_pending and w.bot.known_positions == {} and len(w.ex.orders) == orders
    assert len(closed(w)) == (2 if fills_known else 0)


def _stop_with_a_blind_leg(w, monkeypatch):
    monkeypatch.setattr(mg, "TRANSFER_CONFIRM_SECONDS", 0.0)
    tick(w)
    w.ex.wallet = 300.0
    w.ex.blind = w.ex.refuse = lambda k: k == "ADAUSDT_LONG"
    tick(w, 3)
    assert sorted(w.ex.pos) == ["ADAUSDT_LONG"] and w.r._stop_pending


@pytest.mark.parametrize("restart", [False, True])
def test_pending_stop_finishes_even_with_the_balance_recovered(world, monkeypatch, restart):
    w = world
    _stop_with_a_blind_leg(w, monkeypatch)
    w.ex.wallet = 1000.0
    monkeypatch.setattr(mg.MartingaleRunner, "_stop_is_transfer", lambda *_a: True)   # não se reavalia o que já disparou
    if restart:                                                  # sem save explícito: o tick já gravou
        boot(w)
        w.bot.paused = True
    w.ex.blind = w.ex.refuse = lambda _k: False
    tick(w)
    assert w.ex.pos == {} and w.r.stops == 1 and w.bot.paused
    boot(w)
    assert not w.r._stop_pending


def test_state_without_the_pending_stop_key_loads(world):
    w = world
    tick(w)
    w.bot.save_state()
    path = w.tmp / "state.json"
    state = json.loads(path.read_text())
    del state["martingale_stop_pending"]
    path.write_text(json.dumps(state))
    boot(w)
    assert w.r._stop_pending is False


def test_pending_stop_does_not_end_while_the_order_is_refused(world, monkeypatch):
    w = world
    _stop_with_a_blind_leg(w, monkeypatch)
    w.ex.blind = lambda _k: False
    tick(w, 3)
    texts = [c.args[0] for c in w.bot.telegram.send_message.call_args_list]
    assert w.r.stops == 0 and w.r._stop_pending and not any("STOP DE PORTFÓLIO" in t for t in texts)
    w.ex.refuse = lambda _k: False
    tick(w)
    last = w.bot.telegram.send_message.call_args.args[0]
    assert w.r.stops == 1 and "Todas as posições estão fechadas" in last and "0 posição" not in last


def test_pending_stop_ends_when_the_owner_closes_the_leg(world, monkeypatch):
    w = world
    _stop_with_a_blind_leg(w, monkeypatch)
    w.ex.close_outside("ADAUSDT_LONG")
    tick(w, 3)
    last = w.bot.telegram.send_message.call_args.args[0]
    assert w.r.stops == 1 and not w.r._stop_pending and "0 posição" not in last and len(closed(w)) == 2


def test_close_all_on_an_empty_read_does_not_forget_the_position(world):
    w = world
    tick(w)
    w.bot.paused = True
    real = w.ex.get_open_positions
    reads = iter([real(), [], []])                               # vê as duas, e cada fechamento relê vazio
    w.ex.get_open_positions = lambda force_refresh=False: next(reads)
    left = w.bot._close_all_positions_daily_target("Close all via dashboard")
    w.ex.get_open_positions = real
    assert sorted(w.bot.known_positions) == KEYS and "ADAUSDT LONG, ADAUSDT SHORT" in left


@pytest.mark.parametrize("blind", [ALL, lambda k: k == "ADAUSDT_LONG"], ids=["dois lados", "um lado"])
def test_close_all_reaches_the_legs_out_of_the_read(world, blind):
    w = world
    tick(w)
    w.bot.paused, w.ex.blind, w.ex.refuse = True, blind, lambda k: k == "ADAUSDT_LONG"
    assert [f"{p['symbol']}_{p['side']}" for p in w.bot.unread_positions(w.ex.get_open_positions())] == [k for k in KEYS if blind(k)]
    assert w.bot._close_all_positions_daily_target("x") == "não fecharam: ADAUSDT LONG. Confira no app da corretora"
    w.ex.refuse = lambda _k: False
    tick(w)
    assert w.bot._close_all_positions_daily_target("x") == "" and w.ex.pos == {}
    assert len(w.ex.orders) == 4                                 # 2 bases e 1 fechamento por perna
    tick(w, 2)
    assert w.bot.known_positions == {}
    w.ex.get_open_positions = MagicMock(side_effect=ConnectionError("fora"))
    assert "não respondeu" in w.bot._close_all_positions_daily_target("x")


def test_close_all_does_not_say_closed_on_a_no_position_answer(world):
    from trading_bot.services.telegram_commands import TelegramCommandHandler
    w = world
    tick(w)
    w.bot.paused, w.ex.blind, w.ex.false_gone = True, ALL, ALL
    assert w.bot._close_all_positions_daily_target("x") == (
        "aguardando a corretora confirmar o fechamento: ADAUSDT LONG, ADAUSDT SHORT. Confira no app da corretora")
    handler = TelegramCommandHandler.__new__(TelegramCommandHandler)
    handler.bot, handler.config, handler.send_message = w.bot, SimpleNamespace(PANIC_GUARD_ENABLED=False), MagicMock()
    handler.cmd_close_all(["confirm"])
    text = handler.send_message.call_args.args[0]
    assert "0/2" in text and "aguardando a corretora" in text
    w.ex.refuse = ALL                                            # agora recusada: falha, sem repetir a perna como em espera
    assert w.bot._close_all_positions_daily_target("x") == "não fecharam: ADAUSDT LONG, ADAUSDT SHORT. Confira no app da corretora"


def test_telegram_closeall_reaches_the_legs_out_of_the_read(world):
    from trading_bot.services.telegram_commands import TelegramCommandHandler
    w = world
    tick(w, 25)
    w.ex.prices["ADAUSDT"] = 98.4                                # SHORT no alvo e um degrau na LONG depois da leitura do monitor
    tick(w)
    w.bot.paused, w.ex.blind = True, ALL
    handler = TelegramCommandHandler.__new__(TelegramCommandHandler)
    handler.bot, handler.config, handler.send_message = w.bot, SimpleNamespace(PANIC_GUARD_ENABLED=False), MagicMock()
    handler.cmd_close_all(["confirm"])
    assert w.ex.pos == {} and "1/1" in handler.send_message.call_args.args[0]


def test_red_pair_does_not_leave_at_breakeven_with_one_side_out_of_the_read(monkeypatch, tmp_path):
    w = build_world(monkeypatch, tmp_path, auto=True, balance=100.0)     # faixa de 1 vaga
    tick(w)
    _rank(w, BNB="green", ADA="red")
    w.r.pairs["ADAUSDT"].since = 0.0
    monkeypatch.setattr(config, "MARTINGALE_RED_EXIT_MIN_PNL_USDT", -1.0)
    w.ex.blind = lambda k: k == "ADAUSDT_LONG"
    tick(w, 2)
    assert list(w.r.pairs) == ["ADAUSDT"] and sorted(w.ex.pos) == KEYS
    w.ex.blind = lambda _k: False
    tick(w)
    assert list(w.r.pairs) == ["BNBUSDT"] and not set(KEYS) & set(w.ex.pos)


# ───────────── simulação ─────────────
def _rank(w, **colors):
    scores = {k + "USDT": {"color": c, "vol_pct": 5.0 + i, "adx": 0.0, "max_move_pct": 0.0, "volume_usd": 2e8, "reasons": []}
              for i, (k, c) in enumerate(colors.items())}
    w.r.score_cache = SimpleNamespace(get=lambda: {"scores": scores, "updated_at": None})


def simulate(w, seed, ticks, blanks, lengths=(1, 2, 3, 4, 8), false_gone=0.0):
    """Preço, dono (drenar, trocar, manter, pausar, fechar no painel e no app), ranking e reinícios saem de um sorteio;
    as leituras vazias de outro, para o mercado ser o mesmo com e sem elas."""
    market, blank = random.Random(seed), random.Random(seed + 10_000)
    liar = random.Random(seed + 20_000)
    w.ex.false_gone = lambda k: false_gone > 0 and w.ex.blind(k) and liar.random() < false_gone
    left, outside, colors = 0, 0, dict(ADA="green", BNB="green", TRX="yellow", XRP="red")
    _rank(w, **colors)
    for i in range(ticks):
        for s in w.ex.prices:
            w.ex.prices[s] *= 1 + market.gauss(0, 0.004)
        action, pick = market.random(), market.random()
        active = sorted(w.r.pairs)
        sym = active[int(pick * len(active))] if active else None
        try:
            if action < 0.004 and sym:
                mg.set_pair_drain(w.bot, sym, True, "sim")
            elif action < 0.006 and sym:
                mg.set_pair_drain(w.bot, sym, False, "sim")
            elif action < 0.010 and sym:
                mg.set_pair_swap(w.bot, sym, market.choice(["ADAUSDT", "BNBUSDT", "TRXUSDT", "XRPUSDT"]), "sim")
            elif action < 0.014:
                w.bot.paused = not w.bot.paused
            elif action < 0.018 and sym:
                w.bot.close_position_manual(sym, "sim")
            elif action < 0.022 and w.ex.pos:
                w.ex.close_outside(sorted(w.ex.pos)[int(pick * len(w.ex.pos))])
                outside += 1
            elif action < 0.028:
                market.shuffle(values := list(colors.values()))
                colors = dict(zip(colors, values, strict=True))
                _rank(w, **colors)
            elif action < 0.031:
                paused = w.bot.paused
                w.bot.save_state()
                boot(w)
                w.bot.paused = paused
                _rank(w, **colors)
        except (ValueError, LookupError):
            pass
        w.clock.sleep(TICK_S * 20)        # 1 min entre ticks: anda mercado bastante em poucos passos
        for step in (w.bot.monitor_positions, w.r.tick):
            if blanks and left == 0 and blank.random() < 0.08:
                left = blank.choice(lengths)          # meios ciclos de 1 min: 22 = 11 min, 120 = 1 h
                mode, side = blank.choice(["tudo", "lado", "moeda"]), blank.choice(["LONG", "SHORT"])
                coin = blank.choice(sorted(w.ex.prices))
                w.ex.blind = {"tudo": ALL, "lado": lambda k, s=side: k.endswith(s), "moeda": lambda k, c=coin: k.startswith(c)}[mode]
            step()
            left = max(0, left - 1)
            if left == 0:
                w.ex.blind = lambda _k: False
        orphans = {k.rsplit("_", 1)[0] for k in w.ex.pos} - set(w.r.pairs)
        assert not orphans, f"seed {seed} tick {i}: sem dono {orphans}"
        assert w.ex.doubled == [], f"seed {seed} tick {i}: base em cima de posição viva"
    return outside


@pytest.mark.parametrize("lengths", [(1, 2, 3, 4, 8), (22, 120)], ids=["curtas", "11 min e 1 h"])
@pytest.mark.parametrize("seed", range(4))
def test_simulation_with_random_empty_reads(monkeypatch, tmp_path, seed, lengths):
    w = build_world(monkeypatch, tmp_path, pairs=("ADA", "BNB"), auto=True)
    simulate(w, seed, 600, blanks=True, lengths=lengths, false_gone=0.0 if 120 in lengths else 0.5)
    w.ex.blind = lambda _k: False
    tick(w, 4)
    # cada fechamento real vira exatamente 1 registro, e as linhas abertas são as posições abertas
    flat = [f for f in w.ex.fills if (f["side"] == "SELL") == (f["positionSide"] == "LONG")]
    assert len(closed(w)) == len(flat) and len(flat) > 20
    assert sorted(f"{t['symbol']}_{t['side']}" for t in w.store.open_trades()) == sorted(w.ex.pos)
