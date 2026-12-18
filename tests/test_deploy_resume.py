"""Deploy sem pausa: parada graciosa no fim do tick (SIGTERM) e retomada do `paused` só após deploy limpo."""

import signal
import time
from datetime import datetime, timezone

import pytest

from trading_bot.core.bot import TradingBot
from trading_bot.core.bot_state_serde import DEPLOY_RESUME_MARKER, BotStatePersistence, deploy_resume_paused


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


# ---------------------------------------------------------------- decisão de restaurar `paused`

NOW = 1_800_000_000.0


def _state(paused=False, clean=True, saved_ago=20.0):
    saved = datetime.fromtimestamp(NOW - saved_ago, tz=timezone.utc).isoformat()
    return {"paused": paused, "clean_shutdown": clean, "saved_at": saved}


@pytest.mark.parametrize("paused", [False, True])
def test_clean_recent_deploy_restores_saved_paused(paused):
    assert deploy_resume_paused(_state(paused=paused), NOW - 30, NOW) is paused


@pytest.mark.parametrize("state, marker_ts", [
    (_state(), None),                                  # sem marcador (queda, kill -9, restart manual)
    (_state(), NOW - 16 * 60),                         # marcador velho
    (_state(clean=False), NOW - 30),                   # SIGKILL: sem clean_shutdown
    ({**_state(), "clean_shutdown": "true"}, NOW - 30),
    (_state(saved_ago=16 * 60), NOW - 30),             # saved_at velho
    (_state(saved_ago=10 * 60), NOW - 30),             # parada limpa de ANTES deste deploy
    ({**_state(), "saved_at": "2026-12-18T10:00:00"}, NOW - 30),   # formato antigo, sem fuso
    ({**_state(), "saved_at": "lixo"}, NOW - 30),
    ({**_state(), "paused": None}, NOW - 30),
    (None, NOW - 30),
])
def test_anything_but_a_clean_recent_deploy_keeps_start_paused(state, marker_ts):
    assert deploy_resume_paused(state, marker_ts, NOW) is None


class _StateManager:
    def __init__(self, state, path):
        self.state, self.path = state, path

    def load(self, _path):
        return self.state, self.path


class _Telegram:
    def __init__(self):
        self.sent = []

    def send_message(self, message):
        self.sent.append(message)


def _fresh_clean_state(paused=False):
    return {"paused": paused, "clean_shutdown": True, "saved_at": datetime.now(timezone.utc).isoformat()}


def _boot(tmp_path, monkeypatch, state, marker="now", source="bot_state.json", start_paused=True):
    monkeypatch.setattr("trading_bot.core.bot.config.RUNTIME_DIR", str(tmp_path))
    bot = _make_light_bot()
    bot.paused = start_paused   # START_PAUSED
    bot._state_file_path = str(tmp_path / "bot_state.json")
    bot.state_manager = _StateManager(state, str(tmp_path / source))
    bot.telegram = _Telegram()
    if marker is not None:
        (tmp_path / DEPLOY_RESUME_MARKER).write_text(str(time.time()) if marker == "now" else marker)
    bot._resume_after_deploy()
    return bot


def test_boot_after_clean_deploy_resumes_consumes_marker_and_notifies(tmp_path, monkeypatch):
    bot = _boot(tmp_path, monkeypatch, _fresh_clean_state())
    assert bot.paused is False
    assert not (tmp_path / DEPLOY_RESUME_MARKER).exists()
    assert len(bot.telegram.sent) == 1 and "rodando" in bot.telegram.sent[0]


def test_boot_after_clean_deploy_keeps_a_paused_account_paused(tmp_path, monkeypatch):
    bot = _boot(tmp_path, monkeypatch, _fresh_clean_state(paused=True), start_paused=False)
    assert bot.paused is True


@pytest.mark.parametrize("marker", [None, "lixo", str(time.time() - 16 * 60)])
def test_boot_without_valid_marker_stays_paused(tmp_path, monkeypatch, marker):
    bot = _boot(tmp_path, monkeypatch, _fresh_clean_state(), marker=marker)
    assert bot.paused is True and not bot.telegram.sent
    assert not (tmp_path / DEPLOY_RESUME_MARKER).exists()


def test_boot_from_backup_state_stays_paused(tmp_path, monkeypatch):
    bot = _boot(tmp_path, monkeypatch, _fresh_clean_state(), source="bot_state.json.bak")
    assert bot.paused is True


def test_payload_carries_clean_shutdown_and_utc_saved_at():
    bot = _make_light_bot()
    bot.initial_capital = 0.0
    payload = BotStatePersistence(bot).build_payload()
    assert payload["clean_shutdown"] is False
    assert datetime.fromisoformat(payload["saved_at"]).tzinfo is not None
