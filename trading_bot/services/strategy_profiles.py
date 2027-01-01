"""
Perfis de estratégia da planilha (decisão do dono, 05/12/26): mesma tabela de faixas/pares
(COINTECH2U_SHEET), 20x, 9 níveis, multiplicador 2; muda só a 1ª ordem e o stop de portfólio.

| Perfil       | 1ª ordem                      | Stop de portfólio            |
| conservative | metade da planilha (ceil $1)  | 15% da banca (piso = pico × 0,85) |
| moderate     | $5 até a faixa 2.000; planilha de 3.000 em diante | 25% da banca (piso = pico × 0,75) |
| aggressive   | planilha                      | 60 × 1ª ordem (coluna da planilha, como hoje) |

Double first: o da planilha, exceto no agressivo, que é ON em todas as faixas (dono, 17/12/26; a planilha
desliga em 3.000–5.000).

Default das contas existentes: aggressive (= comportamento atual). Módulo puro, sem Flask/config.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Callable, Dict, List, Optional

from .martingale_pair_score import COINTECH2U_SHEET, sheet_row_index

logger = logging.getLogger(__name__)

DEFAULT_PROFILE = "aggressive"
NEW_ACCOUNT_PROFILE = "moderate"   # conta nova até a checagem ler um saldo (dono, 27/12/26): stop em %, que dispara em toda faixa da planilha
MIN_FIRST_ORDER_USDT = 5.0   # minNotional da Bitget: ordem abaixo disso é recusada
PROFILES: Dict[str, Dict[str, str]] = {
    "conservative": {"name": "Conservador",
                     "description": "Entradas menores e corte cedo: protege a banca, ganha menos por ciclo."},
    "moderate": {"name": "Moderado",
                 "description": "Entradas menores até 3.000 USDT de banca e corte em 25%: equilíbrio entre ganho e proteção."},
    "aggressive": {"name": "Agressivo",
                   "description": "Estratégia completa e corte tardio: ganha mais por ciclo, mas uma queda forte "
                                  "pode levar boa parte da banca."},
}
STOP_PCT = {"conservative": 15.0, "moderate": 25.0}   # ausente = stop em $ da planilha
MODERATE_MIN_ORDER_BELOW_USDT = 3000.0   # moderado: 1ª ordem mínima nas faixas abaixo desta (dono, 01/01/27)
ALWAYS_DOUBLE_FIRST = {"aggressive"}   # double first ON em toda faixa (dono, 17/12/26); demais seguem a planilha
AUTO_PROFILE_THRESHOLD_USDT = 2000.0   # perfil inicial pela banca (dono, 05/12/26): abaixo = moderate, a partir = aggressive


def default_profile_for(equity: Optional[float]) -> Optional[str]:
    """Perfil inicial da conta pela banca; None quando a equity é desconhecida (não decide)."""
    if equity is None or equity <= 0:
        return None
    return "aggressive" if equity >= AUTO_PROFILE_THRESHOLD_USDT else "moderate"


def profile_row(profile: str, equity: Optional[float]) -> Optional[Dict[str, Any]]:
    """Linha da planilha pra essa equity ajustada ao perfil; None abaixo da 1ª faixa. ValueError fora das chaves.
    `stop_usdt` é 0 nos perfis em % e `stop_pct` é None no perfil em $ (portfolio_stop_floor aceita os dois)."""
    if profile not in PROFILES:
        raise ValueError(f"perfil desconhecido: {profile!r}")
    idx = sheet_row_index(equity)
    if idx is None:
        return None
    label, min_bank, _, first, _, lev, stop, double, coins = COINTECH2U_SHEET[idx]
    if profile == "conservative":
        first = max(MIN_FIRST_ORDER_USDT, math.ceil(first / 2))
    elif profile == "moderate" and min_bank < MODERATE_MIN_ORDER_BELOW_USDT:
        first = MIN_FIRST_ORDER_USDT
    pct = STOP_PCT.get(profile)
    return {"profile": profile, "label": label, "min_bank": min_bank, "first_order": float(first),
            "double_first": bool(double) or profile in ALWAYS_DOUBLE_FIRST, "coins": coins, "stop_usdt": 0.0 if pct else float(stop), "stop_pct": pct,
            "leverage": lev, "levels": 9, "mult": 2}   # levels/mult: informativos (planilha)


def profile_stop_usdt(profile: str, equity: Optional[float]) -> float:
    """Stop de portfólio em $ com o pico nessa equity (plano de saque/simulação); 0 abaixo da 1ª faixa."""
    row = profile_row(profile, equity)
    if row is None:
        return 0.0
    return row["stop_usdt"] or float(equity) * row["stop_pct"] / 100.0


def profile_tables() -> List[Dict[str, Any]]:
    """As 3 tabelas pro dashboard, linhas alinhadas às de COINTECH2U_SHEET."""
    return [{"key": key, **meta, "stop_pct": STOP_PCT.get(key),
             "rows": [{k: r[k] for k in ("first_order", "stop_usdt", "stop_pct", "double_first")}
                      for r in (profile_row(key, row[1]) for row in COINTECH2U_SHEET)]}
            for key, meta in PROFILES.items()]


class AccountProfile:
    """Perfil da conta lido do platform.db (cache de 30 s). Falha de leitura mantém o último perfil
    conhecido (default aggressive) e avisa 1 vez até voltar a ler."""

    def __init__(self, store_factory: Callable[[], Any], account_id: int, ttl: float = 30.0):
        self._factory, self._store, self.account_id, self.ttl = store_factory, None, account_id, ttl
        self.key = DEFAULT_PROFILE
        self._read_at = -math.inf
        self._warned = False

    def get(self) -> str:
        now = time.monotonic()
        if now - self._read_at < self.ttl:
            return self.key
        self._read_at = now
        try:
            if self._store is None:
                self._store = self._factory()
            key = self._store.account_profile(self.account_id)
            if key not in PROFILES:
                raise ValueError(f"perfil {key!r} fora das chaves")
            self.key, self._warned = key, False
        except Exception as exc:
            if not self._warned:
                logger.warning(f"⚠️ Perfil da conta {self.account_id} ilegível ({exc}); mantendo {self.key!r}")
                self._warned = True
        return self.key
