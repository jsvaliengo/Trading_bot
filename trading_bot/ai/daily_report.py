"""
Relatório narrativo diário por conta (docs/PLATAFORMA.md §6, PR B): "Resumo de ontem".

Padrão da LeituraHead do CRM: o CÓDIGO coleta todos os fatos (trades fechados ontem, pernas abertas,
créditos, reinícios) num dict compacto; o modelo (Haiku 5.5) só escreve a prosa em três blocos ONTEM /
ATENÇÃO / HOJE a partir desse JSON, sem ferramentas e sem decidir nada. Sem modelo (chave ausente, erro,
timeout) o mesmo dict vira um texto fixo gerado por código: o card nunca mostra erro. 1 chamada por
conta por dia (relatório gravado em platform.db `assistant_reports`); o fallback NÃO é gravado, para
a próxima tentativa usar o modelo. "Ontem" = dia de trading anterior (fuso de DAILY_PNL_TZ_OFFSET_HOURS,
0 = UTC, o mesmo limite do P&L do painel).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from ..core.config import config
from ..core.trade_store import trading_day_start
from ..observability.log_redaction import redact
from . import pricing
from .assistant import AccountTools, FakeProvider  # noqa: F401  (FakeProvider reexportado para os testes)

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
MAX_TOKENS = 1500   # Haiku 5.5 pensa por padrão e o thinking conta aqui; 400 cortava antes dos 3 blocos (visto em prod 28/11)
TIMEOUT_S = 30.0
PREGEN_AFTER_S = 600          # daemon só gera depois de 00:10 do dia de trading (reconciler acerta fees/pnl)
DAEMON_EVERY_S = 300.0
BLOCKS = ("ONTEM", "ATENÇÃO", "HOJE")

SYSTEM_PROMPT = """Você escreve o resumo de ontem de uma conta de trading automatizado (martingale) para o dono da conta, em português do Brasil.
Use SOMENTE os fatos do JSON; se um fato faltar, não invente e não estime (sem dado é sem dado, não zero).
Escreva três blocos, cada um começando numa linha só com o título: ONTEM (o que o robô fez, com números), ATENÇÃO (o que merece olhar: nível alto, perda, crédito baixo, reinícios — ou "nada"), HOJE (o que o dono pode fazer no painel; "monitorar" não é ação). Até 6 frases por bloco, sem saudação, sem markdown.
Sem conselho de investimento, sem previsão de preço, sem promessa de resultado; números com 2 casas e USDT."""

_done_day: Optional[str] = None   # daemon: último dia já varrido (1 passagem por dia)


class AnthropicReportProvider:
    """1 chamada ao Messages API, sem ferramentas. Haiku 5.5: thinking adaptativo (default) e effort low — a prosa
    vem de fatos já prontos; max_tokens 1500 porque o thinking entra no teto (≤ 300 de texto no desenho)."""

    def __init__(self, api_key: str) -> None:
        import anthropic
        self._client = anthropic.Anthropic(api_key=api_key, timeout=TIMEOUT_S, max_retries=1)

    def create(self, *, system: str, messages: List[Dict[str, Any]]) -> Any:
        return self._client.messages.create(model=MODEL, max_tokens=MAX_TOKENS, system=system, messages=messages,
                                            output_config={"effort": "low"})


# ---- dia de trading ----

def _tz() -> timezone:
    return timezone(timedelta(hours=float(getattr(config, "DAILY_PNL_TZ_OFFSET_HOURS", 0.0) or 0.0)))


def yesterday(now: Optional[datetime] = None) -> str:
    return (trading_day_start(now) - timedelta(days=1)).strftime("%Y-%m-%d")


def day_bounds(day: str) -> tuple:
    """[00:00, 24:00) do dia de trading `day` (YYYY-MM-DD) no fuso do P&L; levanta ValueError se inválido."""
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=_tz())
    return start, start + timedelta(days=1)


# ---- coleta (código, não modelo) ----

def _f(v: Any) -> float:
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _trade(r: Dict[str, Any]) -> Dict[str, Any]:
    return {"symbol": r.get("symbol"), "side": r.get("side"), "pnl_net": round(_f(r.get("pnl_net")), 4)}


def collect(bot, platform, account_id: int, day: str) -> Dict[str, Any]:
    """Fatos do dia `day` da conta. Só o que dá para ler barato dos arquivos/DB da conta; o que não existe fica fora."""
    start, end = day_bounds(day)
    tools = AccountTools(bot, platform, account_id)
    facts: Dict[str, Any] = {"account_id": account_id, "day": day, "currency": "USDT"}

    store = getattr(bot, "trade_store", None)
    rows: List[Dict[str, Any]] = []
    if store is not None:
        for r in store.closed_trades(limit=100000):
            try:
                at = datetime.fromisoformat(str(r.get("exit_at")))
            except (TypeError, ValueError):
                continue
            at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
            if start <= at < end:
                rows.append(r)
        pnls = [_f(r.get("pnl_net")) for r in rows]
        facts["closed_trades"] = {
            "count": len(rows), "wins": sum(1 for p in pnls if p > 0), "losses": sum(1 for p in pnls if p <= 0),
            "pnl_net": round(sum(pnls), 4), "fees": round(sum(_f(r.get("fees")) for r in rows), 4),
            "best": _trade(max(rows, key=lambda r: _f(r.get("pnl_net")))) if rows else None,
            "worst": _trade(min(rows, key=lambda r: _f(r.get("pnl_net")))) if rows else None,
        }

    try:
        estado = tools.tool_estado()
        legs = estado.get("martingale_legs") or {}
        unreal = {f"{p.get('symbol')}_{p.get('side')}": p.get("unrealized_pnl_usd") for p in estado.get("positions") or []}
        facts["open_legs"] = [{"symbol": sym, "side": side, "level": leg.get("level"), "qty": leg.get("qty"),
                              "unrealized_pnl": unreal.get(f"{sym}_{side}")}
                             for sym, sides in legs.items() for side, leg in (sides or {}).items() if _f(leg.get("qty")) > 0]
        facts["equity_now"] = estado.get("equity")
        facts["paused"] = estado.get("paused")
    except Exception as exc:
        logger.warning(f"📝 Relatório conta {account_id}: estado indisponível: {redact(str(exc))[:200]}")

    if account_id != 1:
        try:
            cred = tools.tool_creditos()
            consumed = sum(_f(e.get("amount")) for e in platform.credit_ledger(account_id, 500)
                           if e.get("kind") == "consume" and start <= datetime.fromisoformat(e["ts"]) < end)
            facts["credits"] = {"balance": cred.get("balance"), "low": cred.get("low"), "exhausted": cred.get("exhausted"),
                                "consumed_on_day": round(consumed, 4)}
        except Exception as exc:
            logger.warning(f"📝 Relatório conta {account_id}: créditos indisponíveis: {redact(str(exc))[:200]}")

    runtime_dir = getattr(bot, "runtime_dir", None)
    if runtime_dir and os.path.exists(os.path.join(runtime_dir, "restart.log")):
        # shortcut: o restart.log usa a hora local da VM, não o fuso do P&L; só contagem, aceitável para o aviso
        with open(os.path.join(runtime_dir, "restart.log"), encoding="utf-8", errors="replace") as fh:
            facts["restarts"] = sum(1 for line in fh if line.startswith(f"[{day}") and "Iniciando bot" in line)
    return facts


# ---- texto ----

def fallback_text(facts: Dict[str, Any]) -> str:
    """Resumo fixo gerado por código a partir dos mesmos fatos (sem IA)."""
    t = facts.get("closed_trades")
    ontem = ["Sem dado de trades fechados."] if t is None else (
        ["Nenhum ciclo fechado."] if not t["count"] else
        [f"{t['count']} ciclo(s) fechado(s): {t['wins']} ganho(s) e {t['losses']} perda(s), resultado líquido {t['pnl_net']:.2f} USDT, taxas {t['fees']:.2f} USDT.",
         f"Melhor: {t['best']['symbol']} {t['best']['side']} {t['best']['pnl_net']:.2f} USDT; pior: {t['worst']['symbol']} {t['worst']['side']} {t['worst']['pnl_net']:.2f} USDT."])
    atencao = []
    for leg in facts.get("open_legs") or []:
        if (leg.get("level") or 0) >= 3:
            atencao.append(f"{leg['symbol']} {leg['side']} está no nível {leg['level']}.")
    cred = facts.get("credits")
    if cred and cred.get("exhausted"):
        atencao.append("Créditos esgotados: o robô não abre ciclo novo.")
    elif cred and cred.get("low"):
        atencao.append(f"Créditos baixos: {_f(cred.get('balance')):.2f} USDT.")
    if facts.get("restarts"):
        atencao.append(f"O worker reiniciou {facts['restarts']} vez(es).")
    if t and t["count"] and t["pnl_net"] < 0:
        atencao.append("O dia fechou negativo.")
    hoje = ["O robô está pausado: Retomar no painel religa as entradas." if facts.get("paused") else
            "Acompanhe as pernas abertas no card Posições abertas; Pausar interrompe entradas novas."]
    if cred and (cred.get("low") or cred.get("exhausted")):
        hoje.append("Peça recarga de créditos ao operador.")
    return "\n".join(["ONTEM", *ontem, "ATENÇÃO", *(atencao or ["Nada."]), "HOJE", *hoje])


def render(provider, facts: Dict[str, Any]) -> Dict[str, Any]:
    """{content, model, fallback, input_tokens, output_tokens}; provider None ou com erro → fallback por código."""
    if provider is not None:
        try:
            resp = provider.create(system=SYSTEM_PROMPT, messages=[{"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)}])
            text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
            if getattr(resp, "stop_reason", "") != "refusal" and all(b in text for b in BLOCKS):
                u = getattr(resp, "usage", None)
                return {"content": redact(text), "model": MODEL, "fallback": False,
                        "input_tokens": int(getattr(u, "input_tokens", 0) or 0), "output_tokens": int(getattr(u, "output_tokens", 0) or 0)}
            logger.warning(f"📝 Relatório conta {facts.get('account_id')}: resposta sem os três blocos ({getattr(resp, 'stop_reason', '?')}); fallback")
        except Exception as exc:
            logger.warning(f"📝 Relatório conta {facts.get('account_id')}: provedor falhou: {redact(str(exc))[:300]}; fallback")
    return {"content": fallback_text(facts), "model": "", "fallback": True, "input_tokens": 0, "output_tokens": 0}


def generate(bot, platform, account_id: int, day: str, provider, force: bool = False) -> Dict[str, Any]:
    """Relatório gravado do dia ou, sem ele (ou com force), coleta + modelo + grava. Fallback não grava."""
    if not force:
        row = platform.report(account_id, day)
        if row is not None:
            return {"day": day, "content": row["content"], "generated_at": row["created_at"], "model": row["model"], "fallback": False}
    facts = collect(bot, platform, account_id, day)
    out = render(provider, facts)
    now = datetime.now(timezone.utc).isoformat()
    if not out["fallback"]:
        platform.save_report(account_id, day, out["model"], out["content"], json.dumps(facts, ensure_ascii=False, default=str),
                             out["input_tokens"], out["output_tokens"], replace=force,
                             cost_usd=pricing.cost_usd(out["model"], out["input_tokens"], out["output_tokens"]))
        logger.info(f"📝 Relatório conta {account_id} dia {day}: tokens in={out['input_tokens']} out={out['output_tokens']}")
    return {"day": day, "content": out["content"], "generated_at": now, "model": out["model"], "fallback": out["fallback"]}


# ---- pré-geração (daemon do processo do dashboard) ----

def tick(app, provider_factory, now: Optional[datetime] = None) -> int:
    """Uma passagem por dia de trading, a partir de 00:10: gera o relatório de ontem de cada conta com bot (conta 1 +
    contas com worker) que ainda não o tem. Devolve quantos relatórios gerou. Fail-open por conta."""
    global _done_day
    from ..web.accounts import worker_runtime_dir
    now = now or datetime.now(timezone.utc)
    if (now - trading_day_start(now)).total_seconds() < PREGEN_AFTER_S:
        return 0
    day = yesterday(now)
    if _done_day == day:
        return 0
    _done_day = day
    platform = app.config["PLATFORM"]
    made = 0
    for acc in platform.all_accounts():
        if not acc.get("active") or (acc["id"] not in app.config["BOTS"] and worker_runtime_dir(acc["id"]) is None):
            continue
        if platform.report(acc["id"], day) is not None:
            continue
        try:
            bot = app.config["ACCOUNT_HANDLE"](acc)
            if bot is None:
                continue
            out = generate(bot, platform, acc["id"], day, provider_factory())
            made += 0 if out["fallback"] else 1
        except Exception as exc:
            logger.warning(f"📝 Relatório conta {acc['id']} dia {day}: pré-geração falhou: {redact(str(exc))[:300]}")
    return made


def start_daemon(app, provider_factory, every_s: float = DAEMON_EVERY_S):
    import threading
    import time

    def run():
        while True:
            time.sleep(every_s)
            try:
                tick(app, provider_factory)
            except Exception as exc:
                logger.warning(f"📝 Relatório diário: passagem falhou: {redact(str(exc))[:300]}")
    t = threading.Thread(target=run, name="daily-report", daemon=True)
    t.start()
    return t
