"""Freio de mercado (services/market_breaker.py): regra pura e estado (hold, manual, eventos, fail-open)."""
from __future__ import annotations

from trading_bot.services import market_breaker as mb

CFG = mb.BreakerConfig(enabled=True, drop_15m_pct=4.0, drop_1h_pct=8.0, hold_minutes=120)
T0 = 1_700_000_000.0


def _series(points):
    """[(minutos atrás, preço)] → [(epoch, preço)] cronológico."""
    return [(T0 - m * 60, p) for m, p in sorted(points, key=lambda x: -x[0])]


def test_no_trip_on_flat_market_and_empty_window():
    assert mb.breaker_state([], T0, CFG) == {"tripped": False, "drop_15m": 0.0, "drop_1h": 0.0, "reason": ""}
    st = mb.breaker_state(_series([(50, 100.0), (10, 99.0), (0, 98.5)]), T0, CFG)
    assert not st["tripped"] and st["drop_15m"] == 0.505 and st["drop_1h"] == 1.5


def test_trip_15m_and_trip_1h_and_disabled():
    st = mb.breaker_state(_series([(14, 100.0), (0, 95.7)]), T0, CFG)
    assert st["tripped"] and st["reason"] == "BTC caiu 4.3% em 15 min"
    slow = _series([(55, 100.0), (30, 96.0), (14, 93.0), (0, 91.9)])   # 15 min: 1,2% / 1 h: 8,1%
    st = mb.breaker_state(slow, T0, CFG)
    assert st["tripped"] and st["reason"] == "BTC caiu 8.1% em 1 h" and st["drop_15m"] < 4
    assert not mb.breaker_state(slow, T0, mb.BreakerConfig(enabled=False))["tripped"]
    assert not mb.breaker_state(_series([(61, 100.0), (0, 90.0)]), T0, CFG)["tripped"]   # fora da janela


def test_single_sample_window_never_trips():
    assert not mb.breaker_state(_series([(0, 50.0)]), T0, CFG)["tripped"]


def test_breaker_samples_every_15s_trips_once_extends_hold_and_releases():
    now, price = [T0], [100.0]
    b = mb.MarketBreaker(CFG, lambda: price[0], clock=lambda: now[0])
    assert b.tick() is None and not b.active and len(b.prices) == 1
    now[0] += 5
    price[0] = 90.0
    assert b.tick() is None and len(b.prices) == 1          # < 15 s: sem amostra nova
    now[0] += 15
    ev = b.tick()
    assert ev["kind"] == "trip" and ev["reason"] == "BTC caiu 10.0% em 15 min" and b.active
    assert b.payload()["active"] and b.payload()["until"] and b.payload()["reason"] == ev["reason"]
    now[0] += 60 * 60
    price[0] = 80.0                      # queda nova durante o hold: estende, sem evento
    assert b.tick() is None and b.active
    now[0] += 120 * 60 + 1
    price[0] = 80.0                 # janela só com 80: queda 0, hold venceu
    rel = b.tick()
    assert rel["kind"] == "release" and not b.active and b.payload()["until"] is None
    assert [e["kind"] for e in b.events] == ["trip", "release"]


def test_manual_switch_is_independent_from_auto_hold():
    now = [T0]
    b = mb.MarketBreaker(CFG, lambda: 100.0, clock=lambda: now[0])
    assert b.set_manual(True)["kind"] == "manual_on" and b.set_manual(True) is None and b.active
    assert b.payload()["reason"] == "manual"
    b.until = now[0] + 60
    b.reason = "BTC caiu 5.0% em 15 min"
    b.set_manual(False)
    assert b.active and b.payload()["reason"] == "BTC caiu 5.0% em 15 min"   # hold automático segue


def test_ticker_failure_is_fail_open_and_warns_once(caplog):
    now = [T0]
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise ConnectionError("down")

    b = mb.MarketBreaker(CFG, boom, clock=lambda: now[0])
    with caplog.at_level("WARNING"):
        for _ in range(3):
            assert b.tick() is None
            now[0] += 15
    assert calls["n"] == 3 and not b.active and sum("indisponível" in m for m in caplog.messages) == 1


def test_events_capped_at_20():
    b = mb.MarketBreaker(CFG, lambda: 100.0)
    for i in range(25):
        b.set_manual(i % 2 == 0)
    assert len(b.events) == 20 and b.payload()["last_events"] == b.events
