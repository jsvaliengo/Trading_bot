"""Long/short da aba Mercado contra uma Bitget falsa que aceita 1 consulta/s por rota (relógio falso: ninguém dorme de verdade)."""
import threading
import time as real_time
from types import SimpleNamespace

import pytest

from trading_bot.infra import bitget_usage
from trading_bot.web import market

ACCOUNT, POSITION = "/api/v2/mix/market/account-long-short", "/api/v2/mix/market/position-long-short"
EMPTY = {"code": "40054", "msg": "The data fetched is empty", "data": None}


class Bitget:
    def __init__(self):
        self.now, self.last, self.calls, self.refused, self.slept = 1000.0, {}, [], [], []
        self.answer, self.gate, self.guard = {}, None, threading.Lock()   # answer[símbolo] = payload ou exceção

    def sleep(self, s):
        self.slept.append(s)
        self.now += s

    def get(self, url, params=None, timeout=None):
        path, sym = url.replace(market.BASE_URL, ""), params.get("symbol")
        if path.endswith("/candles"):
            return self._ok([["1795258800000", "1", "1", "1", "1", "1", "1"]])
        if not path.endswith("long-short"):
            return self._ok([])
        with self.guard:
            self.calls.append((path, sym))
            busy = self.now - self.last.get(path, float("-inf")) < 1.0
            self.last[path] = self.now
        if self.gate:
            self.gate.wait(5)
        if busy:
            self.refused.append((path, sym))
            return SimpleNamespace(status_code=429, json=lambda: {"code": "429", "msg": "Too Many Requests"})
        out = self.answer.get(sym)
        if isinstance(out, Exception):
            raise out
        if out:
            return SimpleNamespace(status_code=400, json=lambda: out)
        return self._ok([{"longAccountRatio": "0.7", "longShortAccountRatio": "2.3", "longPositionRatio": "0.5", "longShortPositionRatio": "1", "ts": "1795158000000"}])

    @staticmethod
    def _ok(data):
        return SimpleNamespace(status_code=200, json=lambda: {"code": "00000", "msg": "success", "data": data})


@pytest.fixture
def api(monkeypatch):
    fake = Bitget()
    monkeypatch.setattr(market.requests, "get", fake.get)
    monkeypatch.setattr(market, "time", SimpleNamespace(monotonic=lambda: fake.now, sleep=fake.sleep))
    monkeypatch.setattr(market, "_cache", {})
    for name, value in (("_ls_cache", {}), ("_ls_jobs", {}), ("_ls_next", {"at": 0.0})):
        monkeypatch.setattr(market, name, value, raising=False)
    monkeypatch.setattr(bitget_usage, "_logged", {}, raising=False)
    yield fake
    if fake.gate:
        fake.gate.set()
    [job.join(5) for job in getattr(market, "_ls_jobs", {}).values()]


def _together(*args):
    gate, out = threading.Barrier(len(args)), [None] * len(args)

    def run(i, a):
        gate.wait()
        out[i] = market.fetch_market(*a)["long_short"]
    ts = [threading.Thread(target=run, args=(i, a)) for i, a in enumerate(args)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out


def _poll(api, sym="BTCUSDT", after=0.0, interval="1m"):
    """Um poll do painel depois de `after` segundos, sem o cache de 10 s do payload."""
    api.now += after
    market._cache.clear()
    return market.fetch_market(sym, interval)["long_short"]


def test_two_coins_at_once_respect_one_call_per_second(api):
    out = _together(("BTCUSDT", "1m"), ("ETHUSDT", "1m"))
    assert api.refused == [] and all(ls["accounts_long_pct"] == pytest.approx(70.0) for ls in out)
    assert len(api.calls) == 4


def test_same_coin_shares_one_call_across_requests_and_timeframes(api):
    out = _together(("BTCUSDT", "1m"), ("BTCUSDT", "5m"), ("BTCUSDT", "1h"))
    assert all(out) and sorted(api.calls) == [(ACCOUNT, "BTCUSDT"), (POSITION, "BTCUSDT")]


def test_value_is_reused_for_minutes_then_refreshed(api):
    assert _poll(api) and _poll(api, after=market.LS_TTL_S - 1) and len(api.calls) == 2
    assert _poll(api, after=2) and len(api.calls) == 4


@pytest.mark.parametrize("answer", [EMPTY, {"code": "00000", "msg": "success", "data": []}])
def test_unpublished_coin_is_remembered_as_empty(api, answer):
    api.answer["HYPEUSDT"] = answer
    assert _poll(api, "HYPEUSDT") is None and _poll(api, "HYPEUSDT", after=market.LS_TTL_S - 1) is None
    assert len(api.calls) == 2


@pytest.mark.parametrize("failure", [ConnectionError("sem rede"), {"code": "429", "msg": "Too Many Requests"}, {"code": "40725", "msg": "service error"}])
def test_failure_is_not_empty_and_keeps_the_last_good_value_for_a_limited_time(api, failure):
    api.answer["BTCUSDT"] = failure
    assert _poll(api) is None                                          # nunca houve valor
    api.answer.clear()
    good = _poll(api, after=market.LS_RETRY_S + 1)                     # tenta de novo em pouco tempo, não em LS_TTL_S
    assert good
    api.answer["BTCUSDT"] = failure
    assert _poll(api, after=market.LS_TTL_S + 1) == good
    n = len(api.calls)
    assert _poll(api, after=1) == good and len(api.calls) == n         # falha também não martela
    assert _poll(api, after=market.LS_MAX_AGE_S) is None               # velho demais para mostrar


def test_one_route_failing_does_not_hide_the_other(api, monkeypatch):
    real = api.get
    monkeypatch.setattr(market.requests, "get", lambda url, **k: (_ for _ in ()).throw(ConnectionError()) if url.endswith(POSITION) else real(url, **k))
    ls = _poll(api)
    assert ls["accounts_long_pct"] == pytest.approx(70.0) and ls["positions_long_pct"] is None


def test_stuck_indicator_delays_the_chart_by_at_most_the_limit(api, monkeypatch):
    monkeypatch.setattr(market, "LS_WAIT_S", 0.2)
    api.gate = threading.Event()
    t0 = real_time.monotonic()
    d = market.fetch_market("BTCUSDT", "1m")
    assert d["candles"] and d["long_short"] is None and real_time.monotonic() - t0 < 1.0
    api.gate.set()
    market._ls_jobs["BTCUSDT"].join(5)
    assert _poll(api) and len(api.calls) == 2                          # a consulta seguiu sozinha: o próximo poll já tem
