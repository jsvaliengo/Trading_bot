"""Leitura de posições vazia (ou sem um lado) com sucesso e a posição viva na corretora: o robô não pode largar nem
dobrar a posição, e fechamento de verdade segue reconhecido. Usa monitor, engine, ledger, state e runner de verdade."""
from __future__ import annotations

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

    def place_market_order(self, symbol, side, position_side, quantity):
        key = f"{symbol}_{position_side}"
        opening = (side == "BUY") == (position_side == "LONG")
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


def test_previous_cycle_close_is_not_proof_for_the_new_base(world):
    """Alvo, base nova e leitura vazia em seguida, com o fill da base ainda fora da consulta."""
    w = world
    tick(w)
    w.ex.prices["ADAUSDT"] = 101.2
    tick(w, 2)                                                   # LONG no alvo e reaberta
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
    tick(w, 400)                                                 # 20 min, além do prazo de desistência
    assert closed(w) == [] and "ADAUSDT_LONG" in w.bot.known_positions
    assert w.ex.fills_calls <= 400 * TICK_S / bot_module.CLOSE_CONFIRM_RETRY_S
    w.ex.fills_error = None
    tick(w, 2)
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


def test_gone_without_any_fill_is_dropped_after_the_deadline_without_inventing_pnl(world):
    w = world
    tick(w)
    mg.set_pair_drain(w.bot, "ADAUSDT", True, "teste")
    w.ex.pos.clear()                                             # sumiu e os fills não dizem nada
    tick(w, int(bot_module.CLOSE_CONFIRM_MAX_S / TICK_S) - 5)
    assert list(w.r.pairs) == ["ADAUSDT"]
    tick(w, 10)
    assert w.r.pairs == {} and closed(w) == [] and w.bot.known_positions == {}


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
    w.ex.blind = lambda k: k == "ADAUSDT_LONG"
    tick(w, 3)
    assert sorted(w.ex.pos) == ["ADAUSDT_LONG"] and w.bot.paused and w.r.stops == 0
    w.ex.blind = lambda _k: False
    tick(w)
    assert w.ex.pos == {} and w.r.stops == 1 and w.bot.paused and not w.r._stop_pending


def test_close_all_on_an_empty_read_does_not_forget_the_position(world):
    w = world
    tick(w)
    w.bot.paused = True
    real = w.ex.get_open_positions
    reads = iter([real(), [], []])                               # vê as duas, e cada fechamento relê vazio
    w.ex.get_open_positions = lambda force_refresh=False: next(reads)
    w.bot._close_all_positions_daily_target("Close all via dashboard")
    w.ex.get_open_positions = real
    assert sorted(w.bot.known_positions) == KEYS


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


def simulate(w, seed, ticks, blanks):
    """Preço, dono (drenar, trocar, manter, pausar, fechar no painel e no app), ranking e reinícios saem de um sorteio;
    as leituras vazias de outro, para o mercado ser o mesmo com e sem elas."""
    market, blank = random.Random(seed), random.Random(seed + 10_000)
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
                left = blank.choice([1, 2, 3, 4, 8])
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


@pytest.mark.parametrize("seed", range(4))
def test_simulation_with_random_empty_reads(monkeypatch, tmp_path, seed):
    w = build_world(monkeypatch, tmp_path, pairs=("ADA", "BNB"), auto=True)
    simulate(w, seed, 600, blanks=True)
    w.ex.blind = lambda _k: False
    tick(w, 4)
    # cada fechamento real vira exatamente 1 registro, e as linhas abertas são as posições abertas
    flat = [f for f in w.ex.fills if (f["side"] == "SELL") == (f["positionSide"] == "LONG")]
    assert len(closed(w)) == len(flat) and len(flat) > 20
    assert sorted(f"{t['symbol']}_{t['side']}" for t in w.store.open_trades()) == sorted(w.ex.pos)
