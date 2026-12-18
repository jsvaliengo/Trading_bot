"""
Página "Relatório Impostos": o resultado da conta REAL em reais, mês a mês, a partir do extrato e da PTAX guardados
por web/income_ledger.py. É uma prévia para conferência: não calcula imposto devido nem substitui contador.

Regras (todas aqui, para trocar num lugar só se o contador pedir):
- Só lançamentos `environment='prod'`. Conta demo que nunca teve leitura real mostra o extrato demo como TESTE (`test`
  no JSON, TESTE na tela, no nome e nas linhas das planilhas); real e demo nunca se somam (`source_env`).
- Dia e mês no horário de Brasília (TZ; UTC−3 fixo, sem horário de verão desde 2019).
- R$ = valor × PTAX (RATE, venda) do dia do lançamento; sem boletim no dia (fim de semana, feriado, hoje antes do
  fechamento) vale a do último dia útil anterior, até MAX_RATE_AGE dias. Sem cotação: fica fora do R$ e é contado.
- USDT e as outras de USD_ASSETS valem 1 dólar; lançamento em outra moeda fica fora e é contado.
- Ganhos, perdas, taxas e financiamento separados, e os dois resultados (`trading` = ganhos − perdas; `net` = com taxas
  e financiamento): não há posição oficial sobre descontar esses custos.
- TRANSFER (entre carteiras da corretora) e recargas de crédito da plataforma são só informação, fora do resultado.
- Tipo que não é operação (bônus, juros, copy trade) ou que o relatório não conhece fica fora do resultado, mas aparece em
  `other` com valor e quantidade: quem decide o que fazer com ele é o contador.
- `check` confere a soma de tudo que está guardado com o saldo que a corretora informa em cada lançamento; diferença acima
  de CHECK_TOLERANCE vira aviso na tela. Sem saldo informado (Binance, OKX) não há conferência (None).
- Mês sem o período inteiro lido (`income_coverage`) sai como parcial; o ano soma os meses já arredondados, então a
  tabela sempre fecha com o total.
"""

from __future__ import annotations

import csv
import io
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..core.config import config

TZ = timezone(timedelta(hours=-3), "Brasília")
RATE = "sell"
MAX_RATE_AGE = 10   # dias; o maior intervalo sem boletim (Carnaval, fim de ano) fica bem abaixo disso
USD_ASSETS = ("USDT", "USDC", "USD", "BUSD", "FDUSD")
PARTS = ("gains", "losses", "fees", "funding_paid", "funding_received")
STATUS_LABEL = {"complete": "Completo", "open": "Em andamento", "partial": "Parcial", "none": "Sem dados"}
TYPE_LABEL = {"REALIZED_PNL": "Resultado da operação", "COMMISSION": "Taxa da corretora", "FUNDING_FEE": "Financiamento",
              "TRANSFER": "Transferência entre carteiras",
              # fora do resultado (tipos da Bitget); o que não está aqui aparece com o código da corretora e gera aviso
              "bonus_issue": "Bônus recebido", "bonus_recycle": "Bônus recolhido", "bonus_expired": "Bônus vencido",
              "cash_gift_issue": "Cupom recebido", "cash_gift_recycle": "Cupom recolhido", "settle_interest": "Juros",
              "tracking_follow_pay": "Copy trade: valor pago", "tracking_follow_back": "Copy trade: valor devolvido",
              "tracking_trader_income": "Copy trade: ganho como trader", "user_exchange_buy": "Troca de moeda (compra)",
              "user_exchange_sell": "Troca de moeda (venda)", "risk_captital_user_transfer": "Transferência do fundo de risco"}
CHECK_TOLERANCE = 0.01   # dólar
CHECK_DELAY_MS = 86_400_000   # o último dia fica fora da conferência: a corretora publica lançamento com atraso


def _ms(d: date) -> int:
    """Meia-noite de Brasília do dia, em epoch ms."""
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp() * 1000)


def _next_month(d: date) -> date:
    return date(d.year + d.month // 12, d.month % 12 + 1, 1)


class _Rates:
    """PTAX por dia, com a regra do último dia útil anterior."""

    def __init__(self, platform, day_from: date, day_to: date):
        rows = platform.ptax_rows(str(day_from - timedelta(days=MAX_RATE_AGE)), str(day_to))
        self.days, self.values = [r["day"] for r in rows], [float(r[RATE]) for r in rows]

    def at(self, day: str) -> Tuple[Optional[str], Optional[float]]:
        """(dia do boletim, cotação) que vale para o dia; (None, None) sem boletim recente."""
        i = bisect_right(self.days, day) - 1
        if i < 0 or (date.fromisoformat(day) - date.fromisoformat(self.days[i])).days > MAX_RATE_AGE:
            return None, None
        return self.days[i], self.values[i]


def _part(kind: str, positive: bool) -> Optional[str]:
    if kind == "REALIZED_PNL":
        return "gains" if positive else "losses"
    if kind == "COMMISSION":
        return "fees"   # reembolso de taxa (positivo) abate das taxas
    if kind == "FUNDING_FEE":
        return "funding_received" if positive else "funding_paid"
    return None


def _results(parts: Dict[str, float]) -> Dict[str, float]:
    """Componentes arredondados + os dois resultados, que fecham com eles ao centavo."""
    p = {k: round(parts[k], 2) + 0.0 for k in PARTS}
    trading = round(p["gains"] + p["losses"], 2) + 0.0
    return {**p, "trading": trading, "net": round(trading + p["fees"] + p["funding_paid"] + p["funding_received"], 2) + 0.0}


def _status(start_ms: int, end_ms: int, now_ms: int, coverage: List[List[int]]) -> str:
    """Situação do mês: o período lido cobre o mês inteiro, o mês ainda corre, cobre só um pedaço, ou nada."""
    if any(a <= start_ms and b >= end_ms for a, b in coverage):
        return "complete"
    if not any(a < end_ms and b > start_ms for a, b in coverage):
        return "none"
    if now_ms < end_ms and coverage[-1][0] <= start_ms:   # o período mais novo vem desde o dia 1: sem buraco até aqui
        return "open"
    return "partial"


def _iso_day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=TZ).date().isoformat()


def _check(platform, acc: Dict[str, Any], env: str, coverage: List[List[int]], start: date, end: date) -> Optional[Dict[str, Any]]:
    """A soma guardada contra o saldo da corretora, em cada período lido por inteiro do ano: {diff (US$), ok} ou None."""
    gaps = [g for a, b in coverage for g in platform.income_balance_gaps(acc["id"], env, max(a, _ms(start)), min(b - CHECK_DELAY_MS, _ms(end)))]
    if not gaps:
        return None
    diff = round(sum(abs(g) for g in gaps), 2) + 0.0
    return {"diff": diff, "ok": diff <= CHECK_TOLERANCE}


def _outlook(brl: Dict[str, float], final: bool) -> Optional[Dict[str, Any]]:
    """O que o ano indica, pelos dois resultados: ganho, prejuízo ou um de cada ("depends"). None sem resultado.
    É um indício desta conta, não o imposto devido: ganho no exterior não tem valor isento, e prejuízo pode ser
    declarado para abater ganhos futuros (Receita, Perguntas e Respostas IRPF 2026, perguntas 653 e 476)."""
    signs = {v > 0 for v in (brl["trading"], brl["net"]) if v}
    if not signs:
        return None
    return {"result": "depends" if len(signs) == 2 else "gain" if True in signs else "loss", "final": final}


def source_env(platform, acc: Dict[str, Any]) -> str:
    """De que extrato sai o relatório: o real, sempre que a conta é real ou já foi; o demo (teste) só se nunca foi."""
    return "prod" if acc["environment"] == "prod" or platform.income_coverage(acc["id"], "prod") else "demo"


def build_report(platform, acc: Dict[str, Any], year: Optional[int] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Relatório do ano da conta (linha de `accounts` já validada). ValueError se o ano não tem como existir."""
    now = now or datetime.now(timezone.utc)
    now_ms, today = int(now.timestamp() * 1000), now.astimezone(TZ).date()
    env = source_env(platform, acc)
    coverage = platform.income_coverage(acc["id"], env)
    first = int(_iso_day(coverage[0][0])[:4]) if coverage else today.year
    years = list(range(first, today.year + 1))
    year = today.year if year is None else year
    if year not in years:
        raise ValueError("não há dados guardados deste ano")
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    rates = _Rates(platform, start, end)

    months: Dict[str, Dict[str, Any]] = {}
    m = start
    while m < end and m <= today:
        months[m.isoformat()[:7]] = {"usd": dict.fromkeys(PARTS, 0.0), "brl": dict.fromkeys(PARTS, 0.0), "entries": 0,
                                     "status": _status(_ms(m), _ms(_next_month(m)), now_ms, coverage)}
        m = _next_month(m)
    transfers = {"in": 0.0, "out": 0.0, "entries": 0}
    other: Dict[str, Dict[str, Any]] = {}
    no_rate = other_assets = 0
    for r in platform.income_daily(acc["id"], env, _ms(start), _ms(end), int(TZ.utcoffset(None).total_seconds())):
        if r["asset"] not in USD_ASSETS:
            other_assets += r["n"]
            continue
        if r["income_type"] == "TRANSFER":
            transfers["in"] += r["pos"]
            transfers["out"] += r["neg"]
            transfers["entries"] += r["n"]
            continue
        if _part(r["income_type"], True) is None:
            o = other.setdefault(r["income_type"], {"type": r["income_type"], "label": TYPE_LABEL.get(r["income_type"], r["income_type"]),
                                                    "known": r["income_type"] in TYPE_LABEL, "usd": 0.0, "entries": 0})
            o["usd"] += r["pos"] + r["neg"]
            o["entries"] += r["n"]
            continue
        month = months.get(r["day"][:7])
        if month is None:   # lançamento no futuro (relógio da corretora): não há mês para ele ainda
            continue
        month["entries"] += r["n"]
        _, rate = rates.at(r["day"])
        no_rate += r["n"] if rate is None else 0
        for value, positive in ((r["pos"], True), (r["neg"], False)):
            part = _part(r["income_type"], positive)
            month["usd"][part] += value
            month["brl"][part] += value * (rate or 0.0)

    rows = [{"month": k, "status": v["status"], "entries": v["entries"], "brl": _results(v["brl"]), "usd": _results(v["usd"])}
            for k, v in months.items()]
    states = {r["status"] for r in rows}
    total = {"status": "complete" if states == {"complete"} and len(rows) == 12 else "none" if states == {"none"} else "partial",
             "entries": sum(r["entries"] for r in rows),
             **{cur: _results({p: sum(r[cur][p] for r in rows) for p in PARTS}) for cur in ("brl", "usd")}}
    check = _check(platform, acc, env, coverage, start, end)
    # só fala do ano como fechado quando nada falta: meses completos, tudo com cotação e soma batendo com a corretora
    final = total["status"] == "complete" and not no_rate and not other_assets and (check is None or check["ok"]) \
        and all(o["known"] for o in other.values())
    utc = [datetime.fromtimestamp(_ms(d) / 1000, tz=timezone.utc).isoformat() for d in (start, end)]
    topups = platform.credit_topups(acc["id"], *utc)
    inside = [(max(a, _ms(start)), min(b, _ms(end) - 1)) for a, b in coverage if a < _ms(end) and b >= _ms(start)]
    return {"ok": True, "year": year, "years": years[::-1], "test": env == "demo",
            "enabled": bool(getattr(config, "INCOME_LEDGER_ENABLED", True)), "has_data": bool(coverage),
            "year_open": year == today.year, "months": rows, "total": total,
            "coverage": {"from": _iso_day(inside[0][0]), "to": _iso_day(inside[-1][1])} if inside else None,
            "transfers": {"in": round(transfers["in"], 2), "out": round(transfers["out"], 2), "entries": transfers["entries"]},
            "other": [{**o, "usd": round(o["usd"], 2)} for _, o in sorted(other.items())],
            "check": check, "outlook": _outlook(total["brl"], final),
            "credits": {"entries": len(topups), "brl": round(sum(t["amount_brl"] or 0.0 for t in topups), 2),
                        "usdt": round(sum(t["amount"] for t in topups if not t["amount_brl"]), 2)},
            "no_rate": no_rate, "other_assets": other_assets, "ptax_last": platform.ptax_last_day()}


# ---- planilhas: ";" e vírgula decimal com BOM, como o Excel em português abre ----

def _csv(header: List[str], rows) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(header)
    w.writerows(rows)
    return "\ufeff" + buf.getvalue()


def _n(v: Optional[float], digits: int = 2) -> str:
    return "" if v is None else f"{v:.{digits}f}".replace(".", ",")


def months_csv(report: Dict[str, Any]) -> str:
    cols = (("gains", "Ganhos"), ("losses", "Perdas"), ("fees", "Taxas da corretora"), ("funding_paid", "Financiamento pago"),
            ("funding_received", "Financiamento recebido"), ("trading", "Ganhos menos perdas"), ("net", "Com taxas e financiamento"))
    header = ["Mês", "Situação", "Lançamentos"] + [f"{label} ({cur})" for cur in ("R$", "USDT") for _, label in cols]
    lines = [(f"{r['month'][5:]}/{r['month'][:4]}", r) for r in report["months"]] + [(f"Total {report['year']}", report["total"])]
    if report["test"]:
        lines = [(f"TESTE {name}", r) for name, r in lines]
    return _csv(header, ([name, STATUS_LABEL[r["status"]], r["entries"]] + [_n(r[cur][k]) for cur in ("brl", "usd") for k, _ in cols]
                         for name, r in lines))


def entries_csv(platform, acc: Dict[str, Any], year: int) -> str:
    """Todos os lançamentos do ano (reais, ou demo marcados TESTE), com a PTAX de cada um: a trilha para o contador conferir."""
    env = source_env(platform, acc)
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    rates = _Rates(platform, start, end)

    def lines():
        for r in platform.income_rows(acc["id"], _ms(start), _ms(end)):
            if r["environment"] != env:
                continue
            at = datetime.fromtimestamp(r["time_ms"] / 1000, tz=TZ)
            usd = r["asset"] in USD_ASSETS
            quoted, rate = rates.at(at.date().isoformat()) if usd else (None, None)
            counts = usd and rate is not None and _part(r["income_type"], True) is not None
            yield [at.strftime("%d/%m/%Y"), at.strftime("%H:%M:%S"), TYPE_LABEL.get(r["income_type"], r["income_type"]), r["symbol"],
                   _n(r["amount"], 8), r["asset"], f"{quoted[8:]}/{quoted[5:7]}/{quoted[:4]}" if quoted else "", _n(rate, 4),
                   _n(r["amount"] * rate, 6) if rate is not None else "", "TESTE" if env == "demo" else "sim" if counts else "não",
                   _n(r["balance"], 8), f"#{r['tran_id']}"]   # com # o Excel não vira o número em 1,2E+18
    return _csv(["Data (Brasília)", "Hora", "Tipo", "Par", "Valor", "Moeda", "Dia da PTAX", "PTAX de venda", "Valor (R$)",
                 "Entra no resultado", "Saldo na corretora", "ID na corretora"], lines())
