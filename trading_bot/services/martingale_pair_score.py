"""Score por regras (sem IA) das moedas da planilha CoinTech2u pro martingale hedge.

O que mata martingale: tendência forte sustentada e volatilidade que pula degraus.
Cada moeda ganha verde/amarelo/vermelho por 4 critérios (docs/MARTINGALE_HEDGE.md,
"Score dinâmico dos pares"); vermelho em qualquer um = vermelho, todos verdes = verde.
Só leitura: o dashboard mostra, nada troca de par nem pausa.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Union

from ..core.config import config
from ..core.strategy import TechnicalAnalysis

logger = logging.getLogger(__name__)

ADX_PERIOD = 14
VOL_DAYS = 14
MOVE_DAYS = 30
# Klines pedidos à exchange da conta (Bitget/Binance, formato Binance-like): +1 porque o último candle está aberto e é descartado.
KLINES_1D_LIMIT = MOVE_DAYS + 1
KLINES_4H_LIMIT = 60 + 1
# Pausa entre moedas na rodada do score (2 klines por moeda): ~8 req/s por processo, abaixo dos 20 req/s por IP do
# endpoint público da Bitget mesmo com o dashboard e o worker da conta 2 pontuando ao mesmo tempo na mesma VM.
KLINE_THROTTLE_S = 0.25
UNIVERSE_TTL_S = 3600.0          # lista de contratos + volume 24h: 1 chamada de tickers por hora
UNIVERSE_RETRY_S = 300.0         # falhou: usa a planilha e tenta de novo em 5 min


def _pt(v: float, nd: int = 1) -> str:
    return f"{v:.{nd}f}".replace(".", ",")


def max_move_pct(closes: List[float]) -> float:
    """Maior variação close-to-close numa só direção (maior rali ou maior queda, pico-a-vale)."""
    best = 0.0
    for i in range(len(closes)):
        for j in range(i + 1, len(closes)):
            if closes[i] > 0 and closes[j] > 0:
                best = max(best, abs(closes[j] / closes[i] - 1.0) * 100.0)
    return best


def move_green(cfg=config) -> float:
    return cfg.MARTINGALE_SCORE_MOVE_GREEN or cfg.MARTINGALE_STEP_PERCENT * cfg.MARTINGALE_MAX_LEVELS


def rank_score(sc: Dict[str, Any], cfg=config) -> Optional[float]:
    """Score contínuo pro ranking: soma das distâncias normalizadas aos limiares verdes
    (1,0 = exatamente no limiar; menor = melhor) + MIN_VOLUME/volume se abaixo do piso. None sem dado."""
    if sc.get("vol_pct") is None or sc.get("adx") is None or sc.get("max_move_pct") is None:
        return None
    vol_usd = max(float(sc.get("volume_usd") or 0.0), 1.0)
    penalty = cfg.MARTINGALE_SCORE_MIN_VOLUME_USD / vol_usd if vol_usd < cfg.MARTINGALE_SCORE_MIN_VOLUME_USD else 0.0
    return (sc["vol_pct"] / cfg.MARTINGALE_SCORE_VOL_GREEN + sc["adx"] / cfg.MARTINGALE_SCORE_ADX_GREEN
            + sc["max_move_pct"] / move_green(cfg) + penalty)


def score_pair(klines_1d: List[List[Any]], klines_4h: List[List[Any]], cfg=config) -> Dict[str, Any]:
    """Klines FECHADOS no formato bruto da Binance (lista de listas). Dados insuficientes → "unknown"."""
    out: Dict[str, Any] = {"color": "unknown", "vol_pct": None, "adx": None, "max_move_pct": None,
                           "volume_usd": None, "reasons": []}
    if len(klines_1d) < MOVE_DAYS or len(klines_4h) < ADX_PERIOD * 2 + 1:
        out["reasons"] = ["dados insuficientes"]
        return out
    d = klines_1d[-MOVE_DAYS:]
    last = d[-VOL_DAYS:]
    out["vol_pct"] = sum((float(k[2]) - float(k[3])) / float(k[4]) for k in last) / len(last) * 100.0
    out["volume_usd"] = sum(float(k[7]) for k in last) / len(last)
    out["max_move_pct"] = max_move_pct([float(k[4]) for k in d])
    out["adx"] = TechnicalAnalysis.calculate_adx([float(k[2]) for k in klines_4h], [float(k[3]) for k in klines_4h],
                                                 [float(k[4]) for k in klines_4h], period=ADX_PERIOD)
    checks = [  # (rótulo, valor, verde se <, vermelho se >, casas decimais, unidade)
        ("vol", out["vol_pct"], cfg.MARTINGALE_SCORE_VOL_GREEN, cfg.MARTINGALE_SCORE_VOL_RED, 1, "%"),
        ("adx", out["adx"], cfg.MARTINGALE_SCORE_ADX_GREEN, cfg.MARTINGALE_SCORE_ADX_RED, 0, ""),
        ("movimento 30d", out["max_move_pct"], move_green(cfg), cfg.MARTINGALE_SCORE_MOVE_RED, 1, "%"),
    ]
    red = False
    for label, value, green, red_thr, nd, unit in checks:
        if value < green:
            continue
        is_red = value > red_thr
        red |= is_red
        out["reasons"].append(f"{label} {_pt(value, nd)}{unit} (>{_pt(red_thr if is_red else green, nd)}{unit})")
    if out["volume_usd"] < cfg.MARTINGALE_SCORE_MIN_VOLUME_USD:
        red = True
        out["reasons"].append(f"volume {out['volume_usd'] / 1e6:.0f}M (<{cfg.MARTINGALE_SCORE_MIN_VOLUME_USD / 1e6:.0f}M)")
    out["color"] = "red" if red else ("green" if not out["reasons"] else "yellow")
    return out


# Planilha CoinTech2u "Binance Estratégia Padrão": (rótulo da banca, banca mínima USDT,
# estratégia, 1ª ordem long, 1ª ordem short, alavancagem, stop loss, double first, moedas).
# Faixa = da banca mínima até a próxima linha; abaixo de 90 nenhuma.
# Linhas 90–2.000 (original: 1ª ordem 3, stop 180): piso de $5 da Bitget na 1ª faixa e +1 por faixa
# (decisão 29/11/26); stop = 60 × 1ª ordem em TODAS as linhas (regra da planilha, ver assert abaixo).
COINTECH2U_SHEET = [
    ("90–150", 90, "Basic Strategy", 5, 5, 20, 300, True, 1),
    ("300", 300, "Basic Strategy", 6, 6, 20, 360, True, 2),
    ("500", 500, "Basic Strategy", 7, 7, 20, 420, True, 4),
    ("1.000", 1000, "Basic Strategy", 8, 8, 20, 480, True, 6),
    ("2.000", 2000, "Basic Strategy", 9, 9, 20, 540, True, 9),
    ("3.000", 3000, "Basic Strategy", 10, 10, 20, 600, False, 9),
    ("4.000", 4000, "Basic Strategy", 12, 12, 20, 720, False, 10),
    ("5.000", 5000, "Basic Strategy", 15, 15, 20, 900, False, 11),
    ("6.000", 6000, "Basic Strategy", 17, 17, 20, 1020, True, 11),
    ("7.000", 7000, "Basic Strategy", 20, 20, 20, 1200, True, 11),
    ("8.000", 8000, "Basic Strategy", 21, 21, 20, 1260, True, 12),
    ("9.000", 9000, "Basic Strategy", 24, 24, 20, 1440, True, 12),
    ("10.000", 10000, "Basic Strategy", 28, 28, 20, 1680, True, 12),
]
assert all(row[6] == 60 * row[3] == 60 * row[4] for row in COINTECH2U_SHEET), "planilha: stop = 60 × 1ª ordem"
# Verdes incluem as moedas que a planilha só libera nas faixas maiores (UNI ≥3k, BNB ≥4k,
# LTC…AAVE ≥6k, AVAX ≥7k).
COINTECH2U_GREEN = ("ADA TRX ARB XRP APT FIL SUSHI ATOM CFX 1INCH MASK THETA OP COMP CHZ NEAR SAND CRV DOT "
                    "UNI BNB LTC BCH LINK ETC ETH AAVE AVAX").split()
COINTECH2U_RED = "NOT 1000PEPE SNX SUI 1000SHIB DOGE APE SOL".split()


def sheet_coins(coins: Iterable[str], cfg=config) -> List[str]:
    """Moedas da planilha fora da PAIR_BLACKLIST (BCH fora em definitivo, 07/12/26): única porta de
    entrada do score, do ranking, das vagas e do painel."""
    blocked = set(getattr(cfg, "PAIR_BLACKLIST", None) or [])
    return [c for c in coins if c + "USDT" not in blocked]


_universe_cache: Dict[int, tuple] = {}   # id(exchange) -> (monotonic, bases, exchange); a referência mantém o id válido


def strategy_universe(exchange, cfg=config) -> List[str]:
    """Bases que o robô pode escolher: as verdes da planilha (COINTECH2U_GREEN, sem piso de volume: o score de 14 dias
    as pinta de vermelho se for o caso; só as que available_symbols lista, que no demo é a lista do demo) + todo perpétuo USDT de cripto da exchange (sem RWA: ações/ETFs/commodities)
    com volume 24h ≥ MARTINGALE_SCORE_MIN_VOLUME_USD
    (1 chamada de tickers, cache UNIVERSE_TTL_S), menos as vermelhas fixas da planilha, a PAIR_BLACKLIST e os
    missing_symbols da conta (40034 neste ambiente, relidos a cada chamada). Falha ou lista vazia → a última lista boa;
    sem nenhuma (ou sem exchange) → COINTECH2U_GREEN (fail-safe: o robô segue com as moedas da planilha)."""
    bases: List[str] = list(COINTECH2U_GREEN)
    if exchange is not None and hasattr(exchange, "get_all_tickers_24h"):
        now = time.monotonic()
        hit = _universe_cache.get(id(exchange))
        if hit is None or now - hit[0] > UNIVERSE_TTL_S:
            listed: List[str] = []
            try:
                tickers = exchange.get_all_tickers_24h() or {}
                perps = exchange.available_symbols() if hasattr(exchange, "available_symbols") else None
                rwa = exchange.rwa_symbols() if hasattr(exchange, "rwa_symbols") else set()   # só cripto (decisão 15/12/26)
                floor = cfg.MARTINGALE_SCORE_MIN_VOLUME_USD
                listed = sorted(sym[:-4] for sym, t in tickers.items()
                                if sym.endswith("USDT") and (not perps or sym in perps) and sym not in rwa
                                and float(t.get("quoteVolume") or 0) >= floor and sym[:-4] not in COINTECH2U_RED)
                if not listed:
                    logger.warning("⚠️ Universo de moedas vazio (tickers sem volume); usando a última lista boa ou as moedas da planilha")
                else:   # verdes mesmo abaixo do piso (decisão 15/12/26), mas só as listadas: 16 das 28 não existem no demo
                    listed += [b for b in bases if not perps or b + "USDT" in perps]
            except Exception as exc:
                logger.warning(f"⚠️ Universo de moedas indisponível ({exc}); usando a última lista boa ou as moedas da planilha")
            hit = (now, listed) if listed else (now - UNIVERSE_TTL_S + UNIVERSE_RETRY_S, hit[1] if hit else [])
            _universe_cache[id(exchange)] = (*hit, exchange)
        bases = sorted(set(hit[1]) or set(bases))
    missing = set(getattr(exchange, "missing_symbols", ()) or ())
    return [b for b in sheet_coins(bases, cfg) if b + "USDT" not in missing]


def universe_loaded(exchange) -> bool:
    """strategy_universe(exchange) veio da corretora, e não da planilha por falta de leitura?"""
    return not hasattr(exchange, "get_all_tickers_24h") or bool((_universe_cache.get(id(exchange)) or (0, []))[1])


def sheet_row_index(equity: Optional[float]) -> Optional[int]:
    """Índice da linha da planilha pra equity (None abaixo da 1ª faixa ou sem equity)."""
    if equity is None:
        return None
    idx = None
    for i, row in enumerate(COINTECH2U_SHEET):
        if equity >= row[1]:
            idx = i
    return idx


_COLOR_RANK = {"green": 0, "yellow": 1, "red": 2, "unknown": 3}


def rank_pairs(scores: Dict[str, Dict[str, Any]]) -> List[str]:
    """Símbolos do melhor pro pior: cor (verde<amarelo<vermelho<sem dado), depois rank_score
    (menor = melhor). As vermelhas fixas da planilha (COINTECH2U_RED) vão sempre pro fim."""
    def key(sym: str):
        sc = scores[sym]
        rs = rank_score(sc)
        return (sym.replace("USDT", "") in COINTECH2U_RED, _COLOR_RANK.get(sc.get("color"), 3),
                float("inf") if rs is None else rs, sym)
    return sorted(scores, key=key)


class PairScoreCache:
    """Recalcula o score de todos os símbolos a cada `refresh_minutes` numa thread daemon
    iniciada no 1º get(). get() nunca bloqueia: devolve {} até a 1ª rodada terminar.
    Falha de rede num símbolo mantém a entrada anterior (ou "unknown" se não houver).
    `symbols` pode ser uma função: relida a cada rodada (universo que muda com o volume)."""

    def __init__(self, exchange, symbols: Union[Iterable[str], Callable[[], Iterable[str]]], refresh_minutes: float):
        self.exchange = exchange
        self.symbols = symbols if callable(symbols) else list(symbols)
        self.refresh_seconds = max(60.0, float(refresh_minutes) * 60.0)
        self.scores: Dict[str, Dict[str, Any]] = {}
        self.updated_at: Optional[str] = None
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def get(self) -> Dict[str, Any]:
        if self._thread is None and self.exchange is not None and hasattr(self.exchange, "get_klines_raw"):
            self._thread = threading.Thread(target=self._loop, name="martingale-pair-score", daemon=True)
            self._thread.start()
        with self._lock:
            return {"scores": dict(self.scores), "updated_at": self.updated_at}

    def _loop(self) -> None:
        while True:
            try:
                self.refresh()
            except Exception as exc:  # a thread nunca morre por erro de rede
                logger.warning(f"Score dos pares da planilha falhou: {exc}")
            time.sleep(self.refresh_seconds)

    def refresh(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        # Calcula numa cópia e publica tudo de uma vez: get() nunca vê uma rodada parcial
        # (o runner escolhia a vaga livre pelo ranking de 3 moedas durante a 1ª rodada).
        symbols = self.symbols() if callable(self.symbols) else self.symbols
        new = {}
        for i, sym in enumerate(symbols):
            if i:
                time.sleep(KLINE_THROTTLE_S)
            # get_klines_raw já loga e devolve [] em erro; o último candle está aberto.
            d1 = (self.exchange.get_klines_raw(sym, "1d", limit=KLINES_1D_LIMIT) or [])[:-1]
            h4 = (self.exchange.get_klines_raw(sym, "4h", limit=KLINES_4H_LIMIT) or [])[:-1]
            score = score_pair(d1, h4)
            prev = self.scores.get(sym)
            new[sym] = prev if score["color"] == "unknown" and prev else {**score, "updated_at": now}
        with self._lock:
            self.scores = new
            self.updated_at = now
        colors = [v.get("color") for v in new.values()]
        logger.info(f"📊 Score das moedas atualizado: {len(new)} moedas, {colors.count('green')} verdes, "
                    f"{colors.count('yellow')} amarelas, {colors.count('red')} vermelhas")
