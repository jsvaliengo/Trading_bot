"""Saque/depósito na conta de futuros não é perda nem ganho pro stop de portfólio do martingale
(docs/MARTINGALE_HEDGE.md, "Saque e depósito")."""
from __future__ import annotations

import random
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from test_martingale_hedge import _bot, _Ex, _fake_platform_store, _no_add_interval  # noqa: F401  (fixtures autouse)

from trading_bot.core import martingale as mg
from trading_bot.core.bot_state_serde import BotStatePersistence
from trading_bot.core.config import config

T0 = 1_798_000_000.0   # epoch (s) do relógio falso


class _Clock:
    def __init__(self):
        self.now = T0

    def time(self):
        return self.now

    monotonic = time


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(mg, "time", c)
    monkeypatch.setattr("trading_bot.core.bot.time", c)
    for k, v in dict(SIMULATED_BALANCE_USD=0.0, MARTINGALE_FOLLOW_SHEET=False, MARTINGALE_AUTO_PAIRS=False, MARTINGALE_FIRST_ORDER_USDT=5.0,
                     MARTINGALE_FIRST_ORDER_IS_NOTIONAL=True, MARTINGALE_STOP_LOSS_USDT=0.0, MARTINGALE_PORTFOLIO_STOP_PERCENT=20.0).items():
        monkeypatch.setattr(config, k, v)
    return c


class _Broker(_Ex):
    """Corretora com extrato: `move` mexe no saldo já; o registro pode atrasar (`delay`)."""

    def __init__(self, clock, balance=1000.0):
        super().__init__(balance=balance, min_notional=1.0)
        self.clock, self.bills, self.error, self.slow = clock, [], None, 0.0
        self.account_read_error = None

    def bill(self, amount, kind="TRANSFER", tran_id=None, asset="USDT", delay=0.0):
        self.bills.append(({"incomeType": kind, "income": str(amount), "time": int(self.clock.now * 1000), "asset": asset,
                            "tranId": tran_id or f"b{len(self.bills)}"}, self.clock.now + delay))

    def move(self, amount, **kw):
        self.balance += amount
        self.bill(amount, **kw)

    def get_income_history(self, income_type=None, limit=100, symbol=None, start_time=None, raise_errors=False):
        if self.slow:
            time.sleep(self.slow)
        if self.error:
            raise self.error
        return [dict(b) for b, visible_at in self.bills
                if self.clock.now >= visible_at and b["time"] >= (start_time or 0) and income_type in (None, b["incomeType"])]


def _wire(ex, usdt):
    config.MARTINGALE_STOP_LOSS_USDT = usdt   # `clock` restaura
    bot = _bot(ex)
    del bot.drawdown_equity                   # a de verdade: carteira + não realizado
    bot.kill_switch, bot.initial_capital = None, 1000.0
    bot.start_time, bot.last_transfer_check_ts_ms = datetime.fromtimestamp(T0 - 3600), int(T0 * 1000)
    bot.take_portfolio_snapshot = lambda: None
    bot.martingale = mg.MartingaleRunner(bot)
    return bot, bot.martingale


def _boot(ex, *, usdt=0.0, state=None):
    bot, r = _wire(ex, usdt)
    bot.saved = []
    bot.save_state = lambda: bot.saved.append(BotStatePersistence(bot).build_payload()) or True
    if state is not None:
        r.peak = state["martingale_peak_equity"]
        r.load_transfer_state(state.get("martingale_transfers"), state["saved_at"])
    assert r.start()
    _tick(ex, r)
    return bot, r


def _tick(ex, r, n=1):
    for _ in range(n):
        ex.clock.now += 2.0
        r.tick()


@pytest.fixture(params=[0.0, 200.0], ids=["stop20pct", "stop200usd"])
def usdt(request):
    return request.param


# ───────────── a regra ─────────────
def test_rule_keeps_the_drawdown_already_accumulated():
    # pico 1000, equity 850: queda de $150 = 15%; saque de 300 → equity 550
    usd = mg.peak_after_transfer(1000.0, 850.0, -300.0, by_percent=False)
    pct = mg.peak_after_transfer(1000.0, 850.0, -300.0, by_percent=True)
    assert usd - 550.0 == pytest.approx(150.0)                 # stop em $: a mesma queda em dólares
    assert 1 - 550.0 / pct == pytest.approx(0.15)              # stop em %: a mesma queda em %
    # descontar só os dólares no stop em % dispararia sozinho: 550/700 = −21,4%
    assert mg.portfolio_stop_hit(550.0, usd, 20.0) and not mg.portfolio_stop_hit(550.0, pct, 20.0)
    # depósito de 500 na mesma queda
    assert mg.peak_after_transfer(1000.0, 850.0, 500.0, by_percent=False) - 1350.0 == pytest.approx(150.0)
    assert 1 - 1350.0 / mg.peak_after_transfer(1000.0, 850.0, 500.0, by_percent=True) == pytest.approx(0.15)
    # saque total: zera, nunca negativo
    assert mg.peak_after_transfer(1000.0, 850.0, -850.0, by_percent=True) == 0.0
    assert mg.peak_after_transfer(100.0, 100.0, -150.0, by_percent=False) == 0.0


# ───────────── saque ─────────────
@pytest.mark.parametrize("amount", [-50.0, -600.0], ids=["pequeno", "grande"])
def test_withdrawal_never_fires_the_stop(clock, usdt, amount):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.move(amount)
    _tick(ex, r)
    bot.check_for_deposit()                                    # a checagem periódica pega o que não ameaçou o stop
    _tick(ex, r, n=3)
    assert bot.closed == [] and not bot.paused and r.stops == 0
    assert r.peak == pytest.approx(1000.0 + amount)


def test_withdrawal_during_drawdown_keeps_the_remaining_room(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.unrealized = -150.0
    _tick(ex, r)
    ex.move(-300.0)
    _tick(ex, r, n=2)
    assert bot.closed == [] and not bot.paused
    assert r.peak == pytest.approx(700.0 if usdt else 1000.0 * 550 / 850)
    ex.unrealized = -150.0 - (49.0 if usdt else 32.0)          # piso 500 (em $) ou 517,6 (em %)
    _tick(ex, r)
    assert bot.closed == []
    ex.unrealized = -150.0 - (51.0 if usdt else 33.0)
    _tick(ex, r)
    assert bot.paused and len(bot.closed) == 2 and r.stops == 1


def test_real_loss_together_with_a_withdrawal_still_fires_without_waiting(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.move(-300.0)
    ex.unrealized = -250.0                                     # perda além do limite no mesmo intervalo do saque
    _tick(ex, r)
    assert bot.paused and r.stops == 1 and len(bot.closed) == 2


def test_real_loss_fires_in_the_same_tick(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.unrealized = -200.0
    _tick(ex, r)
    assert bot.paused and r.stops == 1 and ex.positions == []


# ───────────── confirmação: atraso, falha, lentidão ─────────────
def test_late_record_holds_the_stop_for_a_short_time_and_opens_nothing(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    orders = len(ex.orders)
    ex.price = 98.4                                            # degrau da LONG pronto: não adiciona enquanto espera
    ex.move(-600.0, delay=11.0)
    _tick(ex, r, n=3)
    assert bot.closed == [] and not bot.paused and r.peak == 1000.0 and len(ex.orders) == orders
    ex.price = 100.0
    _tick(ex, r, n=4)
    assert r.stops == 0 and r.peak == pytest.approx(400.0)


@pytest.mark.parametrize("error", [None, RuntimeError("429")], ids=["sem registro", "erro"])
def test_wallet_drop_never_confirmed_fires_when_the_short_deadline_ends(clock, usdt, error):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.balance -= 300.0                                        # caiu e o extrato não mostra transferência
    ex.error = error
    _tick(ex, r)
    held = clock.now
    assert r.stops == 0
    while not r.stops:
        assert clock.now - held <= mg.TRANSFER_CONFIRM_SECONDS
        _tick(ex, r)
    assert bot.paused and len(bot.closed) == 2


def test_market_loss_during_the_wait_fires_at_once(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.move(-300.0, delay=3600.0)
    _tick(ex, r)
    assert r.stops == 0
    ex.unrealized = -201.0                                     # a queda do mercado basta: o saque não explica mais
    _tick(ex, r)
    assert r.stops == 1 and bot.paused


def test_slow_api_does_not_hang_the_stop(clock, monkeypatch):
    monkeypatch.setattr(mg, "TRANSFER_QUERY_TIMEOUT_S", 0.05)
    ex = _Broker(clock)
    bot, r = _boot(ex)
    ex.slow, ex.unrealized = 5.0, -300.0
    began = time.monotonic()
    _tick(ex, r)
    assert time.monotonic() - began < 2.0 and r.stops == 1 and bot.paused


def test_only_confirmed_usdt_transfers_move_the_peak(clock):
    ex = _Broker(clock)
    bot, r = _boot(ex)
    ex.balance -= 100.0                                        # perda realizada, taxa, funding, liquidação, bônus...
    for kind in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE", "bonus_expired", "risk_captital_user_transfer"):
        ex.bill(-100, kind=kind)
    ex.bill(0)
    ex.bill("nan")
    ex.bill("lixo")
    ex.bill(-100, asset="BTC")
    _tick(ex, r)
    bot.check_for_deposit()
    r.apply_transfers([b for b, _ in ex.bills])                # nem se a corretora ignorar o filtro de tipo
    assert r.peak == 1000.0


# ───────────── depósito ─────────────
def test_deposit_does_not_erase_the_loss_nor_fire(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.unrealized = -150.0
    _tick(ex, r)
    ex.move(500.0)
    _tick(ex, r)
    bot.check_for_deposit()
    assert r.peak == pytest.approx(1500.0 if usdt else 1000.0 * 1350 / 850)
    _tick(ex, r, n=2)
    assert bot.closed == []
    ex.unrealized = -205.0 if usdt else -240.0                 # queda total de $205 / 20,6% desde o pico: dispara
    _tick(ex, r)
    assert r.stops == 1


def test_records_arriving_late_and_out_of_order_rebuild_the_same_peak(clock):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=200.0)
    ex.move(500.0, delay=300.0)
    _tick(ex, r, n=2)
    ex.unrealized = 20.0                                       # pico novo de verdade: 1520
    _tick(ex, r)
    ex.unrealized = -30.0
    _tick(ex, r)
    ex.move(-100.0)
    _tick(ex, r)
    bot.check_for_deposit()
    assert r.peak == pytest.approx(1420.0)
    clock.now += 300.0
    bot.check_for_deposit()                                    # o depósito já está no pico: não soma de novo
    assert r.peak == pytest.approx(1420.0)
    _tick(ex, r)
    assert r.stops == 0


def test_high_after_a_late_withdrawal_is_not_forgotten(clock):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=200.0)
    ex.move(-150.0, delay=600.0)
    _tick(ex, r)
    ex.unrealized = 100.0                                      # 950, já na escala nova
    _tick(ex, r)
    ex.unrealized = 10.0
    _tick(ex, r)
    clock.now += 600.0
    bot.check_for_deposit()
    assert r.peak == pytest.approx(950.0)                      # e não 850


@pytest.mark.parametrize("seed", range(12))
def test_random_sequence_ends_in_the_same_peak_as_if_every_record_were_instant(clock, usdt, seed, monkeypatch):
    """Mercado + saques/depósitos com atraso aleatório e reinícios no meio = pico calculado com tudo confirmado na hora."""
    monkeypatch.setattr(mg, "portfolio_stop_hit", lambda *_a: False)   # só o pico interessa
    rnd, ex = random.Random(seed), _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    peak, before = 1000.0, 1000.0
    for step in range(150):
        flow = 0.0
        if step % 15 == 7:
            flow = round(rnd.uniform(-0.6, 0.6) * before, 2)
            ex.move(flow, delay=rnd.choice([0, 5, 90, 400]))
        ex.unrealized += round(rnd.uniform(-0.02, 0.02) * (before + flow), 2)
        _tick(ex, r)
        equity = ex.balance + ex.unrealized
        peak, before = max(mg.peak_after_transfer(peak, before, flow, by_percent=not usdt), equity), equity
        if step % 9 == 0:
            clock.now += 60
            bot.check_for_deposit()
        if step % 50 == 49:
            bot.save_state()
            state = bot.saved[-1]
            bot, r = _wire(ex, usdt)
            bot.saved, bot.save_state = [], lambda b=bot: b.saved.append(BotStatePersistence(b).build_payload()) or True
            r.peak = state["martingale_peak_equity"]
            r.load_transfer_state(state["martingale_transfers"], None)
            assert r.start()
    clock.now += 500
    bot.check_for_deposit()
    assert r.peak == pytest.approx(peak, rel=1e-6)


def test_withdrawal_crossing_a_sheet_band_uses_the_smaller_band_limit(clock, monkeypatch):
    monkeypatch.setattr(config, "MARTINGALE_FOLLOW_SHEET", True)
    ex = _Broker(clock)
    bot, r = _boot(ex)                                         # agressivo, faixa 1.000: stop $480
    assert r.stop_usdt == 480.0
    ex.move(-600.0)
    _tick(ex, r, n=2)
    assert r.stops == 0 and (r.peak, r.stop_usdt) == (400.0, 360.0)   # faixa 300


def test_full_withdrawal_then_new_deposit_starts_over(clock):
    ex = _Broker(clock)
    bot, r = _boot(ex)
    ex.move(-1000.0)
    _tick(ex, r, n=2)
    bot.check_for_deposit()
    assert r.peak == 0.0
    clock.now += 86_400
    ex.move(500.0)
    _tick(ex, r, n=2)
    bot.check_for_deposit()
    _tick(ex, r)
    assert r.peak == pytest.approx(500.0) and r.stops == 0 and not bot.paused


# ───────────── dedupe, reinício, estado antigo ─────────────
def test_repeated_record_is_applied_once_also_after_restart(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.move(-600.0)
    _tick(ex, r)
    ex.bills.append(ex.bills[-1])                              # registro repetido na resposta
    for _ in range(3):
        clock.now += 60
        bot.check_for_deposit()
        _tick(ex, r)
    assert r.peak == pytest.approx(400.0)
    bot.save_state()
    bot2, r2 = _boot(ex, usdt=usdt, state=bot.saved[-1])
    bot2.processed_transfer_ids = []                           # nem relendo tudo desde o início
    bot2.check_for_deposit()
    _tick(ex, r2, n=2)
    assert r2.peak == pytest.approx(400.0) and r2.stops == 0


@pytest.mark.parametrize("account_id", ["1", "3"], ids=["conta1", "worker"])
def test_withdrawal_while_the_bot_was_off_is_handled_once(clock, usdt, account_id, monkeypatch, tmp_path):
    """save_state/load_state de verdade; conta 1 e worker usam o mesmo caminho (mudam o id e a pasta)."""
    monkeypatch.setenv("TRADING_BOT_ACCOUNT_ID", account_id)
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    del bot.save_state
    bot._state_file_path = str(tmp_path / "bot_state.json")
    assert bot.save_state() is not False

    clock.now += 3 * 86_400
    ex.move(-600.0)
    clock.now += 3600
    for _ in range(2):                                         # dois reinícios seguidos
        bot2, r2 = _wire(ex, usdt)
        bot2._state_file_path = bot._state_file_path
        assert r2.account_id == int(account_id) and bot2.load_state() is True and r2.start()
        bot2.paused, bot2.initial_capital = False, 1000.0
        _tick(ex, r2, n=2)
        bot2.check_for_deposit()
        assert r2.stops == 0 and bot2.closed == [] and r2.peak == pytest.approx(400.0)


def test_close_withdrawals_confirmed_out_of_order_do_not_loosen_the_stop(clock, usdt):
    """Cada registro casa com a mudança de carteira de valor mais próximo: no trocado, o pico em % ficaria baixo demais."""
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.unrealized -= 120.0
    _tick(ex, r)
    peak, before = 1000.0, 880.0
    for amount, loss, delay in ((-270.0, -13.0, 12.0), (-150.0, -5.0, 4.0)):
        ex.move(amount, delay=delay)
        ex.balance += loss                                     # taxa/prejuízo no mesmo tick
        _tick(ex, r)
        peak, before = mg.peak_after_transfer(peak, before, amount, by_percent=not usdt), before + amount + loss
    clock.now += 4
    r.apply_transfers(ex.get_income_history("TRANSFER"))       # só o segundo apareceu
    clock.now += 10
    r.apply_transfers(ex.get_income_history("TRANSFER"))
    assert r.peak == pytest.approx(peak)


def test_restart_in_the_middle_of_the_wait_still_waits_for_the_record(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    ex.move(-600.0, delay=12.0)
    _tick(ex, r)                                               # piso cruzado, registro ainda não apareceu
    bot.save_state()
    clock.now += 3
    bot2, r2 = _boot(ex, usdt=usdt, state=bot.saved[-1])
    _tick(ex, r2, n=4)
    assert r2.stops == 0 and r2.peak == pytest.approx(400.0)


def test_loss_while_the_bot_was_off_plus_withdrawal_fires(clock, usdt):
    ex = _Broker(clock)
    bot, r = _boot(ex, usdt=usdt)
    bot.save_state()
    clock.now += 3600
    ex.move(-500.0)
    ex.unrealized = -210.0
    clock.now += 60
    bot2, r2 = _boot(ex, usdt=usdt, state=bot.saved[-1])
    assert r2.stops == 1 and bot2.paused


def test_old_state_ignores_transfers_before_it_and_handles_the_ones_after(clock, usdt):
    ex = _Broker(clock)
    ex.move(-10.0)
    clock.now += 100
    old = {"martingale_peak_equity": 1000.0, "saved_at": datetime.fromtimestamp(clock.now, timezone.utc).isoformat()}
    clock.now += 60
    bot, r = _boot(ex, usdt=usdt, state=old)
    clock.now += 60
    bot.check_for_deposit()
    assert r.peak == 1000.0 and r.stops == 0                   # nada muda no 1º tick após o deploy
    ex2 = _Broker(clock)
    ex2.move(-600.0)                                           # saque na janela do próprio deploy
    clock.now += 90
    bot2, r2 = _boot(ex2, usdt=usdt, state=old)
    assert r2.stops == 0 and r2.peak == pytest.approx(400.0)


def test_corrupt_saved_fields_do_not_break_the_boot(clock):
    ex = _Broker(clock)
    r = mg.MartingaleRunner(_bot(ex))
    r.load_transfer_state({"since_ms": "x", "marks": 3}, None)
    r.load_transfer_state(["lixo"], "ontem")
    assert r.start()
    _tick(ex, r)
    assert r.stops == 0


def test_stop_resets_the_reference_so_an_older_record_is_not_applied_later(clock):
    ex = _Broker(clock)
    bot, r = _boot(ex)
    ex.move(-300.0, delay=3600.0)
    _tick(ex, r, n=20)
    assert r.stops == 1 and r.peak == 700.0                    # nunca confirmou: disparou e o pico recomeçou em 700
    clock.now += 3600
    bot.check_for_deposit()
    assert r.peak == 700.0


def test_simulated_balance_ignores_transfers(clock, monkeypatch):
    # testnet com SIMULATED_BALANCE_USD: a equity é cap + realizado, a transferência não entra nela
    monkeypatch.setattr(config, "SIMULATED_BALANCE_USD", 90.0)
    monkeypatch.setattr(config, "ENVIRONMENT", "testnet")
    r = mg.MartingaleRunner(SimpleNamespace(exchange=MagicMock(), telegram=MagicMock()))
    r.load_transfer_state({"since_ms": 0, "last": None, "last_ok": None, "marks": [], "applied": []}, None)
    r.peak = 90.0
    r.apply_transfers([{"incomeType": "TRANSFER", "income": "-50", "time": 1, "asset": "USDT", "tranId": "1"}])
    assert r.peak == 90.0


def test_adjustment_is_announced_and_saved(clock):
    ex = _Broker(clock)
    bot, r = _boot(ex)
    ex.move(-600.0, tran_id="id-interno")
    _tick(ex, r)
    msg = bot.telegram.send_message.call_args.args[0]
    assert "saque de $600.00 confirmado pela corretora" in msg and "$1000.00 → $400.00" in msg and "id-interno" not in msg
    assert bot.saved[-1]["martingale_peak_equity"] == pytest.approx(400.0)
