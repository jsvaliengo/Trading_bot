"""
Créditos pré-pagos ("gás") por conta com worker (docs/PLATAFORMA.md §4, PR 6).

Consumo = `accounts.credit_pct`% do lucro LÍQUIDO de cada ciclo positivo do martingale. Um ciclo é uma
linha de `trades` (a base abre a linha em `record_trade_opened`; o TP fecha a mesma linha), então a
chave do ciclo é `"{id}@{opened_at}"` (o opened_at protege contra ids reiniciados por um reset do
trades.db). O ledger é DERIVADO das linhas fechadas do `trades.*.db` da conta (fonte
da verdade), idempotente por (account_id, ref=id), e só olha ciclos fechados há mais de GRACE_S: o
pnl_reconciler do worker ainda reescreve pnl_net/fees nos primeiros minutos.

Trava: saldo ≤ 0 → `new_cycles=false` no control.json da conta (o martingale não abre ciclo novo;
os abertos terminam); saldo > 0 → `true`. Só escreve quando o valor desejado difere do arquivo.
Conta 1, conta com credit_pct 0 e conta demo (dinheiro fictício → lucro fictício) nunca consomem nem são
travadas. Exceção: `TRADING_BOT_CREDITS_CHARGE_DEMO=true` cobra a demo pelo credit_pct cadastrado, mas só ciclos fechados
depois de ligar (marco `credits_since` no control.json da conta, gravado na 1ª passada). Tudo fail-open: exceção vira warning.
"""
from __future__ import annotations

import glob
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..core import control_file
from ..core.config import config
from ..core.martingale import STRATEGY_TYPE as MARTINGALE

logger = logging.getLogger(__name__)

GRACE_S = 3600          # carência pro reconciler acertar pnl_net/fees antes de cobrar
SETTLE_EVERY_S = 60.0   # /api/live liquida no máximo 1× por minuto por conta
DAEMON_EVERY_S = 300.0  # thread do dashboard: todas as contas com worker, mesmo sem ninguém no painel
LOW_FLOOR_USD = 5.0     # aviso amarelo: saldo < max(5, 2 × último consumo)
NOTICE_USD = 2.0        # aviso fixo no topo do painel do cliente: saldo ≤ US$ 2
MIN_TOPUP_BRL = 50.0    # recarga mínima por PIX (TERMOS §4)
GAUGE_N = 30            # card Créditos: média de consumo sobre as últimas N rodadas cobradas
WARN_PCT, BAD_PCT = 15.0, 10.0   # semáforo do card: saldo ≤ 15% da última recarga amarelo, ≤ 10% vermelho

_clock = time.monotonic
_last_settle: Dict[int, float] = {}
_last_level: Dict[int, str] = {}      # alerta ao admin: só quando a conta ENTRA em bad (1ª observação só registra)
admin_cache: Dict[str, Any] = {"at": float("-inf"), "data": None}   # /api/admin/credits (10 s); recarga zera


def _positive_cycles(runtime_dir: str, now: datetime, since: str = "") -> List[Tuple[str, float]]:
    """[(ref, pnl_net)] dos ciclos martingale fechados há > GRACE_S (e depois de `since`, ISO UTC) com lucro líquido > 0,
    lidos só-leitura do trades.*.db mais novo da conta (sem abrir TradeStore: nada de migração/log no DB do worker)."""
    paths = glob.glob(os.path.join(runtime_dir, "trades.*.db"))
    if not paths:
        return []
    path = max(paths, key=os.path.getmtime)
    cutoff = (now - timedelta(seconds=GRACE_S)).astimezone(timezone.utc).isoformat()
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT id, opened_at, pnl_net FROM trades WHERE status = 'closed' AND strategy_type = ?"
                           " AND pnl_net > 0 AND exit_at IS NOT NULL AND exit_at <= ? AND exit_at > ? ORDER BY id", (MARTINGALE, cutoff, since)).fetchall()
    finally:
        con.close()
    return [(f"{r[0]}@{r[1]}", float(r[2])) for r in rows]


def _is_demo(acc: Optional[Dict[str, Any]]) -> bool:
    return (acc or {}).get("environment") == "demo"


def _charge_demo() -> bool:
    return bool(getattr(config, "CREDITS_CHARGE_DEMO", False))


def _pct(acc: Optional[Dict[str, Any]]) -> float:
    """credit_pct efetivo: conta demo vale 0 (lucro fictício não paga crédito), salvo com TRADING_BOT_CREDITS_CHARGE_DEMO."""
    return 0.0 if _is_demo(acc) and not _charge_demo() else float((acc or {}).get("credit_pct") or 0.0)


def _demo_since(acc: Dict[str, Any], runtime_dir: str, now: datetime) -> str:
    """Conta demo cobrada: ciclos fechados antes de ligar a flag não são cobrados. O marco é gravado 1× no control.json
    (`credits_since`, chave ignorada pelo worker) na 1ª passada com a flag ligada; prod devolve "" (sem corte)."""
    if not _is_demo(acc):
        return ""
    since = control_file._raw_control(runtime_dir).get("credits_since")
    if not isinstance(since, str) or not since:
        since = now.astimezone(timezone.utc).isoformat()
        control_file.write_control(runtime_dir, credits_since=since)
        logger.info(f"🪙 Conta {acc['id']} (demo): cobrança de crédito começa em {since}; ciclos anteriores não são cobrados")
    return since


def gauge(ledger: List[Dict[str, Any]], balance: float, pct: float, topup: Optional[float]) -> Dict[str, Any]:
    """Card Créditos: {avg_cycle_cost, cycles_left, last_topup_usd, pct_of_topup, level}. `ledger` = credit_ledger() (mais
    novo primeiro); `topup` = platform.last_topup(). Média = últimas GAUGE_N rodadas cobradas (ref `ia:` é o assistente, não
    rodada). Referência do semáforo = recarga mais recente; sem recarga, o maior saldo já visto no ledger. level: exempt
    (pct 0 / demo) | bad (saldo ≤ 0 ou ≤ BAD_PCT) | warn (≤ WARN_PCT, ou saldo ≤ NOTICE_USD) | ok."""
    costs = [e["amount"] for e in ledger if e["kind"] == "consume" and not str(e.get("ref") or "").startswith("ia:")][:GAUGE_N]
    avg = round(sum(costs) / len(costs), 4) if costs else None
    if topup is None:
        run = peak = 0.0
        for e in reversed(ledger):
            run += e["amount"] if e["kind"] == "topup" else -e["amount"]
            peak = max(peak, run)
        topup = peak or None
    frac = round(balance / topup * 100, 2) if topup else None
    if pct <= 0:
        level = "exempt"
    elif balance <= 0 or (frac is not None and frac <= BAD_PCT):
        level = "bad"
    elif balance <= NOTICE_USD or (frac is not None and frac <= WARN_PCT):
        level = "warn"
    else:
        level = "ok"
    return {"avg_cycle_cost": avg, "cycles_left": None if avg is None else int(max(balance, 0.0) // avg),
            "last_topup_usd": topup, "pct_of_topup": frac, "level": level}


def _charge_open(c: Dict[str, Any]) -> bool:
    """PIX ainda "a caminho" no painel: `paid_pending_fx` (pago, crédito sai com a cotação) sempre; `pending` só dentro
    da validade (o daemon marca `expired` em até DAEMON_EVERY_S; pagamento atrasado ainda é creditado pelo webhook)."""
    if c.get("status") != "pending":
        return True
    try:
        exp = datetime.fromisoformat(str(c.get("expires_at")))
    except ValueError:
        return True
    return (exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)) > datetime.now(timezone.utc)


def _notice(platform, account_id: int, pct: float, balance: float) -> Optional[str]:
    """Aviso fixo no painel: None | low (0 < saldo ≤ NOTICE_USD) | blocked (sem saldo, ciclo novo não abre) | empty (sem saldo
    só por causa do assistente de IA: o robô ainda abre, mesma conta da trava do settle_credits)."""
    if pct <= 0 or balance > NOTICE_USD:
        return None
    if balance > 0:
        return "low"
    return "empty" if platform.credit_balance(account_id, trading_only=True) > 0 else "blocked"


def summary(platform, account_id: int) -> Dict[str, Any]:
    """{balance, credit_pct, demo, exhausted, low, notice, ledger (últimos 50), pending_charges (PIX em aberto)} da conta + gauge()."""
    acc = platform.account(account_id) or {}
    pct = _pct(acc)
    balance = round(platform.credit_balance(account_id), 4)
    ledger = platform.credit_ledger(account_id)
    last = next((e["amount"] for e in ledger if e["kind"] == "consume"), 0.0)
    exhausted = pct > 0 and balance <= 0
    pending = [{"id": c["id"], "ts": c.get("created_at"), "amount_brl": c.get("amount_brl"), "status": c.get("status"),
                "expires_at": c.get("expires_at")}
               for c in platform.pix_charges_open() if c.get("account_id") == account_id and _charge_open(c)]
    return {"balance": balance, "credit_pct": pct, "demo": _is_demo(acc), "exhausted": exhausted,
            "low": pct > 0 and not exhausted and balance < max(LOW_FLOOR_USD, 2 * last),
            "notice": _notice(platform, account_id, pct, balance), "ledger": ledger,
            "pending_charges": pending, **gauge(ledger, balance, pct, platform.last_topup(account_id))}


def _alert_admin_if_bad(platform, account_id: int, out: Dict[str, Any]) -> None:
    """Web Push aos admins quando o nível da conta vira `bad` (≤ BAD_PCT ou zerado). Fail-open."""
    prev, level = _last_level.get(account_id), out["level"]
    _last_level[account_id] = level
    if level != "bad" or prev in (None, "bad"):
        return
    try:
        from . import webpush
        label = (platform.account(account_id) or {}).get("label") or f"#{account_id}"
        how = "sem crédito" if out["exhausted"] else f"em {out['pct_of_topup']:g}% da recarga"
        webpush.notify_admins(platform, lambda rate: f"Créditos: conta {label} {how} (saldo "
                              + (webpush.brl(out["balance"], rate) if rate else f"${out['balance']:.2f}") + ")", f"credits-bad-{account_id}", "/#credits")
    except Exception as exc:
        logger.warning(f"⚠️ Alerta de crédito da conta {account_id} falhou: {exc}")


def admin_overview(platform, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Página Créditos (admin): {totals, accounts}. Uma linha por conta de cliente (isenta credit_pct 0 fica fora; demo entra sem
    consumo). Hoje/7d/30d vêm de credit_daily (SQL por dia); saldo/nível/média/rodadas restantes de summary(); dias restantes =
    saldo ÷ média diária consumida nos últimos 7 dias (None sem consumo)."""
    now = now or datetime.now(timezone.utc)
    today = now.date().isoformat()
    d7, d30 = (now - timedelta(days=6)).date().isoformat(), (now - timedelta(days=29)).date().isoformat()
    daily: Dict[int, List[Dict[str, Any]]] = {}
    for r in platform.credit_daily(d30):
        daily.setdefault(int(r["account_id"]), []).append(r)
    tot = {"balance": 0.0, "consumed_today": 0.0, "consumed_7d": 0.0, "consumed_30d": 0.0, "topups_30d": 0.0,
           "warn": 0, "bad": 0, "exhausted": 0, "accounts": 0}
    rows = []
    for acc in platform.all_accounts():
        if float(acc.get("credit_pct") or 0.0) <= 0:   # isenta (conta 1 inclusa); demo entra pelo credit_pct cadastrado
            continue
        s = summary(platform, acc["id"])
        days = daily.get(acc["id"], [])
        agg = lambda key, since: round(sum(float(r[key]) for r in days if r["day"] >= since), 4)   # noqa: E731
        c7 = agg("consumed", d7)
        last_top, last_use = platform.credit_last(acc["id"], "topup"), platform.credit_last(acc["id"], "consume")
        row = {"id": acc["id"], "label": acc["label"], "owner": acc["owner"], "active": acc["active"], "demo": s["demo"],
               "credit_pct": s["credit_pct"], "balance": s["balance"], "level": s["level"], "pct_of_topup": s["pct_of_topup"],
               "last_topup": last_top, "last_consume_ts": (last_use or {}).get("ts"),
               "consumed_today": agg("consumed", today), "consumed_7d": c7, "consumed_30d": agg("consumed", d30),
               "topups_30d": agg("topups", d30), "rounds_30d": int(agg("rounds", d30)),
               "avg_cycle_cost": s["avg_cycle_cost"], "cycles_left": s["cycles_left"],
               "days_left": round(max(s["balance"], 0.0) / (c7 / 7), 1) if c7 > 0 else None,
               "pending_charges": s["pending_charges"]}
        rows.append(row)
        tot["accounts"] += 1
        for k in ("balance", "consumed_today", "consumed_7d", "consumed_30d", "topups_30d"):
            tot[k] = round(tot[k] + row[k], 4)
        if s["level"] in ("warn", "bad"):
            tot[s["level"]] += 1
        if s["exhausted"]:
            tot["exhausted"] += 1
    return {"totals": tot, "accounts": rows, "updated_at": now.isoformat()}


def admin_overview_cached(platform, ttl_s: float = 10.0) -> Dict[str, Any]:
    if _clock() - admin_cache["at"] > ttl_s:
        admin_cache.update(at=_clock(), data=admin_overview(platform))
    return admin_cache["data"]


def settle_credits(platform, account_id: int, runtime_dir: Optional[str], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Consome os ciclos positivos novos e aplica a trava new_cycles; devolve summary(). Conta 1 ou sem
    runtime_dir: só devolve o resumo. pct 0 / demo: sem consumo e new_cycles sempre true (reabre trava antiga)."""
    now = now or datetime.now(timezone.utc)
    acc = platform.account(account_id)
    if acc is None or account_id == 1 or not runtime_dir:
        return summary(platform, account_id)
    pct = _pct(acc)
    for ref, net in _positive_cycles(runtime_dir, now, _demo_since(acc, runtime_dir, now)) if pct > 0 else []:
        if platform.add_credit(account_id, "consume", round(net * pct / 100.0, 4), ref, f"ciclo {ref}: líquido {net:.4f}"):
            logger.info(f"🪙 Conta {account_id}: ciclo {ref} líquido {net:.4f} → consumo {net * pct / 100.0:.4f} ({pct:g}%)")
    out = summary(platform, account_id)
    _alert_admin_if_bad(platform, account_id, out)
    want = pct <= 0 or platform.credit_balance(account_id, trading_only=True) > 0   # consumo do assistente (ref ia:) nunca trava ciclo
    if control_file.read_control(runtime_dir)["new_cycles"] is not want:
        control_file.write_control(runtime_dir, new_cycles=want)
        logger.warning(f"🪫 Conta {account_id}: saldo {out['balance']:.2f} USDT → new_cycles={want}")
    return out


def settle_throttled(platform, account_id: int, runtime_dir: Optional[str]) -> Optional[Dict[str, Any]]:
    """settle_credits no máximo 1× por SETTLE_EVERY_S por conta (chamado pelo poll do painel); nunca levanta."""
    try:
        if _clock() - _last_settle.get(account_id, float("-inf")) >= SETTLE_EVERY_S:
            _last_settle[account_id] = _clock()
            return settle_credits(platform, account_id, runtime_dir)
        return summary(platform, account_id)
    except Exception as exc:
        logger.warning(f"⚠️ Créditos da conta {account_id} indisponíveis: {exc}")
        return None


def settle_all(platform, asaas_client=None) -> None:
    """Todas as contas com worker (runtime/accounts/N com worker.enabled ou bot_state), menos a 1; depois reconcilia
    as cobranças PIX do Asaas em aberto (webhook perdido, cotação que faltou, cobrança vencida)."""
    from .accounts import worker_runtime_dir
    from .asaas import reconcile_pending_charges
    reconcile_pending_charges(platform, asaas_client)
    base = os.path.join(str(getattr(config, "RUNTIME_DIR", "runtime")), "accounts")
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        if not name.isdigit() or int(name) == 1:
            continue
        d = worker_runtime_dir(int(name))
        if d is not None:
            try:
                settle_credits(platform, int(name), d)
            except Exception as exc:
                logger.warning(f"⚠️ Créditos da conta {name}: liquidação falhou: {exc}")


def start_daemon(platform, every_s: float = DAEMON_EVERY_S, asaas_client=None) -> threading.Thread:
    """Thread daemon do processo do dashboard: a trava vale mesmo com o painel fechado."""
    def run():
        while True:
            time.sleep(every_s)
            settle_all(platform, asaas_client)
    t = threading.Thread(target=run, name="credits-settle", daemon=True)
    t.start()
    return t
