"""Score por regras das moedas da planilha CoinTech2u (services/martingale_pair_score.py):
lateral calmo → verde; tendência forte → vermelho por adx/movimento; volume baixo → vermelho;
misto → amarelo; dados curtos → unknown; cache mantém o último resultado em falha de rede."""
from __future__ import annotations

import threading

import pytest

from trading_bot.core.config import config
from trading_bot.services import martingale_pair_score as ps


def _kline(h, lo, c, qv=100e6):
    # formato bruto da Binance: [open_time, open, high, low, close, volume, close_time, quoteVolume, ...]
    return [0, str(c), str(h), str(lo), str(c), "0", 0, str(qv), 0, "0", "0", "0"]


def _flat(n, amp=0.01, qv=100e6, base=1.0):
    """Lateral calmo: close oscila ±amp em torno de base, range do candle ~2·amp."""
    return [_kline(base * (1 + amp), base * (1 - amp), base * (1 + amp * (1 if i % 2 else -1) * 0.5), qv) for i in range(n)]


def _trend(n, step=0.02, qv=100e6):
    """Alta sustentada: cada candle fecha `step` acima do anterior."""
    out, c = [], 1.0
    for _ in range(n):
        c *= 1 + step
        out.append(_kline(c * 1.005, c / (1 + step), c, qv))
    return out


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    for k, v in dict(MARTINGALE_SCORE_VOL_GREEN=4.0, MARTINGALE_SCORE_VOL_RED=7.0, MARTINGALE_SCORE_ADX_GREEN=25.0,
                     MARTINGALE_SCORE_ADX_RED=35.0, MARTINGALE_SCORE_MOVE_GREEN=0.0, MARTINGALE_SCORE_MOVE_RED=20.0,
                     MARTINGALE_SCORE_MIN_VOLUME_USD=5e6, MARTINGALE_STEP_PERCENT=1.5, MARTINGALE_MAX_LEVELS=9).items():
        monkeypatch.setattr(config, k, v, raising=False)


def test_max_move_is_peak_to_valley_in_either_direction():
    assert ps.max_move_pct([100, 110, 90, 95]) == pytest.approx(18.1818, abs=1e-3)  # 110 → 90
    assert ps.max_move_pct([100, 80, 120]) == pytest.approx(50.0)  # 80 → 120
    assert ps.max_move_pct([100]) == 0.0


def test_calm_range_is_green_with_no_reasons():
    s = ps.score_pair(_flat(30), _flat(60))
    assert s["color"] == "green" and s["reasons"] == []
    assert s["vol_pct"] == pytest.approx(2.0, abs=0.1) and s["adx"] < 25 and s["max_move_pct"] < 13.5
    assert s["volume_usd"] == pytest.approx(100e6)


def test_strong_trend_is_red_by_adx_and_move():
    s = ps.score_pair(_trend(30), _trend(60))
    assert s["color"] == "red" and s["adx"] > 35 and s["max_move_pct"] > 20
    assert any(r.startswith("adx ") and "(>35)" in r for r in s["reasons"])
    assert any(r.startswith("movimento 30d ") and "(>20,0%)" in r for r in s["reasons"])


def test_low_volume_alone_is_red():
    s = ps.score_pair(_flat(30, qv=1e6), _flat(60))
    assert s["color"] == "red" and s["reasons"] == ["volume 1M (<5M)"]


def test_middle_band_is_yellow_with_pt_br_reason():
    s = ps.score_pair(_flat(30, amp=0.025), _flat(60))  # range ~5% do candle: entre 4 e 7
    assert s["color"] == "yellow" and 4.0 < s["vol_pct"] < 7.0
    assert s["reasons"] == [f"vol {s['vol_pct']:.1f}% (>4,0%)".replace(".", ",")]


def test_move_green_threshold_follows_ladder_reach(monkeypatch):
    # 1,5% × 9 níveis = 13,5%: um rali de 14% passa a amarelo; com MOVE_GREEN explícito de 15 fica verde
    d = _flat(30)
    d[-1] = _kline(1.145, 1.13, 1.14)  # closes ~1.0 → 1.14
    assert ps.score_pair(d, _flat(60))["color"] == "yellow"
    monkeypatch.setattr(config, "MARTINGALE_SCORE_MOVE_GREEN", 15.0)
    assert ps.score_pair(d, _flat(60))["color"] == "green"


def test_insufficient_data_is_unknown():
    assert ps.score_pair(_flat(10), _flat(60)) == {"color": "unknown", "vol_pct": None, "adx": None, "max_move_pct": None,
                                                   "volume_usd": None, "reasons": ["dados insuficientes"]}
    assert ps.score_pair(_flat(30), _flat(20))["color"] == "unknown"
    assert ps.score_pair([], [])["color"] == "unknown"


class _Exchange:
    def __init__(self):
        self.fail = False
        self.calls = []

    def get_klines_raw(self, symbol, interval, limit=50):
        self.calls.append((symbol, interval, limit))
        if self.fail:
            return []  # comportamento real do BinanceConnection em erro
        return (_flat(limit) if interval == "1d" else _flat(limit)) + []


def test_cache_refresh_drops_open_candle_and_keeps_last_result_on_failure():
    ex = _Exchange()
    cache = ps.PairScoreCache(ex, ["ADAUSDT"], refresh_minutes=720)
    assert cache.refresh_seconds == 720 * 60
    cache.refresh()
    assert ex.calls == [("ADAUSDT", "1d", 31), ("ADAUSDT", "4h", 61)]
    first = cache.get()
    assert first["scores"]["ADAUSDT"]["color"] == "green" and first["updated_at"]
    ex.fail = True
    cache.refresh()
    assert cache.get()["scores"]["ADAUSDT"] == first["scores"]["ADAUSDT"]  # entrada anterior preservada
    fresh = ps.PairScoreCache(ex, ["TRXUSDT"], refresh_minutes=1)
    fresh.refresh()
    assert fresh.get()["scores"]["TRXUSDT"]["color"] == "unknown" and fresh.refresh_seconds == 60


def test_cache_get_returns_empty_until_first_full_refresh():
    class _Peeking(_Exchange):
        def get_klines_raw(self, symbol, interval, limit=50):
            if symbol == "TRXUSDT" and interval == "1d":
                self.seen_mid_refresh = cache.get()  # o runner lendo no meio da 1ª rodada
            return super().get_klines_raw(symbol, interval, limit)

    ex = _Peeking()
    cache = ps.PairScoreCache(ex, ["ADAUSDT", "TRXUSDT", "BNBUSDT"], 720)
    cache._thread = threading.current_thread()  # refresh roda aqui; get() não deve abrir outra
    cache.refresh()
    assert ex.seen_mid_refresh == {"scores": {}, "updated_at": None}
    assert sorted(cache.get()["scores"]) == ["ADAUSDT", "BNBUSDT", "TRXUSDT"]


def test_cache_get_without_exchange_returns_empty_and_starts_no_thread():
    cache = ps.PairScoreCache(None, ["ADAUSDT"], 720)
    assert cache.get() == {"scores": {}, "updated_at": None} and cache._thread is None


def test_sheet_stop_is_60x_first_order_in_every_row_and_low_rows_step_by_one():
    for row in ps.COINTECH2U_SHEET:
        assert row[6] == 60 * row[3] == 60 * row[4], row
    assert [(r[1], r[3], r[6]) for r in ps.COINTECH2U_SHEET[:6]] == [
        (90, 5, 300), (300, 6, 360), (500, 7, 420), (1000, 8, 480), (2000, 9, 540), (3000, 10, 600)]


# ───────────── universo: todos os perpétuos da exchange acima do piso de volume ─────────────
class _Tickers:
    def __init__(self, tickers, perps=None, missing=()):
        self.tickers, self.perps, self.missing_symbols, self.calls = tickers, perps, set(missing), 0

    def get_all_tickers_24h(self):
        self.calls += 1
        if isinstance(self.tickers, Exception):
            raise self.tickers
        return self.tickers

    def available_symbols(self):
        return self.perps or set()

    def rwa_symbols(self):
        return {"TSLAUSDT"}


def test_strategy_universe_keeps_sheet_greens_and_adds_crypto_above_the_floor(monkeypatch):
    monkeypatch.setattr(ps, "_universe_cache", {})
    monkeypatch.setattr(config, "PAIR_BLACKLIST", ["LTCUSDT"], raising=False)
    floor = config.MARTINGALE_SCORE_MIN_VOLUME_USD
    tickers = {s: {"quoteVolume": str(v)} for s, v in [
        ("BTCUSDT", 3e9), ("HYPEUSDT", floor), ("TINYUSDT", floor - 1),   # piso inclusivo; nova abaixo dele fica de fora
        ("TRXUSDT", 1e3),                                                 # verde da planilha abaixo do piso: fica
        ("DOGEUSDT", 1e9),                                                # vermelha fixa da planilha: nunca entra
        ("LTCUSDT", 1e8), ("AAVEUSDT", 1e8),                              # blacklist / missing (40034) da conta
        ("BTCPERP", 1e9), ("ETHUSDT_250627", 1e9), ("XYZUSDT", 1e8),      # fora de USDT / fora dos perpétuos
        ("TSLAUSDT", 1e9)]}                                               # RWA (ação): só cripto
    perps = {"BTCUSDT", "HYPEUSDT", "TINYUSDT", "TRXUSDT", "DOGEUSDT", "LTCUSDT", "AAVEUSDT", "TSLAUSDT"}
    perps |= {g + "USDT" for g in ps.COINTECH2U_GREEN if g != "ARB"}      # verde que a exchange não lista (demo): fora
    ex = _Tickers(tickers, perps, missing={"AAVEUSDT"})
    expected = sorted((set(ps.COINTECH2U_GREEN) | {"BTC", "HYPE"}) - {"LTC", "AAVE", "ARB"})
    assert ps.strategy_universe(ex) == expected and "TRX" in expected and "BCH" in expected
    ex.missing_symbols.add("BTCUSDT")                                     # 40034 novo vale já, sem esperar o cache
    assert ps.strategy_universe(ex) == [c for c in expected if c != "BTC"] and ex.calls == 1   # 1 chamada de tickers por hora


def test_strategy_universe_falls_back_to_sheet_greens_and_retries(monkeypatch, caplog):
    monkeypatch.setattr(ps, "_universe_cache", {})
    greens = ps.sheet_coins(ps.COINTECH2U_GREEN)
    assert ps.strategy_universe(None) == greens                         # sem exchange (dashboard sem bot)
    ex = _Tickers(RuntimeError("timeout"), missing={"ADAUSDT"})
    assert ps.strategy_universe(ex) == sorted(set(greens) - {"ADA"}) and "indisponível" in caplog.text
    ps.strategy_universe(ex)
    assert ex.calls == 1                                                # falha também tem cache (5 min)
    ex.tickers = {}
    ps._universe_cache[id(ex)] = (-1e9, [])
    assert ps.strategy_universe(ex) == sorted(set(greens) - {"ADA"}) and ex.calls == 2   # vazio → planilha


def test_strategy_universe_keeps_the_last_good_list_when_a_read_fails(monkeypatch):
    monkeypatch.setattr(ps, "_universe_cache", {})
    ex = _Tickers({"BTCUSDT": {"quoteVolume": "1e12"}})
    good = ps.strategy_universe(ex)
    assert "BTC" in good and ps.universe_loaded(ex)
    for broken in (RuntimeError("timeout"), {}):
        ex.tickers = broken
        ps._universe_cache[id(ex)] = (-1e9, *ps._universe_cache[id(ex)][1:])
        assert ps.strategy_universe(ex) == good and ps.universe_loaded(ex)
    never = _Tickers({})
    ps.strategy_universe(never)
    assert not ps.universe_loaded(never) and ps.universe_loaded(None)


def test_cache_rereads_callable_universe_and_drops_coins_that_left(monkeypatch):
    monkeypatch.setattr(ps, "KLINE_THROTTLE_S", 0.0)
    universe = ["ADAUSDT", "TRXUSDT"]
    cache = ps.PairScoreCache(_Exchange(), lambda: list(universe), 720)
    cache.refresh()
    assert sorted(cache.get()["scores"]) == ["ADAUSDT", "TRXUSDT"]
    universe[:] = ["ADAUSDT", "BTCUSDT"]
    cache.refresh()
    assert sorted(cache.get()["scores"]) == ["ADAUSDT", "BTCUSDT"]


# ───────────── blacklist da plataforma (PAIR_BLACKLIST, default vazio desde 15/12/26) ─────────────
def test_blacklisted_coin_never_enters_sheet_or_ranking_even_when_green(monkeypatch):
    monkeypatch.setattr(config, "PAIR_BLACKLIST", ["BCHUSDT"], raising=False)
    coins = ps.sheet_coins(ps.COINTECH2U_GREEN)
    assert "BCH" in ps.COINTECH2U_GREEN and "BCH" not in coins and "ADA" in coins
    green = {"color": "green", "vol_pct": 1.0, "adx": 10.0, "max_move_pct": 2.0, "volume_usd": 1e9, "reasons": []}
    assert "BCHUSDT" not in ps.rank_pairs({c + "USDT": green for c in coins})


def test_pair_blacklist_env_overrides_default_and_feeds_disabled_pairs(monkeypatch):
    from trading_bot.core.config import TradingConfig
    monkeypatch.delenv("TRADING_BOT_PAIR_BLACKLIST", raising=False)
    assert TradingConfig().PAIR_BLACKLIST == []                          # BCH liberado em 15/12/26
    monkeypatch.setenv("TRADING_BOT_PAIR_BLACKLIST", "dogeusdt, ADA")
    c = TradingConfig()
    assert c.PAIR_BLACKLIST == ["DOGEUSDT", "ADAUSDT"]
    assert {"DOGEUSDT", "ADAUSDT"} <= set(c.DISABLED_PAIRS) and "BCHUSDT" not in c.PAIR_BLACKLIST
