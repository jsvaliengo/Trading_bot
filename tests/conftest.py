import os
import sys
import time
from pathlib import Path

import pytest

# Garante imports do pacote local durante pytest.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def set_process_tz(name):
    if name is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = name
    time.tzset()


@pytest.fixture(autouse=True)
def _process_tz_utc():
    """Fuso do processo fixo em UTC: timestamps ingênuos dos testes = UTC, igual
    no Mac (BRT) e no CI. Testes de fuso trocam via set_process_tz."""
    old = os.environ.get("TZ")
    set_process_tz("UTC")
    yield
    set_process_tz(old)


@pytest.fixture(autouse=True)
def _fx_offline(monkeypatch):
    """Cotação USD/BRL do dashboard nunca sai pra rede nos testes: HTTP falha e o
    cache começa vazio (testes de câmbio mockam requests.get por cima)."""
    from trading_bot.web import fx

    def offline(*a, **k):
        raise ConnectionError("offline nos testes")

    monkeypatch.setattr(fx.requests, "get", offline)
    monkeypatch.setitem(fx._cache, "next_at", 0.0)
    monkeypatch.setitem(fx._cache, "data", dict(fx.EMPTY))


@pytest.fixture(autouse=True)
def _market_read_off(monkeypatch):
    """Leitura do mercado por IA nunca chama RSS/Anthropic nos testes (o .env local pode ter a chave)."""
    from trading_bot.ai import market_read
    from trading_bot.core.config import config

    monkeypatch.setattr(config, "MARKET_READ_ENABLED", False)
    monkeypatch.setattr(market_read, "_state", {"tried": 0.0, "good_at": 0.0, "data": None})


@pytest.fixture(autouse=True)
def _start_unpaused(monkeypatch):
    """Produção liga sempre pausada (START_PAUSED=True); os testes de estratégia partem do robô já com play.
    Os testes do início pausado religam a flag. Há testes que dão reload no módulo de config: cada módulo pode
    segurar um objeto `config` diferente, então todos recebem a flag."""
    for mod in [m for name, m in list(sys.modules.items()) if name.startswith("trading_bot")]:
        cfg = getattr(mod, "config", None)
        if hasattr(cfg, "START_PAUSED"):   # duck typing: depois do reload a classe também é outra
            monkeypatch.setattr(cfg, "START_PAUSED", False)


@pytest.fixture(autouse=True)
def _engine_lock_held(tmp_path_factory):
    """Os testes que mandam ordem (cliente mockado) rodam como o processo dono da conta: seguram um lock de
    motor de verdade (engine_lock). Os testes do próprio lock soltam; o fixture repõe no teste seguinte."""
    from trading_bot.core import engine_lock

    if not engine_lock.held():
        engine_lock.release()
        engine_lock.acquire(str(tmp_path_factory.getbasetemp() / "engine.test.lock"))
    yield
