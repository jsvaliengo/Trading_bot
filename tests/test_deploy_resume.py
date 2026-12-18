"""Deploy sem pausa: parada graciosa no fim do tick (SIGTERM) e estado limpo."""

import signal

from trading_bot.core.bot import TradingBot


def _make_light_bot():
    bot = TradingBot.__new__(TradingBot)
    bot._init_runtime_state()
    return bot


def test_signal_only_requests_stop_and_does_not_interrupt_the_tick():
    bot = _make_light_bot()
    bot.running = True
    bot.stop = lambda: (_ for _ in ()).throw(AssertionError("stop() não roda dentro do handler"))

    bot._signal_handler(signal.SIGTERM, None)

    assert bot.running is False and bot._stop_requested is True


def test_stop_marks_clean_shutdown_in_saved_payload(monkeypatch):
    bot = _make_light_bot()
    saved = {}
    bot.exchange = None
    bot.telegram = None
    bot.risk_manager = type("R", (), {"daily_pnl": 0.0})()
    bot.save_state = lambda: saved.update(clean=bot._clean_shutdown) or True
    monkeypatch.setattr("trading_bot.core.bot.config.TRADING_PAIRS", [])

    assert bot._clean_shutdown is False
    bot.stop()

    assert saved == {"clean": True}
