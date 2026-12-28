"""
Mercado de um perpétuo USDT-M (aba Mercado: pares ativos do bot + BTC): velas, ticker
(último/marca/índice, 24h, open interest), funding atual/próximo/histórico e long/short ratio —
tudo da API PÚBLICA da Bitget, sem assinatura e independente da exchange do bot. Cache de
MARKET_TTL_S por (símbolo, timeframe) pra não martelar a API com o poll do dashboard.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from ..infra import bitget_usage
from ..infra.bitget_client import BAR_MAP, BASE_URL

# Letra/dígito de qualquer alfabeto (perpétuo "龙虾USDT" da Bitget); vai em params= do requests, encodado.
SYMBOL_RE = re.compile(r"^[^\W_]{2,20}USDT\Z")
PRODUCT = "USDT-FUTURES"
INTERVALS = ("1m", "5m", "15m", "1h", "4h", "1d")
CANDLES = 200
MARKET_TTL_S = 10.0
TIMEOUT_S = 8.0

_lock = threading.Lock()
_cache: Dict[tuple, Dict[str, Any]] = {}   # (symbol, interval) -> {"at": monotonic, "data": payload}
# Long/short: a Bitget aceita 1 consulta/s por IP em cada rota (as outras daqui, 20/s) e o dado é de 1 h
LS_ACCOUNT, LS_POSITION = "/api/v2/mix/market/account-long-short", "/api/v2/mix/market/position-long-short"
LS_TTL_S = 300.0        # vale também para "sem dado": a Bitget não publica o indicador de várias moedas
LS_RETRY_S = 30.0       # depois de falha
LS_MAX_AGE_S = 3600.0   # com a Bitget falhando, idade máxima do último valor bom
LS_GAP_S = 1.1
LS_WAIT_S = 1.0         # o máximo que o gráfico espera pelo indicador; depois disso ele entra no próximo poll
_ls_cache: Dict[tuple, Dict[str, Any]] = {}   # (rota, símbolo) -> {"until", "good_at", "rows"}
_ls_jobs: Dict[str, threading.Thread] = {}    # última consulta de cada símbolo
_ls_turn = threading.Lock()                   # uma moeda por vez
_ls_next = {"at": 0.0}                        # quando a próxima moeda pode consultar
MINI_TTL_S = 60.0
MINI_MAX = 12
MINI_POINTS = 42   # 7 dias de velas 4h: sparkline 7d; os últimos 6 pontos = 24h


def _f(v: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _iso(ms: Any) -> Optional[str]:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _get(path: str, params: Dict[str, Any]) -> Any:
    """GET público; devolve `data` ou levanta (chamador decide o que é opcional)."""
    r = bitget_usage.send(requests.get, BASE_URL + path, params=params, timeout=TIMEOUT_S)
    payload = r.json()
    if str(payload.get("code")) != "00000":
        raise RuntimeError(f"Bitget {path}: {payload.get('code')} {payload.get('msg')}")
    return payload.get("data")


def _optional(path: str, params: Dict[str, Any]) -> Any:
    try:
        return _get(path, params)
    except Exception:
        return None


def _ls_refresh(symbol: str) -> None:
    """Thread de uma moeda: espera a vez e consulta as rotas vencidas. 429/erro mantém as linhas que havia."""
    with _ls_turn:
        time.sleep(max(0.0, _ls_next["at"] - time.monotonic()))
        try:
            for path in (LS_ACCOUNT, LS_POSITION):
                old = _ls_cache.get((path, symbol)) or {"until": float("-inf"), "good_at": float("-inf"), "rows": []}
                if time.monotonic() < old["until"]:
                    continue
                try:
                    rows = _get(path, {"symbol": symbol, "productType": PRODUCT, "period": "1h"}) or []
                except Exception as exc:
                    if f"{path}: 40054 " not in str(exc):   # 40054 = "data is empty": resposta, não falha
                        _ls_cache[(path, symbol)] = {**old, "until": time.monotonic() + LS_RETRY_S}
                        continue
                    rows = []
                now = time.monotonic()
                _ls_cache[(path, symbol)] = {"until": now + LS_TTL_S, "good_at": now, "rows": rows}
        finally:
            _ls_next["at"] = time.monotonic() + LS_GAP_S


def _ls_start(symbol: str) -> Optional[threading.Thread]:
    """Consulta em andamento do símbolo (pedidos simultâneos dividem a mesma), nova se o cache venceu, ou None."""
    with _lock:
        job = _ls_jobs.get(symbol)
        if job is not None and job.is_alive():
            return job
        now = time.monotonic()
        if all(now < _ls_cache.get((path, symbol), {"until": float("-inf")})["until"] for path in (LS_ACCOUNT, LS_POSITION)):
            return None
        job = _ls_jobs[symbol] = threading.Thread(target=_ls_refresh, args=(symbol,), name="long-short", daemon=True)
        job.start()
        return job


def _ls_rows(path: str, symbol: str) -> List[Dict[str, Any]]:
    c = _ls_cache.get((path, symbol))
    return c["rows"] if c and time.monotonic() - c["good_at"] < LS_MAX_AGE_S else []


def fetch_market(symbol: str, interval: str = "1h") -> Dict[str, Any]:
    """Payload da aba (velas + ticker + funding + long/short) de um perpétuo USDT-M. Cache de 10s
    por (símbolo, timeframe); velas são obrigatórias, o resto é opcional (None se a API falhar). O long/short tem cache
    próprio por símbolo e atrasa a resposta em no máximo LS_WAIT_S.
    ValueError se o símbolo não tem o formato XXXUSDT (o chamador devolve 400)."""
    symbol = str(symbol or "").upper()
    if not SYMBOL_RE.match(symbol):
        raise ValueError(f"símbolo inválido: {symbol!r}")
    interval = interval if interval in INTERVALS else "1h"
    key = (symbol, interval)
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit["at"] < MARKET_TTL_S:
            return hit["data"]
    mkt = {"symbol": symbol, "productType": PRODUCT}
    rows = _get("/api/v2/mix/market/candles", {**mkt, "granularity": BAR_MAP[interval], "limit": CANDLES}) or []
    candles: List[Dict[str, Any]] = sorted(
        ({"t": int(k[0]) // 1000, "o": _f(k[1]), "h": _f(k[2]), "l": _f(k[3]), "c": _f(k[4]), "v": _f(k[5], 0.0)} for k in rows),
        key=lambda c: c["t"])
    ls_job = _ls_start(symbol)   # corre junto com as consultas abaixo
    tk = (_optional("/api/v2/mix/market/ticker", mkt) or [{}])[0]
    fr = (_optional("/api/v2/mix/market/current-fund-rate", mkt) or [{}])[0]
    hist = _optional("/api/v2/mix/market/history-fund-rate", {**mkt, "pageSize": 90}) or []
    oi = (_optional("/api/v2/mix/market/open-interest", mkt) or {}).get("openInterestList") or [{}]
    if ls_job is not None:
        ls_job.join(LS_WAIT_S)
    ls_acc, ls_pos = _ls_rows(LS_ACCOUNT, symbol), _ls_rows(LS_POSITION, symbol)
    last, mark, index = _f(tk.get("lastPr")), _f(tk.get("markPrice")), _f(tk.get("indexPrice"))
    oi_btc = _f(oi[0].get("size")) if oi else _f(tk.get("holdingAmount"))
    data = {
        "symbol": symbol, "interval": interval, "candles": candles,
        "ticker": {
            "last": last, "mark": mark, "index": index,
            "basis_pct": (mark - index) / index * 100.0 if mark and index else None,   # marca − índice: prêmio do perpétuo
            "change_24h_pct": (_f(tk.get("change24h")) or 0.0) * 100.0 if tk else None,
            "high_24h": _f(tk.get("high24h")), "low_24h": _f(tk.get("low24h")),
            "volume_usdt_24h": _f(tk.get("usdtVolume")), "volume_btc_24h": _f(tk.get("baseVolume")),
            "open_interest_btc": oi_btc,
            "open_interest_usdt": oi_btc * mark if oi_btc and mark else None,
        },
        "funding": {
            "rate_pct": (_f(fr.get("fundingRate")) if fr else _f(tk.get("fundingRate")) or 0.0) * 100.0 if (fr or tk) else None,
            "next_at": _iso(fr.get("nextUpdate")) if fr else None,
            "interval_hours": int(_f(fr.get("fundingRateInterval"), 8) or 8) if fr else 8,
            "history": [{"t": _iso(h.get("fundingTime")), "rate_pct": (_f(h.get("fundingRate")) or 0.0) * 100.0}
                        for h in sorted(hist, key=lambda h: int(h.get("fundingTime") or 0))],
        },
        # contas (quantas carteiras estão long) e posições (quanto notional está long), última hora
        "long_short": {
            "accounts_long_pct": (_f(ls_acc[-1].get("longAccountRatio")) or 0.0) * 100.0 if ls_acc else None,
            "accounts_ratio": _f(ls_acc[-1].get("longShortAccountRatio")) if ls_acc else None,
            "positions_long_pct": (_f(ls_pos[-1].get("longPositionRatio")) or 0.0) * 100.0 if ls_pos else None,
            "positions_ratio": _f(ls_pos[-1].get("longShortPositionRatio")) if ls_pos else None,
            "history": [{"t": _iso(a.get("ts")), "accounts_long_pct": (_f(a.get("longAccountRatio")) or 0.0) * 100.0} for a in ls_acc],
        } if (ls_acc or ls_pos) else None,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    with _lock:
        _cache[key] = {"at": time.monotonic(), "data": data}
    return data


def fetch_mini(symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """Resumo leve de vários perpétuos (mini-cards e watchlist da visão geral): último preço e variação 24h
    da lista de tickers (1 chamada) + 42 fechamentos de 4h por símbolo (1 chamada cada, cache de 60s).
    Símbolos inválidos são ignorados; no máximo MINI_MAX. Ticker ausente → preço None, spark vazio."""
    wanted = []
    for sym in symbols:
        sym = str(sym or "").upper()
        if SYMBOL_RE.match(sym) and sym not in wanted:
            wanted.append(sym)
    wanted = wanted[:MINI_MAX]
    if not wanted:
        return {}
    key = ("__mini__", tuple(wanted))
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit["at"] < MINI_TTL_S:
            return hit["data"]
    tickers = {t.get("symbol"): t for t in (_optional("/api/v2/mix/market/tickers", {"productType": PRODUCT}) or [])}
    out: Dict[str, Dict[str, Any]] = {}
    for sym in wanted:
        tk = tickers.get(sym) or {}
        rows = _optional("/api/v2/mix/market/candles", {"symbol": sym, "productType": PRODUCT, "granularity": BAR_MAP["4h"], "limit": MINI_POINTS}) or []
        closes = [_f(k[4]) for k in sorted(rows, key=lambda k: int(k[0]))]
        out[sym] = {"last": _f(tk.get("lastPr")), "change_24h_pct": (_f(tk.get("change24h")) or 0.0) * 100.0 if tk else None,
                    "spark": [c for c in closes if c is not None]}
    with _lock:
        _cache[key] = {"at": time.monotonic(), "data": out}
    return out


TREND_DAY_PCT, TREND_HOUR_PCT = 1.0, 0.5   # alta: 24h > +1% e 1h > −0,5%; queda: 24h < −1% e 1h < +0,5%; senão lateral
TREND_BARS = 289   # velas 5m: 24h + 1


def classify_trend(change_1h_pct: Optional[float], change_24h_pct: Optional[float]) -> Optional[str]:
    """'alta' / 'queda' / 'lateral' pelo BTC; None sem dados. Só informativo: nada no trading lê isto."""
    if change_1h_pct is None or change_24h_pct is None:
        return None
    if change_24h_pct > TREND_DAY_PCT and change_1h_pct > -TREND_HOUR_PCT:
        return "alta"
    if change_24h_pct < -TREND_DAY_PCT and change_1h_pct < TREND_HOUR_PCT:
        return "queda"
    return "lateral"


def fetch_btc_trend() -> Optional[Dict[str, Any]]:
    """Selo "Tendência do mercado" do topo: 1 chamada de velas 5m do BTC, cache de 60s; None se a Bitget falhar."""
    key = ("__trend__", "BTCUSDT")
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit["at"] < MINI_TTL_S:
            return hit["data"]
    rows = _optional("/api/v2/mix/market/candles", {"symbol": "BTCUSDT", "productType": PRODUCT, "granularity": BAR_MAP["5m"], "limit": TREND_BARS}) or []
    closes = [c for c in (_f(k[4]) for k in sorted(rows, key=lambda k: int(k[0]))) if c]
    data = None
    if len(closes) >= TREND_BARS:
        ch1, ch24 = (closes[-1] / closes[-13] - 1) * 100.0, (closes[-1] / closes[-TREND_BARS] - 1) * 100.0
        data = {"trend": classify_trend(ch1, ch24), "change_1h_pct": ch1, "change_24h_pct": ch24}
    with _lock:
        _cache[key] = {"at": time.monotonic(), "data": data}
    return data
