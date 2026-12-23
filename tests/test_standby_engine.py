"""Standby do deploy sem buraco: o processo novo só lê estado e opera depois de pegar o lock de motor;
o `paused` volta como o antigo salvou (etapa A) e FORCE_PAUSE (sem marcador) continua subindo pausado."""

import fcntl
import os
import threading
import time

import pytest

from trading_bot.core import engine_lock
from trading_bot.core.bot import TradingBot
from trading_bot.core.bot_state_serde import DEPLOY_RESUME_MARKER, STANDBY_READY_FILE

from tests.test_daily_report import DUPLICATE, TAKEOVER
from tests.test_engine_lock import _spawn_holder


class _Exchange:
    def __init__(self):
        self.calls = []

    def available_symbols(self):
        self.calls.append(("available_symbols", engine_lock.held()))
        return {"ADAUSDT"}


def _bot(tmp_path, monkeypatch, start_paused=True):
    monkeypatch.setattr("trading_bot.core.bot.config.RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr("trading_bot.core.bot.config.METRICS_ENABLED", False, raising=False)
    monkeypatch.setattr("trading_bot.core.bot.config.DASHBOARD_ENABLED", False, raising=False)
    monkeypatch.setattr("trading_bot.core.bot.config.TRADE_DB_PATH", str(tmp_path / "trades.db"))
    monkeypatch.setattr("trading_bot.core.bot._configure_logging",
                        lambda with_file=True: logs.append((with_file, engine_lock.held())))
    logs = []
    bot = TradingBot.__new__(TradingBot)
    bot._init_runtime_state(open_trade_store=False)   # como no __init__
    bot.logs = logs
    bot.paused = start_paused
    bot._state_file_path = str(tmp_path / "bot_state.json")
    bot._instance_lock_path = str(tmp_path / "trading_bot.lock")
    bot.exchange = _Exchange()
    bot.telegram = None
    bot.loads = []
    real_load = bot.load_state
    bot.load_state = lambda: bot.loads.append(engine_lock.held()) or real_load()
    return bot


def _old_saves_clean_state(tmp_path, paused):
    """O processo antigo: stop() gracioso grava clean_shutdown depois do marcador do deploy."""
    old = TradingBot.__new__(TradingBot)
    old._init_runtime_state()
    old._state_file_path = str(tmp_path / "bot_state.json")
    old.initial_capital = 100.0
    old.paused = paused
    old._clean_shutdown = True
    assert old.save_state()


def _start_in_thread(bot):
    result = {}
    t = threading.Thread(target=lambda: result.update(ok=bot._start_engine()), daemon=True)
    t.start()
    return t, result


def _wait_ready(tmp_path, t):
    ready = tmp_path / STANDBY_READY_FILE
    deadline = time.monotonic() + 10
    while not ready.exists():
        assert t.is_alive() and time.monotonic() < deadline, "standby não ficou pronto"
        time.sleep(0.01)
    assert ready.read_text().strip() == str(os.getpid())


@pytest.fixture
def standby(monkeypatch):
    monkeypatch.setenv("TRADING_BOT_STANDBY", "1")
    engine_lock.release()   # este "processo" é o novo: começa sem lock (o conftest repõe depois)


@pytest.mark.parametrize("old_paused", [False, True])
def test_standby_waits_for_the_lock_then_loads_what_the_old_process_saved(tmp_path, monkeypatch, standby, old_paused, caplog):
    caplog.set_level("INFO")
    bot = _bot(tmp_path, monkeypatch)
    holder = _spawn_holder(bot._instance_lock_path, tmp_path)   # processo antigo operando
    t = None
    try:
        (tmp_path / DEPLOY_RESUME_MARKER).write_text(str(time.time()))   # update_server.sh
        t, result = _start_in_thread(bot)
        _wait_ready(tmp_path, t)
        time.sleep(0.3)
        assert t.is_alive() and bot.loads == [] and not engine_lock.held()   # pronto, mas sem estado e sem lock
        assert bot.trade_store is None and not (tmp_path / "trades.db").exists()   # SQLite só depois do lock
        assert bot.logs == []                                                # log em arquivo só depois do lock
        assert bot.exchange.calls == [("available_symbols", False)]          # pré-aquecimento é só leitura

        _old_saves_clean_state(tmp_path, paused=old_paused)
    except BaseException:
        bot._stop_requested = True   # falhou no meio: a thread não pode pegar o lock depois (vazaria p/ outro teste)
        raise
    finally:
        holder.terminate()   # antigo sai: o kernel solta o lock
        holder.wait(10)
    t.join(10)

    assert result == {"ok": True} and engine_lock.held()
    assert TAKEOVER.split(" - ")[1] in caplog.messages      # o aviso de reinícios (daily_report) data a execução por esta linha
    assert bot.loads == [True]                              # estado lido só com o lock na mão
    assert bot.trade_store is not None and (tmp_path / "trades.db").exists()
    assert bot.logs == [(True, True)]                       # arquivo de log anexado já como dono
    assert "TRADING_BOT_STANDBY" not in os.environ          # restart/supervisor não herdam standby
    assert bot.paused is old_paused                         # retomada da etapa A
    assert bot.initial_capital is None and bot._loaded_initial_capital == 100.0
    assert not (tmp_path / STANDBY_READY_FILE).exists() and not (tmp_path / DEPLOY_RESUME_MARKER).exists()


def test_force_pause_deploy_has_no_marker_so_standby_comes_up_paused(tmp_path, monkeypatch, standby):
    bot = _bot(tmp_path, monkeypatch, start_paused=True)
    _old_saves_clean_state(tmp_path, paused=False)
    assert bot._start_engine() is True                      # lock livre: pega na hora
    assert bot.paused is True


def test_standby_stopped_before_the_lock_leaves_without_touching_state(tmp_path, monkeypatch, standby):
    bot = _bot(tmp_path, monkeypatch)
    holder = _spawn_holder(bot._instance_lock_path, tmp_path)
    try:
        t, result = _start_in_thread(bot)
        _wait_ready(tmp_path, t)
        (tmp_path / STANDBY_READY_FILE).write_text("999999\n")   # outro standby gravou o dele por cima
        bot._signal_handler(15, None)                       # SIGTERM do update_server.sh (fallback)
        t.join(5)
        assert result == {"ok": False} and bot.loads == [] and not engine_lock.held()
        assert (tmp_path / STANDBY_READY_FILE).read_text() == "999999\n"   # só apaga o próprio
        assert not (tmp_path / "bot_state.json").exists() and not (tmp_path / "trades.db").exists()
    finally:
        holder.terminate()
        holder.wait(10)


def test_without_standby_a_held_lock_aborts_at_once(tmp_path, monkeypatch, caplog):
    engine_lock.release()
    bot = _bot(tmp_path, monkeypatch)
    holder = _spawn_holder(bot._instance_lock_path, tmp_path)
    try:
        assert bot._start_engine() is False and bot.loads == []
        assert DUPLICATE.split(" - ")[1] in caplog.messages   # idem: início que nunca operou não é reinício
    finally:
        holder.terminate()
        holder.wait(10)


def _old_code_locks(tmp_path, net):
    """O que o código sem engine.lock faz ao subir: um flock no lock por rede. None = recusado."""
    from trading_bot.core.bot import config

    fh = open(tmp_path / f"trading_bot.{config.APP_ENV}.{net}.lock", "a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def test_after_the_takeover_the_old_code_cannot_operate_the_account(tmp_path, monkeypatch, standby):
    """Rollback com um standby órfão: o motor cai, o standby assume e o wrapper relança o código antigo, que não
    conhece o engine.lock. Esperando, o standby não segura o lock antigo; assumindo, segura o das duas redes."""
    bot = _bot(tmp_path, monkeypatch)
    holder = _spawn_holder(bot._instance_lock_path, tmp_path)
    try:
        t, result = _start_in_thread(bot)
        _wait_ready(tmp_path, t)
        for net in ("mainnet", "testnet"):
            _old_code_locks(tmp_path, net).close()
    except BaseException:
        bot._stop_requested = True
        raise
    finally:
        holder.terminate()
        holder.wait(10)
    t.join(10)
    assert result == {"ok": True}
    assert _old_code_locks(tmp_path, "mainnet") is None and _old_code_locks(tmp_path, "testnet") is None

    bot._release_instance_lock()
    for net in ("mainnet", "testnet"):
        _old_code_locks(tmp_path, net).close()


@pytest.mark.parametrize("net", ["mainnet", "testnet"])
def test_does_not_take_over_while_an_old_engine_operates(tmp_path, monkeypatch, net):
    engine_lock.release()
    bot = _bot(tmp_path, monkeypatch)
    acquire = engine_lock.acquire_legacy
    monkeypatch.setattr(engine_lock, "acquire_legacy", lambda paths: acquire(paths, timeout_s=0.2))
    old = _old_code_locks(tmp_path, net)
    try:
        assert bot._start_engine() is False
        assert bot.loads == [] and not engine_lock.held() and not (tmp_path / "trades.db").exists()
    finally:
        old.close()
    assert bot._start_engine() is True   # nova tentativa do wrapper, com o antigo já fora


def test_run_does_not_touch_the_exchange_without_the_engine(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    bot._start_engine = lambda: False
    bot.setup_exchange = lambda: pytest.fail("setup_exchange escreve na exchange: só depois do lock")
    bot.run()


def test_owner_that_loses_the_lock_stops_without_saving_state(tmp_path, monkeypatch, caplog):
    engine_lock.release()
    bot = _bot(tmp_path, monkeypatch)
    assert bot._acquire_instance_lock()
    bot.running = True
    assert bot._engine_lock_lost() is False
    os.unlink(bot._instance_lock_path)                      # apagado à mão: outro processo pode pegar um novo
    with caplog.at_level("CRITICAL"):
        assert bot._engine_lock_lost() is True
    assert bot.running is False and "Lock de motor perdido" in caplog.text
    bot.save_state = lambda: pytest.fail("não grava estado por cima do novo dono")
    bot.risk_manager = type("R", (), {"daily_pnl": 0.0})()
    monkeypatch.setattr("trading_bot.core.bot.config.TRADING_PAIRS", [])
    bot.exchange = None
    bot.stop()


def test_configure_logging_without_file_has_no_file_handler(tmp_path, monkeypatch):
    import logging
    from trading_bot.core import bot as bot_mod
    monkeypatch.setattr(bot_mod.config, "LOG_FILE_PATH", str(tmp_path / "x.log"))
    root = logging.getLogger()
    saved = root.handlers[:]
    try:
        bot_mod._configure_logging(with_file=False)
        assert not any(isinstance(h, logging.FileHandler) for h in root.handlers)
        assert any(type(h) is logging.StreamHandler for h in root.handlers)
        assert not (tmp_path / "x.log").exists()
    finally:
        for h in root.handlers:
            if h not in saved:
                h.close()
        root.handlers[:] = saved
