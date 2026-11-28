"""
Preço por modelo (USD por 1M tokens) para calcular o custo de cada chamada ao assistente/relatório.

Mesmo padrão do `lib/llm-pricing.ts` do CRM: tabela conferida à mão, com data; modelo sem preço → custo None
("parcial", nunca zero) e quem cobra decide o que fazer (ai_billing cobra o mínimo e avisa no log).
Fonte: tabela de modelos da skill claude-api (cache de 2026-11-03), conferida em 2026-11-28. 1 USDT = 1 USD.
"""
from __future__ import annotations

from typing import Dict, Optional

PRICES_DATE = "2026-11-28"
PRICES: Dict[str, Dict[str, float]] = {
    # cache_read do Haiku 5.5 não vem listado na skill; 10% da entrada é a razão padrão da API (Sonnet: 0,10 de 2,00)
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01},
}


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> Optional[float]:
    """Custo em USD da chamada, ou None se o modelo não tem preço na tabela."""
    p = PRICES.get(model or "")
    if p is None:
        return None
    return (int(input_tokens) * p["input"] + int(output_tokens) * p["output"] + int(cache_read_tokens) * p["cache_read"]) / 1_000_000
