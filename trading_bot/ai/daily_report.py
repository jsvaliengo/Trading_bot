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

import glob
import json
import logging
import os
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from ..core.config import config
from ..core.trade_store import trading_day_start
from ..infra.bitget_client import KEY_PERMISSION_MSG, PERMISSION_ERROR_CODE
from ..observability.log_redaction import redact
from ..web.data import RESTART_LINE
from ..web.pnl_report import account_day_pnl
from . import pricing
from .assistant import PLAIN_LANGUAGE_RULES, AccountTools, FakeProvider  # noqa: F401  (FakeProvider reexportado para os testes)

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
MAX_TOKENS = 1500   # Haiku 5.5 pensa por padrão e o thinking conta aqui; 400 cortava antes dos 3 blocos (visto em prod 28/11)
TIMEOUT_S = 30.0
PREGEN_AFTER_S = 600          # daemon só gera depois de 00:10 do dia de trading (reconciler acerta fees/pnl)
DAEMON_EVERY_S = 300.0
BLOCKS = ("ONTEM", "ATENÇÃO", "HOJE")
RESTARTS_CRITICAL = 5         # quedas no mesmo dia: 1–4 = aviso (amarelo); a partir de 5 = crítico (vermelho)

SYSTEM_PROMPT = """Você escreve o resumo de ontem de uma conta de trading automatizado para o dono da conta, em português do Brasil.
Quem lê é um cliente leigo, não um trader: explique como para um amigo que não entende do assunto.
Use SOMENTE os fatos do JSON; se um fato faltar, não invente e não estime (sem dado é sem dado, não zero).

Escreva três blocos, cada um começando numa linha só com o título, exatamente assim: ONTEM, ATENÇÃO, HOJE. Sem saudação, sem markdown, sem negrito.
Cada bloco tem no máximo 4 frases curtas. Números no padrão brasileiro, com vírgula decimal e 2 casas (13,80 e 1.234,56, nunca 13.80); "USDT" uma vez por linha.
- ONTEM: o que o robô fez (quantas rodadas fechou, quantas deram lucro, o resultado líquido já descontadas as taxas) e o que ficou em aberto, em palavras.
- ATENÇÃO: só alertas reais — posição em aberto com prejuízo há um tempo, créditos baixos ou esgotados. Reinícios do robô, chave da corretora sem permissão (key_permission) e dia negativo NÃO entram no texto: o painel já os mostra como selos de alerta acima do resumo. Sem nada disso, escreva só: Nada de especial.
- HOJE: só o que o cliente pode fazer no painel: olhar as posições em aberto, conferir o saldo de créditos, pausar ou retomar o robô se quiser. Se key_permission for "open", escreva só: Siga o aviso acima sobre a chave da Bitget; sem isso o robô não opera. Sem nada a fazer, escreva só: Nada a fazer hoje; o robô segue sozinho.

Proibido em qualquer bloco: sugerir ou pedir decisão sobre stop, alavancagem, moedas/pares, tamanho de ordem, número de níveis ou qualquer parâmetro do robô — isso é do operador, nunca do cliente.
Proibido escrever "PnL", "P&L", "perna(s)", "nível N", "LONG"/"SHORT" ou quantidade de contratos/moedas (não escreva "544 de quantidade"); a posição é "aposta na alta/na baixa em ADA" e o nível é "o robô já fez N entradas".
Sem conselho de investimento, sem previsão de preço, sem promessa de resultado.

""" + PLAIN_LANGUAGE_RULES + """

Exemplo no estilo certo:
ONTEM
O robô fechou 11 rodadas, todas com lucro, somando 13,80 USDT já descontadas as taxas da corretora (1,74 USDT).
Ficaram 4 posições em aberto: em ADA e BNB o robô já fez 4 entradas e espera o preço voltar para fechar com lucro; juntas estão com -2,10 USDT ainda não fechados.
ATENÇÃO
As posições em aberto estão com pequeno prejuízo, normal nessa fase; nenhum alerta de créditos.
HOJE
Nada a fazer hoje; o robô segue sozinho. Se quiser, veja as posições em aberto no painel."""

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

    # shortcut: o extrato é por dia UTC enquanto day_bounds segue DAILY_PNL_TZ_OFFSET_HOURS (0 em prod); revisar se mudar o fuso
    acc = account_day_pnl(getattr(bot, "exchange", None), day)
    if acc is not None:
        facts["account_day"] = acc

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
        facts.update(_restart_facts(runtime_dir, day))
    return facts


def _restart_facts(runtime_dir: str, day: str) -> Dict[str, Any]:
    """`restarts` = inícios do dia que vieram depois de uma queda. Só saem da conta os explicados pelo log do próprio bot:
    parada pedida (deploy, desligar no painel) e chave sem permissão de Futuros. Sem explicação no log = queda.
    Na troca de motor o robô novo sobe em standby ANTES de o antigo parar, e o log do bot só o registra quando ele assume
    a conta: a execução dele começa aí. Início que nunca operou (standby morto, instância duplicada) não é reinício.
    `key_permission` só existe se houve recusa da chave no dia: "resolved" se a Bitget a aceitou depois, senão "open"."""
    # shortcut: os logs usam a hora local da VM, não o fuso do P&L; só contagem, aceitável para o aviso
    with open(os.path.join(runtime_dir, "restart.log"), encoding="utf-8", errors="replace") as fh:
        starts = sorted(m.group(1) for m in map(RESTART_LINE.match, fh) if m)
    # shortcut: troca que cruza a meia-noite com queda do antigo fica sem contar se for o único início; rever se houver deploy nessa hora
    if not any(s.startswith(day) for s in starts):
        return {"restarts": 0}
    stops: List[str] = []         # horários lidos do log do bot
    booted: List[str] = []
    takeovers: List[str] = []
    duplicates: List[str] = []
    denied: List[str] = []
    refused = accepted = ""       # última recusa / último aceite da chave no dia
    for path in glob.glob(os.path.join(runtime_dir, "trading_bot.*.log*")):   # inclui os rotacionados (.log.1…)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "👋 Bot finalizado!" in line:
                        stops.append(line[:19])
                    elif "🤖 INICIANDO BOT DE TRADING" in line:
                        booted.append(line[:19])
                    elif "🔁 Standby assumiu a conta" in line:
                        takeovers.append(line[:19])
                    elif "❌ Outra instância do bot já está em execução!" in line:
                        duplicates.append(line[:19])
                    elif "Erro ao ativar Hedge Mode" in line and f"code={PERMISSION_ERROR_CODE}" in line:
                        denied.append(line[:19])
                        if line.startswith(day):
                            refused = max(refused, line[:23])
                    elif "✅ Hedge Mode ativo" in line and line.startswith(day):
                        accepted = max(accepted, line[:23])
        except OSError as exc:
            logger.warning(f"📝 Relatório: log do bot ilegível, reinícios contam como queda: {redact(str(exc))[:200]}")
            booted.extend(starts)   # log incompleto não prova que um início nunca operou

    def running_at(ts: str) -> int:
        return bisect_right(starts, ts) - 1

    for ts in sorted(takeovers):
        if (i := running_at(ts)) >= 0:
            starts[i] = ts
    operated = {running_at(ts) for ts in booted + takeovers}
    aborted = {running_at(ts) for ts in duplicates}
    kept = [i for i in range(len(starts)) if i not in aborted]
    operated = {n for n, i in enumerate(kept) if i in operated}
    starts = [starts[i] for i in kept]
    explained = {running_at(ts) for ts in denied}   # índices das execuções cujo fim não foi queda
    for ts in stops:
        i = bisect_left(starts, ts) - 1   # bisect_left: no mesmo segundo do início, é o fim da execução anterior
        explained.add(i)
        while i > 0 and i not in operated:   # quem finalizou já operava antes: os inícios depois dele eram standby que não assumiu
            i -= 1
            explained.add(i)
    facts: Dict[str, Any] = {"restarts": sum(1 for i, s in enumerate(starts)
                                             if s.startswith(day) and i > 0 and i - 1 not in explained)}   # i == 0: primeira vez que o robô subiu
    if refused:
        facts["key_permission"] = "resolved" if accepted > refused else "open"
    return facts


# ---- texto ----

def _br(value: Any) -> str:
    """Número no padrão brasileiro com 2 casas (1234.5 → "1.234,50"): o painel inteiro usa vírgula decimal."""
    return f"{_f(value):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def alerts(facts: Dict[str, Any]) -> List[Dict[str, str]]:
    """Alertas reais do dia, calculados por CÓDIGO a partir dos fatos (nunca pelo modelo): viram selos visíveis no
    topo do card, em vez de uma frase perdida no parágrafo ("o robô foi reiniciado 25 vezes"). Só fatos do próprio
    dia: créditos e pausa são estado de agora e já têm indicador ao vivo no painel (um selo gravado ficaria velho).
    Cada item: {key, level: "warn" | "bad", title, detail}."""
    out: List[Dict[str, str]] = []
    if facts.get("key_permission") == "open":
        out.append({"key": "key_permission", "level": "bad", "title": "O robô não conseguiu começar a operar", "detail": KEY_PERMISSION_MSG})
    elif facts.get("key_permission") == "resolved":
        out.append({"key": "key_permission", "level": "warn", "title": "Chave da Bitget sem permissão de Futuros: já resolvido",
                    "detail": "O robô não conseguia começar porque a chave não tinha permissão para operar Futuros. "
                              "Ainda no mesmo dia a chave passou a funcionar. Você não precisa fazer nada."})
    try:
        n = int(facts.get("restarts") or 0)
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        critical = n >= RESTARTS_CRITICAL
        out.append({"key": "restarts", "level": "bad" if critical else "warn",
                    "title": f"Robô reiniciado {n} {'vez' if n == 1 else 'vezes'}",
                    "detail": ("O robô caiu e voltou sozinho várias vezes no dia; em cada reinício ele fica alguns instantes sem operar. Avise o operador."
                               if critical else
                               "Em cada reinício o robô fica alguns instantes sem operar. Se repetir nos próximos dias, avise o operador.")})
    acc, t = facts.get("account_day"), facts.get("closed_trades")
    net = _f(acc.get("net")) if acc else (_f(t.get("pnl_net")) if t and t.get("count") else 0.0)
    if net < 0:
        out.append({"key": "negative_day", "level": "warn", "title": f"Dia fechou no prejuízo: {_br(net)} USDT",
                    "detail": ("Resultado do dia pelo extrato da corretora, já com taxas e financiamento." if acc
                               else "Resultado líquido das rodadas fechadas no dia, já descontadas as taxas.")})
    return out


def fallback_text(facts: Dict[str, Any]) -> str:
    """Resumo fixo gerado por código a partir dos mesmos fatos (sem IA), no mesmo vocabulário leigo do prompt."""
    lado = {"LONG": "aposta na alta", "SHORT": "aposta na baixa"}
    t = facts.get("closed_trades")
    ontem = ["Sem dado de rodadas fechadas."] if t is None else (
        ["Nenhuma rodada fechada."] if not t["count"] else
        [f"O robô fechou {t['count']} {'rodada' if t['count'] == 1 else 'rodadas'}: {t['wins']} com lucro e {t['losses']} com prejuízo, resultado líquido {_br(t['pnl_net'])} USDT, "
         f"já descontadas as taxas da corretora ({_br(t['fees'])} USDT).",
         f"Melhor rodada: {lado.get(t['best']['side'], '')} em {t['best']['symbol']} {_br(t['best']['pnl_net'])} USDT; "
         f"pior: {lado.get(t['worst']['side'], '')} em {t['worst']['symbol']} {_br(t['worst']['pnl_net'])} USDT."])
    acc = facts.get("account_day")
    if acc is not None:
        ontem.append(f"Pelo extrato da corretora, o dia fechou em {_br(acc['net'])} USDT (resultado das rodadas, taxas e financiamento).")
    atencao = []
    deep = [leg for leg in facts.get("open_legs") or [] if (leg.get("level") or 0) >= 3]
    if len(deep) > 3:   # uma frase só: uma por posição enchia o card
        itens = ", ".join(f"{leg['symbol']} ({lado.get(leg['side'], leg['side'])}, {leg['level']} entradas)" for leg in deep)
        atencao.append(f"Em {len(deep)} posições o robô já fez 3 ou mais entradas e está esperando o preço voltar para fechar com lucro: {itens}.")
    else:
        for leg in deep:
            atencao.append(f"Em {leg['symbol']} ({lado.get(leg['side'], leg['side'])}) o robô já fez {leg['level']} entradas e está esperando o preço voltar para fechar com lucro.")
    cred = facts.get("credits")
    if cred and cred.get("exhausted"):
        atencao.append("Créditos esgotados: o robô não começa rodada nova.")
    elif cred and cred.get("low"):
        atencao.append(f"Créditos baixos: {_br(cred.get('balance'))} USDT.")
    # reinícios, chave sem permissão e dia negativo não entram na prosa: são selos de alerta no topo do card (alerts())
    hoje = ["O robô está pausado: o botão Retomar (no painel novo, Funcionando) religa as entradas." if facts.get("paused") else
            "Nada a fazer hoje; o robô segue sozinho. Se quiser, veja as posições em aberto no painel."]
    if facts.get("key_permission") == "open":
        hoje = ["Siga o aviso acima sobre a chave da Bitget; sem isso o robô não opera."]
    if cred and (cred.get("low") or cred.get("exhausted")):
        hoje.append("Confira o saldo de créditos no painel e recarregue pelo botão Comprar créditos (PIX).")
    return "\n".join(["ONTEM", *ontem, "ATENÇÃO", *(atencao or ["Nada de especial."]), "HOJE", *hoje])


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
            try:   # selos pelos fatos gravados junto com o texto (relatório antigo sem fatos: sem selo)
                stored = alerts(json.loads(row.get("facts_json") or "{}"))
            except (TypeError, ValueError, AttributeError):
                stored = []
            return {"day": day, "content": row["content"], "generated_at": row["created_at"], "model": row["model"], "fallback": False,
                    "alerts": stored}
    facts = collect(bot, platform, account_id, day)
    out = render(provider, facts)
    now = datetime.now(timezone.utc).isoformat()
    if not out["fallback"]:
        platform.save_report(account_id, day, out["model"], out["content"], json.dumps(facts, ensure_ascii=False, default=str),
                             out["input_tokens"], out["output_tokens"], replace=force,
                             cost_usd=pricing.cost_usd(out["model"], out["input_tokens"], out["output_tokens"]))
        logger.info(f"📝 Relatório conta {account_id} dia {day}: tokens in={out['input_tokens']} out={out['output_tokens']}")
    return {"day": day, "content": out["content"], "generated_at": now, "model": out["model"], "fallback": out["fallback"],
            "alerts": alerts(facts)}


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
