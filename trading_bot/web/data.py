"""
Coleta de dados do bot para o dashboard. Lê estruturas in-memory do
TradingBot respeitando os locks existentes (_positions_lock, _state_io_lock).

Princípio: não fazer chamadas pesadas à Binance aqui — apenas LER o que o
bot já cacheou. O loop principal do bot é quem alimenta esses caches. Se
um dado não estiver disponível (ex: posições nunca foram listadas ainda),
retornamos campos vazios em vez de bloquear.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from ..core.config import config, exchange_label
from ..core.donchian import r_multiple_now
from ..core.equity import effective_equity, simulated_balance
from ..core.martingale import STRATEGY_TYPE as MARTINGALE_STRATEGY
from ..core.martingale import build_ladder
from ..core.trade_store import pnl_since_ms, trading_day_start
from ..services.martingale_pair_score import (COINTECH2U_GREEN, COINTECH2U_RED, COINTECH2U_SHEET, PairScoreCache, rank_pairs, rank_score,
                                              sheet_coins, sheet_row_index, strategy_universe)
from ..services.strategy_profiles import profile_tables
from . import forward_test as ft
from .fx import usd_brl

logger = logging.getLogger(__name__)


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _iso(dt: Any) -> Optional[str]:
    if isinstance(dt, datetime):
        return dt.isoformat()
    if isinstance(dt, str):
        return dt
    return None


def collect_snapshot(bot) -> Dict[str, Any]:
    """Snapshot completo (/api/snapshot): o que muda a cada poll + o histórico."""
    return {**collect_live(bot), **collect_history(bot)}


def collect_live(bot, shared_scores: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """O que o dashboard pede a cada poll (pequeno): KPIs, posições, motor, saúde,
    progresso do forward test. `shared_scores`: avaliação das moedas (dado público de mercado) para a planilha de uma
    conta fora deste processo, que não tem o cache de score do runner."""
    server_time = datetime.utcnow().isoformat() + "Z"   # antes de ler: o painel compara com a hora de um fechamento
    summary = collect_summary(bot)
    positions = collect_positions(bot)
    engine = collect_engine(bot)
    if engine:
        engine["gross_notional"] = sum(
            _safe_float(p.get("quantity")) * _safe_float(p.get("mark_price") or p.get("entry_price"))
            for p in positions
        )
    martingale = collect_martingale(bot, positions, summary)
    ladder = collect_ladder(bot, positions, summary)
    return {
        "summary": summary,
        "positions": positions,
        "forward_test": collect_forward_test(bot, summary),
        "martingale": martingale,
        # a mesma escada numa conta fora deste processo (worker / só leitura); o painel mostra
        # os mesmos cartões com uma ou com a outra (mgOf no main.js)
        "ladder": ladder,
        # planilha sempre presente (a página Planilha não depende do runner)
        "sheet": martingale["sheet"] if martingale else collect_sheet(
            bot, _safe_float(summary.get("last_balance")) or None, set((ladder or {}).get("pairs") or {}),
            with_scores=False, shared=shared_scores),
        "engine": engine,
        "breaker": getattr(bot, "breaker", None),   # freio de mercado (None sem martingale / conta só-leitura)
        "health": collect_health(bot, summary),
        "server_time": server_time,
        # fuso em que o dashboard mostra horários (o mesmo do dia de trading)
        "tz_offset_hours": float(getattr(config, "DAILY_PNL_TZ_OFFSET_HOURS", 0.0) or 0.0),
        "fx": usd_brl(),
    }


def collect_history(bot) -> Dict[str, Any]:
    """O que muda só quando um trade fecha (pedido a cada minuto): trades,
    curva de equity e agregados do TradeStore."""
    curve = _equity_curve(bot, limit=3000)   # 1 leitura: gráfico + pior drawdown
    return {
        "recent_trades": collect_recent_trades(bot, limit=300),
        "regime": collect_regime(bot),
        "portfolio_history": downsample(curve, 600),
        "max_drawdown": max_drawdown(curve),
        "daily_history": collect_daily_history(bot),
        "pnl_analysis": collect_pnl_analysis(bot),
        "pnl_by_symbol": collect_pnl_by_symbol(bot),
        "mfe_distribution": collect_mfe_distribution(bot),
        "chart_events": collect_chart_events(bot),
    }


# Marcadores do gráfico "Desempenho da carteira": o que explica uma queda brusca da curva.
RESTART_LINE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] Iniciando bot")
RESTART_LOG_TAIL_BYTES = 256 * 1024   # o log cresce a vida toda; a cauda cobre meses de reinícios
RESTART_EVENTS_CAP = 500
CLOSE_BURST_GAP_S = 180               # fechamentos a até 3 min um do outro são a mesma rajada
CLOSE_BURST_MIN = 4                   # um ciclo normal fecha 1–2 pernas; 4+ juntas é stop/fechar tudo
CLOSE_BURSTS_CAP = 200


def _restart_times(bot) -> List[str]:
    """Horários (ISO UTC) em que o robô da conta foi iniciado, lidos do restart.log que o
    run_bot_loop.sh escreve na hora local da VM. Conta só-leitura não tem robô: lista vazia."""
    runtime_dir = getattr(bot, "runtime_dir", None)
    if not runtime_dir and getattr(bot, "readonly", None) is None:
        runtime_dir = str(getattr(config, "RUNTIME_DIR", "") or "")   # robô deste processo (conta 1)
    if not runtime_dir:
        return []
    path = os.path.join(str(runtime_dir), "restart.log")
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - RESTART_LOG_TAIL_BYTES))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    out: List[str] = []
    for line in text.splitlines():
        m = RESTART_LINE.match(line)
        if not m:
            continue
        try:
            local = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
            out.append(local.astimezone(timezone.utc).isoformat())   # naive = hora local da VM
        except (ValueError, OSError, OverflowError):
            continue
    return out[-RESTART_EVENTS_CAP:]


def _close_bursts(bot) -> List[Dict[str, Any]]:
    """Rajadas de fechamentos: CLOSE_BURST_MIN+ operações fechadas em sequência, cada uma a até
    CLOSE_BURST_GAP_S da anterior (stop de portfólio, "fechar tudo", meta do dia). `reason` = o
    motivo mais comum da rajada; `net` = soma do resultado líquido."""
    store = getattr(bot, "trade_store", None)
    if store is None or not hasattr(store, "recent_trades"):
        return []
    closed: List[Any] = []
    try:
        for t in store.recent_trades(1000):
            ts = _parse_ts(t.get("exit_time"))
            if ts is not None:
                closed.append((ts, _safe_float(t.get("pnl_net")), str(t.get("close_reason") or "").strip()))
    except Exception:
        return []
    closed.sort(key=lambda c: c[0])
    out: List[Dict[str, Any]] = []
    group: List[Any] = []

    def flush() -> None:
        if len(group) >= CLOSE_BURST_MIN:
            reasons: Dict[str, int] = {}
            for _ts, _net, why in group:
                if why:
                    reasons[why] = reasons.get(why, 0) + 1
            out.append({"t": group[0][0].isoformat(), "t_end": group[-1][0].isoformat(), "count": len(group),
                        "net": round(sum(c[1] for c in group), 2),
                        "reason": max(reasons, key=reasons.get) if reasons else ""})

    for c in closed:
        if group and (c[0] - group[-1][0]).total_seconds() > CLOSE_BURST_GAP_S:
            flush()
            group = []
        group.append(c)
    flush()
    return out[-CLOSE_BURSTS_CAP:]


def collect_chart_events(bot) -> Dict[str, Any]:
    """Eventos marcados sobre a curva do saldo: reinícios do robô e rajadas de fechamentos."""
    return {"restarts": _restart_times(bot), "close_bursts": _close_bursts(bot)}


def collect_forward_test(bot, summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Progresso do forward test (trades Donchian fechados desde o início) com a
    MESMA equity/pico do drawdown do bot. Fora do Donchian, os mesmos números sobre
    TODOS os trades fechados do TradeStore, sem a janela do forward test (card
    "Desde o início" e Performance e risco). Vazio sem TradeStore."""
    store = getattr(bot, "trade_store", None)
    if store is None or not hasattr(store, "closed_trades"):
        return {}
    donchian = str(getattr(config, "STRATEGY", "") or "").lower() == ft.STRATEGY
    try:
        rows = store.closed_trades(ft.STRATEGY if donchian else None)
    except Exception:
        return {}
    restart = _forward_test_restart() if donchian else None
    start_iso = ft.START_ISO if donchian or not rows else str(rows[0].get("exit_at"))
    summary = summary or {}
    mart_peak = _martingale_peak(bot)
    peak = mart_peak or _safe_float(getattr(bot, "peak_equity", 0.0) or 0.0)
    equity = summary.get("last_balance")
    base = None
    if equity is not None:
        # equity no início do teste = equity agora − não-realizado − realizado Donchian
        start = ft.parse_utc(restart or start_iso)
        net = sum(_safe_float(r.get("pnl_net")) for r in rows
                  if start is None or (ft.parse_utc(r.get("exit_at")) or start) >= start)
        base = _safe_float(equity) - _safe_float(summary.get("unrealized_pnl")) - net
    return ft.summarize(
        rows,
        sim_balance=simulated_balance(config) or _safe_float(summary.get("initial_capital")),
        base_equity=base,
        equity_now=_safe_float(equity) if equity is not None else None,
        peak_equity=peak or None,
        peak_fixed=bool(mart_peak),
        start_iso=start_iso,
        restart_iso=restart,
        # a parada em 20% só existe no Donchian (kill_switch.check_all); no martingale o limite é o stop de portfólio (live.stop)
        dd_limit_pct=_safe_float(getattr(config, "DONCHIAN_MAX_DRAWDOWN_PERCENT", ft.DD_LIMIT_PCT), ft.DD_LIMIT_PCT) if donchian else None,
    )


def _martingale_peak(bot) -> float:
    """Pico do stop de portfólio do martingale (o mesmo do card do stop; o stop o zera), 0 fora do martingale.
    bot.peak_equity do processo é o pico legado do drawdown, nunca zerado: com ele a queda atual saía falsa."""
    runner = getattr(bot, "martingale", None)
    if runner is not None and getattr(runner, "peak", None) is not None:
        return _safe_float(runner.peak)
    return _safe_float((getattr(bot, "_state", None) or {}).get("martingale_peak_equity"))   # WorkerAccount


def _forward_test_restart() -> Optional[str]:
    return str(getattr(config, "FORWARD_TEST_RESTART_AT", "") or "").strip() or ft.RESTART_ISO


def collect_martingale(bot, positions: List[Dict[str, Any]], summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Escada do martingale hedge (params, pico, stop de portfólio, pernas) + planilha
    CoinTech2u com a linha da equity atual. None fora da estratégia; a matemática fica
    em MartingaleRunner.ladder()."""
    runner = getattr(bot, "martingale", None)
    if runner is None or not hasattr(runner, "ladder"):
        return None
    equity = _safe_float(summary.get("last_balance")) or None
    try:
        out = runner.ladder(positions, equity)
    except Exception:
        return None
    out["sheet"] = collect_sheet(bot, equity, set(out.get("pairs") or {}), with_scores=True)
    return out


def collect_ladder(bot, positions: List[Dict[str, Any]], summary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Escada do card Posições abertas numa conta SEM runner neste processo: o worker grava o snapshot no bot_state e a
    conta é a mesma do runner (build_ladder), com preço e P&L das posições de agora. State antigo (sem
    `martingale_view`) ou conta só leitura: as posições, com degrau/alvo None. None fora do martingale."""
    if getattr(bot, "readonly", None) is None or getattr(config, "STRATEGY", "") != MARTINGALE_STRATEGY:
        return None
    live = bot.exchange_positions()   # média e quantidade da corretora: as do state são do último save do worker
    positions = [{**p, **{k: live.get(f"{p['symbol']}_{p['side']}", {}).get(k) or p[k] for k in ("entry_price", "quantity")}}
                 for p in positions]
    pairs = {s: dict(sides) for s, sides in (getattr(bot, "martingale_legs", None) or {}).items()}
    for p in positions:   # posição que a escada salva não tem (só leitura, aberta à mão): só o que a corretora diz
        pairs.setdefault(p["symbol"], {}).setdefault(p["side"], {})
    view = dict((getattr(bot, "_state", None) or {}).get("martingale_view") or {})
    equity = _safe_float(summary.get("last_balance")) or None
    if view:
        view["peak_equity"] = max(_safe_float(view.get("peak_equity")), equity or 0.0)   # o runner sobe o pico a cada tick
    try:
        out = build_ladder({**view, "pairs": pairs}, positions, equity)
    except Exception as exc:
        logger.warning(f"Escada da conta fora do processo: snapshot ilegível, só posições ({exc})")
        out = build_ladder({"pairs": pairs}, positions, equity)
    for row in out["legs"]:
        saved = _safe_float(pairs[row["symbol"]][row["side"]].get("qty"))
        if row["quantity"] and abs(row["quantity"] - saved) > 0.005 * row["quantity"]:
            # a perna andou depois do último save do worker (ou não é dele): o degrau salvo não vale para esta quantidade
            row.update(level=None, next_add_price=None, next_add_pct=None, next_add_pnl_usd=None)
    return out


def collect_sheet(bot, equity: Optional[float], active: set, with_scores: bool,
                  shared: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Planilha CoinTech2u (estática) com a faixa da equity atual, moedas verdes/vermelhas, score e
    ranking. Renderiza sempre, com ou sem runner do martingale; o score só é consultado com runner
    (sem ele não vale subir a thread de score) ou vem pronto em `shared`, e aí só saem as moedas desta conta."""
    scores = _pair_scores(bot) if with_scores else shared or {"scores": {}, "updated_at": None}
    universe = strategy_universe(getattr(bot, "exchange", None))   # já sem blacklist e sem missing_symbols
    unavailable = _untradable_coins(getattr(bot, "exchange", None),   # as da planilha também: a UI explica o sumiço
                                    sorted(set(universe) | set(COINTECH2U_GREEN) | set(COINTECH2U_RED)))
    green = [c for c in universe if c not in unavailable]
    red = [c for c in sheet_coins(COINTECH2U_RED) if c not in unavailable]
    full = {c + "USDT": scores["scores"].get(c + "USDT", {"color": "unknown"}) for c in green + red}
    ranking = [{"symbol": sym, "rank": i + 1, "color": full[sym]["color"], "score": rank_score(full[sym]),
                "active": sym in active, "sheet_red": sym.replace("USDT", "") in COINTECH2U_RED}
               for i, sym in enumerate(rank_pairs(full))]
    cur = sheet_row_index(equity)
    nxt = COINTECH2U_SHEET[0 if cur is None else cur + 1] if cur is None or cur + 1 < len(COINTECH2U_SHEET) else None
    return {"rows": COINTECH2U_SHEET, "current": cur, "profiles": profile_tables(),
            "green": green, "red": red, "unavailable": sorted(unavailable),
            "scores": scores["scores"] if with_scores else {s: v for s, v in scores["scores"].items() if s in full or s in active},
            "scores_updated_at": scores["updated_at"], "ranking": ranking,
            "projection": _martingale_projection(bot, equity, nxt[1] if nxt else None)}


def _untradable_coins(exchange, coins) -> set:
    """Moedas da planilha que esta conta não negocia: contrato inexistente já respondido pela conta
    (missing_symbols, 40034) ou fora da lista pública de contratos da exchange (quando ela expõe
    available_symbols; lista vazia/erro não filtra, pra uma falha de rede não esvaziar a planilha)."""
    missing = set(getattr(exchange, "missing_symbols", ()))
    try:
        listed = exchange.available_symbols() if hasattr(exchange, "available_symbols") else set()
    except Exception:
        listed = set()
    return {c for c in coins if c + "USDT" in missing or (listed and c + "USDT" not in listed)}


def _martingale_projection(bot, balance: Optional[float], next_bank: Optional[float]) -> Optional[Dict[str, Any]]:
    """Ritmo de P&L realizado (SQLite) desde o 1º trade do martingale, no máximo 14 dias;
    o dia de hoje só conta se já fechou trade. None sem trades."""
    store = getattr(bot, "trade_store", None)
    try:
        rows = store.closed_trades(MARTINGALE_STRATEGY) if store is not None else []
    except Exception:
        rows = []
    stamped = [(ft.parse_utc(r.get("exit_at")), _safe_float(r.get("pnl_net"))) for r in rows]
    stamped = [(t, pnl) for t, pnl in stamped if t is not None]
    if not stamped or balance is None:
        return None
    now = datetime.now(timezone.utc)
    today0 = trading_day_start(now)
    start = max(trading_day_start(min(t for t, _ in stamped)), today0 - timedelta(days=13))
    end = now if any(t >= today0 for t, _ in stamped) else today0
    days = max(1, math.ceil((end - start) / timedelta(days=1)))
    window = [pnl for t, pnl in stamped if t >= start]
    avg = sum(window) / days
    return {"avg_daily": avg, "days_elapsed": days, "trades": len(window),
            **project_next_bank(balance, next_bank, avg, today0.date())}


def project_next_bank(balance: float, next_bank: Optional[float], avg_daily: float, today: date) -> Dict[str, Any]:
    """Quanto falta pra próxima faixa da planilha e em quantos dias chega nesse ritmo (None se ritmo <= 0)."""
    gap = None if next_bank is None else max(0.0, float(next_bank) - float(balance))
    eta_days = None if gap is None or avg_daily <= 0 else math.ceil(gap / avg_daily)
    return {"next_bank": next_bank, "gap": gap, "eta_days": eta_days,
            "eta_date": (today + timedelta(days=eta_days)).isoformat() if eta_days is not None else None}


_score_cache: Optional[PairScoreCache] = None


def _pair_scores(bot) -> Dict[str, Any]:
    """Score verde/amarelo/vermelho do universo de moedas + vermelhas da planilha (thread de fundo, 12h). O runner
    do martingale é o dono do cache quando a seleção automática está ligada; senão, um local."""
    global _score_cache
    runner_cache = getattr(getattr(bot, "martingale", None), "score_cache", None)
    if runner_cache is not None:
        return runner_cache.get()
    if _score_cache is None:
        ex = getattr(bot, "exchange", None)
        _score_cache = PairScoreCache(ex, lambda: [c + "USDT" for c in strategy_universe(ex) + sheet_coins(COINTECH2U_RED)],
                                      config.MARTINGALE_SCORE_REFRESH_MINUTES)
    return _score_cache.get()


def collect_engine(bot) -> Dict[str, Any]:
    """Estado do motor Donchian (barra, universo, pulos). {} sem runner."""
    runner = getattr(bot, "donchian", None)
    if runner is None or not hasattr(runner, "snapshot"):
        return {}
    try:
        return runner.snapshot()
    except Exception:
        return {}


_deploy_cache: Dict[str, Any] = {"mtime": None, "data": {}}


def _deploy_info() -> Dict[str, Any]:
    """runtime/deploy_info.json (escrito pelo deploy), relido só quando muda."""
    path = os.path.join(str(getattr(config, "PROJECT_ROOT", "") or "."), "runtime", "deploy_info.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _deploy_cache["mtime"] != mtime:
        try:
            with open(path, encoding="utf-8") as fh:
                _deploy_cache["data"] = json.load(fh)
        except (OSError, ValueError):
            _deploy_cache["data"] = {}
        _deploy_cache["mtime"] = mtime
    return dict(_deploy_cache["data"])


def collect_health(bot, summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Saúde operacional: user stream, erros do loop, deploy, uptime e o motivo provável
    da pausa (o bot não guarda o motivo; inferido do estado)."""
    summary = summary or {}
    exchange = getattr(bot, "exchange", None)
    user = None
    try:
        value = exchange.get_user_stream_stats() if exchange is not None and hasattr(exchange, "get_user_stream_stats") else None
    except Exception:
        value = None
    if value:
        user = {k: value.get(k) for k in ("started", "error_count", "restart_attempts", "last_message_age_seconds")}
    runtime: Dict[str, Any] = {}
    try:
        if hasattr(bot, "get_runtime_stats_report"):
            r = bot.get_runtime_stats_report(reset=False)
            runtime = {"loop_errors": r.get("loop_errors", 0), "last_error": r.get("last_error", ""),
                       "monitor_cycles": r.get("monitor_cycles", 0)}
    except Exception:
        runtime = {}
    started = getattr(bot, "start_time", None)
    uptime = None
    if isinstance(started, datetime):
        now = datetime.now(started.tzinfo) if started.tzinfo else datetime.now()
        uptime = max(0.0, (now - started).total_seconds())
    paused = bool(summary.get("paused", getattr(bot, "paused", False)))
    reason = None
    if paused:
        peak = _martingale_peak(bot) or _safe_float(getattr(bot, "peak_equity", 0.0))
        eq = getattr(bot, "last_drawdown_equity", None)
        limit = _safe_float(getattr(config, "DONCHIAN_MAX_DRAWDOWN_PERCENT", 20.0), 20.0)
        if getattr(bot, "donchian", None) is not None and eq is not None and peak > 0 and (peak - _safe_float(eq)) / peak * 100.0 >= limit:
            reason = f"drawdown ≥ {limit:g}% do pico (regra do forward test)"
        elif bool(getattr(config, "START_PAUSED", False)):
            reason = "o robô sempre liga pausado; dê play para operar"
        else:
            reason = "pausa manual (dashboard ou Telegram)"
    deploy = _deploy_info()
    return {
        "user_stream": user,
        "runtime": runtime,
        "uptime_seconds": uptime,
        "paused_reason": reason,
        "deploy_sha": str(deploy.get("deploy_sha") or deploy.get("sha") or deploy.get("commit") or deploy.get("git_sha") or "")[:12] or None,
        "deploy_at": deploy.get("deployed_at_utc") or deploy.get("deployed_at") or deploy.get("timestamp") or deploy.get("date"),
    }


def collect_pnl_by_symbol(bot) -> List[Dict[str, Any]]:
    """P&L líquido por moeda (trades fechados) — viz "P&L por moeda"."""
    store = getattr(bot, "trade_store", None)
    if store is None:
        return []
    try:
        return store.pnl_by_symbol()
    except Exception:
        return []


def collect_mfe_distribution(bot) -> Dict[str, Any]:
    """Distribuição do MFE + o gatilho de ativação do trailing (linha de
    referência na viz)."""
    store = getattr(bot, "trade_store", None)
    base = {"labels": [], "counts": [], "edges": [], "avg": 0.0, "n": 0}
    if store is not None:
        try:
            base = store.mfe_distribution()
        except Exception:
            pass
    base["activation_pct"] = _safe_float(
        getattr(config, "TRAILING_ACTIVATION_MIN_PERCENT", 0.0)
    )
    return base


def collect_pnl_analysis(bot) -> Dict[str, Any]:
    """Agregados de P&L (Total Profit/Loss, win rate, dias, médias, volume) do
    TradeStore durável — base do painel "Análise P&L". Vazio sem store."""
    store = getattr(bot, "trade_store", None)
    if store is None:
        return {}
    try:
        return store.pnl_analysis()
    except Exception:
        return {}


def collect_daily_history(bot, limit: int = 90) -> List[Dict[str, Any]]:
    """Histórico de P&L por dia de trading — fonte durável do TradeStore.

    Cada item: day, trades, wins, losses, win_rate, net (P&L do dia), fees e
    cumulative (acumulado corrido). Base da tabela "Histórico por dia" do
    dashboard. Vazio quando não há TradeStore.
    """
    store = getattr(bot, "trade_store", None)
    if store is None:
        return []
    try:
        return store.daily_pnl_history(limit=limit)
    except Exception:
        return []


_BINANCE_TTL = 15.0
_BINANCE_MIN_GAP = 5.0
# por objeto exchange (= por conta: o bot e cada handle só-leitura têm o seu): {id(exchange): {exchange, at, data}}
_binance_cache: Dict[int, Dict[str, Any]] = {}
# single-flight por (cache, conta): na rajada de /api/live (celular acordando, 22/12/26) cada thread achava o cache
# vencido e chamava a Bitget → 429 e pool cheio, que também atinge o monitor (mesmo rate limit e sessão HTTP).
_account_locks: Dict[tuple, threading.Lock] = {}
_account_locks_guard = threading.Lock()


def _account_lock(kind: str, exchange) -> threading.Lock:
    with _account_locks_guard:
        return _account_locks.setdefault((kind, id(exchange)), threading.Lock())


def _binance_summary(exchange, store) -> Dict[str, float]:
    """Só uma thread por conta renova; as outras esperam e leem o cache recém-gravado (inclusive a falha)."""
    with _account_lock("summary", exchange):
        return _binance_summary_locked(exchange, store)


def _binance_summary_locked(exchange, store) -> Dict[str, float]:
    """As 3 chamadas REST da exchange do card de KPIs, uma vez a cada 15s POR CONTA: com o
    poll de 5s eram ~0,6s de latência em TODA resposta. Guarda a referência da exchange
    (não só o id) para o cache não vazar entre objetos diferentes. Rate limit por conta:
    mesmo com falha, no mínimo 5s entre rajadas de chamadas privadas da mesma conta."""
    now = time.monotonic()
    for key in [k for k, v in list(_binance_cache.items()) if now - v["at"] > _BINANCE_TTL]:
        _binance_cache.pop(key, None)
    c = _binance_cache.get(id(exchange))
    if c is not None and c["exchange"] is exchange and now - c["at"] < (_BINANCE_TTL if c["ok"] else _BINANCE_MIN_GAP):
        return c["data"]
    out: Dict[str, float] = {}
    ok = True
    try:
        daily = exchange.get_daily_pnl_from_binance()
        # `total` já é o income de HOJE desde 00:00 do dia de trading (realized+funding+
        # commission) = exatamente o P&L do dia da Binance. NÃO subtrair o
        # daily_pnl_binance_baseline: ele re-ancora a cada restart e zerava o
        # card no meio do dia (#136). O dia reseta naturalmente à meia-noite.
        out["daily_realized"] = _safe_float(daily.get("total"))
        # funding_fee é negativo quando paga, positivo quando recebe; commission sempre negativo.
        out["funding_fee"] = _safe_float(daily.get("funding_fee"))
        out["commission"] = _safe_float(daily.get("commission"))
        out["realized_pnl"] = _safe_float(daily.get("realized_pnl"))
    except Exception:
        ok = False
    # Funding/comissão acumulados vêm do extrato (income_since em collect_summary): o get_cumulative_income daqui
    # baixava o mesmo histórico de bills uma 2ª vez a cada cache frio e era sobrescrito.
    try:
        info = exchange.get_account_info()
        if info.get("error"):   # o client devolve zeros na falha: não é saldo $0
            raise RuntimeError(info["error"])
        if "wallet_balance" in info:
            out["wallet_balance"] = _safe_float(info.get("wallet_balance"))
        out["unrealized"] = _safe_float(info.get("unrealized_pnl"))
        out["available"] = _safe_float(info.get("available_balance"))
        out["margin_used"] = _safe_float(info.get("total_initial_margin"))
        if info.get("maintenance_margin") is not None:   # só quando a corretora informa (ver get_account_info dos clients)
            out["maintenance_margin"] = _safe_float(info.get("maintenance_margin"))
    except Exception:
        ok = False
    # falha transitória não fica presa 15s no cache: só o gap mínimo, depois o poll tenta de novo
    _binance_cache[id(exchange)] = {"exchange": exchange, "at": time.monotonic(), "data": out, "ok": ok}
    return out


_INCOME_TTL = 300.0
# extrato P&L por objeto exchange (= por conta): {id(exchange): {exchange, at, since, rows}}; rows=None = falha (reavalia em 60 s)
_income_cache: Dict[int, Dict[str, Any]] = {}


def income_since(exchange, since_ms: Optional[int]) -> Optional[List[Dict[str, Any]]]:
    """Extrato P&L da corretora desde `since_ms` (REALIZED_PNL/FUNDING_FEE/COMMISSION; TRANSFER fora), piso
    PNL_SINCE_UTC, cache de 5 min por conta. None (caller cai no DB/bot_state) sem `since`, cliente sem o método
    ou erro — 1 WARNING por falha, reavaliada só após 60 s.
    shortcut: bills da Bitget/OKX cobrem 90 dias (conta mais antiga fica truncada) e a Binance não pagina (limit 1000 → erro
    → fallback); revisar se alguma conta real passar de 90 dias."""
    if since_ms is None or not hasattr(exchange, "get_income_history"):
        return None
    with _account_lock("income", exchange):
        return _income_since_locked(exchange, int(since_ms))


def _income_since_locked(exchange, since_ms: int) -> Optional[List[Dict[str, Any]]]:
    since = max(since_ms, pnl_since_ms() or 0)
    now = time.monotonic()
    c = _income_cache.get(id(exchange))
    if c is not None and c["exchange"] is exchange and c["since"] == since and now - c["at"] < (_INCOME_TTL if c["rows"] is not None else 60.0):
        return c["rows"]
    rows: Optional[List[Dict[str, Any]]]
    try:
        raw = exchange.get_income_history(limit=5000, start_time=since, raise_errors=True)
        rows = [{"time": int(r["time"]), "type": r["incomeType"], "value": float(r["income"])} for r in raw
                if r.get("incomeType") in ("REALIZED_PNL", "FUNDING_FEE", "COMMISSION")]
    except Exception as exc:
        logger.warning(f"extrato da corretora indisponível (P&L desde o início cai no banco de trades): {exc}")
        rows = None
    _income_cache[id(exchange)] = {"exchange": exchange, "at": now, "since": since, "rows": rows}
    return rows


def income_totals(rows: List[Dict[str, Any]], from_ms: int = 0) -> Dict[str, float]:
    """Soma do extrato por tipo a partir de `from_ms`: {trades, funding, commission, net}."""
    s = {"REALIZED_PNL": 0.0, "FUNDING_FEE": 0.0, "COMMISSION": 0.0}
    for r in rows:
        if r["time"] >= from_ms:
            s[r["type"]] += r["value"]
    out = {"trades": s["REALIZED_PNL"], "funding": s["FUNDING_FEE"], "commission": s["COMMISSION"]}
    out["net"] = sum(out.values())
    return out


def collect_summary(bot) -> Dict[str, Any]:
    """KPIs do topo da página.

    Fonte de verdade para os valores monetários é a Binance (mesma origem
    que o /portfolio do Telegram), não os contadores internos do bot —
    os contadores estimam taxas com base no taker rate e não capturam
    funding fee + slippage real, então divergem do extrato. Bot counters
    ficam disponíveis em `bot_*` fields pra debugging.

    Saldo exibido = wallet REAL + unrealized PnL (equity total). Em testnet
    com SIMULATED_BALANCE_USD ativo, o wallet vem cappado em $130; nesse
    caso o equity é $130 + realized_dia + unrealized.
    """
    initial_capital = _safe_float(getattr(bot, "initial_capital", 0.0))
    # Contagem de fechados vem do SQLite (fonte de verdade): o contador em
    # memória pode dessincronizar dos fechamentos server-side (caso 14/06:
    # SQLite=7, contador=6). Fallback no contador em memória se não houver store.
    closed_trades = int(getattr(bot, "closed_trades_count", 0) or 0)
    closed_trades_today: Optional[int] = None
    _store = getattr(bot, "trade_store", None)
    if _store is not None:
        try:
            closed_trades = int(_store.count_closed_trades())
            closed_trades_today = int(_store.count_closed_since(trading_day_start()))
        except Exception:
            pass
    paused = bool(getattr(bot, "paused", False))
    running = bool(getattr(bot, "running", False))

    # Contadores internos do bot (fonte secundária, mostrada como bot_*)
    bot_total_pnl = _safe_float(getattr(bot, "total_pnl", 0.0))
    bot_daily_pnl = _safe_float(getattr(bot, "daily_realized_pnl", 0.0))

    # Fonte de verdade: Binance
    binance_daily_realized = 0.0
    binance_unrealized = 0.0
    binance_funding_fee = 0.0
    binance_commission = 0.0
    binance_realized = 0.0
    binance_funding_total = 0.0
    binance_commission_total = 0.0
    wallet_balance = _safe_float(getattr(bot, "last_known_balance", 0.0) or 0.0)
    available_balance: Optional[float] = None
    margin_used: Optional[float] = None
    maintenance_margin: Optional[float] = None
    exchange = getattr(bot, "exchange", None)
    if exchange is not None:
        b = _binance_summary(exchange, getattr(bot, "trade_store", None))
        available_balance = b.get("available")
        margin_used = b.get("margin_used")
        maintenance_margin = b.get("maintenance_margin")
        binance_daily_realized = b.get("daily_realized", 0.0)
        binance_funding_fee = b.get("funding_fee", 0.0)
        binance_commission = b.get("commission", 0.0)
        binance_realized = b.get("realized_pnl", 0.0)
        binance_funding_total = b.get("funding_total", 0.0)
        binance_commission_total = b.get("commission_total", 0.0)
        wallet_balance = b.get("wallet_balance", wallet_balance)
        binance_unrealized = b.get("unrealized", 0.0)

    # Realizado ACUMULADO do TradeStore — usado só no effective_balance do testnet
    # simulado (cap fixo). Em mainnet o wallet real já reflete o realizado.
    cumulative_realized = bot_total_pnl
    store = getattr(bot, "trade_store", None)
    since_ms = getattr(bot, "account_created_ms", None)   # conta da plataforma; o bot deste processo ancora no 1º trade
    if store is not None:
        try:
            cumulative_realized = _safe_float(store.cumulative_realized_pnl())
            since_ms = since_ms or store.first_trade_time_ms()
        except Exception:
            pass

    # P&L desde o início pelo EXTRATO da corretora (o TradeStore nasce no reset e o initial_capital do bot_state no
    # 1º boot do state novo: conta 2 mostrava −$118 com extrato +$437). Capital inicial exibido = wallet − extrato
    # (inclui aportes posteriores). Sem extrato, segue DB/bot_state.
    since_start: Optional[Dict[str, Any]] = None
    rows = income_since(exchange, since_ms) if exchange is not None else None
    if rows is not None:
        since_start = {**income_totals(rows), "from": datetime.fromtimestamp(max(since_ms, pnl_since_ms() or 0) / 1000, tz=timezone.utc).isoformat()}
        initial_capital = wallet_balance - since_start["net"]
        binance_funding_total, binance_commission_total = since_start["funding"], since_start["commission"]

    # Equity efetivo (card SALDO). No mainnet vem do wallet real + não-realizado;
    # no testnet simulado, cap fixo + realizado acumulado + não-realizado.
    effective_balance = effective_equity(
        config, wallet=wallet_balance, cumulative_realized=cumulative_realized, unrealized=binance_unrealized
    )

    # Os cards de P&L vêm da BINANCE (fonte de verdade do dinheiro), NÃO do DB —
    # o DB tinha valores fabricados/estimados (#181) e divergia do extrato.
    #  - P&L Hoje  = realizado do dia da Binance (income realized+funding+commission,
    #    ajustado pelo baseline do /reset).
    #  - P&L Total = equity atual − capital inicial (real; bate com o app).
    # O DB segue alimentando trade list / MFE / win-loss / histórico por dia.
    daily_realized = binance_daily_realized
    if initial_capital > 0:
        total_pnl = effective_balance - initial_capital
        roi_percent = (total_pnl / initial_capital) * 100.0
    else:
        total_pnl = cumulative_realized + binance_unrealized
        roi_percent = 0.0

    # Distância até a liquidação da CONTA (margem cruzada): a corretora liquida quando a equity encosta na margem de
    # manutenção, então a folga é equity − manutenção. O preço de liquidação por posição não serve com hedge (cada perna
    # é calculada isolada e sai negativa ou a milhares de % do preço). None quando a corretora não informa a manutenção.
    liquidation: Optional[Dict[str, float]] = None
    if maintenance_margin is not None and effective_balance > 0:
        cushion = max(0.0, effective_balance - maintenance_margin)
        liquidation = {"maintenance_margin": maintenance_margin, "cushion_usd": cushion,
                       "cushion_pct": cushion / effective_balance * 100.0}

    return {
        "initial_capital": initial_capital,
        "last_balance": effective_balance,
        "total_pnl": total_pnl,
        # extrato da corretora desde o início da conta ({trades, funding, commission, net, from}); None = fonte DB/bot_state
        "since_start": since_start,
        "daily_pnl": daily_realized,
        "unrealized_pnl": binance_unrealized,
        # Perpétuos: margem presa nas posições e saldo livre pra novas ordens (None sem exchange).
        "margin_used": margin_used,
        "available_balance": available_balance,
        # {maintenance_margin, cushion_usd, cushion_pct}: quanto a equity pode cair até a liquidação da conta (None = sem dado).
        "liquidation": liquidation,
        "funding_fee_today": binance_funding_fee,
        "commission_today": binance_commission,
        # Parcelas que compõem daily_pnl (= soma das três) p/ o subtítulo do card.
        "daily_pnl_breakdown": {"trades": binance_realized, "funding": binance_funding_fee,
                                "commission": binance_commission},
        # Acumulado (todos os dias) — usado nos cards que não devem zerar diário.
        "funding_fee_total": binance_funding_total,
        "commission_total": binance_commission_total,
        # Debug: contadores internos do bot (estimados, podem divergir)
        "bot_total_pnl": bot_total_pnl,
        "bot_daily_pnl": bot_daily_pnl,
        "roi_percent": round(roi_percent, 4),
        "closed_trades": closed_trades,
        "closed_trades_today": closed_trades_today,
        "paused": paused,
        "running": running,
        "environment": "testnet" if getattr(config, "USE_TESTNET", False) else "mainnet",
        "exchange": exchange_label(config),
        "signal_data_source": "mainnet" if config.SIGNALS_FROM_MAINNET else config.ENVIRONMENT,
        "ai_mode": str(getattr(config, "AI_CONSULTIVE_MODE", "off") or "off"),
        "strategy": str(getattr(config, "STRATEGY", "pullback") or "pullback"),
    }


def _trailing_live_state(
    bot, position_key: str, side: str, entry_price: float, payload: Dict[str, Any]
) -> Dict[str, Any]:
    """Estado vivo do trailing por posição p/ a barra do dashboard.

    Expõe onde o trailing ARMA (activation_price), se já armou, o pico alcançado
    e o STOP ATUAL (que sobe/trava lucro conforme o preço anda a favor). O stop
    é o mesmo cálculo do bot (`_trailing_stop_price`, com piso de breakeven).
    """
    out: Dict[str, Any] = {
        "trailing_activated": False,
        "trailing_peak_price": None,
        "trailing_stop_price": None,
        "trailing_activation_price": None,
    }
    act, dist = payload.get("trailing_activation_pct"), payload.get("trailing_distance_pct")
    try:
        # Os MESMOS valores do _check_trailing_stop: ATR gravado na posição, ou o
        # fallback do .env quando ela não tem (reconciliada/pré-feature).
        act, dist = bot._get_position_trailing_params(position_key)
    except Exception:
        pass
    out["trailing_activation_pct"], out["trailing_distance_pct"] = act, dist
    act_pct, dist_pct = _safe_float(act), _safe_float(dist)

    # Onde o trailing arma: activation_pct de lucro a partir da entrada.
    if entry_price > 0 and act_pct > 0:
        if side == "LONG":
            out["trailing_activation_price"] = entry_price * (1 + act_pct / 100.0)
        else:
            out["trailing_activation_price"] = entry_price * (1 - act_pct / 100.0)

    peak = (getattr(bot, "peak_prices", {}) or {}).get(position_key)
    out["trailing_activated"] = bool(
        (getattr(bot, "trailing_activated", {}) or {}).get(position_key, False)
    )
    if peak is not None:
        out["trailing_peak_price"] = _safe_float(peak)
        # Stop atual: usa o cálculo autoritativo do bot (piso de breakeven incluso).
        try:
            out["trailing_stop_price"] = _safe_float(
                bot._trailing_stop_price(
                    side, entry_price, _safe_float(peak),
                    distance_pct=(dist_pct if dist_pct > 0 else None),
                )
            )
        except Exception:
            out["trailing_stop_price"] = None
    return out


def _panel_positions(exchange) -> List[Dict[str, Any]]:
    """Posições na corretora para exibir: a leitura recente compartilhada (Bitget) ou a consulta normal do cliente."""
    return getattr(exchange, "get_recent_positions", exchange.get_open_positions)() or []


def collect_positions(bot) -> List[Dict[str, Any]]:
    """Posições conhecidas + mark_price e P&L unrealized da exchange.

    Lê known_positions (metadata estratégica) e cruza com a leitura recente
    da exchange (mark_price, unrealized_pnl; ver _panel_positions). Em caso de
    falha de API, mark_price/unrealized_pnl voltam None.
    """
    positions: List[Dict[str, Any]] = []
    lock = getattr(bot, "_positions_lock", None)
    known = getattr(bot, "known_positions", {}) or {}

    if lock is not None:
        try:
            with lock:
                snapshot = dict(known)
        except Exception:
            snapshot = dict(known)
    else:
        snapshot = dict(known)

    # Cruza com o cache da exchange pra ter mark_price/unrealized_pnl.
    live_by_key: Dict[str, Dict[str, Any]] = {}
    exchange = getattr(bot, "exchange", None)
    if exchange is not None:
        try:
            for live in _panel_positions(exchange):
                key = f"{live.get('symbol', '')}_{live.get('side', '')}"
                live_by_key[key] = live
        except Exception:
            # API down: dashboard segue sem mark_price (mostra "—" nos campos).
            live_by_key = {}

    for position_key, payload in snapshot.items():
        if not isinstance(payload, dict):
            continue
        live = live_by_key.get(position_key, {})
        mark_price = _safe_float(live.get("mark_price")) if live else None
        unrealized_pnl = _safe_float(live.get("unrealized_pnl")) if live else None
        entry_price = _safe_float(payload.get("entry_price"))
        side = payload.get("side", "")
        quantity = _safe_float(payload.get("quantity"))
        # Perpétuo: notional, alavancagem, margem e liquidação vêm da exchange; ROE = P&L / margem.
        leverage = int(_safe_float(live.get("leverage"))) or None if live else None
        notional = quantity * (mark_price or entry_price) if quantity else None
        margin_usd = _safe_float(live.get("margin")) or None if live else None
        if margin_usd is None and notional and leverage:
            margin_usd = notional / leverage
        roe_percent = unrealized_pnl / margin_usd * 100.0 if unrealized_pnl is not None and margin_usd else None

        pnl_percent: Optional[float] = None
        if mark_price and entry_price > 0:
            raw_pct = (mark_price - entry_price) / entry_price * 100.0
            pnl_percent = raw_pct if side == "LONG" else -raw_pct

        positions.append(
            {
                "key": position_key,
                "symbol": payload.get("symbol", ""),
                "side": side,
                "entry_price": entry_price,
                "mark_price": mark_price,
                "quantity": quantity,
                "unrealized_pnl_usd": unrealized_pnl,
                "unrealized_pnl_percent": pnl_percent,
                "notional": notional,
                "leverage": leverage,
                "margin_usd": margin_usd,
                "roe_percent": roe_percent,
                "liquidation_price": (_safe_float(live.get("liquidation_price")) or None) if live else None,
                "strategy_name": payload.get("strategy_name", "primary"),
                "strategy_type": payload.get("strategy_type", "trend_signal"),
                "custom_stop_loss": payload.get("custom_stop_loss"),
                "custom_take_profit": payload.get("custom_take_profit"),
                "last_seen": _iso(payload.get("last_seen")),
                "entry_time": _iso(payload.get("entry_time")),
                "unconfirmed": bool(payload.get("unconfirmed")) and not live,   # fora da leitura e sem fill (bot._confirm_closes)
                # Donchian não tem trailing: stop na exchange + saída no canal de 20.
                **(_donchian_position_risk(bot, payload, mark_price, unrealized_pnl)
                   if payload.get("strategy_type") == "donchian_4h"
                   else _trailing_live_state(bot, position_key, side, entry_price, payload)),
            }
        )

    positions.sort(key=lambda p: (p["symbol"], p["side"]))
    return positions


def _donchian_position_risk(bot, payload: Dict[str, Any], mark: Optional[float],
                            unrealized: Optional[float]) -> Dict[str, Any]:
    """Risco da posição Donchian: $ até o stop, % até o stop, R atual e o nível do
    canal de saída da última barra (do runner, sem chamada à exchange)."""
    trade = {"entry_price": payload.get("entry_price"), "stop_loss": payload.get("custom_stop_loss"),
             "qty": payload.get("quantity")}
    risk = ft.initial_risk_usd(trade)
    entry, stop = _safe_float(payload.get("entry_price")), _safe_float(payload.get("custom_stop_loss"))
    side = payload.get("side", "")
    ref = mark if mark else entry
    stop_dist = ((ref - stop) / ref * 100.0 if side == "LONG" else (stop - ref) / ref * 100.0) if stop and ref else None
    levels = (getattr(getattr(bot, "donchian", None), "exit_levels", None) or {}).get(payload.get("symbol"), {})
    exit_level = levels.get("exit_long" if side == "LONG" else "exit_short")
    floor_r = (getattr(bot, "trail_floors", None) or {}).get(f"{payload.get('symbol')}_{side}")
    # preço onde R == piso: entrada ± piso × |entrada − stop| (só se o piso armou)
    floor_px = (entry + (1 if side == "LONG" else -1) * floor_r * abs(entry - stop)) if (floor_r and entry and stop) else None
    return {
        "risk_usd": risk,
        "stop_distance_pct": stop_dist,
        "r_now": r_multiple_now(unrealized, payload.get("entry_price"), payload.get("custom_stop_loss"),
                                payload.get("quantity")),
        "exit_level": exit_level,
        "trail_floor_r": floor_r,
        "trail_floor_price": floor_px,
    }


def collect_recent_trades(bot, limit: int = 20) -> List[Dict[str, Any]]:
    """Últimos trades — fonte: TradeStore durável (traz o mfe_pct, fonte de
    verdade). Fallback no trade_history em memória se não houver store."""
    store = getattr(bot, "trade_store", None)
    if store is not None:
        try:
            rows = store.recent_trades(limit)  # cronológico
            out = []
            for e in rows:
                if not isinstance(e, dict):
                    continue
                row = {"opened_at": e.get("timestamp"), "exit_at": e.get("exit_time"), **e}
                out.append({
                    "timestamp": _iso(e.get("timestamp")) or e.get("timestamp"),
                    "exit_time": _iso(e.get("exit_time")),
                    "symbol": e.get("symbol", ""),
                    "side": e.get("side", ""),
                    "signal": e.get("signal", ""),
                    "entry_price": _safe_float(e.get("entry_price")),
                    "exit_price": _safe_float(e.get("exit_price")),
                    "qty": e.get("qty"),
                    "stop_loss": e.get("stop_loss"),
                    "pnl_net": _safe_float(e.get("pnl_net")),
                    "pnl_gross": _safe_float(e.get("pnl_gross")),
                    "fees": _safe_float(e.get("fees")),
                    "funding": e.get("funding"),
                    "strategy_name": e.get("strategy_name", "primary"),
                    "strategy_type": e.get("strategy_type"),
                    "close_reason": e.get("close_reason", ""),
                    "mfe_pct": e.get("mfe_pct"),
                    "mae_pct": e.get("mae_pct"),
                    **ft.enrich_trade(row),
                })
            out.reverse()  # mais recentes primeiro
            return out
        except Exception:
            pass

    history = getattr(bot, "trade_history", []) or []
    out: List[Dict[str, Any]] = []
    for entry in history[-limit:]:
        if not isinstance(entry, dict):
            continue
        out.append(
            {
                "timestamp": _iso(entry.get("timestamp")) or entry.get("timestamp"),
                "symbol": entry.get("symbol", ""),
                "side": entry.get("side", ""),
                "signal": entry.get("signal", ""),
                "entry_price": _safe_float(entry.get("entry_price")),
                "exit_price": _safe_float(entry.get("exit_price")),
                "pnl_net": _safe_float(entry.get("pnl_net")),
                "pnl_gross": _safe_float(entry.get("pnl_gross")),
                "fees": _safe_float(entry.get("fees")),
                "strategy_name": entry.get("strategy_name", "primary"),
                "close_reason": entry.get("close_reason", ""),
                "mfe_pct": entry.get("mfe_pct"),
            }
        )
    out.reverse()
    return out


def collect_regime(bot) -> Dict[str, Any]:
    """Estado do regime classifier — só pares ATIVOS no momento.

    O classifier acumula observações pra todos os símbolos que passam
    pela análise (top N por score), inclusive os que o bot nem chega a
    operar. Pra o painel, filtramos só os pares que estão sendo
    efetivamente operados — união de:
      - pares no trading set atual (config.TRADING_PAIRS)
      - pares com posição aberta agora (known_positions)
    """
    committed_all = dict(getattr(bot, "_regime_committed", {}) or {})
    observations_all = dict(getattr(bot, "_regime_observations", {}) or {})

    active_pairs = set(str(p).upper() for p in (getattr(config, "TRADING_PAIRS", []) or []))
    for pk in (getattr(bot, "known_positions", {}) or {}).keys():
        # known_positions keys são "{SYMBOL}_{SIDE}" — extrai o símbolo
        if isinstance(pk, str) and "_" in pk:
            sym = pk.rsplit("_", 1)[0]
            if sym:
                active_pairs.add(sym.upper())

    committed = {k: v for k, v in committed_all.items() if str(k).upper() in active_pairs}
    observations = {
        k: list(v or [])
        for k, v in observations_all.items()
        if str(k).upper() in active_pairs
    }
    return {
        "committed": committed,
        "observations": observations,
        "enabled": bool(getattr(config, "REGIME_CLASSIFIER_ENABLED", False)),
    }


def _parse_ts(value: Any) -> Optional[datetime]:
    """Parse robusto de timestamp p/ datetime UTC-aware (None se ilegível)."""
    from datetime import timezone
    if value is None:
        return None
    dt = value if isinstance(value, datetime) else None
    if dt is None:
        try:
            dt = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def collect_portfolio_history(bot, limit: int = 200) -> List[Dict[str, Any]]:
    """Série de equity para o gráfico (≤ 600 pontos)."""
    return downsample(_equity_curve(bot, limit), 600)


def max_drawdown(points: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Pior drawdown flutuante da série de equity ({timestamp, equity}): maior
    (pico acumulado − equity), `pct` sobre o pico, `at` = hora do fundo. Só pontos
    após PNL_SINCE_UTC (reset de banca). None sem drawdown."""
    since = pnl_since_ms()
    peak = None
    worst: Optional[Dict[str, Any]] = None
    for p in points:
        ts = _parse_ts(p.get("timestamp"))
        if since and ts is not None and ts.timestamp() * 1000 < since:
            continue
        eq = _safe_float(p.get("equity"))
        peak = eq if peak is None else max(peak, eq)
        dd = peak - eq
        if dd > 0 and (worst is None or dd > worst["usd"]):
            worst = {"usd": round(dd, 2), "pct": round(dd / peak * 100, 2) if peak else 0.0, "at": p.get("timestamp")}
    return worst


def _equity_curve(bot, limit: int) -> List[Dict[str, Any]]:
    """Série completa de equity ({timestamp, equity}), sem downsample.

    Equity de cada ponto = capital + realizado ACUMULADO até aquele instante +
    não-realizado do snapshot — derivado do MESMO realizado do SQLite que o card
    SALDO usa (store.cumulative_realized_pnl). Antes a curva usava o `pnl_total`
    do snapshot, que carrega o realizado do DIA (reseta à meia-noite UTC), então
    o gráfico divergia do card (302 no card, 299 na curva). Agora batem.
    """
    store = getattr(bot, "trade_store", None)
    # A lista em memória guarda 144 snapshots; a tabela portfolio_history do SQLite
    # guarda a vida toda, e o forward test precisa da curva desde o início.
    history: List = []
    if store is not None and hasattr(store, "recent_equity"):
        try:
            history = store.recent_equity(limit) or []
        except Exception:
            history = []
    if not history:
        history = getattr(bot, "portfolio_history", []) or []

    # Trades fechados (exit_at, pnl_net) ordenados — base do realizado acumulado.
    closed: List = []
    if store is not None:
        try:
            for t in store.recent_trades(1000):
                # _row_to_trade só expõe `exit_time` em trade fechado (não há `status`/`exit_at`).
                ts = _parse_ts(t.get("exit_time"))
                if ts is not None:
                    closed.append((ts, _safe_float(t.get("pnl_net"))))
            closed.sort(key=lambda x: x[0])
        except Exception:
            closed = []

    def _cumulative_realized_until(ts: Optional[datetime]) -> float:
        if ts is None:
            return sum(p for _t, p in closed)
        return sum(p for _t, p in closed if _t <= ts)

    out: List[Dict[str, Any]] = []
    for snap in history[-limit:]:
        if not isinstance(snap, dict):
            continue
        balance = _safe_float(snap.get("balance"))
        unrealized = _safe_float(snap.get("pnl_unrealized"))
        snap_ts = _parse_ts(snap.get("timestamp"))
        cum_realized = _cumulative_realized_until(snap_ts)
        # Mesma fórmula do card: testnet simulado soma o realizado acumulado ao
        # cap fixo; em mainnet o wallet já reflete o realizado.
        equity = effective_equity(config, wallet=balance, cumulative_realized=cum_realized, unrealized=unrealized)
        # só o que o gráfico usa: 600 pontos × 7 campos eram 127 KB por poll
        out.append({"timestamp": _iso(snap.get("timestamp")) or snap.get("timestamp"), "equity": round(equity, 4)})
    return out


def downsample(points: List[Any], max_points: int) -> List[Any]:
    """Mantém no máximo max_points, sempre com o primeiro e o último; o Chart.js
    não precisa de mais que isso em 1000px e o JSON fica pequeno."""
    n = len(points)
    if n <= max_points or max_points < 2:
        return points
    step = (n - 1) / (max_points - 1)
    return [points[round(i * step)] for i in range(max_points)]
