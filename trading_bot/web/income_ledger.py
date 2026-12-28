"""
Extrato da corretora e PTAX guardados no platform.db: a base do relatório mensal em R$ para o IR.

O painel lê o extrato (bills) da corretora ao vivo, e Bitget/OKX só devolvem os últimos 90 dias: sem guardar, um
mês sai da janela e não dá mais pra montar o relatório dele. A thread `income-ledger` do dashboard faz uma passagem
2 min depois do boot e depois a cada 6 h:

- Extrato: por conta ativa com chaves, lê os lançamentos desde onde a última leitura parou (com 1 dia de
  sobreposição; na 1ª vez, os últimos 89 dias, o máximo que a corretora devolve) e grava em `income_ledger`. A chave
  (conta, tranId, tipo) deduplica, então sobreposição e restart não duplicam nada. Guarda tudo, inclusive
  TRANSFER, e sem o piso PNL_SINCE_UTC: filtrar é papel do relatório. Cada linha leva o ambiente (demo/prod) da
  conta na hora da leitura, para o relatório ler só prod mesmo que a conta troque de ambiente, e o saldo que a
  corretora informou nele (`balance`, só a Bitget manda): é com ele que o relatório confere se a soma está certa.
- Cobertura (`income_coverage`): que período foi lido por inteiro, por ambiente e por chave de API. Conta que passa
  de demo para real, ou que troca de chave, volta a ler os 89 dias em vez de continuar de onde a outra parou; e o
  relatório sabe quais meses estão completos.
- PTAX: boletim de fechamento do Banco Central (compra e venda, API pública Olinda, sem chave), desde o dia
  seguinte ao último guardado; na 1ª vez, desde 1º de janeiro do ano anterior. Quem escolhe a cotação e a data é o
  relatório (web/tax_report.py): aqui só guarda.

Falha de uma conta ou do BCB fica no log e não para as outras; a passagem seguinte retoma do que está guardado.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import requests

from ..core.config import config
from . import accounts

logger = logging.getLogger(__name__)

EVERY_S = 6 * 3600.0
FIRST_DELAY_S = 120.0
DAY_MS = 86_400_000
BACKFILL_DAYS = 89          # bills da Bitget/OKX: 90 dias; 1 a menos pra não pedir fora da janela
OVERLAP_MS = DAY_MS         # relê o último dia: lançamento que a corretora publica com atraso não escapa
PAGE = 1000
MAX_PAGES = 50
PTAX_URL = ("https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
            "CotacaoDolarPeriodo(dataInicial=@dataInicial,dataFinalCotacao=@dataFinalCotacao)")
PTAX_TIMEOUT = 15.0


def _now_ms() -> int:
    return int(time.time() * 1000)


def _f(v: Any) -> float:
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _balance(v: Any) -> Optional[float]:
    """Saldo informado no lançamento; None quando a corretora não manda (0.0 é saldo zerado, não ausência)."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _row(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Lançamento Binance-like da corretora → linha do income_ledger; None se faltar horário ou tipo."""
    t, kind = int(item.get("time") or 0), str(item.get("incomeType") or "")
    if t <= 0 or not kind:
        return None
    symbol = str(item.get("symbol") or "")
    # sem tranId (não acontece nos clients de hoje): horário + par + valor bruto identificam o lançamento
    tran_id = str(item.get("tranId") or "") or f"{t}:{symbol}:{item.get('income')}"
    return {"tran_id": tran_id, "type": kind, "symbol": symbol, "time_ms": t, "amount": _f(item.get("income")),
            "asset": str(item.get("asset") or "USDT"), "balance": _balance(item.get("balance"))}


def fetch_income(exchange, start_ms: int) -> List[Dict[str, Any]]:
    """Lançamentos desde start_ms. Bitget/OKX devolvem tudo da janela numa chamada; a Binance corta em `limit`,
    então pagina pelo horário do último (repetido na página seguinte e deduplicado no banco). Erro sobe."""
    out: List[Dict[str, Any]] = []
    cursor = start_ms
    for _ in range(MAX_PAGES):
        batch = exchange.get_income_history(limit=PAGE, start_time=cursor, raise_errors=True) or []
        out.extend(r for r in map(_row, batch) if r is not None)
        if len(batch) < PAGE:
            break
        last = max(int(i.get("time") or 0) for i in batch)
        if last <= cursor:   # página inteira no mesmo milissegundo: avançar evita laço infinito
            break
        cursor = last
    return out


def _environment(app, acc: Dict[str, Any]) -> str:
    """Ambiente real da conta: a do bot deste processo segue BITGET_DEMO, não a coluna do banco (como o painel)."""
    if acc["id"] in app.config["BOTS"]:
        return "demo" if getattr(config, "BITGET_DEMO", False) else "prod"
    return str(acc.get("environment") or "demo")


def _key_id(platform, acc: Dict[str, Any], exchange) -> str:
    """Hash curto da chave de API em uso: separa a leitura de uma chave da de outra sem guardar a chave."""
    key = str(getattr(exchange, "api_key", "") or platform.account_credentials(acc["id"]).get("api_key") or "")
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12] if key else ""


def sync_account(app, acc: Dict[str, Any], now_ms: Optional[int] = None) -> Optional[int]:
    """Guarda o extrato novo de uma conta. Lançamentos novos gravados; None se a conta não tem chaves/extrato."""
    platform = app.config["PLATFORM"]
    handle = app.config["ACCOUNT_HANDLE"](acc)
    exchange = getattr(handle, "exchange", None)
    if exchange is None or not hasattr(exchange, "get_income_history"):
        return None
    now_ms = _now_ms() if now_ms is None else now_ms
    floor = now_ms - BACKFILL_DAYS * DAY_MS
    environment, key_id = _environment(app, acc), _key_id(platform, acc, exchange)
    read_to = platform.income_cursor(acc["id"], environment, key_id)
    start = floor if read_to is None else max(floor, read_to - OVERLAP_MS)
    rows = fetch_income(exchange, start)
    saved = platform.income_save(acc["id"], environment, rows, key_id)
    # paginação cortada em MAX_PAGES: o que está lido por inteiro só vai até o último lançamento recebido
    cut = len(rows) >= MAX_PAGES * PAGE
    platform.income_covered(acc["id"], environment, key_id, start, max(r["time_ms"] for r in rows) if cut else now_ms)
    return saved


def fetch_ptax(day_from: date, day_to: date, get: Callable = requests.get) -> List[Dict[str, Any]]:
    """Boletins de fechamento da PTAX (USD/BRL) de [day_from, day_to] na API Olinda do BCB. Erro sobe."""
    params = {"@dataInicial": f"'{day_from:%m-%d-%Y}'", "@dataFinalCotacao": f"'{day_to:%m-%d-%Y}'",
              "$format": "json", "$select": "cotacaoCompra,cotacaoVenda,dataHoraCotacao"}
    resp = get(PTAX_URL, params=params, timeout=PTAX_TIMEOUT)
    resp.raise_for_status()
    by_day: Dict[str, Dict[str, Any]] = {}
    for v in resp.json().get("value") or []:
        quoted_at = str(v["dataHoraCotacao"])[:19]
        buy, sell = float(v["cotacaoCompra"]), float(v["cotacaoVenda"])
        if buy > 0 and sell > 0:
            by_day[quoted_at[:10]] = {"day": quoted_at[:10], "buy": buy, "sell": sell, "quoted_at": quoted_at}
    return [by_day[d] for d in sorted(by_day)]


def sync_ptax(platform, today: Optional[date] = None, get: Callable = requests.get) -> int:
    """Guarda os boletins que faltam até hoje. Boletins novos gravados (0 se já está em dia)."""
    today = today or datetime.now(timezone.utc).date()
    last = platform.ptax_last_day()
    start = date.fromisoformat(last) + timedelta(days=1) if last else date(today.year - 1, 1, 1)
    if start > today:
        return 0
    return platform.ptax_save(fetch_ptax(start, today, get))


def tick(app, get: Callable = requests.get) -> Dict[str, int]:
    """Uma passagem: extrato de cada conta ativa e PTAX. Devolve {accounts, rows, ptax, errors}."""
    platform = app.config["PLATFORM"]
    out = {"accounts": 0, "rows": 0, "ptax": 0, "errors": 0}
    for acc in platform.all_accounts():
        if not acc.get("active"):
            continue
        try:
            accounts.recheck_key_withdraw(app, acc)   # carona na passagem por conta: aviso de chave com saque
            saved = sync_account(app, acc)
        except Exception as exc:
            out["errors"] += 1
            logger.warning(f"🧾 Extrato da conta {acc['id']}: leitura falhou, tenta na próxima passagem: {str(exc)[:200]}")
            continue
        if saved is not None:
            out["accounts"] += 1
            out["rows"] += saved
    try:
        out["ptax"] = sync_ptax(platform, get=get)
    except Exception as exc:
        out["errors"] += 1
        logger.warning(f"🧾 PTAX do Banco Central indisponível, tenta na próxima passagem: {str(exc)[:200]}")
    logger.info(f"🧾 Extrato guardado: {out['rows']} lançamentos novos em {out['accounts']} contas, "
                f"{out['ptax']} boletins PTAX novos, {out['errors']} falhas")
    return out


def start_daemon(app, every_s: float = EVERY_S, first_delay_s: float = FIRST_DELAY_S) -> threading.Thread:
    def run():
        time.sleep(first_delay_s)
        while True:
            try:
                tick(app)
            except Exception as exc:
                logger.warning(f"🧾 Extrato guardado: passagem falhou: {str(exc)[:200]}")
            time.sleep(every_s)
    t = threading.Thread(target=run, name="income-ledger", daemon=True)
    t.start()
    return t
