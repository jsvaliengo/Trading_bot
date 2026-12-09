"""
Cobrança e limites do assistente de IA (docs/PLATAFORMA.md §6, PR D).

Regra por mensagem do usuário: admin → ilimitado e nunca cobra; conta com credit_pct ≤ 0 (conta 1) → nunca cobra,
mas vale a cota de FREE_PER_DAY/dia; demais usuários → FREE_PER_DAY mensagens grátis por dia UTC e, a partir daí,
débito no ledger de créditos da conta (mesmo saldo que o robô consome, um número só). Sem saldo → 402, só o chat
para: o consumo `ia:` fica fora da trava new_cycles (credit_balance(trading_only=True)), IA nunca trava ciclo.

Débito = max(custo × IA_MARKUP, IA_MIN_CHARGE) USDT (1 USDT = 1 USD), ref `ia:<conversa>:<mensagem>` → idempotente
pelo índice único do ledger. Modelo sem preço → cobra o mínimo e avisa no log (nunca zero).

Rate limit: RATE_LIMIT POSTs por usuário por RATE_WINDOW_S (janela deslizante em memória, por processo). Login é
obrigatório na rota, então não há limite por IP.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional

logger = logging.getLogger(__name__)

FREE_PER_DAY = 20
IA_MARKUP = 2.0          # cobre API + margem; mude aqui e no doc
IA_MIN_CHARGE = 0.01     # USDT por mensagem cobrada
RATE_LIMIT = 10
RATE_WINDOW_S = 60.0

_hits: Dict[int, Deque[float]] = {}
_hits_lock = threading.Lock()
_clock = time.monotonic


def retry_after(user_id: int) -> int:
    """Registra o POST e devolve 0 se passou ou os segundos até a janela liberar (429)."""
    now = _clock()
    with _hits_lock:
        q = _hits.setdefault(user_id, deque())
        while q and now - q[0] >= RATE_WINDOW_S:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            return max(1, int(RATE_WINDOW_S - (now - q[0])) + 1)
        q.append(now)
        return 0


def decide(platform, user: Dict[str, Any], account_id: int) -> Dict[str, Any]:
    """Antes da chamada: {mode: free|paid|exempt, free_remaining, balance, error, status}.
    `error` preenchido = bloquear com `status` (429 cota da conta isenta, 402 sem saldo)."""
    out: Dict[str, Any] = {"mode": "exempt", "free_remaining": None, "balance": None, "error": None, "status": 200}
    if user.get("role") == "admin":
        return out
    used = platform.user_messages_today(user["id"])
    out["free_remaining"] = max(0, FREE_PER_DAY - used)
    pct = float((platform.account(account_id) or {}).get("credit_pct") or 0.0)
    if used < FREE_PER_DAY:
        out["mode"] = "free"
        return out
    if pct <= 0:
        out.update(error=f"limite de {FREE_PER_DAY} mensagens por dia atingido; volte amanhã", status=429)
        return out
    out["balance"] = round(platform.credit_balance(account_id), 4)
    if out["balance"] <= 0:
        out.update(error="sem crédito para o assistente; recarregue créditos", status=402)
        return out
    out["mode"] = "paid"
    return out


def charge(platform, account_id: int, conversation_id: int, message_id: int, model: str, usage: Dict[str, int],
           cost: Optional[float]) -> float:
    """Depois da resposta (modo paid): lança o consumo no ledger e devolve o valor em USDT (0 se o ref já existia)."""
    if cost is None:
        logger.warning(f"🤖 Conta {account_id}: modelo {model!r} sem preço em ai/pricing.py; cobrando o mínimo {IA_MIN_CHARGE}")
    amount = round(max((cost or 0.0) * IA_MARKUP, IA_MIN_CHARGE), 4)
    tokens = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
    if platform.add_credit(account_id, "consume", amount, f"ia:{conversation_id}:{message_id}", f"assistente IA ({tokens} tokens, {model})"):
        logger.info(f"🪙 Conta {account_id}: assistente IA conversa {conversation_id} msg {message_id} → consumo {amount:.4f} USDT")
        return amount
    return 0.0
