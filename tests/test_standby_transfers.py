"""Troca de processo no deploy (standby + lock de motor): pico do stop e saques já descontados passam pro processo
novo sem aplicar duas vezes nem perder o que aconteceu no meio."""
from datetime import datetime

import pytest
from test_martingale_hedge import _fake_platform_store, _no_add_interval  # noqa: F401  (fixtures autouse)
from test_martingale_transfers import T0, _boot, _Broker, _tick, clock, usdt  # noqa: F401  (fixtures)
from test_standby_engine import _bot, _start_in_thread, _wait_ready, standby  # noqa: F401  (fixture)

from trading_bot.core import engine_lock
from trading_bot.core import martingale as mg
from trading_bot.core.bot import TradingBot

from tests.test_engine_lock import _spawn_holder


def test_handoff_keeps_the_peak_and_never_applies_a_withdrawal_twice(clock, usdt, tmp_path, monkeypatch, standby):  # noqa: F811
    ex = _Broker(clock)
    old, r_old = _boot(ex, usdt=usdt)
    old.save_state = TradingBot.save_state.__get__(old)
    old._state_file_path = str(tmp_path / "bot_state.json")
    ex.move(-100.0)
    _tick(ex, r_old)
    old.check_for_deposit()                                    # A: já descontado pelo processo antigo
    assert r_old.peak == pytest.approx(900.0)

    for n in range(2):                                         # duas trocas seguidas
        monkeypatch.setenv("TRADING_BOT_STANDBY", "1")
        engine_lock.release()
        new = _bot(tmp_path, monkeypatch)
        new.exchange = ex
        ex.available_symbols = lambda: {"ADAUSDT"}
        new.kill_switch, new.telegram, new.ledger, new.close_position = None, old.telegram, old.ledger, old.close_position
        r = new.martingale = mg.MartingaleRunner(new)
        (tmp_path / f"dono{n}").mkdir()
        holder = _spawn_holder(new._instance_lock_path, tmp_path / f"dono{n}")
        try:
            t, result = _start_in_thread(new)
            _wait_ready(tmp_path, t)
            if n == 0:                                         # com o novo já em standby: B sai, o antigo entra na espera e é desligado
                ex.move(-600.0, delay=9.0)
                _tick(ex, r_old)
                assert r_old.stops == 0 and r_old.peak == pytest.approx(900.0)
            old._clean_shutdown = True
            assert old.save_state()
        finally:
            new._stop_requested = not t.is_alive()
            holder.terminate()
            holder.wait(10)
        t.join(10)
        assert result == {"ok": True} and r.start()
        new.paused, new.initial_capital, new.start_time = False, 1000.0, datetime.fromtimestamp(T0 - 3600)
        new.processed_transfer_ids, new.take_portfolio_snapshot = [], lambda: None
        _tick(ex, r, n=6)
        new.check_for_deposit()                                # relê tudo: A e B de novo
        _tick(ex, r)
        assert r.stops == 0 and old.closed == [] and r.peak == pytest.approx(300.0)
        old, r_old, new.closed = new, r, []
