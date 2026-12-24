"""
Moedas que o dono da conta tirou do robô (página Moedas do painel; docs/MARTINGALE_HEDGE.md,
"Moedas bloqueadas pelo dono da conta").

A lista é POR CONTA e só de exclusão: o ranking continua escolhendo, mas pula as bloqueadas. Vive em
`accounts.blocked_coins` no platform.db (bases da planilha, ex. "ADA,BNB") e o runner do martingale a
relê a cada 30 s. Moeda bloqueada não abre base, não adiciona nível nem segura vaga (a drenada pelo operador, sim), nunca é
candidata e sai da vaga quando as pernas zeram; decidida pelo cliente e desfeita por ele.
`accounts.blocked_all` = "bloquear todas, inclusive as novas": ligada, TODA moeda conta como bloqueada, até a que
entrar no universo depois de salvar (a lista explícita fica guardada, mas não decide nada).
"""

from __future__ import annotations

import logging
import math
import re
import time
from typing import Any, Callable, FrozenSet, Iterable, List, Optional

from .martingale_pair_score import COINTECH2U_RED

logger = logging.getLogger(__name__)

# Sem teto (antes 10): o dono pode bloquear todas. Bloqueada nunca é candidata, nem como "1º vermelho" da vaga
# livre; sem moeda liberada a vaga fica vazia e o robô não abre ciclo novo (não volta pra lista padrão).
# Letra/dígito de qualquer alfabeto: a Bitget tem perpétuo cripto com nome não-ASCII ("龙虾USDT") no universo.
_BASE = re.compile(r"[^\W_]{1,20}")


def normalize(coins: Iterable[Any], universe: Optional[Iterable[str]] = None) -> List[str]:
    """Bases válidas, sem repetição, em ordem alfabética. Aceita "ada", "ADAUSDT". ValueError se a moeda é vermelha
    fixa da planilha ou está fora de `universe` (quando dado: a gravação pelo painel).
    Sem `universe` (o robô relendo o banco) só confere o formato: o universo muda com o volume."""
    if isinstance(coins, (str, bytes)) or not isinstance(coins, Iterable):
        raise ValueError("lista de moedas inválida")
    allowed = None if universe is None else set(universe)
    wanted = set()
    for raw in coins:
        base = str(raw or "").strip().upper()
        base = base[:-4] if base.endswith("USDT") else base
        if not _BASE.fullmatch(base) or base in COINTECH2U_RED or (allowed is not None and base not in allowed):
            raise ValueError(f"moeda fora da estratégia: {str(raw)[:20]!r}")
        wanted.add(base)
    return sorted(wanted)


class AccountBlocklist:
    """Símbolos bloqueados da conta ("ADAUSDT"), lidos do platform.db (cache de 30 s). Falha de leitura
    mantém a última lista conhecida (a do bot_state no restart, via seed) e avisa 1 vez até voltar a ler."""

    def __init__(self, store_factory: Callable[[], Any], account_id: int, ttl: float = 30.0):
        self._factory, self._store, self.account_id, self.ttl = store_factory, None, account_id, ttl
        self.symbols: FrozenSet[str] = frozenset()
        self.all = False   # marca "bloquear todas, inclusive as novas"
        self._read_at = -math.inf
        self._warned = False

    def seed(self, symbols: Iterable[Any], all_coins: bool = False) -> None:
        """Lista gravada no bot_state: vale até a 1ª leitura do banco (restart com o banco ilegível não libera moeda)."""
        self.symbols = frozenset(str(s) for s in symbols or ())
        self.all = bool(all_coins)

    def get(self) -> FrozenSet[str]:
        now = time.monotonic()
        if now - self._read_at < self.ttl:
            return self.symbols
        self._read_at = now
        try:
            if self._store is None:
                self._store = self._factory()
            symbols = frozenset(c + "USDT" for c in normalize(self._store.account_blocked(self.account_id)))
            every = bool(self._store.account_blocked_all(self.account_id))
            if symbols != self.symbols or every != self.all:
                logger.info(f"🚫 Conta {self.account_id}: moedas bloqueadas pelo dono agora: " + (
                            "todas, inclusive as que entrarem depois" if every else ', '.join(sorted(symbols)) or 'nenhuma'))
            self.symbols, self.all, self._warned = symbols, every, False
        except Exception as exc:
            if not self._warned:
                logger.warning(f"⚠️ Moedas bloqueadas da conta {self.account_id} ilegíveis ({exc}); "
                               f"mantendo {sorted(self.symbols) or 'nenhuma'}")
                self._warned = True
        return self.symbols
