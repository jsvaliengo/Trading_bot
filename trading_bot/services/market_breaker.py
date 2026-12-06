"""
Freio de mercado (modo defensivo) — docs/MARTINGALE_HEDGE.md, "Freio de mercado".

Mede o BTCUSDT (ticker público) numa janela em memória de ~60 min e dispara quando a queda do máximo da
janela até o preço atual chega a DROP_15M_PCT em 15 min ou DROP_1H_PCT em 1 h. Disparado (ou ligado à mão),
o martingale não abre ciclo novo (base) nem par novo por HOLD_MINUTES; escadas abertas seguem com adições,
TP e stop de portfólio normais. Cada processo (bot da conta 1, cada worker) mede sozinho: 1 ticker a cada
SAMPLE_SECONDS. Puro: sem exchange nem bot; o runner injeta `fetch_price` e trata os eventos (log/Telegram/state).
Falha no ticker = sem amostra = não dispara (fail-open).
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

SAMPLE_SECONDS = 15.0
WINDOW_SECONDS = 3600.0
MAX_EVENTS = 20
SYMBOL = "BTCUSDT"


@dataclass(frozen=True)
class BreakerConfig:
    enabled: bool = True
    drop_15m_pct: float = 4.0
    drop_1h_pct: float = 8.0
    hold_minutes: float = 120.0


def _drop(prices: Sequence[Tuple[float, float]], now: float, seconds: float) -> float:
    """Queda % do máximo dos últimos `seconds` até o último preço; 0.0 sem amostra."""
    window = [p for ts, p in prices if now - ts <= seconds and p > 0]
    if not window:
        return 0.0
    return round((max(window) - window[-1]) / max(window) * 100.0, 3)


def breaker_state(prices: Sequence[Tuple[float, float]], now: float, cfg: BreakerConfig) -> Dict[str, Any]:
    """{tripped, drop_15m, drop_1h, reason} para a janela `prices` ([(epoch, preço)], ordem cronológica)."""
    d15, d1h = _drop(prices, now, 900.0), _drop(prices, now, WINDOW_SECONDS)
    reason = ""
    if cfg.enabled and d15 >= cfg.drop_15m_pct > 0:
        reason = f"BTC caiu {d15:.1f}% em 15 min"
    elif cfg.enabled and d1h >= cfg.drop_1h_pct > 0:
        reason = f"BTC caiu {d1h:.1f}% em 1 h"
    return {"tripped": bool(reason), "drop_15m": d15, "drop_1h": d1h, "reason": reason}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class MarketBreaker:
    """Estado do freio num processo: janela de preços, hold automático (`until`), chave manual e eventos."""

    def __init__(self, cfg: BreakerConfig, fetch_price: Callable[[], float], clock: Callable[[], float] = time.time):
        self.cfg, self._fetch, self._clock = cfg, fetch_price, clock
        self.prices: Deque[Tuple[float, float]] = deque()
        self.until: float = 0.0
        self.manual: bool = False
        self.reason: str = ""
        self.events: List[Dict[str, Any]] = []
        self.last: Dict[str, Any] = {"drop_15m": 0.0, "drop_1h": 0.0}
        self._sampled_at: float = float("-inf")
        self._fetch_failed = False

    @property
    def active(self) -> bool:
        return self.manual or self._clock() < self.until

    def _event(self, kind: str, reason: str) -> Dict[str, Any]:
        ev = {"ts": _iso(self._clock()), "kind": kind, "reason": reason,
              "drop_15m": self.last["drop_15m"], "drop_1h": self.last["drop_1h"]}
        self.events = (self.events + [ev])[-MAX_EVENTS:]
        return ev

    def set_manual(self, on: bool) -> Optional[Dict[str, Any]]:
        """Liga/desliga a parte manual; não solta um hold automático em curso. Evento só se mudou."""
        if bool(on) == self.manual:
            return None
        self.manual = bool(on)
        return self._event("manual_on" if on else "manual_off", "modo defensivo ligado à mão" if on else "modo defensivo desligado à mão")

    def tick(self) -> Optional[Dict[str, Any]]:
        """Amostra (≤1×/SAMPLE_SECONDS), avalia e devolve o evento novo (trip/release) ou None."""
        now = self._clock()
        if now - self._sampled_at >= SAMPLE_SECONDS:
            self._sampled_at = now
            try:
                price = float(self._fetch())
                self._fetch_failed = False
            except Exception as exc:
                if not self._fetch_failed:
                    self._fetch_failed = True
                    logger.warning(f"🛑 Freio de mercado: ticker {SYMBOL} indisponível ({exc}) — sem amostra, não dispara")
                price = 0.0
            if price > 0:
                self.prices.append((now, price))
            while self.prices and now - self.prices[0][0] > WINDOW_SECONDS:
                self.prices.popleft()
        st = breaker_state(self.prices, now, self.cfg)
        self.last = {"drop_15m": st["drop_15m"], "drop_1h": st["drop_1h"]}
        if st["tripped"]:
            fresh = now >= self.until           # já em hold: só estende o prazo, sem evento
            self.until = now + self.cfg.hold_minutes * 60.0
            self.reason = st["reason"]
            return self._event("trip", st["reason"]) if fresh else None
        if self.reason and now >= self.until:   # hold venceu
            reason, self.reason = self.reason, ""
            return self._event("release", f"hold de {self.cfg.hold_minutes:g} min encerrado ({reason})")
        return None

    def payload(self) -> Dict[str, Any]:
        """O que vai pro bot_state e pro /api/live."""
        auto = self._clock() < self.until
        return {"active": self.manual or auto, "manual": self.manual, "until": _iso(self.until) if auto else None,
                "reason": "manual" if self.manual and not auto else (self.reason if auto else ""),
                "drop_15m": self.last["drop_15m"], "drop_1h": self.last["drop_1h"],
                "price": self.prices[-1][1] if self.prices else None, "last_events": list(self.events)}
