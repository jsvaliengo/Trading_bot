"""Martingale/DCA hedge (docs/MARTINGALE_HEDGE.md): escada, gatilhos, teto de níveis,
stop de portfólio, recusa sem hedge mode, pular par abaixo do minNotional e integração."""
from __future__ import annotations

import math
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from trading_bot.core import martingale as mg
from trading_bot.core.bot import TradingBot
from trading_bot.core.config import config
from trading_bot.services.kill_switch import KillSwitchMonitor


# ───────────── matemática da escada ─────────────
def test_ladder_sum_and_base_notional_match_prereg():
    assert mg.ladder_sum(2.0, 7) == 127.0
    # $300 × 10 × 0,5 / (3 pares × 2 × 127) = $1,97 (tabela do relatório, universo 3)
    assert mg.base_notional(capital=300, leverage=10, n_pairs=3, m=2.0, n=7) == pytest.approx(1.9685, abs=1e-3)
    assert mg.base_notional(capital=0, leverage=10, n_pairs=3, m=2.0, n=7) == 0.0
    assert mg.level_notional(2.0, 2.0, 3) == 16.0


def test_add_fill_recomputes_average():
    avg, qty = mg.add_fill(100.0, 1.0, 98.0, 2.0)
    assert (avg, qty) == (pytest.approx(98.6667, abs=1e-4), 3.0)
    assert mg.add_fill(100.0, 0.0, 98.0, 0.0) == (100.0, 0.0)


@pytest.mark.parametrize("side,trigger,tp", [("LONG", 98.5, 101.0), ("SHORT", 101.5, 99.0)])
def test_next_trigger_and_tp_are_mirrored(side, trigger, tp):
    assert mg.next_trigger(100.0, side, 1.5) == pytest.approx(trigger)
    assert mg.tp_price(100.0, side, 1.0) == pytest.approx(tp)
    assert mg.add_triggered(trigger, side, trigger) and not mg.add_triggered(100.0, side, trigger)
    assert mg.tp_hit(tp, side, tp) and not mg.tp_hit(100.0, side, tp)


def test_infer_level_from_exchange_notional():
    assert mg.infer_level(2.0, 2.0, 2.0, 7) == 1          # só a base
    assert mg.infer_level(14.0, 2.0, 2.0, 7) == 3         # B(1+2+4)
    assert mg.infer_level(13.0, 2.0, 2.0, 7) == 3         # arredondamento de step
    assert mg.infer_level(1000.0, 2.0, 2.0, 7) == 7       # acima da escada: teto
    assert mg.infer_level(5.0, 0.0, 2.0, 7) == 1


def test_portfolio_stop_hit_at_20_percent():
    assert mg.portfolio_stop_hit(80.0, 100.0, 20.0)
    assert not mg.portfolio_stop_hit(80.01, 100.0, 20.0)
    assert not mg.portfolio_stop_hit(50.0, 0.0, 20.0)


# ───────────── runner com fakes ─────────────
@pytest.fixture(autouse=True)
def _no_add_interval(monkeypatch):
    # os testes de escada dão vários ticks seguidos; o freio de intervalo tem teste próprio
    monkeypatch.setattr(config, "MARTINGALE_MIN_ADD_INTERVAL_SECONDS", 0)


@pytest.fixture(autouse=True)
def _no_transfer_wait(monkeypatch):
    # aqui a perda é simulada na carteira; a espera pela confirmação de saque tem testes em test_martingale_transfers.py
    monkeypatch.setattr(mg, "TRANSFER_CONFIRM_SECONDS", 0.0)


PROFILE = {"key": "aggressive"}   # perfil da conta "no platform.db" (os testes trocam em runtime)
BLOCKED = {"coins": [], "all": False}   # moedas que o dono bloqueou "no platform.db" + marca "todas, inclusive as novas"
ROTATE = {"on": False}           # chave da troca automática "no platform.db"
START = {"coins": None}           # moeda inicial escolhida "no platform.db" (None = o dono ainda não escolheu)


@pytest.fixture(autouse=True)
def _fake_platform_store(monkeypatch):
    # o runner lê o perfil e as moedas bloqueadas do platform.db; aqui um stub (nunca abre runtime/platform.db do repo)
    PROFILE["key"] = "aggressive"
    BLOCKED.update(coins=[], all=False)
    START["coins"] = None
    ROTATE["on"] = False
    monkeypatch.setattr(mg, "_platform_store", lambda: SimpleNamespace(
        account_profile=lambda _id: PROFILE["key"], account_blocked=lambda _id: list(BLOCKED["coins"]),
        account_blocked_all=lambda _id: BLOCKED["all"], account_auto_rotate=lambda _id: ROTATE["on"], account_target_order=lambda _id: False,
        account_start_coins=lambda _id: None if START["coins"] is None else list(START["coins"])))


class _Ex:
    def __init__(self, price=100.0, hedge=True, balance=300.0, min_notional=5.0, stale=False, fill_price=None):
        self.price, self.hedge, self.balance, self.min_notional = price, hedge, balance, min_notional
        self.stale, self.fill_price = stale, fill_price   # stale: posição não reflete o fill; fill_price: avgPrice forçado
        self.unrealized = 0.0
        self.positions = []
        self.orders = []
        self.set_leverage = MagicMock(return_value=True)
        self.cancel_open_orders = MagicMock(return_value=True)
        self.min_notionals = {}   # minNotional por símbolo (override do default)

    def set_hedge_mode(self):
        return self.hedge

    def get_account_balance(self, force_refresh=False):
        return self.balance

    def get_open_positions(self, force_refresh=False):
        return [dict(p) for p in self.positions]

    def get_account_info(self):
        return {"wallet_balance": self.balance, "unrealized_pnl": self.unrealized,
                "margin_balance": self.balance + self.unrealized}

    def get_symbol_info(self, s):
        return {"minNotional": self.min_notionals.get(s, self.min_notional), "quantityPrecision": 2, "pricePrecision": 4}

    def get_symbol_ticker(self, _s):
        return {"price": str(self.price)}

    def place_market_order(self, **kw):
        self.orders.append(kw)
        fill = self.fill_price or self.price
        # hedge mode agrega fills da mesma perna: simula a média da exchange
        for p in self.positions:
            if p["symbol"] == kw["symbol"] and p["side"] == kw["position_side"]:
                if not self.stale:
                    p["entry_price"], p["quantity"] = mg.add_fill(p["entry_price"], p["quantity"], fill, kw["quantity"])
                return {"avgPrice": str(fill)}
        self.positions.append({"symbol": kw["symbol"], "side": kw["position_side"], "entry_price": fill,
                               "quantity": kw["quantity"], "unrealized_pnl": 0.0, "mark_price": self.price})
        return {"avgPrice": str(fill)}


def _bot(ex, pairs=("ADAUSDT",)):
    START["coins"] = sorted(p[:-4] for p in pairs)   # o dono escolheu estas moedas no painel
    bot = TradingBot.__new__(TradingBot)
    bot._init_runtime_state()
    bot._positions_lock = threading.Lock()
    bot.exchange = ex
    bot.known_positions = {}
    bot.drawdown_equity = lambda wallet: wallet
    bot.ledger = SimpleNamespace(record_trade_opened=MagicMock())
    bot.telegram = SimpleNamespace(send_trade_alert=MagicMock(), send_message=MagicMock())
    bot.trade_store = None
    closed = []

    def close(pos, reason):
        closed.append((pos["symbol"], pos["side"], reason))
        ex.positions = [p for p in ex.positions if (p["symbol"], p["side"]) != (pos["symbol"], pos["side"])]
        bot.known_positions.pop(f"{pos['symbol']}_{pos['side']}", None)   # como o close_position de verdade
        return True

    bot.close_position = close
    bot.closed = closed
    return bot


def test_start_sizes_base_and_opens_both_legs_on_first_tick():
    ex = _Ex(balance=300.0, min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start() and r.enabled
    assert r.base == pytest.approx(300 * 10 * 0.5 / (1 * 2 * 127))     # $5,91 com 1 par
    ex.set_leverage.assert_called_once_with("ADAUSDT", config.MARTINGALE_LEVERAGE)
    r.tick()
    assert [(o["side"], o["position_side"]) for o in ex.orders] == [("BUY", "LONG"), ("SELL", "SHORT")]
    assert {k: m["strategy_type"] for k, m in bot.known_positions.items()} == {
        "ADAUSDT_LONG": "martingale_hedge", "ADAUSDT_SHORT": "martingale_hedge"}
    assert bot.ledger.record_trade_opened.call_count == 2
    r.tick()                                   # idempotente: posições existem
    assert len(ex.orders) == 2


def test_adds_level_on_step_against_last_fill_and_caps_at_n(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_MAX_LEVELS", 3)
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()                                   # base em 100
    long_leg = r.pairs["ADAUSDT"].legs["LONG"]
    ex.price = 98.6                            # −1,4%: ainda não
    r.tick()
    assert long_leg.level == 1
    ex.price = 98.5                            # −1,5% do último fill: nível 1
    r.tick()
    assert long_leg.level == 2 and long_leg.last_fill == 98.5
    add = [o for o in ex.orders if o["position_side"] == "LONG"][-1]
    assert add["side"] == "BUY" and add["quantity"] == pytest.approx(round(r.base * 2 / 98.5, 2))
    ex.price = 97.0                            # −1,52% de 98,5: nível 2 (último permitido com N=3)
    r.tick()
    assert long_leg.level == 3
    ex.price = 90.0                            # N atingido: espera o TP
    r.tick()
    assert long_leg.level == 3 and len([o for o in ex.orders if o["position_side"] == "LONG"]) == 3
    # só a base vai para o SQLite como abertura (a perna SHORT bateu o TP na queda e reabriu)
    assert sum(c.kwargs["side"] == "LONG" for c in bot.ledger.record_trade_opened.call_args_list) == 1


@pytest.mark.parametrize("side,price", [("LONG", 101.0), ("SHORT", 99.0)])
def test_tp_closes_leg_at_average_plus_tp_and_reopens_next_tick(side, price):
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()
    ex.price = price
    r.tick()
    assert bot.closed == [("ADAUSDT", side, "Martingale TP nível 1")]
    assert r.pairs["ADAUSDT"].legs[side].level == 0
    r.tick()                                   # reabre a base da perna fechada
    assert len(ex.positions) == 2 and len(ex.orders) == 3


@pytest.mark.parametrize("demo,closed", [(True, []), (False, [("LTCUSDT", "SHORT", "Martingale TP nível 1")])])
def test_demo_tick_uses_position_mark_not_mainnet_ticker(demo, closed):
    # Bitget demo: ticker público (mainnet) 33,6 vs mark do simulador 34,4; SHORT aberta a 34,57 (TP 1% = 34,22)
    ex = _Ex(price=34.57, min_notional=1.0)
    ex.demo = demo
    bot = _bot(ex, pairs=("LTCUSDT",))
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()
    for p in ex.positions:
        p["mark_price"] = 34.4
    ex.price = 33.6
    r.tick()
    assert bot.closed == closed


def test_paused_bot_still_takes_profit_but_opens_nothing():
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()
    bot.paused = True
    ex.price = 98.5                            # SHORT bate o TP (fecha); LONG não adiciona
    r.tick()
    ex.price = 101.0                           # LONG bate o TP
    r.tick()
    r.tick()
    assert [c[1] for c in bot.closed] == ["SHORT", "LONG"]
    assert len(ex.orders) == 2                 # sem adição nem reabertura


def test_without_credit_open_cycles_finish_but_no_new_cycle_opens(caplog):
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()                                   # 2 bases abertas com crédito
    bot.allow_new_cycles = False
    ex.price = 98.5                            # SHORT bate o TP (fecha); LONG ainda ADICIONA (ciclo aberto)
    with caplog.at_level("INFO"):
        r.tick()
        r.tick()                               # SHORT não reabre; aviso só 1× por par
    assert [c[1] for c in bot.closed] == ["SHORT"]
    assert r.pairs["ADAUSDT"].legs["LONG"].level == 2 and r.pairs["ADAUSDT"].legs["SHORT"].level == 0
    assert len(ex.orders) == 3 and sum("sem crédito" in m for m in caplog.messages) == 1
    bot.allow_new_cycles = True
    r.tick()                                   # crédito de volta: a base SHORT reabre
    assert len(ex.orders) == 4 and r.pairs["ADAUSDT"].legs["SHORT"].level == 1


def test_portfolio_stop_closes_everything_pauses_and_does_not_restart():
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()
    assert r.peak == 300.0
    ex.balance = 240.0                         # −20% do pico
    r.tick()
    assert sorted(bot.closed) == [("ADAUSDT", "LONG", "Stop de portfólio"), ("ADAUSDT", "SHORT", "Stop de portfólio")]
    assert bot.paused and r.stops == 1 and ex.positions == []
    msg = bot.telegram.send_message.call_args.args[0]
    assert "STOP DE PORTFÓLIO" in msg and "caiu $60.00 do pico $300.00" in msg
    r.tick()
    assert len(ex.orders) == 2                 # pausado: não reabre sozinho


@pytest.mark.parametrize("unrealized,fires", [(-600.0, True), (-100.0, False)])
def test_portfolio_stop_uses_equity_with_unrealized_pnl(monkeypatch, unrealized, fires):
    # Incidente 04/12: wallet (sem não realizado) ficou em $925 enquanto o não realizado ia a −$882;
    # piso = pico 930 − 420 = 510 nunca "cruzou" e a conta liquidou. Equity do stop = wallet + não realizado.
    monkeypatch.setattr(config, "SIMULATED_BALANCE_USD", 0.0)   # produção: drawdown_equity real, sem cap
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", False)
    ex = _Ex(balance=925.0, min_notional=1.0)
    bot = _bot(ex)
    del bot.drawdown_equity                                     # usa TradingBot.drawdown_equity de verdade
    r = mg.MartingaleRunner(bot)
    assert r.start()
    r.tick()
    r.peak, r.stop_usdt = 930.0, 420.0
    ex.unrealized = unrealized
    r.tick()
    assert (r.stops == 1) is fires and bot.paused is fires
    assert (ex.positions == []) is fires
    if fires:
        assert "Equity $325.00" in bot.telegram.send_message.call_args.args[0]


def test_portfolio_stop_floor_is_enforced_by_config():
    assert 5.0 <= config.MARTINGALE_PORTFOLIO_STOP_PERCENT <= 25.0


def test_refuses_to_start_without_hedge_mode():
    ex = _Ex(hedge=False)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start() is False and not r.enabled and bot.paused
    assert "Hedge mode" in bot.telegram.send_message.call_args.args[0]
    r.tick()
    assert ex.orders == []


def test_skips_pair_when_base_is_below_min_notional(caplog):
    ex = _Ex(balance=50.0, min_notional=5.0)   # B = 50×10×0,5/(2×127) ≈ $0,98
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start() is False and bot.paused
    assert "minNotional" in caplog.text and "nenhum par cabe" in caplog.text


def test_restart_recovers_leg_level_from_exchange_notional():
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    # médias longe do TP (LONG 101 → TP 102,01; SHORT 99 → TP 98,01) para só medir a recuperação
    ex.positions = [{"symbol": "ADAUSDT", "side": "LONG", "entry_price": 101.0, "quantity": round(r.base * 3 / 101, 2)},
                    {"symbol": "ADAUSDT", "side": "SHORT", "entry_price": 99.0, "quantity": round(r.base / 99, 2)}]
    r.tick()
    assert r.pairs["ADAUSDT"].legs["LONG"].level == 2 and r.pairs["ADAUSDT"].legs["SHORT"].level == 1
    assert ex.orders == []
    # último fill = média da exchange, não o preço atual (100): degrau não desloca a cada restart
    assert (r.pairs["ADAUSDT"].legs["LONG"].last_fill, r.pairs["ADAUSDT"].legs["SHORT"].last_fill) == (101.0, 99.0)


# ───────────── incidente 2026-11-08: cascata de adições (nível 3→9 em 18 s) ─────────────
def test_stale_exchange_read_and_fill_above_mark_do_not_cascade(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_MAX_LEVELS", 9)
    now = [1_000.0]
    monkeypatch.setattr(mg.time, "time", lambda: now[0])
    ex = _Ex(min_notional=1.0, stale=True)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()                                   # base @ 100 nas duas pernas
    leg = r.pairs["ADAUSDT"].legs["LONG"]
    base_qty = leg.qty
    ex.price, ex.fill_price = 98.2, 100.0      # ticker −1,8%; fill reportado em 100 (igual ao log: @ 0.1762 com mark 0.1731)
    r.tick()
    assert leg.level == 2
    assert leg.last_fill == 98.2               # degrau ancorado no pior entre fill e mark, não no fill acima do mercado
    assert leg.qty > base_qty and leg.avg == pytest.approx(100.0)
    for _ in range(5):                         # exchange segue devolvendo avg/qty antigos: NÃO adiciona de novo
        r.tick()
    assert leg.level == 2 and len([o for o in ex.orders if o["position_side"] == "LONG"]) == 2
    assert ex.positions[0]["quantity"] == base_qty   # exchange stale (qty < local) não sobrescreve o estado local
    ex.positions[0]["quantity"], ex.positions[0]["entry_price"] = leg.qty, 99.0
    r.tick()                                   # exchange reflete o fill (qty ≥ local): reconcilia
    assert (leg.avg, leg.qty) == (99.0, ex.positions[0]["quantity"])
    ex.positions[0]["quantity"], now[0] = base_qty, now[0] + 31   # passada a janela, a exchange volta a ser a verdade
    r.tick()
    assert leg.qty == base_qty and leg.level == 2


def test_min_interval_between_adds_on_same_leg(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_MIN_ADD_INTERVAL_SECONDS", 60)
    now = [1_000.0]
    monkeypatch.setattr(mg.time, "time", lambda: now[0])
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()                                   # base em t=1000
    leg = r.pairs["ADAUSDT"].legs["LONG"]
    ex.price = 97.0                            # −3%: gatilho satisfeito, mas há 10 s da base
    now[0] += 10
    r.tick()
    assert leg.level == 1
    now[0] += 50                               # 60 s: adiciona UMA vez por tick
    r.tick()
    assert leg.level == 2
    r.tick()
    assert leg.level == 2
    ex.price, now[0] = 95.0, now[0] + 60          # próximo degrau (−2% de 97) e intervalo vencido
    r.tick()
    assert leg.level == 3


def test_leg_state_survives_restart_via_state():
    from trading_bot.core.bot_state_serde import BotStatePersistence

    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()
    ex.price = 98.5
    r.tick()                                   # LONG nível 2, último fill 98,5
    bot.martingale, bot.kill_switch = r, None
    r.drain.add("TRXUSDT")
    payload = BotStatePersistence(bot).build_payload()
    legs = payload["martingale_legs"]
    assert payload["martingale_drain_pairs"] == ["TRXUSDT"]
    assert legs["ADAUSDT"]["LONG"]["level"] == 2 and legs["ADAUSDT"]["LONG"]["last_fill"] == 98.5
    bot2 = _bot(ex)
    r2 = mg.MartingaleRunner(bot2)
    r2.saved_legs = legs                       # bot.load_state() guarda state['martingale_legs'] aqui
    r2.start()
    r2.tick()
    leg = r2.pairs["ADAUSDT"].legs["LONG"]
    assert (leg.level, leg.last_fill) == (2, 98.5)                        # restaurado do state, não inferido
    assert len([o for o in ex.orders if o["position_side"] == "LONG"]) == 2   # sem reabrir/adicionar (SHORT bateu TP e reabriu)


# ───────────── seleção automática de pares pelo ranking ─────────────
def _sc(color, reasons=()):
    # números coerentes com a cor pra rank_score ordenar; adx varia pra desempatar na ordem dada
    vol, adx, mv = {"green": (2.0, 15.0, 5.0), "yellow": (4.0, 28.0, 12.0), "red": (6.0, 40.0, 30.0)}[color]
    return {"color": color, "vol_pct": vol, "adx": adx, "max_move_pct": mv, "volume_usd": 200e6, "reasons": list(reasons)}


def _scored(r, **colors):
    """Instala um cache de score falso no runner: BNB="green", ADA="red"…; adx cresce na ordem dada (desempate)."""
    scores = {}
    for i, (base, color) in enumerate(colors.items()):
        sc = _sc(color, ["adx 40 (>35)"] if color == "red" else [])
        sc["adx"] += i * 0.1
        scores[base + "USDT"] = sc
    r.score_cache = SimpleNamespace(get=lambda: {"scores": scores, "updated_at": "2026-11-09T12:00:00+00:00"})
    return scores


def _forget_closed(ex, bot):
    """O que o monitor faz ao confirmar um fechamento (aqui ele não roda): tira a posição do rastreamento."""
    live = {f"{p['symbol']}_{p['side']}" for p in ex.positions}
    bot.known_positions = {k: v for k, v in bot.known_positions.items() if k in live}


def _tp_closed_all(ex, r):
    """Simula as pernas fechadas por TP: exchange sem posição e pernas locais resetadas."""
    ex.positions = []
    _forget_closed(ex, r.bot)
    for plan in r.pairs.values():
        for leg in plan.legs.values():
            leg.reset()


@pytest.fixture
def _one_slot_auto(monkeypatch):
    # banca 100 → faixa 90–150 = 1 moeda; auto ligado, sem cooldown
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", True)
    monkeypatch.setattr(config, "MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES", 0)


def _runner(ex, pairs=("ADAUSDT",)):
    bot = _bot(ex, pairs)
    r = mg.MartingaleRunner(bot)
    bot.martingale = r
    assert r.start()
    return bot, r


def test_swaps_red_pair_for_best_green_when_both_legs_are_flat(_one_slot_auto, caplog):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    _scored(r, BNB="green", ADA="red", TRX="yellow")
    caplog.set_level("INFO")
    r.tick()
    assert list(r.pairs) == ["BNBUSDT"]
    assert {o["symbol"] for o in ex.orders} == {"BNBUSDT"} and len(ex.orders) == 2      # base LONG+SHORT no par novo
    ex.set_leverage.assert_any_call("BNBUSDT", config.MARTINGALE_LEVERAGE)
    assert "trocando slot ADAUSDT → BNBUSDT" in caplog.text and "ADA vermelho: adx 40 (>35)" in caplog.text
    assert "BNB verde, 1º no ranking" in caplog.text
    assert "ADAUSDT → BNBUSDT" in bot.telegram.send_message.call_args[0][0]


def test_never_swaps_while_one_leg_is_open_below_breakeven(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    r.tick()                                                   # abre LONG e SHORT em ADA
    ex.positions = [p for p in ex.positions if p["side"] == "SHORT"]   # LONG fechada fora; SHORT segue aberta
    ex.positions[0]["unrealized_pnl"] = -0.5                   # no prejuízo: a saída no zero-a-zero não se aplica
    _scored(r, BNB="green", ADA="red")
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"] and all(o["symbol"] == "ADAUSDT" for o in ex.orders)
    bot.telegram.send_message.assert_not_called()


def test_transient_empty_positions_read_does_not_swap(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    r.tick()                                                   # ADA LONG+SHORT abertas (pernas locais nível 1)
    real = ex.positions
    ex.positions = []                                          # leitura vazia transitória da exchange
    _scored(r, BNB="green", ADA="red")
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"]                        # pernas locais ainda não zeradas: não troca
    ex.positions = real


@pytest.mark.parametrize("current", ["green", "yellow"])
def test_keeps_current_pair_when_green_or_yellow(_one_slot_auto, current):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    _scored(r, BNB="green", ADA=current)        # BNB tem número melhor, mas ADA não está vermelho
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"]


def test_keeps_current_pair_without_score(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"]        # cache vazio (1ª rodada ainda não terminou)
    r.score_cache = SimpleNamespace(get=lambda: {"scores": {"BNBUSDT": _sc("green")}, "updated_at": None})
    _tp_closed_all(ex, r)
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"]        # ADA sem score (unknown): mantém


def test_swap_cooldown_blocks_ping_pong(_one_slot_auto, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES", 360)
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    _scored(r, BNB="green", ADA="red")
    r.tick()
    assert list(r.pairs) == ["BNBUSDT"]        # par inicial (since=0) troca na hora
    _tp_closed_all(ex, r)
    _scored(r, ETH="green", BNB="red")
    r.tick()
    assert list(r.pairs) == ["BNBUSDT"]        # BNB acabou de ocupar a vaga: 6h de cooldown
    r.pairs["BNBUSDT"].since -= 361 * 60
    _tp_closed_all(ex, r)
    r.tick()
    assert list(r.pairs) == ["ETHUSDT"]


def test_fills_slots_of_current_sheet_row_and_shrinks_when_row_drops(_one_slot_auto):
    ex = _Ex(balance=300.0, min_notional=1.0)   # faixa 300 → 2 moedas
    bot, r = _runner(ex)
    _scored(r, TRX="green", BNB="yellow", ADA="red")
    r.tick()
    assert list(r.pairs) == ["TRXUSDT", "BNBUSDT"]   # ADA vermelho sai, TRX entra; 2ª vaga vai pro próximo (BNB)
    _tp_closed_all(ex, r)
    ex.balance = 250.0                               # faixa 90–300 = 1 moeda (sem bater o stop de 20%): solta o pior zerado
    r.tick()
    assert list(r.pairs) == ["TRXUSDT"]


def test_free_slot_takes_first_red_of_ranking_when_no_green_or_yellow(_one_slot_auto, caplog):
    ex = _Ex(balance=500.0, min_notional=1.0)   # faixa 500 → 4 moedas, ADA+XRP ativos, resto vermelho
    bot, r = _runner(ex, pairs=("ADAUSDT", "XRPUSDT"))
    _scored(r, ADA="red", XRP="red", BNB="red", TRX="red", DOGE="green")   # DOGE é vermelha fixa: fora do ranking
    caplog.set_level("INFO")
    r.tick()
    assert list(r.pairs) == ["ADAUSDT", "XRPUSDT", "BNBUSDT", "TRXUSDT"]   # 2 vagas livres: 3º e 4º do ranking
    assert "ocupando vaga livre com BNBUSDT (3º no ranking, vermelho: adx 40 (>35); faixa pede 4 moeda(s))" in caplog.text
    assert "nenhuma verde/amarela elegível" not in caplog.text


def test_free_slot_prefers_green_over_red(_one_slot_auto):
    ex = _Ex(balance=500.0, min_notional=1.0)
    bot, r = _runner(ex, pairs=("ADAUSDT", "XRPUSDT"))
    _scored(r, ADA="yellow", XRP="yellow", BNB="red", TRX="green")   # BNB é 3º no ranking; TRX 1º verde
    r.tick()
    assert list(r.pairs) == ["ADAUSDT", "XRPUSDT", "TRXUSDT", "BNBUSDT"]   # faixa 500 = 4 moedas: verde entra antes da vermelha


def test_symbol_missing_on_exchange_frees_slot_once_and_is_not_retried(_one_slot_auto, caplog):
    # demo da Bitget sem o contrato (40034 na margin-mode): a lista pública vem do mainnet e o par entrava
    # em loop de ordem rejeitada a cada tick (AAVE/ARB, 04/12/26)
    ex = _Ex(balance=300.0, min_notional=1.0)   # faixa 300 → 2 moedas, só ADA ativo
    ex.missing_symbols = set()
    ex.set_leverage = MagicMock(side_effect=lambda s, _lev: ex.missing_symbols.add(s) if s == "BNBUSDT" else None)
    bot, r = _runner(ex)
    _scored(r, ADA="yellow", BNB="green", TRX="green")   # BNB 1º do ranking, mas não existe nesta conta
    caplog.set_level("INFO")
    r.tick()
    assert "BNBUSDT" not in r.pairs and not [o for o in ex.orders if o["symbol"] == "BNBUSDT"]
    r.tick()
    r.tick()
    assert list(r.pairs) == ["ADAUSDT", "TRXUSDT"]
    assert not [o for o in ex.orders if o["symbol"] == "BNBUSDT"]
    assert caplog.text.count("BNBUSDT não existe nesta exchange/ambiente (40034) — pulado") == 1
    assert "ocupando vaga livre com BNBUSDT" not in caplog.text   # nem ocupou: sem card fantasma "Aguardando entrada"


def test_symbol_missing_loaded_at_boot_is_skipped_without_set_leverage(_one_slot_auto, caplog):
    # restart: missing_symbols veio do missing_symbols.json; o par do state/config nem passa pelo set-leverage
    ex = _Ex(balance=300.0, min_notional=1.0)
    ex.missing_symbols = {"BNBUSDT"}
    caplog.set_level("WARNING")
    bot, r = _runner(ex, pairs=("ADAUSDT", "BNBUSDT"))
    assert list(r.pairs) == ["ADAUSDT"]
    assert [c.args[0] for c in ex.set_leverage.call_args_list] == ["ADAUSDT"]
    assert "BNBUSDT não existe nesta exchange/ambiente — pulado" in caplog.text
    _scored(r, ADA="yellow", BNB="green", TRX="green")
    r.tick()
    assert list(r.pairs) == ["ADAUSDT", "TRXUSDT"] and not [o for o in ex.orders if o["symbol"] == "BNBUSDT"]


def test_logs_once_per_hour_when_row_wants_more_coins_but_none_is_eligible(_one_slot_auto, caplog, monkeypatch):
    ex = _Ex(balance=300.0, min_notional=1.0)   # faixa 300 → 2 moedas, só ADA ativo; BNB vermelho mas com posição órfã
    bot, r = _runner(ex)
    ex.positions = [{"symbol": "BNBUSDT", "side": "LONG", "entry_price": 1.0, "quantity": 1.0, "unrealized_pnl": 0.0, "mark_price": 1.0}]
    _scored(r, ADA="yellow", BNB="red")
    caplog.set_level("INFO")
    r.tick()
    r.tick()
    assert caplog.text.count("faixa pede 2 moeda(s), 1 ativa(s) — nenhuma verde/amarela elegível") == 1
    monkeypatch.setattr(mg.time, "time", lambda: r._no_candidate_logged_at + 3601)
    r.tick()
    assert caplog.text.count("nenhuma verde/amarela elegível") == 2
    bot.telegram.send_message.assert_not_called()


def test_skips_candidates_already_in_slot_with_open_position_or_below_min_notional(_one_slot_auto):
    ex = _Ex(balance=300.0, min_notional=0.5)   # faixa 300 → 2 vagas, ambas ocupadas
    ex.min_notionals["ETHUSDT"] = 1000.0
    bot, r = _runner(ex, pairs=("ADAUSDT", "TRXUSDT"))
    ex.positions = [{"symbol": "BNBUSDT", "side": "LONG", "entry_price": 1.0, "quantity": 1.0, "unrealized_pnl": 0.0, "mark_price": 1.0}]
    _scored(r, TRX="green", BNB="green", ETH="green", LINK="green", ADA="red")
    r.tick()
    # TRX já ocupa vaga, BNB tem posição órfã na exchange, ETH não cabe na 1ª ordem → LINK
    assert "LINKUSDT" in r.pairs and "ADAUSDT" not in r.pairs and "ETHUSDT" not in r.pairs and "BNBUSDT" not in r.pairs


def _red_with_open_legs(pnl=(0.02, 0.01), **colors):
    """ADA vermelho com LONG+SHORT abertas e P&L não realizado dado por perna; BNB verde como candidato."""
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    r.tick()                                                   # abre LONG e SHORT em ADA
    for p, u in zip(ex.positions, pnl):
        p["unrealized_pnl"] = u
    _scored(r, **(colors or {"BNB": "green", "ADA": "red"}))
    return ex, bot, r


def test_red_pair_exits_at_breakeven_and_frees_slot_for_green(_one_slot_auto, caplog):
    ex, bot, r = _red_with_open_legs(pnl=(0.02, 0.01))
    caplog.set_level("INFO")
    r.tick()
    assert [c[:2] for c in bot.closed] == [("ADAUSDT", "LONG"), ("ADAUSDT", "SHORT")]
    assert all(c[2] == "Martingale: par vermelho saindo no zero-a-zero" for c in bot.closed)
    assert list(r.pairs) == ["BNBUSDT"]
    assert [o["symbol"] for o in ex.orders][-2:] == ["BNBUSDT", "BNBUSDT"]     # base do par novo no mesmo tick
    assert "fechando ADAUSDT no zero-a-zero (+0.03$) para liberar vaga: ADA vermelho (adx 40 (>35)); candidato BNB verde 1º" in caplog.text
    assert "trocando slot ADAUSDT → BNBUSDT" in caplog.text
    assert any("zero-a-zero" in c[0][0] for c in bot.telegram.send_message.call_args_list)


def test_red_pair_with_negative_pnl_stays(_one_slot_auto):
    ex, bot, r = _red_with_open_legs(pnl=(-0.6, 0.1))
    r.tick()
    assert bot.closed == [] and list(r.pairs) == ["ADAUSDT"]


def test_red_pair_never_closes_into_an_empty_slot(_one_slot_auto):
    ex, bot, r = _red_with_open_legs(pnl=(0.02, 0.01), ADA="red", TRX="red")   # nenhum candidato verde/amarelo
    r.tick()
    assert bot.closed == [] and list(r.pairs) == ["ADAUSDT"]


def test_red_exit_respects_feature_flag(_one_slot_auto, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_RED_EXIT_AT_BREAKEVEN", False)
    ex, bot, r = _red_with_open_legs(pnl=(0.02, 0.01))
    r.tick()
    assert bot.closed == [] and list(r.pairs) == ["ADAUSDT"]


def test_red_exit_respects_swap_cooldown(_one_slot_auto, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES", 360)
    ex, bot, r = _red_with_open_legs(pnl=(0.02, 0.01))
    r.pairs["ADAUSDT"].since = time.time()                     # acabou de ocupar a vaga
    r.tick()
    assert bot.closed == [] and list(r.pairs) == ["ADAUSDT"]
    r.pairs["ADAUSDT"].since -= 361 * 60
    r.tick()
    assert len(bot.closed) == 2 and list(r.pairs) == ["BNBUSDT"]


def test_red_exit_keeps_pair_when_a_close_fails(_one_slot_auto):
    ex, bot, r = _red_with_open_legs(pnl=(0.02, 0.01))
    bot.close_position = lambda pos, reason: False
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"] and r.pairs["ADAUSDT"].legs["LONG"].level == 1


def test_pairs_persist_in_state_and_win_over_start_choice_on_restart(_one_slot_auto):
    from trading_bot.core.bot_state_serde import BotStatePersistence

    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    _scored(r, BNB="green", ADA="red")
    r.tick()
    bot.kill_switch = None
    payload = BotStatePersistence(bot).build_payload()
    assert payload["martingale_pairs"] == ["BNBUSDT"] and payload["martingale_start_coins"] == ["ADAUSDT"]
    bot2 = _bot(_Ex(balance=100.0, min_notional=1.0), pairs=("ADAUSDT",))
    r2 = mg.MartingaleRunner(bot2)
    r2.saved_pairs = payload["martingale_pairs"]   # bot.load_state() guarda state['martingale_pairs'] aqui
    r2.applied_start = payload["martingale_start_coins"]   # escolha já aplicada: o ranking (BNB) prevalece
    assert r2.start() and list(r2.pairs) == ["BNBUSDT"]


def test_auto_pairs_off_pins_start_choice(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", False)
    monkeypatch.setattr(config, "MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES", 0)
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    r.saved_pairs = ["BNBUSDT"]
    assert r.start() and list(r.pairs) == ["ADAUSDT"] and r.score_cache is None
    _scored(r, BNB="green", ADA="red")
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"]


# ───────────── moeda inicial escolhida pelo dono (sem par default) ─────────────
def _fresh(ex):
    """Conta nova: o dono ainda não escolheu moeda e o state não tem pares."""
    bot = _bot(ex)
    START["coins"] = None
    r = mg.MartingaleRunner(bot)
    bot.martingale = r
    return bot, r


def test_account_without_start_choice_starts_paused_with_no_pair_and_ranking_never_picks(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _fresh(ex)
    assert r.start() and r.enabled and r.awaiting_start and list(r.pairs) == [] and bot.paused
    _scored(r, BNB="green", ADA="green")
    bot.paused = False                      # /resume do Telegram sem escolha: o tick pausa de novo
    r.tick()
    assert list(r.pairs) == [] and ex.orders == [] and bot.paused


def test_start_choice_made_while_paused_becomes_the_pair_and_opens_on_play(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _fresh(ex)
    assert r.start() and bot.paused
    START["coins"] = ["TRX"]
    r._choice_at = -1e9                      # expira o cache de 30 s
    r.tick()
    assert list(r.pairs) == ["TRXUSDT"] and r.applied_start == ["TRXUSDT"] and not r.awaiting_start
    assert ex.orders == []                   # pausado: só grava a escolha
    bot.paused = False                       # play do dono
    r.tick()
    assert {(o["symbol"], o["position_side"]) for o in ex.orders} == {("TRXUSDT", "LONG"), ("TRXUSDT", "SHORT")}


def test_existing_account_with_pairs_in_state_keeps_them_without_a_choice(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _fresh(ex)
    r.saved_pairs = ["ADAUSDT", "XRPUSDT"]   # conta que já opera (premissa: par no state = já escolheu)
    assert r.start() and list(r.pairs) == ["ADAUSDT", "XRPUSDT"] and not r.awaiting_start and not bot.paused
    r.tick()
    assert {o["symbol"] for o in ex.orders} == {"ADAUSDT", "XRPUSDT"}


def test_open_position_without_choice_or_state_stays_managed(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=1.0)
    ex.positions = [{"symbol": "ADAUSDT", "side": "LONG", "entry_price": 100.0, "quantity": 0.05,
                     "unrealized_pnl": 0.0, "mark_price": 100.0}]
    bot, r = _fresh(ex)
    assert r.start() and list(r.pairs) == ["ADAUSDT"] and not r.awaiting_start


def test_swap_start_choice_only_when_paused_and_current_pair_is_flat(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)                      # ADA escolhida e aplicada
    r.tick()
    assert r.applied_start == ["ADAUSDT"] and ex.positions
    START["coins"] = ["TRX"]
    r._choice_at = -1e9
    bot.paused = True
    r.tick()                                  # ADA com perna aberta: a troca espera
    assert list(r.pairs) == ["ADAUSDT"]
    _tp_closed_all(ex, r)
    r.tick()
    assert list(r.pairs) == ["TRXUSDT"] and r.applied_start == ["TRXUSDT"]


def test_restart_starts_paused_by_default(monkeypatch):
    monkeypatch.setattr(config, "START_PAUSED", True)
    bot = TradingBot.__new__(TradingBot)
    bot._init_runtime_state()
    assert bot.paused


def test_dashboard_reads_scores_from_runner_cache(_one_slot_auto):
    from trading_bot.web import data as dashboard_data

    bot, r = _runner(_Ex(balance=100.0, min_notional=1.0))
    scores = _scored(r, ADA="green")
    assert dashboard_data._pair_scores(bot)["scores"] == scores


# ───────────── integração no bot ─────────────
def test_bot_builds_runner_only_for_martingale_strategy(monkeypatch):
    for strategy, has in (("pullback", False), ("donchian_4h", False), ("martingale_hedge", True)):
        monkeypatch.setattr(config, "STRATEGY", strategy)
        bot = _bot(_Ex())
        assert isinstance(bot.martingale, mg.MartingaleRunner) is has
        assert (bot.strategy_runner is not None) is (strategy != "pullback")


def test_monitor_never_applies_tp_or_trailing_to_martingale_positions(monkeypatch):
    monkeypatch.setattr(config, "STRATEGY", "martingale_hedge")
    monkeypatch.setattr(config, "USE_TRAILING_STOP", True)
    monkeypatch.setattr(config, "TAKE_PROFIT_PERCENT", 1.5)
    bot = TradingBot.__new__(TradingBot)
    bot._init_runtime_state()
    bot._positions_lock = threading.Lock()
    pos = {"symbol": "ADAUSDT", "side": "LONG", "entry_price": 100.0, "quantity": 1.0,
           "unrealized_pnl": 10.0, "mark_price": 110.0}
    bot.exchange = SimpleNamespace(get_open_positions=lambda *a, **kw: [dict(pos)])
    bot._close_position_with_notification = MagicMock(return_value=True)
    bot._process_binance_closed_position = MagicMock()
    bot.telegram = SimpleNamespace(send_message=MagicMock(), send_trade_alert=MagicMock())
    bot.known_positions = {"ADAUSDT_LONG": {**pos, "strategy_name": "martingale_hedge",
                                            "strategy_type": "martingale_hedge"}}
    bot.monitor_positions()
    bot._close_position_with_notification.assert_not_called()


def test_kill_switch_is_off_under_martingale(monkeypatch):
    monkeypatch.setattr(config, "STRATEGY", "martingale_hedge")
    ks = KillSwitchMonitor(config_obj=config, telegram=SimpleNamespace(send_message=MagicMock()))
    ks._check_loss_streak = ks._check_drawdown_alert = ks._check_win_rate_floor = MagicMock()
    ks.check_all(bot=SimpleNamespace(paused=False))
    assert not ks._check_loss_streak.called and not ks._check_drawdown_alert.called


def test_validate_accepts_martingale_strategy(monkeypatch):
    # Regressão: validate() rejeitava 'martingale_hedge' e o bot abortava no boot da VM (08/11/26).
    monkeypatch.setattr(config, "STRATEGY", "martingale_hedge")
    assert not [e for e in _validation_errors() if "STRATEGY inválida" in e]
    monkeypatch.setattr(config, "STRATEGY", "foo")
    assert [e for e in _validation_errors() if "STRATEGY inválida" in e]


def _validation_errors():
    import logging
    msgs = []
    class _H(logging.Handler):
        def emit(self, rec):
            msgs.append(rec.getMessage())
    h = _H()
    root = logging.getLogger()
    root.addHandler(h)
    try:
        config.validate()
    finally:
        root.removeHandler(h)
    return msgs


# ───────────── escada pro dashboard ─────────────
def test_ladder_exposes_next_add_tp_and_portfolio_stop(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_MAX_LEVELS", 3)
    ex = _Ex(price=100.0, balance=300.0, min_notional=1.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start()
    r.tick()                                   # abre LONG e SHORT @ 100
    ex.price = 99.0
    positions = [{"symbol": p["symbol"], "side": p["side"], "entry_price": p["entry_price"], "quantity": p["quantity"],
                  "mark_price": 99.0, "unrealized_pnl_usd": -0.05 if p["side"] == "LONG" else 0.05} for p in ex.positions]
    out = r.ladder(positions, equity=300.0)
    assert out["portfolio_stop_equity"] == pytest.approx(240.0)          # pico 300 × 0,8
    assert out["portfolio_stop_room_pct"] == pytest.approx(20.0)
    assert out["params"]["max_levels"] == 3
    long, short = {leg["side"]: leg for leg in out["legs"]}["LONG"], {leg["side"]: leg for leg in out["legs"]}["SHORT"]
    assert (long["level"], long["max_levels"], long["avg_price"], long["mark_price"]) == (1, 3, 100.0, 99.0)
    assert long["next_add_price"] == pytest.approx(98.5) and long["next_add_pct"] == pytest.approx(-0.5 / 99 * 100)
    assert long["tp_price"] == pytest.approx(101.0) and long["tp_pct"] == pytest.approx(2.0 / 99 * 100)
    assert long["unrealized_pnl_usd"] == -0.05 and long["notional"] == pytest.approx(long["quantity"] * 99.0)
    assert short["next_add_price"] == pytest.approx(101.5) and short["tp_price"] == pytest.approx(99.0)
    # teto da escada: sem próxima adição; perna sem posição: só o nível
    r.pairs["ADAUSDT"].legs["LONG"].level = 3
    out = r.ladder(positions, equity=None)
    assert out["portfolio_stop_room_pct"] is None
    assert {leg["side"]: leg["next_add_price"] for leg in out["legs"]}["LONG"] is None
    empty = r.ladder([], equity=300.0)
    assert all(leg["avg_price"] is None and leg["level"] == lvl for leg, lvl in zip(empty["legs"], (3, 1)))


def test_worker_state_rebuilds_the_same_ladder_and_is_saved_on_level_change(monkeypatch):
    """O painel da conta com worker monta a escada só com o bot_state (JSON): igual à do runner, e o state é gravado
    quando uma perna muda de nível, não a cada tick."""
    import json
    from trading_bot.core.bot_state_serde import BotStatePersistence
    ex = _Ex(price=100.0, balance=300.0, min_notional=1.0)
    bot = _bot(ex)
    r = bot.martingale = mg.MartingaleRunner(bot)
    assert r.start()
    bot.save_state = MagicMock()
    r.tick()
    r.tick()
    n = bot.save_state.call_count
    r.tick()
    assert n >= 1 and bot.save_state.call_count == n             # abriu as bases; tick sem mudança não grava
    ex.price = 98.4                                              # 1ª adição da LONG (passo 1,5%)
    monkeypatch.setattr(config, "MARTINGALE_MIN_ADD_INTERVAL_SECONDS", 0)
    r.tick()
    assert r.pairs["ADAUSDT"].legs["LONG"].level == 2 and bot.save_state.call_count == n + 1
    state = json.loads(json.dumps({"martingale_view": {k: v for k, v in r.snapshot().items() if k != "pairs"},
                                   "martingale_legs": r.snapshot()["pairs"]}))
    positions = [{"symbol": p["symbol"], "side": p["side"], "entry_price": p["entry_price"], "quantity": p["quantity"],
                  "mark_price": 98.4, "unrealized_pnl_usd": -0.1} for p in ex.positions]
    assert mg.build_ladder({**state["martingale_view"], "pairs": state["martingale_legs"]}, positions, 300.0) == r.ladder(positions, 300.0)
    assert BotStatePersistence(bot).build_payload()["martingale_view"]["params"]["taker_rate"] > 0
    bot.save_state.side_effect = OSError("disco cheio")          # falha ao gravar não derruba o tick
    ex.price = 110.0
    r.tick()


def test_state_file_follows_open_add_close_and_failed_save_never_stops_the_tick(monkeypatch, tmp_path):
    """O arquivo que o painel lê acompanha cada evento no MESMO tick; gravação que falha é refeita no próximo tick e uma
    exceção depois do fill não deixa a posição de fora."""
    import json
    f = tmp_path / "bot_state.json"
    ex = _Ex(price=100.0, balance=300.0, min_notional=1.0)
    bot = _bot(ex)
    r = bot.martingale = mg.MartingaleRunner(bot)
    assert r.start()
    monkeypatch.setattr(config, "MARTINGALE_MIN_ADD_INTERVAL_SECONDS", 0)
    ok = [True]

    def save():
        if ok[0]:
            f.write_text(json.dumps(r.snapshot()["pairs"]))
        return ok[0]
    bot.save_state = save
    levels = lambda: {s: x["level"] for s, x in json.loads(f.read_text())["ADAUSDT"].items()}   # noqa: E731
    r.tick()
    assert levels() == {"LONG": 1, "SHORT": 1}                   # abriu
    ex.price = 98.4
    ok[0] = False
    r.tick()                                                     # adicionou, mas o disco falhou: o ciclo segue
    assert r.pairs["ADAUSDT"].legs["LONG"].level == 2 and levels()["LONG"] == 1
    ok[0] = True
    r.tick()
    assert levels()["LONG"] == 2                                 # refeito no tick seguinte
    ex.price = 110.0
    r.tick()
    assert levels()["LONG"] == 0                                 # fechou no alvo
    real = r._leg_tick

    def boom(plan, leg, pos, price):
        real(plan, leg, pos, price)
        if leg.side == "LONG":
            raise RuntimeError("falha depois do fill")
    monkeypatch.setattr(r, "_leg_tick", boom)
    with pytest.raises(RuntimeError):
        r.tick()
    assert levels()["LONG"] == 1


def test_leg_pnl_at_nets_round_trip_taker_long_and_short():
    # média 100, 0,5 moeda, taker 0,06%: empate LONG 100,12 / SHORT 99,88
    assert mg.leg_pnl_at(101.0, 100.0, 0.5, "LONG", 0.0006) == pytest.approx(0.44)      # alvo acima: (101 − 100,12) × 0,5
    assert mg.leg_pnl_at(98.5, 100.0, 0.5, "LONG", 0.0006) == pytest.approx(-0.81)      # degrau abaixo
    assert mg.leg_pnl_at(99.0, 100.0, 0.5, "SHORT", 0.0006) == pytest.approx(0.44)      # alvo abaixo: (99,88 − 99) × 0,5
    assert mg.leg_pnl_at(101.5, 100.0, 0.5, "SHORT", 0.0006) == pytest.approx(-0.81)    # degrau acima


def test_ladder_exposes_pnl_at_target_and_next_add(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_MAX_LEVELS", 3)
    ex = _Ex(price=100.0, balance=300.0, min_notional=1.0)
    bot = _bot(ex)
    bot.commission_rates = {"taker_rate": 0.0006}
    r = mg.MartingaleRunner(bot)
    assert r.start()
    r.tick()
    positions = [{"symbol": "ADAUSDT", "side": sd, "entry_price": 100.0, "quantity": 0.5, "mark_price": 99.0,
                  "unrealized_pnl_usd": 0.0} for sd in ("LONG", "SHORT")]
    legs = {leg["side"]: leg for leg in r.ladder(positions, equity=300.0)["legs"]}
    assert legs["LONG"]["tp_pnl_usd"] == pytest.approx(0.44) and legs["LONG"]["next_add_pnl_usd"] == pytest.approx(-0.81)
    assert legs["SHORT"]["tp_pnl_usd"] == pytest.approx(0.44) and legs["SHORT"]["next_add_pnl_usd"] == pytest.approx(-0.81)
    r.pairs["ADAUSDT"].legs["LONG"].level = 3                              # teto: sem degrau, alvo segue
    legs = {leg["side"]: leg for leg in r.ladder(positions, equity=300.0)["legs"]}
    assert legs["LONG"]["next_add_pnl_usd"] is None and legs["LONG"]["tp_pnl_usd"] == pytest.approx(0.44)
    empty = r.ladder([], equity=300.0)["legs"]                              # perna sem posição: nulo
    assert all(leg["tp_pnl_usd"] is None and leg["next_add_pnl_usd"] is None for leg in empty)


# ───────────── perfil planilha CoinTech2u (sizing fixo, double first, stop em USDT) ─────────────
def test_double_first_doubles_only_the_first_order():
    assert mg.ladder_sum(2.0, 9, double_first=True) == 512.0          # 2 + (2^9 − 2)
    assert mg.ladder_sum(2.0, 0, double_first=True) == 0.0
    assert [mg.level_notional(3.0, 2.0, k, double_first=True) for k in range(4)] == [6.0, 6.0, 12.0, 24.0]
    assert mg.base_notional(capital=300, leverage=20, n_pairs=2, m=2.0, n=9, double_first=True) == pytest.approx(
        300 * 20 * 0.5 / (2 * 2 * 512))
    assert mg.infer_level(12.0, 3.0, 2.0, 9, double_first=True) == 2   # 2B + 2B


def test_fixed_base_notional_margin_vs_notional():
    assert mg.fixed_base_notional(3.0, 20, is_notional=False) == 60.0
    assert mg.fixed_base_notional(3.0, 20, is_notional=True) == 3.0


def test_stop_loss_usdt_prevails_over_percent_without_clamp():
    assert mg.portfolio_stop_floor(300.0, 20.0) == pytest.approx(240.0)
    assert mg.portfolio_stop_floor(300.0, 20.0, stop_usdt=180.0) == pytest.approx(120.0)
    assert mg.portfolio_stop_hit(120.0, 300.0, 20.0, 180.0) and not mg.portfolio_stop_hit(120.01, 300.0, 20.0, 180.0)
    assert not mg.portfolio_stop_hit(240.0, 300.0, 20.0, 180.0)    # −20% não dispara quando o $ manda


def test_start_uses_fixed_first_order_and_warns_on_big_usdt_stop(monkeypatch, caplog):
    monkeypatch.setattr(config, "MARTINGALE_FIRST_ORDER_USDT", 3.0)
    monkeypatch.setattr(config, "MARTINGALE_LEVERAGE", 20)
    monkeypatch.setattr(config, "MARTINGALE_DOUBLE_FIRST", True)
    monkeypatch.setattr(config, "MARTINGALE_STOP_LOSS_USDT", 180.0)
    ex = _Ex(price=100.0, balance=300.0, min_notional=5.0)
    bot = _bot(ex, pairs=("ADAUSDT", "TRXUSDT"))
    r = mg.MartingaleRunner(bot)
    assert r.start() and r.base == 60.0                                  # $3 margem × 20x, não a fórmula
    assert "60% da banca" in caplog.text
    r.tick()
    assert [o["quantity"] for o in ex.orders] == [pytest.approx(1.2)] * 4   # 1ª ordem dobrada: $120 @ 100
    ex.price = 98.5
    r.tick()
    add = [o for o in ex.orders if o["position_side"] == "LONG" and o["symbol"] == "ADAUSDT"][-1]
    assert add["quantity"] == pytest.approx(round(120 / 98.5, 2))        # nível 1 = 2B, igual à 1ª
    assert r.ladder([], equity=300.0)["portfolio_stop_equity"] == pytest.approx(120.0)
    ex.balance = 120.0                                                   # pico 300 − $180
    r.tick()
    assert bot.paused and r.stops == 1 and ex.positions == []


def test_fixed_mode_bumps_base_to_min_notional_instead_of_skipping(monkeypatch, caplog):
    monkeypatch.setattr(config, "MARTINGALE_FIRST_ORDER_USDT", 3.0)
    monkeypatch.setattr(config, "MARTINGALE_FIRST_ORDER_IS_NOTIONAL", True)
    monkeypatch.setattr(config, "MARTINGALE_DOUBLE_FIRST", False)
    ex = _Ex(min_notional=5.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start() and r.base == 5.0 and "ADAUSDT" in r.pairs
    assert "base subida para $5.00" in caplog.text
    monkeypatch.setattr(config, "MARTINGALE_DOUBLE_FIRST", True)
    r2 = mg.MartingaleRunner(_bot(_Ex(min_notional=5.0)))
    assert r2.start() and r2.base == 3.0                                 # 1ª ordem dobrada = $6 ≥ $5: sem bump
    monkeypatch.setattr(config, "MARTINGALE_FIRST_ORDER_USDT", 2.0)
    r3 = mg.MartingaleRunner(_bot(_Ex(min_notional=5.0)))
    assert r3.start() and r3.base == 2.5                                 # $4 dobrado < $5: base = 5/2


# ───────────── FOLLOW_SHEET: 1ª ordem/stop/double first pela faixa da planilha ─────────────
@pytest.fixture
def _env_profile(monkeypatch):
    # env "planilha original" (3/180, sem double): com FOLLOW_SHEET a linha da planilha deve prevalecer
    for k, v in dict(MARTINGALE_FIRST_ORDER_USDT=3.0, MARTINGALE_FIRST_ORDER_IS_NOTIONAL=False, MARTINGALE_LEVERAGE=20,
                     MARTINGALE_DOUBLE_FIRST=False, MARTINGALE_STOP_LOSS_USDT=180.0, MARTINGALE_AUTO_PAIRS=False).items():
        monkeypatch.setattr(config, k, v)


def test_follow_sheet_takes_first_order_stop_and_double_first_from_row(_env_profile, monkeypatch, caplog):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=300.0, min_notional=5.0)
    r = mg.MartingaleRunner(_bot(ex))
    caplog.set_level("INFO")
    assert r.start()
    assert (r.first_order, r.stop_usdt, r.double_first, r.base) == (6.0, 360.0, True, 120.0)   # faixa 300: 6 × 20x
    assert "sizing fixo (planilha) — 1ª ordem $6" in caplog.text and "stop $360" in caplog.text
    assert r.snapshot()["params"] == {**r.snapshot()["params"], "first_order_usdt": 6.0, "stop_loss_usdt": 360.0,
                                      "double_first": True, "follow_sheet": True}
    r.tick()
    assert [o["quantity"] for o in ex.orders] == [pytest.approx(2.4)] * 2        # 1ª ordem dobrada: $240 @ 100
    assert r.ladder([], equity=300.0)["portfolio_stop_equity"] == pytest.approx(300 - 360)


def test_follow_sheet_row_change_moves_stop_now_but_base_only_for_new_cycles(_env_profile, monkeypatch, caplog):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=300.0, min_notional=5.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start()
    r.tick()                                                   # escada aberta com B = 120 (faixa 300)
    caplog.set_level("INFO")
    ex.balance = 500.0                                         # faixa 500: 1ª ordem 7 → B = 140, stop 420
    r.tick()
    assert (r.first_order, r.stop_usdt, r.base) == (7.0, 420.0, 140.0)
    assert "planilha: faixa 500 (pico $500 → stop $420) · 1ª ordem $7, double first ON" in caplog.text
    assert any("faixa 500" in c[0][0] for c in bot.telegram.send_message.call_args_list)
    assert r.ladder([], equity=500.0)["portfolio_stop_equity"] == pytest.approx(500 - 420)   # stop vale já
    ex.price = 98.5
    r.tick()
    add = [o for o in ex.orders if o["position_side"] == "LONG"][-1]
    assert add["quantity"] == pytest.approx(round(240 / 98.5, 2))                 # nível 1 = 2 × 120 (base antiga)
    assert r.snapshot()["pairs"]["ADAUSDT"]["LONG"]["base"] == 120.0              # persistido com a perna
    _tp_closed_all(ex, r)
    ex.price = 100.0
    r.tick()
    assert [o["quantity"] for o in ex.orders[-2:]] == [pytest.approx(2.8)] * 2   # ciclo novo: 2 × 140 @ 100
    r.tick()
    assert "planilha: faixa" in caplog.text and caplog.text.count("planilha: faixa 500") == 1   # faixa igual não reanuncia


@pytest.mark.parametrize("profile, first, base, floor, stop_usdt", [
    ("conservative", 14.0, 280.0, 8500.0, 0.0),      # metade de 28, piso = pico × 0,85
    ("moderate", 28.0, 560.0, 7500.0, 0.0),          # planilha, piso = pico × 0,75
    ("aggressive", 28.0, 560.0, 10_000 - 1680.0, 1680.0),   # como hoje: stop 60 × 1ª ordem
])
def test_follow_sheet_applies_account_profile(_env_profile, monkeypatch, caplog, profile, first, base, floor, stop_usdt):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    PROFILE["key"] = profile
    ex = _Ex(balance=10_000.0, min_notional=5.0)
    r = mg.MartingaleRunner(_bot(ex))
    caplog.set_level("INFO")
    assert r.start()
    assert (r.first_order, r.base, r.stop_usdt, r.stop_floor()) == (first, base, stop_usdt, pytest.approx(floor))
    assert f"perfil {profile} ativo" in caplog.text
    assert r.snapshot()["params"]["profile"] == profile
    assert r.ladder([], equity=10_000.0)["portfolio_stop_equity"] == pytest.approx(floor)
    r.tick()
    assert [o["quantity"] for o in ex.orders] == [pytest.approx(round(2 * base / 100, 2))] * 2   # double first ON na faixa 10k


def test_profile_switch_at_runtime_moves_stop_next_tick_and_keeps_open_ladder_base(_env_profile, monkeypatch, caplog):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=10_000.0, min_notional=5.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start()
    r.tick()                                                   # escada aberta com B = 560 (agressivo)
    assert r.stop_floor() == pytest.approx(10_000 - 1680)
    caplog.set_level("INFO")
    PROFILE["key"] = "conservative"
    r.profile._read_at = -1e9                                  # expira o cache de 30 s
    ex.balance = 9_000.0                                       # drawdown: NÃO pode disparar o stop novo (piso 8.500 do PICO)
    r.tick()
    assert (r.first_order, r.base, r.stop_usdt, r.stop_pct) == (12.0, 240.0, 0.0, 15.0)   # faixa 9k: 24 / 2
    assert r.stop_floor() == pytest.approx(8_500.0) and not bot.closed and not bot.paused
    assert "perfil conservative ativo" in caplog.text and "stop 15% (piso $8500)" in caplog.text
    assert r.snapshot()["pairs"]["ADAUSDT"]["LONG"]["base"] == 560.0                 # Leg.base congelado
    ex.price = 98.0
    r.tick()
    add = [o for o in ex.orders if o["position_side"] == "LONG"][-1]
    assert add["quantity"] == pytest.approx(round(2 * 560 / 98.0, 2))                 # adição ainda na base antiga
    _tp_closed_all(ex, r)
    ex.price = 100.0
    r.tick()
    assert [o["quantity"] for o in ex.orders[-2:]] == [pytest.approx(4.8)] * 2        # ciclo novo: 2 × 240 @ 100
    ex.balance = 8_400.0
    r.tick()                                                                          # abaixo do piso 8.500: stop
    assert bot.paused and bot.closed


def test_follow_sheet_off_or_equity_below_first_row_keeps_env(_env_profile, monkeypatch):
    r = mg.MartingaleRunner(_bot(_Ex(balance=300.0, min_notional=5.0)))
    assert r.start() and (r.first_order, r.stop_usdt, r.double_first, r.base) == (3.0, 180.0, False, 60.0)
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=80.0, min_notional=5.0)
    r2 = mg.MartingaleRunner(_bot(ex))
    assert r2.start() and (r2.first_order, r2.stop_usdt, r2.double_first, r2.base) == (3.0, 180.0, False, 60.0)
    r2.tick()
    assert (r2.first_order, r2.stop_usdt) == (3.0, 180.0)



def test_follow_sheet_double_first_off_in_upper_row_keeps_open_ladder_and_applies_to_new_cycle(_env_profile, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    PROFILE["key"] = "moderate"                                            # agressivo é double ON em toda faixa
    ex = _Ex(balance=2000.0, min_notional=5.0)
    r = mg.MartingaleRunner(_bot(ex))
    assert r.start() and (r.base, r.double_first) == (100.0, True)        # faixa 2.000 no moderado: 5 × 20x, dobrada
    r.tick()
    assert [o["quantity"] for o in ex.orders] == [pytest.approx(2.0)] * 2  # 2 × 100 @ 100
    ex.balance = 3000.0                                                    # faixa 3.000: 10 × 20x, SEM double
    ex.price = 98.5
    r.tick()
    assert (r.base, r.double_first, r.stop_pct) == (200.0, False, 25.0)  # moderado: stop em % da banca
    add = [o for o in ex.orders if o["position_side"] == "LONG"][-1]
    assert add["quantity"] == pytest.approx(round(200 / 98.5, 2))         # nível 1 = 2 × 100 (base da escada aberta)
    _tp_closed_all(ex, r)
    ex.price = 100.0
    r.tick()
    assert [o["quantity"] for o in ex.orders[-2:]] == [pytest.approx(2.0)] * 2   # ciclo novo: 200, 1ª ordem simples


def test_follow_sheet_aggressive_keeps_double_first_in_3000_band(_env_profile, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=3000.0, min_notional=5.0)
    r = mg.MartingaleRunner(_bot(ex))
    assert r.start() and (r.base, r.double_first, r.stop_usdt) == (200.0, True, 600.0)
    r.tick()
    assert [o["quantity"] for o in ex.orders] == [pytest.approx(4.0)] * 2  # 1ª ordem dobrada: 2 × 200 @ 100


def test_follow_sheet_old_state_without_leg_base_falls_back_to_runner_base(_env_profile, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=300.0, min_notional=5.0)
    r = mg.MartingaleRunner(_bot(ex))
    assert r.start()
    r.tick()                                                   # escada B = 120 aberta
    legs = r.snapshot()["pairs"]
    for side in legs["ADAUSDT"].values():
        side.pop("base")                                       # state salvo por versão anterior (sem Leg.base)
    r2 = mg.MartingaleRunner(_bot(ex))
    r2.saved_legs = legs
    assert r2.start() and r2.base == 120.0
    ex.price = 98.5
    r2.tick()
    add = [o for o in ex.orders if o["position_side"] == "LONG"][-1]
    assert add["quantity"] == pytest.approx(round(240 / 98.5, 2))      # nível 1 com a base do runner (2 × 120)
    assert r2.pairs["ADAUSDT"].legs["LONG"].level == 2


def test_follow_sheet_stop_follows_peak_row_not_current_equity(_env_profile, monkeypatch, caplog):
    # pico 650 (faixa 500, stop 420, piso 230): equity caindo a 299 troca a base pra faixa 90 mas o stop
    # NÃO cai pra 300 (piso subiria a 350 e dispararia no cruzamento da fronteira)
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=650.0, min_notional=5.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start() and (r.first_order, r.stop_usdt, r.base) == (7.0, 420.0, 140.0)
    caplog.set_level("INFO")
    ex.balance = 299.0
    r.tick()
    assert (r.first_order, r.stop_usdt, r.base, r.peak) == (5.0, 420.0, 100.0, 650.0)
    assert not mg.portfolio_stop_hit(299.0, r.peak, config.MARTINGALE_PORTFOLIO_STOP_PERCENT, r.stop_usdt)
    assert bot.closed == [] and r.stops == 0 and not bot.paused
    assert "planilha: faixa 90–150 (pico $650 → stop $420) · 1ª ordem $5, double first ON" in caplog.text
    ex.balance = 500.0                                         # sobe sem pico novo: base da faixa 500, stop igual
    r.tick()
    assert (r.first_order, r.stop_usdt, r.base) == (7.0, 420.0, 140.0)
    assert "planilha: faixa 500 (pico $650 → stop $420) · 1ª ordem $7" in caplog.text
    ex.balance = 1000.0                                        # pico novo: stop sobe junto com a faixa do pico
    r.tick()
    assert (r.first_order, r.stop_usdt, r.base, r.peak) == (8.0, 480.0, 160.0, 1000.0)
    assert "planilha: faixa 1.000 (pico $1000 → stop $480) · 1ª ordem $8" in caplog.text


def test_follow_sheet_restart_uses_persisted_peak_for_stop(_env_profile, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=299.0, min_notional=5.0)
    r = mg.MartingaleRunner(_bot(ex))
    r.peak = 650.0                                             # martingale_peak_equity restaurado do bot_state
    assert r.start() and (r.first_order, r.stop_usdt, r.base) == (5.0, 420.0, 100.0)
    r2 = mg.MartingaleRunner(_bot(ex))                         # sem pico salvo: pico = equity atual
    assert r2.start() and (r2.first_order, r2.stop_usdt) == (5.0, 300.0)


def test_tick_with_zero_equity_skips_stop_and_keeps_sheet_row(_env_profile, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Ex(balance=600.0, min_notional=5.0)
    bot = _bot(ex)
    r = mg.MartingaleRunner(bot)
    assert r.start() and r.stop_usdt == 420.0                  # faixa 500; piso = 600 − 420 = 180 > 0
    r.tick()
    ex.balance = 0.0                                           # Bitget devolve 0.0 quando a API falha
    r.tick()
    assert bot.closed == [] and not bot.paused and r.stops == 0
    assert (r.first_order, r.stop_usdt, r.base) == (7.0, 420.0, 140.0)
    ex.balance = 600.0
    r.tick()
    assert bot.closed == []


def test_zero_equity_warns_once_per_reason_and_distinguishes_read_failure(caplog):
    ex = _Ex(balance=300.0, min_notional=1.0)
    r = mg.MartingaleRunner(_bot(ex))
    assert r.start()
    ex.balance = 0.0                                           # saldo real zero (leitura ok): tick a cada ~2 s
    with caplog.at_level("INFO"):
        for _ in range(5):
            r.tick()
        ex.account_read_error = "429 Too Many Requests"       # agora é falha de API: motivo novo, avisa de novo
        r.tick()
        r.tick()
        ex.balance, ex.account_read_error = 300.0, None
        r.tick()
    warns = [m for m in caplog.messages if "equity 0" in m]
    assert warns == ["⚠️ Martingale: equity 0 (saldo zero na conta) — tick adiado",
                     "⚠️ Martingale: equity 0 (falha ao ler a conta: 429 Too Many Requests) — tick adiado"]
    assert sum("ticks retomados" in m for m in caplog.messages) == 1


# ───────────── drenagem de par (MARTINGALE_DRAIN_PAIRS / /drain) ─────────────
@pytest.fixture
def _drain_ada(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_DRAIN_PAIRS", ["ADAUSDT"])


def _open_leg(ex, r, side, *, avg, last_fill, level=1, qty=0.1, sym="ADAUSDT"):
    """Perna já aberta na exchange e no runner (escada em andamento, sem passar pelos ticks anteriores)."""
    leg = r.pairs[sym].legs[side]
    leg.level, leg.avg, leg.last_fill, leg.qty, leg.base = level, avg, last_fill, qty, 10.0
    ex.positions.append({"symbol": sym, "side": side, "entry_price": avg, "quantity": qty, "unrealized_pnl": 0.0, "mark_price": ex.price})
    return leg


@pytest.fixture
def _four_levels(monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_MAX_LEVELS", 4)
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", False)


def _tick_at(ex, r, price, n=1):
    ex.price = price
    for _ in range(n):
        r.tick()


def test_draining_leg_keeps_its_ladder_to_the_cap_then_closes_at_target_and_never_reopens(_four_levels):
    """Pedido do dono (24/12/26): sem as adições o preço médio não acompanha e a perna drenada não fecha nunca."""
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    leg = _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    for i, price in enumerate((101.5, 103.1, 104.7), start=2):
        _tick_at(ex, r, price, n=3)                            # 1 ordem por degrau, por mais ticks que passem
        assert (leg.level, len(ex.orders)) == (i, i - 1)
    _tick_at(ex, r, 120.0, n=3)                                # teto da conta (4): não adiciona mais
    assert leg.level == 4 and len(ex.orders) == 3
    assert {(o["position_side"], o["side"]) for o in ex.orders} == {("SHORT", "SELL")}   # LONG zerada nunca abre
    qty = [o["quantity"] * p for o, p in zip(ex.orders, (101.5, 103.1, 104.7))]
    assert qty == pytest.approx([20.0, 40.0, 80.0], abs=1.1)   # multiplicador normal sobre a base da perna
    assert leg.avg > 103.0                                     # a média andou: o alvo ficou perto do preço
    _tick_at(ex, r, leg.avg * 0.99 - 0.01, n=4)
    assert bot.closed == [("ADAUSDT", "SHORT", "Martingale TP nível 4")]
    assert len(ex.orders) == 3 and "ADAUSDT" not in r.pairs    # não reabre e sai da vaga


def test_draining_pair_with_both_sides_open_runs_each_ladder_until_it_closes(_four_levels):
    ex = _Ex(min_notional=1.0, price=98.0)
    bot, r = _runner(ex)
    long_leg = _open_leg(ex, r, "LONG", avg=110.0, last_fill=100.0)
    short_leg = _open_leg(ex, r, "SHORT", avg=90.0, last_fill=96.0)
    r.drain.add("ADAUSDT")
    _tick_at(ex, r, 98.0, n=3)                                 # além do degrau das duas
    assert (long_leg.level, short_leg.level) == (2, 2) and len(ex.orders) == 2
    _tick_at(ex, r, long_leg.avg * 1.01 + 0.01, n=3)           # LONG no alvo; SHORT adiciona no mesmo preço
    assert [c[1] for c in bot.closed] == ["LONG"] and long_leg.level == 0 and short_leg.level == 3
    assert [o["position_side"] for o in ex.orders] == ["LONG", "SHORT", "SHORT"]
    _tick_at(ex, r, short_leg.avg * 0.99 - 0.01, n=3)
    assert [c[1] for c in bot.closed] == ["LONG", "SHORT"] and "ADAUSDT" not in r.pairs and len(ex.orders) == 3


def test_leg_drained_long_ago_adds_a_single_level_after_a_big_move(_four_levels):
    """1º ciclo depois do deploy: preço 13% contra (8 degraus de 1,5%) = UMA ordem; o próximo degrau é medido dela."""
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    leg = _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    _tick_at(ex, r, 113.0, n=10)
    assert len(ex.orders) == 1 and (leg.level, leg.last_fill) == (2, 113.0)
    _tick_at(ex, r, 114.6, n=10)                               # +1,4%: ainda não
    assert len(ex.orders) == 1
    _tick_at(ex, r, 114.7, n=10)                               # +1,5%: o próximo
    assert len(ex.orders) == 2 and leg.level == 3


def test_undrain_goes_back_to_normal_and_reopens_the_flat_side(_four_levels):
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    bot.save_state = MagicMock()
    leg = _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    mg.set_pair_drain(bot, "ADAUSDT", True, "dashboard")
    _tick_at(ex, r, 101.5, n=2)
    assert leg.level == 2 and [o["position_side"] for o in ex.orders] == ["SHORT"]
    mg.set_pair_drain(bot, "ADAUSDT", False, "dashboard")
    _tick_at(ex, r, 101.5, n=2)
    assert [o["position_side"] for o in ex.orders] == ["SHORT", "LONG"] and r.snapshot()["draining"] == []


@pytest.mark.parametrize("why", ["bloqueada", "todas", "blacklist"])
def test_block_and_blacklist_win_over_drain_and_never_add(_four_levels, monkeypatch, why):
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    leg = _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")                                     # drenada pelo operador E fora por outro motivo
    if why == "blacklist":
        monkeypatch.setattr(config, "PAIR_BLACKLIST", ["ADAUSDT"])
    else:
        BLOCKED.update(coins=["ADA"] if why == "bloqueada" else [], all=why == "todas")
        r.blocklist._read_at = -1e9
    _tick_at(ex, r, 113.0, n=3)
    assert ex.orders == [] and leg.level == 1
    _tick_at(ex, r, 98.9, n=3)                                 # segue até o alvo, como sempre
    assert [c[1] for c in bot.closed] == ["SHORT"] and ex.orders == []


def test_drained_leg_obeys_pause_credit_and_brake_like_any_open_leg(_four_levels):
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    leg = _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    bot.paused = True
    _tick_at(ex, r, 101.5)
    assert leg.level == 1                                      # pausado: nada
    bot.paused, bot.allow_new_cycles = False, False            # sem crédito e com freio: só a base não abre
    r.breaker.set_manual(True)
    _tick_at(ex, r, 101.5)
    assert leg.level == 2 and [o["position_side"] for o in ex.orders] == ["SHORT"]


def test_drained_leg_refused_for_lack_of_margin_waits_and_keeps_its_target(_four_levels, caplog):
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    leg = _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    ex.place_market_order = MagicMock(return_value=None)       # 40762 "The order amount exceeds the balance"
    caplog.set_level("WARNING")
    _tick_at(ex, r, 101.5, n=5)
    assert ex.place_market_order.call_count == 1 and leg.level == 1
    assert "adição nível 1 recusada — nova tentativa em 5 min" in caplog.text
    _tick_at(ex, r, 98.9)
    assert [c[1] for c in bot.closed] == ["SHORT"]


def test_open_leg_of_symbol_marked_missing_is_not_dropped_by_an_add(_four_levels):
    """40940/40034 numa adição marca o símbolo; a adição seguinte tirava o par da escada com a perna aberta (sem alvo)."""
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    ex.missing_symbols = {"ADAUSDT"}
    _tick_at(ex, r, 101.5, n=2)
    assert ex.orders == [] and "ADAUSDT" in r.pairs
    _tick_at(ex, r, 98.9)
    assert [c[1] for c in bot.closed] == ["SHORT"]


@pytest.mark.parametrize("account_id", ["1", "3"])
def test_drain_from_the_panel_adds_and_survives_restart_on_main_and_worker(_four_levels, monkeypatch, tmp_path, account_id):
    """Conta 1 (rota direta) e worker (control.json) passam pelo mesmo runner; o restart lê a drenagem do bot_state."""
    from trading_bot.core import control_file as cf
    monkeypatch.setenv("TRADING_BOT_ACCOUNT_ID", account_id)
    monkeypatch.setattr(config, "CONTROL_FILE_ENABLED", True)
    monkeypatch.setattr(config, "RUNTIME_DIR", str(tmp_path))
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    bot.kill_switch, bot._state_file_path = None, str(tmp_path / "bot_state.json")
    leg = _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    if account_id == "1":
        mg.set_pair_drain(bot, "ADAUSDT", True, "dashboard")
    else:
        cf.write_control(str(tmp_path), commands=[{"id": "d1", "cmd": "drain", "symbol": "ADAUSDT"}])
        bot._apply_control_file()
    assert r.drain == {"ADAUSDT"}
    _tick_at(ex, r, 101.5, n=2)
    assert leg.level == 2 and len(ex.orders) == 1

    bot2 = _bot(ex)
    r2 = bot2.martingale = mg.MartingaleRunner(bot2)
    bot2.kill_switch, bot2._state_file_path = None, bot._state_file_path
    assert r2.account_id == int(account_id) and bot2.load_state() is True and r2.start()
    bot2.paused = False
    assert r2.drain == {"ADAUSDT"}
    _tick_at(ex, r2, 101.5, n=2)
    assert len(ex.orders) == 1                                 # restart não repete o degrau nem abre a LONG
    _tick_at(ex, r2, 103.1, n=2)
    assert r2.pairs["ADAUSDT"].legs["SHORT"].level == 3 and [o["position_side"] for o in ex.orders] == ["SHORT"] * 2
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", True)
    ex.balance = r2.peak = 100.0                               # 1 vaga: a drenada a segura também depois do restart
    _scored(r2, BNB="green", ADA="green")
    _tick_at(ex, r2, 103.1, n=3)
    assert list(r2.pairs) == ["ADAUSDT"]


def _adopt(r, *syms):
    for sym in syms:
        r._add_pair(sym, r.bot.exchange.get_symbol_info(sym), since=0.0)


def test_draining_pair_holds_its_slot_until_it_closes_then_the_next_enters(_one_slot_auto):
    """Decisão do dono (24/12/26): a drenada segura a vaga; a substituta só entra quando ela fechar."""
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    _scored(r, BNB="green", TRX="green", ADA="green")
    _tick_at(ex, r, 100.0, n=5)
    assert list(r.pairs) == ["ADAUSDT"] and ex.orders == []    # vaga presa: BNB espera
    _tick_at(ex, r, 98.9, n=2)                                 # alvo → no tick seguinte a vaga libera e BNB entra
    assert bot.closed == [("ADAUSDT", "SHORT", "Martingale TP nível 1")]
    assert list(r.pairs) == ["BNBUSDT"] and {o["symbol"] for o in ex.orders} == {"BNBUSDT"}


def test_more_pairs_than_slots_keeps_everything_and_only_blocks_new_ones(_one_slot_auto):
    """1º ciclo depois do deploy: BNB entrou no lugar de ADA e TRX (regra antiga). Ninguém sai; BNB segue ciclando,
    mesmo vermelho, e par novo só entra quando couber."""
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    bot, r = _runner(ex, pairs=("BNBUSDT", "ADAUSDT", "TRXUSDT"))
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0, sym="TRXUSDT")
    r.drain |= {"ADAUSDT", "TRXUSDT"}
    _scored(r, XRP="green", BNB="red", ADA="green", TRX="green")
    _tick_at(ex, r, 100.0, n=3)
    assert set(r.pairs) == {"BNBUSDT", "ADAUSDT", "TRXUSDT"} and bot.closed == []
    assert [o["symbol"] for o in ex.orders] == ["BNBUSDT"] * 2
    ex.positions = [p for p in ex.positions if p["symbol"] != "BNBUSDT"]   # BNB zerou: reabre nela mesma
    _forget_closed(ex, bot)
    _tick_at(ex, r, 100.0, n=2)
    assert [o["symbol"] for o in ex.orders] == ["BNBUSDT"] * 4 and "XRPUSDT" not in r.pairs
    ex.positions = [p for p in ex.positions if p["symbol"] == "BNBUSDT"]   # as drenadas fecharam: 1 par em 1 vaga
    _forget_closed(ex, bot)
    _scored(r, XRP="green", BNB="green")
    _tick_at(ex, r, 100.0, n=3)
    assert list(r.pairs) == ["BNBUSDT"]


def test_undrain_does_not_duplicate_the_slot(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    _scored(r, BNB="green", ADA="green")
    r.drain.add("ADAUSDT")
    _tick_at(ex, r, 100.0, n=2)
    r.drain.discard("ADAUSDT")
    _tick_at(ex, r, 100.0, n=3)
    assert list(r.pairs) == ["ADAUSDT"] and [o["position_side"] for o in ex.orders] == ["LONG"]   # voltou a abrir os dois lados


def test_sheet_band_change_counts_the_draining_pair(_one_slot_auto):
    ex = _Ex(balance=300.0, min_notional=0.5)                  # faixa 300: 2 vagas
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    _scored(r, BNB="green", TRX="green", ADA="green")
    _tick_at(ex, r, 100.0, n=3)
    assert list(r.pairs) == ["ADAUSDT", "BNBUSDT"]             # subiu pra 2: ADA presa + 1 novo, não 2
    ex.balance = r.peak = 100.0                                # caiu pra 1 vaga
    ex.positions = [p for p in ex.positions if p["symbol"] == "ADAUSDT"]
    _tick_at(ex, r, 100.0, n=3)
    assert list(r.pairs) == ["ADAUSDT", "BNBUSDT"]             # nada é retirado por causa da drenada


@pytest.mark.parametrize("why", ["bloqueada", "blacklist"])
def test_blocked_or_blacklisted_open_leg_still_frees_the_slot_even_if_drained(_one_slot_auto, monkeypatch, why):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    if why == "blacklist":
        monkeypatch.setattr(config, "PAIR_BLACKLIST", ["ADAUSDT"])
    else:
        BLOCKED["coins"] = ["ADA"]
        r.blocklist._read_at = -1e9
    _scored(r, BNB="green", ADA="green")
    _tick_at(ex, r, 100.0, n=2)
    assert list(r.pairs) == ["ADAUSDT", "BNBUSDT"]


@pytest.mark.parametrize("extra", [False, True])
def test_red_draining_pair_still_leaves_at_breakeven_with_the_slot_held(_one_slot_auto, extra):
    """A saída no zero-a-zero só espia a candidata: dispara com a vaga presa (e com pares em excesso) e o lugar é reocupado
    uma vez só, no mesmo tick, se couber."""
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    if extra:
        _adopt(r, "TRXUSDT")
        _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0, sym="TRXUSDT")
    r.drain.add("ADAUSDT")
    _scored(r, BNB="green", TRX="green", ADA="red")
    ex.positions[0]["unrealized_pnl"] = -0.5
    _tick_at(ex, r, 100.0)
    assert bot.closed == []
    ex.positions[0]["unrealized_pnl"] = 0.01
    _tick_at(ex, r, 100.0, n=2)
    assert bot.closed == [("ADAUSDT", "SHORT", "Martingale: par vermelho saindo no zero-a-zero")]
    assert list(r.pairs) == (["TRXUSDT"] if extra else ["BNBUSDT"])


def test_draining_pair_is_removed_once_flat_and_never_re_added(_one_slot_auto, _drain_ada, caplog):
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    bot, r = _runner(ex, pairs=("ADAUSDT", "TRXUSDT"))
    r.drain = set(config.MARTINGALE_DRAIN_PAIRS)
    _scored(r, ADA="green", TRX="yellow")
    caplog.set_level("INFO")
    r.tick()
    assert list(r.pairs) == ["TRXUSDT"] and "ADAUSDT drenado" in caplog.text
    assert all(o["symbol"] == "TRXUSDT" for o in ex.orders)
    _tp_closed_all(ex, r)
    _scored(r, ADA="green", TRX="red")                         # ADA 1º no ranking, mas drenando: não volta
    r.tick()
    assert "ADAUSDT" not in r.pairs


def test_blacklisted_pair_with_open_leg_drains_to_tp_and_never_returns(_one_slot_auto, monkeypatch, caplog):
    # 07/12/26: BCH na blacklist; conta 1 tinha BCH LONG aberto no state. Nada fecha à força: a perna
    # segue até o TP, não adiciona nem reabre, a vaga é reocupada já no 1º tick e BCH nunca volta.
    monkeypatch.setattr(config, "PAIR_BLACKLIST", ["BCHUSDT"])
    monkeypatch.setattr(config, "MARTINGALE_DRAIN_PAIRS", [])
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    bot, r = _runner(ex, pairs=("BCHUSDT", "ADAUSDT"))         # "state" antigo ainda com BCH
    assert r.drain == {"BCHUSDT"}
    bch = r.pairs["BCHUSDT"].legs["LONG"]
    bch.level, bch.last_fill, bch.avg, bch.qty = 2, 100.0, 100.0, 1.0
    ex.positions = [{"symbol": "BCHUSDT", "side": "LONG", "entry_price": 100.0, "quantity": 1.0, "unrealized_pnl": -0.2, "mark_price": 100.0}]
    _scored(r, BCH="green", ADA="green")
    caplog.set_level("INFO")
    ex.price = 97.0                                            # cruzou a adição do LONG: nada pra BCH
    r.tick()
    assert bch.level == 2 and r.snapshot()["draining"] == ["BCHUSDT"]
    assert {o["symbol"] for o in ex.orders} == {"ADAUSDT"}     # ADA ocupa a vaga; BCH sem base/adição
    ex.price = 101.5                                           # TP do LONG de BCH (1%)
    r.tick()
    assert ("BCHUSDT", "LONG", "Martingale TP nível 2") in bot.closed
    r.tick()
    assert "BCHUSDT" not in r.pairs and "BCHUSDT drenado" in caplog.text
    _tp_closed_all(ex, r)
    _scored(r, BCH="green", ADA="red")                         # BCH 1º no ranking: mesmo assim não volta
    r.tick()
    assert "BCHUSDT" not in r.pairs and all(o["symbol"] != "BCHUSDT" for o in ex.orders)


# ───────────── a marca de Drenar sai sozinha depois que a moeda fecha (28/12/26) ─────────────
_WAIT_S = 360 * 60


@pytest.fixture
def _clock(monkeypatch, _one_slot_auto):
    """1 vaga, auto-pares ligado, espera padrão de 6 h e relógio de parede controlado (o monotonic segue real)."""
    monkeypatch.setattr(config, "MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES", 360)
    monkeypatch.setattr(config, "MARTINGALE_DRAIN_PAIRS", [])
    now = [1_800_000_000.0]
    monkeypatch.setattr(mg.time, "time", lambda: now[0])
    return now


def _drained_and_closed(ex, coins=("BNB",)):
    """ADA (1ª do ranking) drenada pelo dono com SHORT aberta, que fecha no alvo."""
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    mg.set_pair_drain(bot, "ADAUSDT", True, "dashboard")
    _scored(r, ADA="green", **{c: "green" for c in coins})
    _tick_at(ex, r, 98.9, n=3)
    assert bot.closed == [("ADAUSDT", "SHORT", "Martingale TP nível 1")] and "ADAUSDT" not in r.pairs
    return bot, r


def _restart(bot, ex, path):
    """Reinício de verdade: grava o bot_state, lê num bot novo e dá start."""
    bot.kill_switch, bot._state_file_path = None, str(path)
    assert bot.save_state() is not False
    bot2 = _bot(ex)
    bot2.kill_switch, bot2._state_file_path = None, str(path)
    r2 = bot2.martingale = mg.MartingaleRunner(bot2)
    assert bot2.load_state() is True and r2.start()
    bot2.paused = False
    return bot2, r2


def test_drain_mark_goes_away_and_the_other_coin_gets_the_slot_first(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _drained_and_closed(ex)
    assert list(r.pairs) == ["BNBUSDT"]                        # a vaga foi pra outra, embora ADA seja a 1ª do ranking
    _clock[0] += _WAIT_S - 60
    r.tick()
    assert "ADAUSDT" in r.excluded
    _clock[0] += 120
    r.tick()
    assert r.drain == set() and list(r.pairs) == ["BNBUSDT"]   # solta, sem tirar ninguém da vaga
    _tp_closed_all(ex, r)
    _scored(r, ADA="green", BNB="red")
    r.tick()
    assert list(r.pairs) == ["ADAUSDT"]                        # e volta a ser opção como as outras


def test_drained_coin_alone_waits_with_the_slot_empty_then_returns(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _drained_and_closed(ex, coins=())
    _clock[0] += _WAIT_S - 60
    _tick_at(ex, r, 100.0, n=3)
    assert r.pairs == {} and ex.orders == [] and not bot.paused
    _clock[0] += 120
    _tick_at(ex, r, 100.0, n=2)
    assert list(r.pairs) == ["ADAUSDT"] and [o["symbol"] for o in ex.orders] == ["ADAUSDT"] * 2


@pytest.mark.parametrize("account_id", ["1", "3"])
def test_drain_wait_survives_restart_on_main_and_worker(_clock, monkeypatch, tmp_path, account_id):
    """Sem par ativo o start() volta pra moeda inicial (ADA, a drenada): o reinício não pode reabri-la antes da hora."""
    monkeypatch.setenv("TRADING_BOT_ACCOUNT_ID", account_id)
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _drained_and_closed(ex, coins=())
    r.applied_start = ["ADAUSDT"]
    _clock[0] += _WAIT_S - 600
    bot, r = _restart(bot, ex, tmp_path / "bot_state.json")
    assert r.account_id == int(account_id)
    _scored(r, ADA="green")
    _tick_at(ex, r, 100.0, n=3)
    assert r.pairs == {} and ex.orders == [] and not bot.paused
    _clock[0] += 660                                           # a espera conta de quando fechou, não do reinício
    _tick_at(ex, r, 100.0, n=2)
    assert list(r.pairs) == ["ADAUSDT"] and r.drain == set()


def test_old_saved_mark_of_a_coin_without_position_clears_itself(_clock, tmp_path):
    """bot_state de antes desta regra: só `martingale_drain_pairs`, sem a hora do fechamento."""
    import json
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _runner(ex, pairs=("BNBUSDT",))
    r.drain |= {"ADAUSDT", "LINKUSDT"}
    path = tmp_path / "bot_state.json"
    bot.kill_switch, bot._state_file_path = None, str(path)
    bot.save_state()
    state = json.loads(path.read_text())
    state.pop("martingale_drain_closed", None)
    path.write_text(json.dumps(state))
    bot2 = _bot(ex, pairs=("BNBUSDT",))
    bot2.kill_switch, bot2._state_file_path = None, str(path)
    r2 = bot2.martingale = mg.MartingaleRunner(bot2)
    assert bot2.load_state() is True and r2.start() and r2.drain == {"ADAUSDT", "LINKUSDT"}
    r2.tick()
    assert r2.drain == {"ADAUSDT", "LINKUSDT"}                 # não se sabe quando fechou: conta do 1º tick
    _clock[0] += _WAIT_S + 60
    r2.tick()
    assert r2.drain == set()


def test_empty_or_failed_read_does_not_release_an_open_drained_coin(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _runner(ex)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    r.drain.add("ADAUSDT")
    real, pos = ex.get_open_positions, list(ex.positions)
    ex.get_open_positions = MagicMock(side_effect=RuntimeError("API fora"))
    _tick_at(ex, r, 100.0, n=3)
    _clock[0] += _WAIT_S + 60
    r.tick()
    assert r.drain == {"ADAUSDT"} and r.drain_closed == {}     # falha: tick adiado, nada conta
    ex.get_open_positions, ex.positions = real, []
    _tick_at(ex, r, 100.0, n=2)                                # duas leituras vazias: sai da vaga e o relógio começa
    assert "ADAUSDT" in r.drain_closed
    ex.positions = pos                                         # a posição reaparece: a marca fica e o relógio zera
    _clock[0] += _WAIT_S + 60
    _tick_at(ex, r, 100.0, n=2)
    assert r.drain == {"ADAUSDT"} and r.drain_closed == {}


def test_env_drain_and_blacklist_are_permanent(_clock, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_DRAIN_PAIRS", ["ADAUSDT"])
    monkeypatch.setattr(config, "PAIR_BLACKLIST", ["BCHUSDT"])
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _runner(ex, pairs=("BNBUSDT",))
    r.tick()
    _clock[0] += _WAIT_S * 10
    _tick_at(ex, r, 100.0, n=2)
    assert r.drain == {"ADAUSDT", "BCHUSDT"} and r.drain_closed == {}


def test_owner_block_outlives_the_drain_mark(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _drained_and_closed(ex, coins=())
    BLOCKED["coins"], r.blocklist._read_at = ["ADA"], -math.inf
    _clock[0] += _WAIT_S + 60
    _tick_at(ex, r, 100.0, n=3)
    assert r.drain == set() and "ADAUSDT" in r.excluded and r.pairs == {}


def test_choosing_the_drained_coin_as_start_coin_ends_the_wait(_clock):
    """Trocar moeda (robô pausado) pra uma que ainda espera: vale a escolha do dono, não o ranking."""
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _drained_and_closed(ex)
    _tp_closed_all(ex, r)
    bot.paused, r.applied_start, r._choice_at = True, ["BNBUSDT"], -math.inf
    START["coins"] = ["ADA"]
    r.tick()
    bot.paused = False
    _tick_at(ex, r, 100.0, n=2)
    assert list(r.pairs) == ["ADAUSDT"] and r.drain == set()


def test_drained_again_waits_from_the_new_close(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _drained_and_closed(ex, coins=())
    r.drain.discard("ADAUSDT")                                 # /undrain no Telegram encerra a espera
    _tick_at(ex, r, 100.0, n=2)
    assert list(r.pairs) == ["ADAUSDT"]
    _clock[0] += _WAIT_S - 60
    mg.set_pair_drain(bot, "ADAUSDT", True, "dashboard")
    _tp_closed_all(ex, r)
    r.tick()
    _clock[0] += 120
    _tick_at(ex, r, 100.0, n=2)
    assert r.drain == {"ADAUSDT"} and r.pairs == {}


# ───────────── moedas bloqueadas pelo dono da conta (página Moedas → platform.db) ─────────────
def test_blocked_coin_neither_adds_nor_reopens_but_still_takes_profit(monkeypatch):
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", False)
    r.tick()
    ex.price = 98.5
    r.tick()
    ex.price = 97.0
    r.tick()                                                   # LONG nível 3
    BLOCKED["coins"] = ["ADA"]                                 # o dono bloqueia ADA com a escada aberta
    r.blocklist._read_at = -1e9                                # expira o cache de 30 s
    n = len(ex.orders)
    ex.price = 95.5
    r.tick()                                                   # cruzou a próxima adição: nada
    assert r.pairs["ADAUSDT"].legs["LONG"].level == 3 and len(ex.orders) == n
    ex.price = 96.0                                            # SHORT (reaberta a 97 após TP) → TP em 96.03
    r.tick()
    assert ("ADAUSDT", "SHORT", "Martingale TP nível 1") in bot.closed
    r.tick()                                                   # SHORT fechada não reabre
    assert len(ex.orders) == n and r.pairs["ADAUSDT"].legs["SHORT"].level == 0
    assert r.snapshot()["draining"] == ["ADAUSDT"] and "ADAUSDT" not in r.drain   # fora de operação sem entrar na drenagem do operador
    BLOCKED["coins"] = []                                      # liberou de novo: a SHORT reabre na base
    r.blocklist._read_at = -1e9
    r.tick()
    assert len(ex.orders) == n + 1 and r.snapshot()["draining"] == []


def test_blocked_coin_leaves_its_slot_and_is_never_picked_even_as_red_fallback(_one_slot_auto, caplog):
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    BLOCKED["coins"] = ["ADA", "BNB"]
    bot, r = _runner(ex, pairs=("ADAUSDT",))
    _scored(r, BNB="green", ADA="green", TRX="yellow")         # BNB é o 1º do ranking, mas está bloqueada
    caplog.set_level("INFO")
    r.tick()
    assert list(r.pairs) == ["TRXUSDT"] and "ADAUSDT bloqueado pelo dono da conta" in caplog.text
    assert all(o["symbol"] == "TRXUSDT" for o in ex.orders)
    _tp_closed_all(ex, r)
    del r.pairs["TRXUSDT"]                                     # vaga livre e só sobram vermelhas: a bloqueada continua fora
    BLOCKED["coins"] = ["ADA", "BNB", "TRX"]
    r.blocklist._read_at = -1e9
    _scored(r, BNB="red", ADA="red", TRX="red", XRP="red")
    r.tick()
    assert list(r.pairs) == ["XRPUSDT"]                        # 1º vermelho NÃO bloqueado


def test_blocked_coins_survive_restart_via_state_until_the_db_is_readable(monkeypatch):
    from trading_bot.core.bot_state_serde import BotStatePersistence

    ex = _Ex(min_notional=1.0)
    BLOCKED["coins"] = ["TRX"]
    bot, r = _runner(ex)
    r.tick()
    bot.kill_switch = None
    assert BotStatePersistence(bot).build_payload()["martingale_blocked_pairs"] == ["TRXUSDT"]

    def broken():
        raise RuntimeError("database is locked")
    monkeypatch.setattr(mg, "_platform_store", broken)         # restart com o banco ilegível
    r2 = mg.MartingaleRunner(_bot(ex))
    r2.blocklist.seed(["TRXUSDT"])                             # bot.load_state() faz isso com state['martingale_blocked_pairs']
    assert r2.excluded - r2.drain == {"TRXUSDT"}               # drain já traz a PAIR_BLACKLIST da plataforma (BCH)


def test_all_coins_blocked_opens_no_new_cycle_no_fallback_and_open_leg_still_takes_profit(_one_slot_auto, caplog):
    """Dono bloqueia TODAS (sem teto desde 16/12/26): perna aberta segue até o TP, nada reabre nem adiciona, nenhuma
    moeda (verde, vermelha ou da env/planilha) entra na vaga, e o runner segue rodando com a vaga vazia."""
    from trading_bot.services.martingale_pair_score import strategy_universe
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga; sem tickers: universo = as 28 verdes
    bot, r = _runner(ex)
    r.tick()
    ex.price = 98.5
    r.tick()                                                   # LONG nível 2, SHORT reaberta: escada aberta em ADA
    caplog.set_level("INFO")
    BLOCKED["coins"] = strategy_universe(ex)                   # "Bloquear todas"
    r.blocklist._read_at = -1e9
    _scored(r, **{b: "green" for b in BLOCKED["coins"]})       # todas verdes: mesmo assim nenhuma é candidata
    n = len(ex.orders)
    ex.price = 97.0
    r.tick()                                                   # cruzou a adição da LONG: nada
    assert len(ex.orders) == n and list(r.pairs) == ["ADAUSDT"] and r.pairs["ADAUSDT"].legs["LONG"].level == 2
    ex.price = 96.0                                            # SHORT → TP: fecha e não reabre
    r.tick()
    assert ("ADAUSDT", "SHORT", "Martingale TP nível 1") in bot.closed and len(ex.orders) == n
    _tp_closed_all(ex, r)                                      # LONG também zerou
    for _ in range(3):
        r.tick()
    assert r.pairs == {} and len(ex.orders) == n and r.enabled and not bot.paused   # vaga vazia, sem fallback, sem pausa
    assert "ADAUSDT bloqueado pelo dono da conta" in caplog.text
    assert caplog.text.count("nenhuma verde/amarela elegível") == 1                    # vaga vazia: 1 aviso (1×/hora), não 1 por tick
    r2 = mg.MartingaleRunner(_bot(ex))                         # restart sem par salvo: cai na env (ADA), que está bloqueada
    r2.bot.martingale = r2
    assert r2.start()
    r2.score_cache = r.score_cache
    r2.tick()
    assert r2.pairs == {} and len(ex.orders) == n



def test_all_coins_mark_blocks_coins_outside_the_saved_list_including_new_ones(_one_slot_auto):
    """Marca "bloquear todas, inclusive as novas": a lista salva tinha só ADA, mas TRX/XRP (entraram depois no universo,
    verdes) também ficam fora; perna aberta segue até o TP; desligar a marca volta a valer só a lista."""
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    bot, r = _runner(ex)
    r.tick()                                                   # ADA aberta (LONG + SHORT)
    BLOCKED.update(coins=["ADA"], all=True)                    # "Bloquear todas" + Salvar quando o universo só tinha ADA
    r.blocklist._read_at = -1e9
    _scored(r, TRX="green", XRP="green", ADA="green")
    n = len(ex.orders)
    assert "TRXUSDT" in r.excluded and "NEWUSDT" in r.excluded and r.snapshot()["draining"] == ["ADAUSDT"]
    ex.price = 98.5
    r.tick()                                                   # LONG cruzou a adição: nada
    assert len(ex.orders) == n
    _tp_closed_all(ex, r)
    for _ in range(2):
        r.tick()
    assert r.pairs == {} and len(ex.orders) == n               # TRX/XRP verdes, fora da lista salva: nenhuma entra
    BLOCKED.update(all=False)                                  # liberou uma moeda: marca desligada, vale a lista
    r.blocklist._read_at = -1e9
    r.tick()
    assert list(r.pairs) in (["TRXUSDT"], ["XRPUSDT"]) and len(ex.orders) > n


def test_all_coins_mark_survives_restart_via_state(monkeypatch):
    from trading_bot.core.bot_state_serde import BotStatePersistence

    ex = _Ex(min_notional=1.0)
    BLOCKED.update(coins=[], all=True)
    bot, r = _runner(ex)
    r.tick()
    bot.kill_switch = None
    assert BotStatePersistence(bot).build_payload()["martingale_blocked_all"] is True

    def broken():
        raise RuntimeError("database is locked")
    monkeypatch.setattr(mg, "_platform_store", broken)
    r2 = mg.MartingaleRunner(_bot(ex))
    r2.blocklist.seed([], True)                                # bot.load_state() com state['martingale_blocked_all']
    assert "ADAUSDT" in r2.excluded and "NEWUSDT" in r2.excluded

def test_pair_outside_drain_list_behaves_as_before(_drain_ada):
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex, pairs=("TRXUSDT",))
    r.tick()
    assert [o["symbol"] for o in ex.orders] == ["TRXUSDT", "TRXUSDT"] and r.snapshot()["draining"] == []


def test_base_rejected_three_times_frees_slot_and_marks_symbol_missing(_one_slot_auto, caplog):
    # 40805 "Unsupported operation" no CRV (05/12/26): código novo, mesmo loop de base LONG+SHORT a cada ciclo.
    # Genérico: 3 rejeições seguidas da base → par indisponível neste ambiente, persistido via _mark_missing.
    ex = _Ex(balance=300.0, min_notional=1.0)   # faixa 300 → 2 moedas, só ADA ativo
    ex.missing_symbols = set()
    ex._mark_missing = MagicMock(side_effect=ex.missing_symbols.add)
    real = ex.place_market_order
    ex.place_market_order = lambda **kw: None if kw["symbol"] == "BNBUSDT" else real(**kw)
    bot, r = _runner(ex)
    _scored(r, ADA="yellow", BNB="green", TRX="green")   # BNB 1º do ranking
    caplog.set_level("WARNING")
    r.tick()                                              # BNB entra; base LONG+SHORT rejeitadas (2×)
    assert "BNBUSDT" in r.pairs
    r.tick()                                              # 3ª rejeição → vaga liberada
    assert "BNBUSDT" not in r.pairs
    ex._mark_missing.assert_called_once_with("BNBUSDT")
    assert caplog.text.count("BNBUSDT base rejeitada 3× seguidas — vaga liberada") == 1
    r.tick()
    assert list(r.pairs) == ["ADAUSDT", "TRXUSDT"]        # próximo do ranking entra; BNB não volta
    assert {o["symbol"] for o in ex.orders if o["symbol"] != "ADAUSDT"} == {"TRXUSDT"}


def test_base_rejected_twice_then_filled_resets_counter_and_keeps_pair():
    ex = _Ex(balance=100.0, min_notional=1.0)
    ex._mark_missing = MagicMock()
    real, rejects = ex.place_market_order, iter([True, True])
    ex.place_market_order = lambda **kw: None if next(rejects, False) else real(**kw)
    bot, r = _runner(ex)
    r.tick()                                              # LONG e SHORT rejeitadas (2×)
    assert r._base_rejects == {"ADAUSDT": 2} and "ADAUSDT" in r.pairs
    r.tick()                                              # abre → zera
    assert r._base_rejects == {} and "ADAUSDT" in r.pairs and len(ex.positions) == 2
    ex._mark_missing.assert_not_called()


def _reject(ex, code, msg, only=None):
    """place_market_order recusando como os clientes reais (None + last_order_error); `only` = filtro (symbol, side)."""
    real, sent = ex.place_market_order, []

    def place(**kw):
        ex.last_order_error = None
        if only is None or only == (kw["symbol"], kw["position_side"]):
            sent.append(kw)
            ex.last_order_error = type("ApiError", (Exception,), {"code": code})(msg)
            return None
        return real(**kw)
    ex.place_market_order = place
    return real, sent


def _missing_ex(**kw):
    ex = _Ex(**kw)
    ex.missing_symbols = set()
    ex._mark_missing = MagicMock(side_effect=ex.missing_symbols.add)
    ex.unmark_missing = MagicMock(side_effect=ex.missing_symbols.discard)
    return ex


NO_MARGIN = ("40762", "The order amount exceeds the balance")


def test_no_margin_never_burns_the_universe_and_waits_before_retrying(_one_slot_auto, monkeypatch, caplog):
    """24/12/26: 3 recusas por margem (~4 s) marcavam a moeda como inexistente pra sempre e passavam pra próxima."""
    clock = [1000.0]
    monkeypatch.setattr(mg.time, "monotonic", lambda: clock[0])
    ex = _missing_ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    _scored(r, ADA="green", BNB="green", TRX="green")
    real, sent = _reject(ex, *NO_MARGIN)
    caplog.set_level("WARNING")
    for _ in range(12):
        r.tick()
    assert len(sent) == 1 and list(r.pairs) == ["ADAUSDT"] and ex.missing_symbols == set()
    assert caplog.text.count("sem margem livre para a base LONG ADAUSDT") == 1 and "nova tentativa em 5 min" in caplog.text
    clock[0] += mg.BASE_RETRY_BACKOFF_S
    r.tick()
    assert len(sent) == 2                                      # venceu o prazo: 1 tentativa, e espera de novo
    ex.place_market_order = real                               # margem voltou
    clock[0] += mg.BASE_RETRY_BACKOFF_S
    r.tick()
    assert len(ex.positions) == 2 and r._base_retry_at == {}


@pytest.mark.parametrize("code,msg", [NO_MARGIN, ("40805", "Unsupported operation")])
def test_rejected_base_never_drops_a_pair_whose_other_leg_is_open(_one_slot_auto, monkeypatch, code, msg):
    """O SHORT aberto ficava órfão (sem alvo) quando a base LONG do mesmo par era recusada 3×."""
    clock = [1000.0]
    monkeypatch.setattr(mg.time, "monotonic", lambda: clock[0])
    ex = _missing_ex(balance=100.0, min_notional=1.0)
    bot, r = _runner(ex)
    r.tick()
    ex.positions = [p for p in ex.positions if p["side"] == "SHORT"]   # LONG fechou no alvo
    _forget_closed(ex, bot)
    real, sent = _reject(ex, code, msg, only=("ADAUSDT", "LONG"))
    for _ in range(12):
        r.tick()
    assert "ADAUSDT" in r.pairs and ex.missing_symbols == set() and len(sent) == (1 if code == "40762" else 3)
    ex.price = 98.9
    r.tick()
    assert ("ADAUSDT", "SHORT", "Martingale TP nível 1") in bot.closed


def test_symbol_marked_missing_keeps_the_open_leg_until_target_and_leaves_when_flat(monkeypatch):
    """40940/40034 numa adição marca o símbolo de verdade: sem ordens novas, mas o alvo da perna aberta vale."""
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", False)
    ex = _missing_ex(min_notional=1.0)
    bot, r = _runner(ex)
    r.tick()
    ex.missing_symbols.add("ADAUSDT")
    n = len(ex.orders)
    ex.price = 98.5                                            # SHORT no alvo, LONG no degrau
    for _ in range(3):
        r.tick()
    assert "ADAUSDT" in r.pairs and len(ex.orders) == n and [c[1] for c in bot.closed] == ["SHORT"]
    ex.price = 101.0
    r.tick()
    assert [c[1] for c in bot.closed] == ["SHORT", "LONG"]
    r.tick()
    assert "ADAUSDT" not in r.pairs                            # zerado: aí sim o inexistente sai


def test_boot_takes_back_an_open_position_of_a_symbol_marked_missing(monkeypatch, caplog):
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", False)
    ex = _missing_ex(min_notional=1.0)
    ex.missing_symbols |= {"BNBUSDT", "TRXUSDT"}
    ex.positions = [{"symbol": "BNBUSDT", "side": "SHORT", "entry_price": 100.0, "quantity": 0.1, "unrealized_pnl": 0.0, "mark_price": 100.0}]
    caplog.set_level("WARNING")
    bot, r = _runner(ex, pairs=("ADAUSDT", "TRXUSDT"))
    assert list(r.pairs) == ["ADAUSDT", "BNBUSDT"] and ex.missing_symbols == {"TRXUSDT"}   # sem posição: segue fora
    assert "BNBUSDT estava marcado como inexistente, mas tem posição aberta" in caplog.text
    ex.price = 98.9
    r.tick()
    assert ("BNBUSDT", "SHORT") in [c[:2] for c in bot.closed]


def test_rejected_level_add_backs_off_five_minutes_then_retries(monkeypatch, caplog):
    # 45121 (mark vs market) no LINK SHORT (05/12/26): a adição era retentada a cada tick, 26 erros em 4 min.
    clock = [1000.0]
    monkeypatch.setattr(mg.time, "monotonic", lambda: clock[0])
    ex = _Ex(min_notional=1.0)
    bot, r = _runner(ex)
    r.tick()                                              # bases
    real = ex.place_market_order
    ex.place_market_order = lambda **kw: None if kw["position_side"] == "LONG" else real(**kw)
    long_leg = r.pairs["ADAUSDT"].legs["LONG"]
    caplog.set_level("WARNING")
    ex.price = 98.5                                       # −1,5%: adição LONG recusada
    r.tick()
    longs = lambda: [o for o in ex.orders if o["position_side"] == "LONG"]   # noqa: E731
    assert long_leg.level == 1 and long_leg.add_retry_at == 1000.0 + mg.ADD_RETRY_BACKOFF_S
    for _ in range(3):                                    # dentro dos 5 min: nenhuma tentativa nova na perna
        clock[0] += 60
        r.tick()
    assert len(longs()) == 1 and long_leg.level == 1
    assert caplog.text.count("LONG ADAUSDT adição nível 1 recusada — nova tentativa em 5 min") == 1
    ex.place_market_order = real
    clock[0] += mg.ADD_RETRY_BACKOFF_S                    # prazo vencido: tenta de novo e entra → backoff zera
    r.tick()
    assert long_leg.level == 2 and long_leg.add_retry_at == 0.0 and len(longs()) == 2


def test_market_breaker_blocks_base_and_new_pair_but_adds_level_and_closes_tp(caplog, monkeypatch):
    """Freio de mercado ativo: ciclo novo (base) e par novo não abrem; adição de nível e TP seguem normais."""
    ex = _Ex(min_notional=1.0)
    bot = _bot(ex)
    bot.save_state = MagicMock()
    r = mg.MartingaleRunner(bot)
    r.start()
    r.tick()                                   # 2 bases abertas
    btc = [100.0]
    r.breaker._fetch = lambda: btc[0]
    r.breaker._sampled_at = float("-inf")
    r.tick()                                   # 1ª amostra do BTC a 100
    btc[0] = 95.0                              # depois cai 5%
    r.breaker._sampled_at = float("-inf")
    rebalanced = []
    monkeypatch.setattr(r, "_rebalance", lambda *a, **k: rebalanced.append(1))
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", True)
    r.score_cache = SimpleNamespace(get=lambda: {"scores": {"ADAUSDT": {"color": "green"}}})
    ex.price = 98.5                            # SHORT bate o TP; LONG adiciona
    with caplog.at_level("INFO"):
        r.tick()
        r.tick()
    assert r.breaker.active and r.breaker.payload()["active"] and r.breaker.payload()["reason"] == "BTC caiu 5.0% em 15 min"
    assert bot.save_state.called and bot.telegram.send_message.call_args[0][0].startswith("🛑 Freio de mercado: BTC caiu 5.0% em 15 min. Sem rodadas novas por 120 min.")
    assert rebalanced == []                    # sem par novo
    assert [c[1] for c in bot.closed] == ["SHORT"]
    assert r.pairs["ADAUSDT"].legs["LONG"].level == 2 and r.pairs["ADAUSDT"].legs["SHORT"].level == 0
    assert len(ex.orders) == 3 and sum("modo defensivo" in m for m in caplog.messages) == 1
    r.breaker.until = 0.0                      # hold acabou e a janela de 60 min já virou (hold 120 > janela)
    r.breaker.reason = ""
    r.breaker.prices.clear()
    r.tick()
    assert len(ex.orders) == 4 and r.pairs["ADAUSDT"].legs["SHORT"].level == 1 and len(rebalanced) == 1


# ───────────── Trocar: drenagem com destino escolhido pelo dono (29/12/26) ─────────────
def _swapping(ex, to="ETHUSDT", pairs=("ADAUSDT",), **colors):
    """ADA com SHORT aberta e a troca pedida; BNB verde e 1ª do ranking, para provar que quem escolhe é o dono."""
    bot, r = _runner(ex, pairs)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    _scored(r, **(colors or dict(BNB="green", ADA="green", ETH="red")))
    mg.set_pair_swap(bot, "ADAUSDT", to, "dashboard")
    return bot, r


def _announced(bot):
    return " | ".join(c.args[0] for c in bot.telegram.send_message.call_args_list)


def test_swap_waits_for_the_target_price_then_the_chosen_coin_enters(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga
    bot, r = _swapping(ex)
    assert r.drain == {"ADAUSDT"} and r.snapshot()["swaps"] == [{"from": "ADAUSDT", "to": "ETHUSDT", "wait": ""}]
    _tick_at(ex, r, 100.0, n=5)
    assert list(r.pairs) == ["ADAUSDT"] and ex.orders == [] and bot.closed == []   # nunca as duas ao mesmo tempo
    _tick_at(ex, r, 98.9, n=2)
    assert bot.closed == [("ADAUSDT", "SHORT", "Martingale TP nível 1")]
    assert list(r.pairs) == ["ETHUSDT"] and [o["symbol"] for o in ex.orders] == ["ETHUSDT"] * 2   # vermelha, contra BNB verde
    r.tick()
    assert r.swaps == {} and "ETHUSDT entrou na vaga" in _announced(bot)
    assert r.pairs["ETHUSDT"].since == _clock[0]               # o cooldown do ranking conta da 1ª posição


def test_swapping_leg_keeps_its_ladder_and_skips_the_breakeven_market_exit(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex, BNB="green", ADA="red", ETH="green")
    ex.positions[0]["unrealized_pnl"] = 0.01                   # drenada sem destino sairia a mercado aqui
    _tick_at(ex, r, 100.0, n=2)
    assert bot.closed == []
    _tick_at(ex, r, 101.6)
    assert [(o["symbol"], o["position_side"]) for o in ex.orders] == [("ADAUSDT", "SHORT")]   # degrau seguinte


@pytest.mark.parametrize("hold", ["pausado", "defensivo", "sem crédito"])
def test_chosen_coin_takes_the_slot_but_waits_for_the_robot_to_be_released(_clock, hold):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    if hold == "pausado":
        bot.paused = True
    elif hold == "defensivo":
        r.breaker.set_manual(True)
    else:
        bot.allow_new_cycles = False
    _tick_at(ex, r, 98.9, n=3)
    assert bot.closed and list(r.pairs) == ["ETHUSDT"] and ex.orders == []
    _clock[0] += 7 * 3600                                      # passou da espera do ranking sem abrir: segue sendo ETH
    r.breaker.set_manual(False)
    bot.paused, bot.allow_new_cycles = False, True
    _tick_at(ex, r, 98.9, n=2)
    assert list(r.pairs) == ["ETHUSDT"] and {o["symbol"] for o in ex.orders} == {"ETHUSDT"}


@pytest.mark.parametrize("when", ["fechando", "esperando a vaga"])
def test_swap_survives_restart(_clock, tmp_path, when):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    if when == "esperando a vaga":                             # ADA já fechou e ETH está bloqueada: sem par nenhum no state
        BLOCKED["coins"] = ["ETH"]
        r.blocklist._read_at = -1e9
        _tick_at(ex, r, 98.9, n=3)
        assert r.pairs == {}
    r.applied_start = ["ADAUSDT"]
    bot, r = _restart(bot, ex, tmp_path / "bot_state.json")
    _scored(r, BNB="green", ADA="green", ETH="red")
    assert r.swaps == {"ADAUSDT": "ETHUSDT"} and r.drain == {"ADAUSDT"}
    BLOCKED["coins"] = []
    _tick_at(ex, r, 98.9, n=4)
    assert list(r.pairs) == ["ETHUSDT"] and {o["symbol"] for o in ex.orders} == {"ETHUSDT"}


def test_blocked_target_keeps_the_slot_reserved_warns_once_and_can_be_changed_or_cancelled(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    BLOCKED["coins"] = ["ETH"]
    r.blocklist._read_at = -1e9
    _tick_at(ex, r, 98.9, n=6)
    assert r.pairs == {} and ex.orders == []                   # BNB verde não entra no lugar
    assert "bloqueada" in r.snapshot()["swaps"][0]["wait"] and _announced(bot).count("ainda não entrou") == 1
    _clock[0] += _WAIT_S + 60
    r.tick()
    assert "ADAUSDT" in r.drain and r.pairs == {}              # a marca de ADA não vence com a troca pendente
    mg.set_pair_swap(bot, "ADAUSDT", "TRXUSDT", "dashboard")   # outro destino, com ADA já fora
    _tick_at(ex, r, 98.9, n=2)
    assert list(r.pairs) == ["TRXUSDT"]


def test_cancelling_gives_the_slot_back_to_the_ranking(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    mg.set_pair_drain(bot, "ADAUSDT", False, "dashboard")      # Manter antes de fechar: tudo como era
    assert r.swaps == {} and r.drain == set()
    mg.set_pair_swap(bot, "ADAUSDT", "ETHUSDT", "dashboard")
    BLOCKED["coins"] = ["ETH"]
    r.blocklist._read_at = -1e9
    _tick_at(ex, r, 98.9, n=3)
    assert r.pairs == {}
    mg.set_pair_drain(bot, "ADAUSDT", False, "dashboard")      # cancelar depois de ADA fechar
    _tick_at(ex, r, 98.9, n=2)
    assert list(r.pairs) == ["BNBUSDT"] and r.swaps == {}


def test_plain_drain_after_a_swap_forgets_the_destination(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    mg.set_pair_drain(bot, "ADAUSDT", True, "dashboard")
    _tick_at(ex, r, 98.9, n=3)
    assert r.swaps == {} and list(r.pairs) == ["BNBUSDT"]


def test_rejected_first_order_reserves_the_slot_instead_of_retrying_forever(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    tries = []
    ex.place_market_order = lambda **kw: tries.append(kw["symbol"])
    _tick_at(ex, r, 98.9, n=10)
    assert set(tries) == {"ETHUSDT"} and len(tries) <= mg.BASE_REJECT_LIMIT + 1 and r.pairs == {}   # +1: o outro lado, no mesmo tick
    assert "recusou" in r.snapshot()["swaps"][0]["wait"] and _announced(bot).count("ainda não entrou") == 1


def test_blocking_the_leaving_coin_does_not_give_its_slot_to_the_ranking(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    BLOCKED["coins"] = ["ADA"]
    r.blocklist._read_at = -1e9
    _tick_at(ex, r, 100.0, n=3)
    assert list(r.pairs) == ["ADAUSDT"]
    _tick_at(ex, r, 98.9, n=2)
    assert list(r.pairs) == ["ETHUSDT"]


def test_portfolio_stop_cancels_the_swap_and_stays_paused(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    r.stop_usdt, r.stop_pct, r._follow_sheet = 0.0, 20.0, lambda *a, **k: False
    ex.balance = 70.0
    _tick_at(ex, r, 100.0, n=3)
    assert bot.paused and r.swaps == {} and "ETHUSDT" not in r.pairs and ex.orders == []
    assert "Troca cancelada: ADA → ETH" in _announced(bot)


def test_swap_only_replaces_its_own_slot_and_works_without_auto_pairs(_one_slot_auto, monkeypatch):
    ex = _Ex(balance=300.0, min_notional=0.5)                  # 2 vagas
    bot, r = _swapping(ex, pairs=("ADAUSDT", "TRXUSDT"), ETH="green", BNB="green", TRX="green", ADA="green")
    _tick_at(ex, r, 100.0, n=2)
    assert set(r.pairs) == {"ADAUSDT", "TRXUSDT"}              # ETH é a 1ª do ranking e mesmo assim espera ADA
    monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", False)
    ex.positions = [p for p in ex.positions if p["symbol"] != "ADAUSDT"]
    _tick_at(ex, r, 100.0, n=2)
    assert set(r.pairs) == {"TRXUSDT", "ETHUSDT"}


def test_swap_without_room_in_the_band_waits_for_a_slot(_one_slot_auto):
    ex = _Ex(balance=100.0, min_notional=0.5)                  # 1 vaga e 2 pares (a banca caiu de faixa)
    bot, r = _runner(ex, pairs=("ADAUSDT", "TRXUSDT"))
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0)
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0, sym="TRXUSDT")
    _scored(r, BNB="green", TRX="green", ADA="green", ETH="green")
    mg.set_pair_swap(bot, "ADAUSDT", "ETHUSDT", "dashboard")
    ex.positions = [p for p in ex.positions if p["symbol"] != "ADAUSDT"]
    _tick_at(ex, r, 100.0, n=3)
    assert list(r.pairs) == ["TRXUSDT"] and "vaga livre" in r.snapshot()["swaps"][0]["wait"]


def test_swap_refuses_what_cannot_work_and_changes_nothing(_one_slot_auto, monkeypatch):
    monkeypatch.setattr(config, "PAIR_BLACKLIST", ["BCHUSDT"])
    ex = _Ex(balance=300.0, min_notional=0.5)
    ex.min_notionals["LTCUSDT"] = 1e6
    ex.missing_symbols = {"CRVUSDT"}
    bot, r = _runner(ex, pairs=("ADAUSDT", "TRXUSDT"))
    BLOCKED["coins"] = ["ETH"]
    r.blocklist._read_at = -1e9
    r._held = {"XRPUSDT"}
    for to, why in {"ADAUSDT": "já opera", "TRXUSDT": "já opera", "ETHUSDT": "bloqueada", "BCHUSDT": "fora das moedas", "SOLUSDT": "fora das moedas",
                    "NADAUSDT": "fora das moedas", "CRVUSDT": "fora das moedas", "LTCUSDT": "menor que o mínimo", "XRPUSDT": "fora do robô"}.items():
        with pytest.raises(ValueError, match=why):
            mg.set_pair_swap(bot, "ADAUSDT", to, "dashboard")
    with pytest.raises(ValueError, match="par ativo"):
        mg.set_pair_swap(bot, "LINKUSDT", "BNBUSDT", "dashboard")
    assert r.swaps == {} and r.drain == {"BCHUSDT"}
    mg.set_pair_swap(bot, "ADAUSDT", "BNBUSDT", "dashboard")
    with pytest.raises(ValueError, match="outra troca"):
        mg.set_pair_swap(bot, "TRXUSDT", "BNBUSDT", "dashboard")
    bot.martingale = None
    with pytest.raises(LookupError):
        mg.set_pair_swap(bot, "ADAUSDT", "BNBUSDT", "dashboard")


def test_swap_back_to_a_recently_drained_coin_does_not_wait(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _drained_and_closed(ex)                           # ADA drenada há pouco; BNB na vaga
    mg.set_pair_swap(bot, "BNBUSDT", "ADAUSDT", "dashboard")
    ex.positions = []
    _tp_closed_all(ex, r)
    _tick_at(ex, r, 100.0, n=2)
    assert list(r.pairs) == ["ADAUSDT"] and r.drain == {"BNBUSDT"}


def test_new_start_choice_wins_over_a_pending_swap(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    bot.paused, START["coins"], r._choice_at = True, ["LINK"], -1e9
    _tick_at(ex, r, 98.9, n=3)
    assert list(r.pairs) == ["LINKUSDT"] and r.swaps == {}


def test_telegram_undrain_also_cancels_the_swap(_one_slot_auto):
    from trading_bot.services.telegram_commands import TelegramCommandHandler
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    h = TelegramCommandHandler.__new__(TelegramCommandHandler)
    h.bot, h.config, h.send_message, h._persist_runtime_state = bot, config, MagicMock(), MagicMock()
    h.cmd_drain(["ADAUSDT"], undrain=True)
    assert r.swaps == {} and r.drain == set()


# ───────────── Trocar: reinício com a vaga reservada e troca em cadeia ─────────────
def _reboot(bot, ex, path, coins):
    """Reinício de verdade, como o deploy: o robô volta como estava (rodando ou pausado) e o start() decide o resto."""
    bot.kill_switch, bot._state_file_path = None, str(path)
    assert bot.save_state() is not False
    bot2 = _bot(ex)
    START["coins"] = coins
    bot2.kill_switch, bot2._state_file_path, bot2.paused = None, str(path), bot.paused
    r2 = bot2.martingale = mg.MartingaleRunner(bot2)
    assert bot2.load_state() is True and r2.start()
    _scored(r2, BNB="green", ADA="green", TRX="green", ETH="green")
    return bot2, r2


def _block(r, *coins):
    BLOCKED["coins"] = list(coins)
    r.blocklist._read_at = -1e9


def _swap_waiting(ex, coins):
    """ADA já fechou, ETH foi bloqueada depois do pedido: nenhum par na conta, só a vaga reservada. `coins` = moeda inicial."""
    bot, r = _swapping(ex, BNB="green", ADA="green", TRX="green", ETH="green")
    _block(r, "ETH")
    _tick_at(ex, r, 98.9, n=3)
    START["coins"], r._choice = coins, coins and [c + "USDT" for c in coins]
    r.applied_start = r._choice
    assert r.pairs == {} and r.swaps == {"ADAUSDT": "ETHUSDT"}
    return bot, r


@pytest.mark.parametrize("paused", [False, True], ids=["rodando", "pausado"])
@pytest.mark.parametrize("coins", [["ADA"], ["TRX"], None], ids=["inicial = antiga", "inicial = outra", "sem inicial"])
def test_restart_keeps_the_slot_reserved_and_the_robot_as_it_was(_clock, tmp_path, coins, paused):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swap_waiting(ex, coins)
    bot.paused = paused
    bot, r = _reboot(bot, ex, tmp_path / "s.json", coins)
    _tick_at(ex, r, 98.9, n=3)
    assert (r.pairs, ex.orders, bot.paused, r.awaiting_start) == ({}, [], paused, False)
    snap = r.snapshot()                                        # o painel da conta com worker lê daqui (martingale_view)
    assert r.swaps == {"ADAUSDT": "ETHUSDT"} and "bloqueada" in snap["swaps"][0]["wait"] and snap["awaiting_start"] is False
    _block(r)
    _tick_at(ex, r, 98.9, n=2)
    assert list(r.pairs) == ["ETHUSDT"] and bot.paused is paused and {o["symbol"] for o in ex.orders} == (set() if paused else {"ETHUSDT"})


@pytest.mark.parametrize("coins", [["ADA"], ["TRX"], None], ids=["inicial = antiga", "inicial = outra", "sem inicial"])
def test_cancelling_after_the_restart_gives_the_slot_to_the_ranking(_clock, tmp_path, coins):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _reboot(_swap_waiting(ex, coins)[0], ex, tmp_path / "s.json", coins)
    mg.set_pair_drain(bot, "ADAUSDT", False, "dashboard")
    _scored(r, BNB="green", ADA="red", TRX="red")
    _tick_at(ex, r, 98.9, n=2)
    assert list(r.pairs) == ["BNBUSDT"] and not bot.paused and {o["symbol"] for o in ex.orders} == {"BNBUSDT"}


@pytest.mark.parametrize("coins", [["TRX"], None], ids=["com inicial", "sem inicial"])
def test_restart_right_after_cancelling_is_an_empty_account_again(_clock, tmp_path, coins):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, _ = _swap_waiting(ex, coins)
    mg.set_pair_drain(bot, "ADAUSDT", False, "dashboard")      # cancelada, e caiu antes de o ranking escolher
    bot, r = _reboot(bot, ex, tmp_path / "s.json", coins)
    assert r.swaps == {} and (list(r.pairs), r.awaiting_start) == ((["TRXUSDT"], False) if coins else ([], True))


def test_restart_with_another_pair_saved_keeps_it_and_the_reserved_slot(_one_slot_auto, tmp_path):
    ex = _Ex(balance=300.0, min_notional=0.5)                  # 2 vagas
    bot, r = _swapping(ex, pairs=("ADAUSDT", "TRXUSDT"), ETH="green", BNB="green", TRX="green", ADA="green")
    _block(r, "ETH")
    ex.positions = []
    _tick_at(ex, r, 100.0, n=2)
    assert list(r.pairs) == ["TRXUSDT"]
    bot, r = _reboot(bot, ex, tmp_path / "s.json", ["ADA", "TRX"])
    _tick_at(ex, r, 100.0, n=3)
    assert list(r.pairs) == ["TRXUSDT"] and r.swaps == {"ADAUSDT": "ETHUSDT"} and not bot.paused   # BNB verde não toma a vaga
    _block(r)
    _tick_at(ex, r, 100.0, n=2)
    assert set(r.pairs) == {"TRXUSDT", "ETHUSDT"}


def test_choice_made_while_off_still_wins_over_the_waiting_swap(_clock, tmp_path):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swap_waiting(ex, ["ADA"])
    bot, r = _reboot(bot, ex, tmp_path / "s.json", ["LINK"])
    assert list(r.pairs) == ["LINKUSDT"] and r.swaps == {}


def test_restart_sizing_by_capital_still_sizes_the_reserved_slot(_clock, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_FIRST_ORDER_USDT", 0.0)
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swap_waiting(ex, None)
    before = r.base
    assert before > 0 and _reboot(bot, ex, tmp_path / "s.json", None)[1].base == pytest.approx(before)


def test_coin_leaving_in_a_pending_swap_cannot_be_a_target(_one_slot_auto):
    ex = _Ex(balance=300.0, min_notional=0.5)                  # 2 vagas
    bot, r = _swapping(ex, pairs=("ADAUSDT", "TRXUSDT"), ETH="green", BNB="green", TRX="green", ADA="green")
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0, sym="TRXUSDT")
    _block(r, "ETH")
    ex.positions = [p for p in ex.positions if p["symbol"] != "ADAUSDT"]
    _tick_at(ex, r, 100.0, n=2)                                # ADA fechou e espera ETH
    with pytest.raises(ValueError, match="ADA está sendo trocada por ETH"):
        mg.set_pair_swap(bot, "TRXUSDT", "ADAUSDT", "dashboard")
    assert r.swaps == {"ADAUSDT": "ETHUSDT"} and r.drain == {"ADAUSDT"}
    mg.set_pair_swap(bot, "ADAUSDT", "BNBUSDT", "dashboard")   # Mudar o destino da mesma troca segue valendo
    _tick_at(ex, r, 100.0, n=2)
    assert set(r.pairs) == {"TRXUSDT", "BNBUSDT"}


def test_going_back_before_the_chosen_coin_opens_replaces_the_swap(_clock):
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _swapping(ex)
    bot.paused = True
    _tick_at(ex, r, 98.9, n=2)                                 # ETH na vaga, ainda sem ordem: ADA → ETH segue registrada
    assert list(r.pairs) == ["ETHUSDT"] and r.swaps == {"ADAUSDT": "ETHUSDT"}
    mg.set_pair_swap(bot, "ETHUSDT", "ADAUSDT", "dashboard")
    assert r.swaps == {"ETHUSDT": "ADAUSDT"} and r.drain == {"ETHUSDT"}   # sem ciclo
    bot.paused = False
    _tick_at(ex, r, 98.9, n=3)
    assert list(r.pairs) == ["ADAUSDT"] and r.swaps == {}
