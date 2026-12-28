"""
TradeStore — persistência durável de histórico de trades e de equity em SQLite.

Motivação: até aqui `trade_history` e `portfolio_history` viviam dentro do
arquivo de estado JSON, reescrito inteiro a cada save. Dois problemas:

  1. `trade_history` era capado em 500 e `portfolio_history` em 144 — ou seja,
     o histórico LONGO era PERDIDO. Diagnósticos (ex.: bruto vs fees vs net
     em 72 dias / milhares de closes) eram impossíveis a partir do estado.
  2. Os dois arrays incham o JSON que é reescrito a cada ~5-10min na VM Micro.

O TradeStore move esses dois conjuntos para um SQLite local (1 arquivo,
biblioteca stdlib, sem servidor, sem custo). O estado JSON deixa de carregar
os arrays — passa a guardar só estado quente. Os arrays em memória continuam
existindo (janela recente) para os leitores atuais (dashboard), reidratados
do SQLite no boot.

Regras:
- Escritor único (loop principal do bot). Mesmo assim usamos um Lock interno
  + check_same_thread=False para robustez caso algum caller venha de outra
  thread no futuro.
- Falha de escrita NUNCA pode derrubar o trading: os métodos de escrita logam
  e seguem (retornam None/False) em vez de propagar exceção.
- WAL ligado para leitura concorrente futura (dashboard read-only) sem travar
  a escrita do loop.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from .config import config

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    opened_at     TEXT    NOT NULL,
    symbol        TEXT    NOT NULL,
    signal        TEXT,
    side          TEXT    NOT NULL,
    qty           REAL,
    value         REAL,
    entry_price   REAL,
    stop_loss     REAL,
    take_profit   REAL,
    strategy_name TEXT    NOT NULL DEFAULT 'primary',
    strategy_type TEXT,
    double_first  INTEGER NOT NULL DEFAULT 0,
    ai_consultive TEXT,
    exit_at       TEXT,
    exit_price    REAL,
    pnl_gross     REAL,
    pnl_net       REAL,
    fees          REAL,
    close_reason  TEXT,
    status        TEXT    NOT NULL DEFAULT 'open',
    mfe_pct       REAL
);
CREATE INDEX IF NOT EXISTS idx_trades_open_lookup ON trades (symbol, side, status);
CREATE INDEX IF NOT EXISTS idx_trades_exit_at      ON trades (exit_at);
CREATE INDEX IF NOT EXISTS idx_trades_symbol       ON trades (symbol);

CREATE TABLE IF NOT EXISTS portfolio_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_iso         TEXT NOT NULL,
    balance        REAL,
    pnl_realized   REAL,
    pnl_unrealized REAL,
    pnl_total      REAL,
    closed_trades  INTEGER
);
CREATE INDEX IF NOT EXISTS idx_portfolio_ts ON portfolio_history (ts_iso);
"""


def _to_iso(value: Any) -> Optional[str]:
    """Normaliza timestamp (datetime|str|None) p/ ISO em UTC com offset
    ('…+00:00'). Ingênuo = horário LOCAL do processo (é o que datetime.now()
    gravava na VM). Uniforme em UTC, comparar/ordenar como string é correto."""
    if value is None:
        return None
    dt = value
    if not isinstance(dt, datetime):
        try:
            dt = datetime.fromisoformat(str(value))
        except ValueError:
            return str(value)
    return dt.astimezone(timezone.utc).isoformat()


def _tz_offset(tz_offset_hours: Optional[float] = None) -> float:
    if tz_offset_hours is not None:
        return tz_offset_hours
    return float(config.DAILY_PNL_TZ_OFFSET_HOURS or 0.0)


def trading_day_start(now: Optional[datetime] = None) -> datetime:
    """00:00 do dia de trading que contém `now`. ÚNICO limite de "dia" do bot
    (histórico, kill switch, P&L de hoje, metas, card): o fuso de
    DAILY_PNL_TZ_OFFSET_HOURS (0 = UTC, como o income diário da Binance)."""
    tz = timezone(timedelta(hours=_tz_offset()))
    local = (now or datetime.now(timezone.utc)).astimezone(tz)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def pnl_since_ms() -> Optional[int]:
    """Piso do P&L exibido (ms) = PNL_SINCE_UTC (reset de banca); None sem env."""
    if not config.PNL_SINCE_UTC:
        return None
    return int(datetime.fromisoformat(config.PNL_SINCE_UTC.replace("Z", "+00:00")).timestamp() * 1000)


def daily_pnl_start_ms(now: Optional[datetime] = None) -> int:
    """Início da janela do P&L de hoje (ms): 00:00 do dia ou PNL_SINCE_UTC, o que vier depois."""
    return max(int(trading_day_start(now).timestamp() * 1000), pnl_since_ms() or 0)


def trading_day(now: Optional[datetime] = None) -> str:
    return trading_day_start(now).strftime("%Y-%m-%d")


def _parse_dt(value: Any) -> Any:
    """ISO string -> datetime (mantém o que não der parse)."""
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


class TradeStore:
    """Persistência SQLite de trades e snapshots de equity."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.Lock()
        # check_same_thread=False: o Lock serializa; permite acesso de outra
        # thread sem o erro "SQLite objects created in a thread...".
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
            self._ensure_column("trades", "mfe_pct", "REAL")
            self._ensure_column("trades", "mae_pct", "REAL")
            # FUNDING_FEE atribuído pelo reconciliador; já incluso em pnl_net.
            self._ensure_column("trades", "funding", "REAL")
            self._conn.commit()
            self._normalize_legacy_timestamps()
        logger.info("🗃️ TradeStore inicializado em %s", db_path)

    def _ensure_column(self, table: str, column: str, decl: str) -> None:
        """Migração idempotente: ADD COLUMN se ainda não existir (DB antigo).

        CREATE TABLE IF NOT EXISTS não altera tabela já existente, então colunas
        novas precisam deste backfill. Chamado sob self._lock.
        """
        cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def _normalize_legacy_timestamps(self) -> None:
        """Migração idempotente: opened_at/exit_at ingênuos (datetime.now() no
        fuso da VM) -> UTC com offset. Uma transação; em falha, rollback e o DB
        fica como estava. Chamado sob self._lock."""
        try:
            rows = self._conn.execute(
                "SELECT id, opened_at, exit_at FROM trades "
                "WHERE opened_at NOT LIKE '%+00:00' "
                "OR (exit_at IS NOT NULL AND exit_at NOT LIKE '%+00:00')"
            ).fetchall()
            for r in rows:
                self._conn.execute(
                    "UPDATE trades SET opened_at=?, exit_at=? WHERE id=?",
                    (_to_iso(r["opened_at"]), _to_iso(r["exit_at"]), r["id"]),
                )
            self._conn.commit()
            if rows:
                logger.info("🗃️ %d trades com timestamp ingênuo migrados p/ UTC", len(rows))
        except Exception:
            self._conn.rollback()
            logger.exception("🗃️ Falha ao migrar timestamps ingênuos p/ UTC")

    # ------------------------------------------------------------------ write

    def record_open(self, record: Dict[str, Any]) -> Optional[int]:
        """Insere um trade aberto a partir do dict canônico da ledger.

        Retorna o id da linha (ou None em falha — nunca propaga exceção).
        """
        try:
            with self._lock:
                cur = self._conn.execute(
                    """
                    INSERT INTO trades (
                        opened_at, symbol, signal, side, qty, value, entry_price,
                        stop_loss, take_profit, strategy_name, strategy_type,
                        double_first, ai_consultive, status
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'open')
                    """,
                    (
                        _to_iso(record.get("timestamp")),
                        record.get("symbol"),
                        record.get("signal"),
                        record.get("side"),
                        record.get("qty"),
                        record.get("value"),
                        record.get("entry_price"),
                        record.get("stop_loss"),
                        record.get("take_profit"),
                        str(record.get("strategy_name") or "primary"),
                        record.get("strategy_type"),
                        1 if record.get("double_first") else 0,
                        json.dumps(record.get("ai_consultive") or {}),
                    ),
                )
                self._conn.commit()
                return int(cur.lastrowid)
        except Exception:
            logger.exception("🗃️ Falha ao gravar trade aberto no TradeStore")
            return None

    def record_close(
        self,
        *,
        symbol: str,
        side: Optional[str],
        entry_price: Optional[float],
        exit_price: Optional[float],
        exit_at: Optional[str],
        pnl_gross: Optional[float],
        pnl_net: float,
        fees: float,
        close_reason: str,
        strategy_name: str,
        mfe_pct: Optional[float] = None,
        mae_pct: Optional[float] = None,
    ) -> bool:
        """Fecha o trade aberto mais recente (symbol+side) — lookup indexado.

        Espelha a semântica do enrich em memória: pega o último `status='open'`
        com mesmo symbol (e side, quando informado). Se não achar, insere um
        registro close-only (caso: posição vinda de reconciliação sem open).
        """
        exit_at = _to_iso(exit_at or datetime.now(timezone.utc))
        try:
            with self._lock:
                if side is not None:
                    row = self._conn.execute(
                        "SELECT id FROM trades WHERE symbol=? AND side=? AND status='open' "
                        "ORDER BY id DESC LIMIT 1",
                        (symbol, side),
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        "SELECT id FROM trades WHERE symbol=? AND status='open' "
                        "ORDER BY id DESC LIMIT 1",
                        (symbol,),
                    ).fetchone()

                if row is not None:
                    self._conn.execute(
                        """
                        UPDATE trades
                           SET exit_at=?, exit_price=?, pnl_gross=?, pnl_net=?,
                               fees=?, close_reason=?, mfe_pct=?, mae_pct=?, status='closed'
                         WHERE id=?
                        """,
                        (exit_at, exit_price, pnl_gross, pnl_net, fees,
                         close_reason, mfe_pct, mae_pct, row["id"]),
                    )
                else:
                    # Close-only: não havia open correspondente.
                    self._conn.execute(
                        """
                        INSERT INTO trades (
                            opened_at, symbol, side, entry_price, strategy_name,
                            exit_at, exit_price, pnl_gross, pnl_net, fees,
                            close_reason, mfe_pct, mae_pct, status
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'closed')
                        """,
                        (exit_at, symbol, side or "", entry_price,
                         str(strategy_name or "primary"), exit_at, exit_price,
                         pnl_gross, pnl_net, fees, close_reason, mfe_pct, mae_pct),
                    )
                self._conn.commit()
                return True
        except Exception:
            logger.exception("🗃️ Falha ao gravar fechamento no TradeStore")
            return False

    def is_duplicate_close(
        self,
        *,
        symbol: str,
        side: Optional[str],
        entry_price: Optional[float],
    ) -> bool:
        """True quando este fechamento já foi registrado (re-processamento).

        Assinatura de duplicata: NÃO há linha `open` para (symbol[, side]) — ou
        seja, nada a fechar — MAS já existe uma linha `closed` com o mesmo
        entry_price. Distingue de reconciliação legítima (close-only sem open),
        que não casa o entry_price de nenhum closed anterior.

        Usado como guarda de idempotência: um restart na janela entre registrar
        o fechamento e remover de known_positions faz o monitor re-disparar o
        mesmo close. O store persistido é a fonte de verdade que sobrevive ao
        restart. Fail-open: em erro, retorna False (não perde close legítimo).
        """
        if entry_price is None:
            return False
        try:
            with self._lock:
                if side is not None:
                    has_open = self._conn.execute(
                        "SELECT 1 FROM trades WHERE symbol=? AND side=? AND status='open' LIMIT 1",
                        (symbol, side),
                    ).fetchone()
                else:
                    has_open = self._conn.execute(
                        "SELECT 1 FROM trades WHERE symbol=? AND status='open' LIMIT 1",
                        (symbol,),
                    ).fetchone()
                if has_open is not None:
                    return False  # há um open para fechar → fechamento legítimo
                if side is not None:
                    dup = self._conn.execute(
                        "SELECT 1 FROM trades WHERE symbol=? AND side=? AND status='closed' "
                        "AND entry_price=? LIMIT 1",
                        (symbol, side, entry_price),
                    ).fetchone()
                else:
                    dup = self._conn.execute(
                        "SELECT 1 FROM trades WHERE symbol=? AND status='closed' "
                        "AND entry_price=? LIMIT 1",
                        (symbol, entry_price),
                    ).fetchone()
                return dup is not None
        except Exception:
            logger.exception("🗃️ Falha ao checar duplicata de fechamento")
            return False

    def record_equity(self, snapshot: Dict[str, Any]) -> bool:
        """Persiste um snapshot de equity."""
        try:
            with self._lock:
                self._conn.execute(
                    """
                    INSERT INTO portfolio_history (
                        ts_iso, balance, pnl_realized, pnl_unrealized,
                        pnl_total, closed_trades
                    ) VALUES (?,?,?,?,?,?)
                    """,
                    (
                        _to_iso(snapshot.get("timestamp")),
                        snapshot.get("balance"),
                        snapshot.get("pnl_realized"),
                        snapshot.get("pnl_unrealized"),
                        snapshot.get("pnl_total"),
                        int(snapshot.get("closed_trades", 0) or 0),
                    ),
                )
                self._conn.commit()
                return True
        except Exception:
            logger.exception("🗃️ Falha ao gravar snapshot de equity no TradeStore")
            return False

    # ------------------------------------------------------------------- read

    def recent_trades(self, limit: int = 500) -> List[Dict[str, Any]]:
        """Últimos N trades em ordem cronológica (mais antigo -> mais novo).

        Retorna dicts no MESMO formato do `trade_history` em memória, para os
        leitores atuais (dashboard) não mudarem.
        """
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
        except Exception:
            logger.exception("🗃️ Falha ao ler trades recentes do TradeStore")
            return []

        out: List[Dict[str, Any]] = [self._row_to_trade(r) for r in rows]
        out.reverse()  # cronológico
        return out

    def recent_equity(self, limit: int = 144) -> List[Dict[str, Any]]:
        """Últimos N snapshots em ordem cronológica, formato do snapshot in-memory."""
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM portfolio_history ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        except Exception:
            logger.exception("🗃️ Falha ao ler equity recente do TradeStore")
            return []

        out = [
            {
                "timestamp": _parse_dt(r["ts_iso"]),
                "balance": r["balance"],
                "pnl_realized": r["pnl_realized"],
                "pnl_unrealized": r["pnl_unrealized"],
                "pnl_total": r["pnl_total"],
                "closed_trades": r["closed_trades"],
            }
            for r in rows
        ]
        out.reverse()
        return out

    def cumulative_realized_pnl(self) -> float:
        """Soma de pnl_net de TODOS os trades fechados (realizado acumulado).

        Fonte durável e cumulativa do progresso do bot — não zera na virada do
        dia (diferente do realizado diário da Binance). Usado no saldo/P&L total
        do dashboard.
        """
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT COALESCE(SUM(pnl_net), 0) FROM trades WHERE status='closed'"
                ).fetchone()
            return float(row[0] or 0.0) if row else 0.0
        except Exception:
            logger.exception("🗃️ Falha ao somar pnl realizado acumulado")
            return 0.0

    @staticmethod
    def _local_day_sql(tz_offset_hours: Optional[float]) -> tuple[str, list]:
        """(expr_sql, params) p/ o dia de trading a partir de exit_at (UTC).

        Com offset, desloca via SQLite `datetime(exit_at, '±N hours')` e cai pra
        substr cru se o parse falhar. Sem offset, usa substr direto (UTC).
        None = DAILY_PNL_TZ_OFFSET_HOURS.
        """
        tz_offset_hours = _tz_offset(tz_offset_hours)
        if not tz_offset_hours:
            return "substr(exit_at, 1, 10)", []
        mod = f"{tz_offset_hours:+g} hours"
        return (
            "COALESCE(substr(datetime(exit_at, ?), 1, 10), substr(exit_at, 1, 10))",
            [mod],
        )

    def realized_pnl_today(
        self, day: Optional[str] = None, tz_offset_hours: Optional[float] = None
    ) -> float:
        """Soma de pnl_net dos trades fechados HOJE (no fuso local), do TradeStore.

        MESMA fonte da coluna "P&L DO DIA" do dashboard (daily_pnl_history) e do
        "P&L TOTAL" (cumulative_realized_pnl). O dia segue `tz_offset_hours` (0 =
        UTC; -3 = Brasília) p/ casar com o "Realizados de Hoje" do app da Binance.

        day: data 'YYYY-MM-DD' a consultar; default = hoje no fuso local.
        """
        if day is None:
            tz = timezone(timedelta(hours=_tz_offset(tz_offset_hours)))
            day = datetime.now(tz).strftime("%Y-%m-%d")
        day_expr, params = self._local_day_sql(tz_offset_hours)
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT COALESCE(SUM(pnl_net), 0) FROM trades "
                    "WHERE status='closed' AND exit_at IS NOT NULL "
                    f"AND {day_expr} = ?",
                    [*params, day],
                ).fetchone()
            return float(row[0] or 0.0) if row else 0.0
        except Exception:
            logger.exception("🗃️ Falha ao somar pnl realizado de hoje")
            return 0.0

    def realized_curve(self, limit: int = 6) -> List[Dict[str, Any]]:
        """Curva do realizado ACUMULADO (net) ponto a ponto por trade fechado.

        Cada ponto: {'exit_at': iso, 'cum_pnl': soma de pnl_net até aquele trade
        (inclusive)}. O último ponto é, por construção, igual a
        cumulative_realized_pnl() — então o histórico do card EVOLUÇÃO fecha com
        o "Realizado" do topo (mesma fonte SQLite, net de taxas).

        Substitui a antiga série baseada no income DIÁRIO da Binance (que incluía
        taxas/funding com baseline e divergia do topo). Ordena por exit_at — todos
        normalizados p/ UTC com offset (_to_iso), então a ordem é coerente.

        Retorna os últimos `limit` pontos (a soma acumulada ainda reflete TODOS os
        trades anteriores, não só os exibidos).
        """
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT exit_at, pnl_net FROM trades "
                    "WHERE status='closed' AND exit_at IS NOT NULL "
                    "ORDER BY exit_at ASC, id ASC"
                ).fetchall()
        except Exception:
            logger.exception("🗃️ Falha ao montar curva de realizado")
            return []

        running = 0.0
        curve: List[Dict[str, Any]] = []
        for r in rows:
            running += float(r["pnl_net"] or 0.0)
            curve.append({"exit_at": r["exit_at"], "cum_pnl": running})
        if limit and limit > 0:
            return curve[-limit:]
        return curve

    def first_opened_at(self, strategy_type: str) -> Optional[str]:
        """opened_at (ISO) do 1º trade de uma estratégia, ou None."""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT MIN(opened_at) FROM trades WHERE strategy_type=?", (strategy_type,)
                ).fetchone()
            return str(row[0]) if row and row[0] else None
        except Exception:
            logger.exception("🗃️ Falha ao obter 1º trade da estratégia")
            return None

    def last_opened_at(self, symbol: str, strategy_type: str) -> Optional[str]:
        """opened_at (ISO UTC) do trade mais recente de symbol nessa estratégia, ou None."""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT MAX(opened_at) FROM trades WHERE symbol=? AND strategy_type=?",
                    (symbol, strategy_type),
                ).fetchone()
            return str(row[0]) if row and row[0] else None
        except Exception:
            logger.exception("🗃️ Falha ao ler último trade do símbolo")
            return None

    def open_strategy_type(self, symbol: str, side: str) -> Optional[str]:
        """strategy_type do trade aberto mais recente de symbol+side, ou None."""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT strategy_type FROM trades WHERE symbol=? AND side=? AND status='open' "
                    "ORDER BY id DESC LIMIT 1",
                    (symbol, side),
                ).fetchone()
            return str(row[0]) if row and row[0] else None
        except Exception:
            logger.exception("🗃️ Falha ao ler strategy_type do trade aberto")
            return None

    def first_trade_time_ms(self) -> Optional[int]:
        """Epoch ms do trade mais antigo (MIN opened_at), ou None se vazio.

        Âncora do "período atual" de tracking: usada pra alinhar funding/comissão
        acumulados ao MESMO intervalo do P&L realizado acumulado (que recomeça
        quando o DB é resetado). Sem isso, o income da Binance traria a vida
        toda da conta, destoando do saldo pós-reset.
        """
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT MIN(opened_at) FROM trades"
                ).fetchone()
            if not row or not row[0]:
                return None
            return int(datetime.fromisoformat(str(row[0])).timestamp() * 1000)
        except Exception:
            logger.exception("🗃️ Falha ao obter timestamp do primeiro trade")
            return None

    def daily_pnl_history(
        self, limit: int = 90, tz_offset_hours: Optional[float] = None
    ) -> List[Dict[str, Any]]:
        """P&L agregado por dia (no fuso local) dos trades fechados, cronológico.

        Agrega por dia: nº de trades, wins, net, fees, win_rate e o acumulado
        corrido (`cumulative`). Base da tabela de histórico diário do dashboard.
        O dia segue `tz_offset_hours` (0 = UTC; -3 = Brasília) p/ casar com o app
        da Binance. O acumulado é computado sobre TODOS os dias e só então o
        resultado é cortado nos últimos `limit`, então fica correto mesmo com o
        corte.
        """
        day_expr, params = self._local_day_sql(tz_offset_hours)
        try:
            with self._lock:
                rows = self._conn.execute(
                    f"""
                    SELECT {day_expr}                                   AS day,
                           COUNT(*)                                     AS trades,
                           SUM(CASE WHEN pnl_net > 0 THEN 1 ELSE 0 END) AS wins,
                           COALESCE(SUM(pnl_net), 0)                    AS net,
                           COALESCE(SUM(fees), 0)                       AS fees
                      FROM trades
                     WHERE status='closed' AND exit_at IS NOT NULL
                     GROUP BY day
                     ORDER BY day
                    """,
                    params,
                ).fetchall()
        except Exception:
            logger.exception("🗃️ Falha ao agregar P&L diário")
            return []

        out: List[Dict[str, Any]] = []
        cumulative = 0.0
        for r in rows:
            net = float(r["net"] or 0.0)
            cumulative += net
            trades = int(r["trades"] or 0)
            wins = int(r["wins"] or 0)
            out.append({
                "day": r["day"],
                "trades": trades,
                "wins": wins,
                "losses": trades - wins,
                "win_rate": round(wins / trades * 100.0, 1) if trades else 0.0,
                "net": round(net, 4),
                "fees": round(float(r["fees"] or 0.0), 4),
                "cumulative": round(cumulative, 4),
            })
        return out[-int(limit):] if limit else out

    def closed_trades_since(self, lookback_hours: float = 48.0) -> List[Dict[str, Any]]:
        """Trades FECHADOS com exit_at nas últimas `lookback_hours` (p/ reconciliação).

        Retorna os campos necessários p/ casar com o income da Binance e corrigir
        o P&L (id, symbol, side, opened_at, exit_at, qty, entry_price, pnl_*).
        """
        cutoff = _to_iso(datetime.now(timezone.utc) - timedelta(hours=lookback_hours))
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, symbol, side, opened_at, exit_at, qty, entry_price, "
                    "       pnl_net, pnl_gross, fees, funding "
                    "  FROM trades "
                    " WHERE status='closed' AND exit_at IS NOT NULL AND exit_at >= ? "
                    " ORDER BY exit_at ASC",
                    (cutoff,),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            logger.exception("🗃️ Falha ao ler trades fechados recentes")
            return []

    def update_trade_pnl(
        self,
        trade_id: int,
        *,
        pnl_gross: float,
        fees: float,
        pnl_net: float,
        funding: Optional[float] = None,
        exit_price: Optional[float] = None,
    ) -> bool:
        """Corrige o P&L de um trade fechado (reconciliação com a Binance).

        pnl_net = pnl_gross − fees + funding. funding/exit_price só são
        sobrescritos quando fornecidos (COALESCE). Idempotente: reaplicar os
        mesmos valores é no-op efetivo.
        """
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE trades SET pnl_gross=?, fees=?, pnl_net=?, "
                    "funding=COALESCE(?, funding), exit_price=COALESCE(?, exit_price) WHERE id=?",
                    (pnl_gross, fees, pnl_net, funding, exit_price, trade_id),
                )
                self._conn.commit()
            return True
        except Exception:
            logger.exception(f"🗃️ Falha ao atualizar P&L do trade {trade_id}")
            return False

    def pnl_analysis(
        self, since_utc: Optional[str] = None, tz_offset_hours: Optional[float] = None
    ) -> Dict[str, Any]:
        """Agregados de P&L dos trades FECHADOS — base do painel "Análise P&L".

        Retorna (todos derivados de pnl_net, líquido de taxas):
          total_profit  : soma dos pnl_net positivos (ganhos)
          total_loss    : soma dos pnl_net negativos (perdas, valor negativo)
          net_pnl       : total_profit + total_loss
          trades        : nº de trades fechados
          wins / losses / breakeven : contagem por sinal de pnl_net
          win_rate      : wins / trades * 100
          avg_profit    : total_profit / wins
          avg_loss      : total_loss / losses (negativo)
          profit_loss_ratio : avg_profit / |avg_loss| (0 se não há perdas)
          trading_volume    : soma do notional (value) dos trades fechados
          winning_days / losing_days / breakeven_days : dias por sinal do net diário

        since_utc: 'YYYY-MM-DD' opcional pra limitar ao período (exit_at >= data).
        """
        where = "status='closed' AND exit_at IS NOT NULL"
        params: tuple = ()
        if since_utc:
            where += " AND substr(exit_at, 1, 10) >= ?"
            params = (since_utc,)
        try:
            with self._lock:
                row = self._conn.execute(
                    f"""
                    SELECT
                        COUNT(*)                                              AS trades,
                        SUM(CASE WHEN pnl_net > 0 THEN 1 ELSE 0 END)          AS wins,
                        SUM(CASE WHEN pnl_net < 0 THEN 1 ELSE 0 END)          AS losses,
                        SUM(CASE WHEN pnl_net = 0 THEN 1 ELSE 0 END)          AS breakeven,
                        COALESCE(SUM(CASE WHEN pnl_net > 0 THEN pnl_net END), 0) AS total_profit,
                        COALESCE(SUM(CASE WHEN pnl_net < 0 THEN pnl_net END), 0) AS total_loss,
                        COALESCE(SUM(pnl_net), 0)                             AS net_pnl,
                        COALESCE(SUM(value), 0)                               AS trading_volume
                      FROM trades
                     WHERE {where}
                    """,
                    params,
                ).fetchone()
        except Exception:
            logger.exception("🗃️ Falha ao agregar análise de P&L")
            row = None

        trades = int(row["trades"] or 0) if row else 0
        wins = int(row["wins"] or 0) if row else 0
        losses = int(row["losses"] or 0) if row else 0
        breakeven = int(row["breakeven"] or 0) if row else 0
        total_profit = float(row["total_profit"] or 0.0) if row else 0.0
        total_loss = float(row["total_loss"] or 0.0) if row else 0.0
        net_pnl = float(row["net_pnl"] or 0.0) if row else 0.0
        trading_volume = float(row["trading_volume"] or 0.0) if row else 0.0

        avg_profit = total_profit / wins if wins else 0.0
        avg_loss = total_loss / losses if losses else 0.0
        pl_ratio = (avg_profit / abs(avg_loss)) if avg_loss else 0.0

        # Dias ganhos/perdas/breakeven — reusa o net diário já agregado (mesmo fuso).
        daily = self.daily_pnl_history(limit=0, tz_offset_hours=tz_offset_hours)
        if since_utc:
            daily = [d for d in daily if d["day"] >= since_utc]
        winning_days = sum(1 for d in daily if d["net"] > 0)
        losing_days = sum(1 for d in daily if d["net"] < 0)
        breakeven_days = sum(1 for d in daily if d["net"] == 0)

        return {
            "trades": trades,
            "wins": wins,
            "losses": losses,
            "breakeven": breakeven,
            "win_rate": round(wins / trades * 100.0, 2) if trades else 0.0,
            "total_profit": round(total_profit, 4),
            "total_loss": round(total_loss, 4),
            "net_pnl": round(net_pnl, 4),
            "avg_profit": round(avg_profit, 4),
            "avg_loss": round(avg_loss, 4),
            "profit_loss_ratio": round(pl_ratio, 2),
            "trading_volume": round(trading_volume, 2),
            "winning_days": winning_days,
            "losing_days": losing_days,
            "breakeven_days": breakeven_days,
        }

    def pnl_by_symbol(self) -> List[Dict[str, Any]]:
        """P&L líquido acumulado por símbolo (trades fechados), do maior |valor|
        pro menor, com quantos fecharam no lucro (`wins`). Base da viz "P&L por moeda" e do
        "Sua moeda" do Resumo de agora no dashboard."""
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT symbol, COALESCE(SUM(pnl_net),0) AS net, COUNT(*) AS trades, "
                    "COALESCE(SUM(CASE WHEN pnl_net > 0 THEN 1 ELSE 0 END),0) AS wins "
                    "FROM trades WHERE status='closed' GROUP BY symbol"
                ).fetchall()
        except Exception:
            logger.exception("🗃️ Falha ao agregar P&L por símbolo")
            return []
        out = [
            {
                "symbol": r["symbol"],
                "net": round(float(r["net"] or 0.0), 4),
                "trades": int(r["trades"] or 0),
                "wins": int(r["wins"] or 0),
            }
            for r in rows
        ]
        out.sort(key=lambda d: abs(d["net"]), reverse=True)
        return out

    def mfe_distribution(self, edges: Optional[List[float]] = None) -> Dict[str, Any]:
        """Histograma da Maximum Favorable Excursion (mfe_pct) dos trades fechados.

        edges: limites dos buckets em % (ex.: [0.25,0.5,0.75,1.0,1.5]). Retorna
        labels, counts (1 bucket a mais que edges, p/ "acima do último"), avg e n
        (trades com MFE medido). Base da viz "até onde os trades vão" — calibra o
        gatilho do trailing com dado, não com impressão."""
        if not edges:
            edges = [0.25, 0.5, 0.75, 1.0, 1.5]
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT mfe_pct FROM trades "
                    "WHERE status='closed' AND mfe_pct IS NOT NULL"
                ).fetchall()
        except Exception:
            logger.exception("🗃️ Falha ao ler MFE para distribuição")
            rows = []
        vals = [float(r["mfe_pct"]) for r in rows if r["mfe_pct"] is not None]
        counts = [0] * (len(edges) + 1)
        for v in vals:
            placed = False
            for i, e in enumerate(edges):
                if v < e:
                    counts[i] += 1
                    placed = True
                    break
            if not placed:
                counts[-1] += 1
        labels: List[str] = []
        prev = 0.0
        for e in edges:
            labels.append(f"{prev:g}-{e:g}")
            prev = e
        labels.append(f"{prev:g}+")
        avg = round(sum(vals) / len(vals), 4) if vals else 0.0
        return {"labels": labels, "counts": counts, "edges": edges, "avg": avg, "n": len(vals)}

    def count_trades(self) -> int:
        try:
            with self._lock:
                return int(
                    self._conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
                )
        except Exception:
            logger.exception("🗃️ Falha ao contar trades no TradeStore")
            return 0

    def count_closed_trades(self) -> int:
        """Conta só os trades FECHADOS (status='closed') — fonte de verdade do
        contador exibido no dashboard, em vez do contador em memória que pode
        ficar dessincronizado dos fechamentos server-side."""
        try:
            with self._lock:
                return int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM trades WHERE status = 'closed'"
                    ).fetchone()[0]
                )
        except Exception:
            logger.exception("🗃️ Falha ao contar trades fechados no TradeStore")
            return 0

    def closed_trades(self, strategy_type: Optional[str] = None, limit: int = 2000) -> List[Dict[str, Any]]:
        """Trades FECHADOS com todas as colunas (stop_loss, qty, value, funding...),
        em ordem de saída. Base do painel do forward test (R-múltiplos, calendário).
        strategy_type=None traz todas as estratégias."""
        where = "status='closed' AND exit_at IS NOT NULL"
        params: list = []
        if strategy_type:
            where += " AND strategy_type = ?"
            params.append(strategy_type)
        try:
            with self._lock:
                rows = self._conn.execute(
                    f"SELECT * FROM trades WHERE {where} ORDER BY exit_at ASC, id ASC LIMIT ?",
                    [*params, int(limit)],
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            logger.exception("🗃️ Falha ao ler trades fechados")
            return []

    def open_trades(self) -> List[Dict[str, Any]]:
        """Trades ainda ABERTOS (status='open'), todas as colunas, em ordem de abertura."""
        try:
            with self._lock:
                rows = self._conn.execute("SELECT * FROM trades WHERE status='open' ORDER BY opened_at ASC, id ASC").fetchall()
            return [dict(r) for r in rows]
        except Exception:
            logger.exception("🗃️ Falha ao ler trades abertos")
            return []

    def count_closed_since(self, start: Any) -> int:
        """Fechados com exit_at >= start (datetime ou ISO; normalizado p/ UTC)."""
        try:
            with self._lock:
                return int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM trades WHERE status = 'closed' AND exit_at >= ?",
                        (_to_iso(start),),
                    ).fetchone()[0]
                )
        except Exception:
            logger.exception("🗃️ Falha ao contar trades fechados desde %s", start)
            return 0

    def closed_trade_counters(self) -> Dict[str, int]:
        """Contadores de fechados derivados do SQLite (fonte de verdade):
        {closed, wins, losses}. win = pnl_net > 0 (mesma definição do ledger).
        Usado pra ANCORAR os contadores em memória no startup — imuniza contra
        drift quando um crash/kill ocorre entre o write no SQLite e o save do
        state (o guard de idempotência então barra o re-incremento)."""
        try:
            with self._lock:
                closed = int(self._conn.execute(
                    "SELECT COUNT(*) FROM trades WHERE status = 'closed'"
                ).fetchone()[0])
                wins = int(self._conn.execute(
                    "SELECT COUNT(*) FROM trades WHERE status = 'closed' AND pnl_net > 0"
                ).fetchone()[0])
            return {"closed": closed, "wins": wins, "losses": max(0, closed - wins)}
        except Exception:
            logger.exception("🗃️ Falha ao derivar contadores de fechados")
            return {"closed": 0, "wins": 0, "losses": 0}

    def closed_trade_totals(self) -> Dict[str, float]:
        """Somas dos fechados {win_total, loss_total, fees}, mesma regra do ledger
        (win = pnl_net > 0; o resto soma em loss_total). Ancora os contadores no startup."""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT COALESCE(SUM(CASE WHEN pnl_net > 0 THEN pnl_net END), 0), "
                    "       COALESCE(SUM(CASE WHEN pnl_net <= 0 THEN pnl_net END), 0), "
                    "       COALESCE(SUM(fees), 0) "
                    "  FROM trades WHERE status = 'closed'"
                ).fetchone()
            return {"win_total": float(row[0]), "loss_total": float(row[1]), "fees": float(row[2])}
        except Exception:
            logger.exception("🗃️ Falha ao derivar totais de fechados")
            return {"win_total": 0.0, "loss_total": 0.0, "fees": 0.0}

    def count_equity(self) -> int:
        try:
            with self._lock:
                return int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM portfolio_history"
                    ).fetchone()[0]
                )
        except Exception:
            logger.exception("🗃️ Falha ao contar equity no TradeStore")
            return 0

    def reset(self) -> Dict[str, int]:
        """Apaga TODO o histórico durável: trades + portfolio_history.

        Usado pelo reset do bot (scripts/reset_bot_state.py). Sem isso o reset
        zerava só o JSON e o dashboard continuava mostrando o histórico antigo
        (o acumulado/histórico por dia vêm do TradeStore). Retorna as contagens
        removidas. Faz VACUUM para recuperar espaço.
        """
        removed = {"trades": 0, "equity": 0}
        try:
            with self._lock:
                removed["trades"] = int(
                    self._conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
                )
                removed["equity"] = int(
                    self._conn.execute("SELECT COUNT(*) FROM portfolio_history").fetchone()[0]
                )
                self._conn.execute("DELETE FROM trades")
                self._conn.execute("DELETE FROM portfolio_history")
                try:
                    self._conn.execute(
                        "DELETE FROM sqlite_sequence WHERE name IN ('trades','portfolio_history')"
                    )
                except Exception:
                    pass  # sqlite_sequence só existe se houve AUTOINCREMENT
                self._conn.commit()
                self._conn.execute("VACUUM")  # fora da transação (após commit)
        except Exception:
            logger.exception("🗃️ Falha ao resetar TradeStore")
        return removed

    # -------------------------------------------------------------- migration

    def migrate_from_state(
        self,
        trade_history: Optional[List[Dict[str, Any]]],
        portfolio_history: Optional[List[Dict[str, Any]]],
    ) -> bool:
        """Importa os arrays do estado JSON legado para o SQLite (one-shot).

        Idempotente: só importa cada tabela se estiver vazia. Retorna True se
        importou algo.
        """
        imported = False
        try:
            if trade_history and self.count_trades() == 0:
                with self._lock:
                    for rec in trade_history:
                        if not isinstance(rec, dict):
                            continue
                        closed = rec.get("exit_price") is not None
                        self._conn.execute(
                            """
                            INSERT INTO trades (
                                opened_at, symbol, signal, side, qty, value,
                                entry_price, stop_loss, take_profit, strategy_name,
                                strategy_type, double_first, ai_consultive,
                                exit_at, exit_price, pnl_gross, pnl_net, fees,
                                close_reason, status
                            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                            """,
                            (
                                _to_iso(rec.get("timestamp")),
                                rec.get("symbol"),
                                rec.get("signal"),
                                rec.get("side"),
                                rec.get("qty"),
                                rec.get("value"),
                                rec.get("entry_price"),
                                rec.get("stop_loss"),
                                rec.get("take_profit"),
                                str(rec.get("strategy_name") or "primary"),
                                rec.get("strategy_type"),
                                1 if rec.get("double_first") else 0,
                                json.dumps(rec.get("ai_consultive") or {}),
                                _to_iso(rec.get("exit_time")),
                                rec.get("exit_price"),
                                rec.get("pnl_gross"),
                                rec.get("pnl_net"),
                                rec.get("fees"),
                                rec.get("close_reason"),
                                "closed" if closed else "open",
                            ),
                        )
                    self._conn.commit()
                imported = True
                logger.info(
                    "🗃️ Migrados %d trades do estado JSON para o TradeStore",
                    len(trade_history),
                )

            if portfolio_history and self.count_equity() == 0:
                with self._lock:
                    for snap in portfolio_history:
                        if not isinstance(snap, dict):
                            continue
                        self._conn.execute(
                            """
                            INSERT INTO portfolio_history (
                                ts_iso, balance, pnl_realized, pnl_unrealized,
                                pnl_total, closed_trades
                            ) VALUES (?,?,?,?,?,?)
                            """,
                            (
                                _to_iso(snap.get("timestamp")),
                                snap.get("balance"),
                                snap.get("pnl_realized"),
                                snap.get("pnl_unrealized"),
                                snap.get("pnl_total"),
                                int(snap.get("closed_trades", 0) or 0),
                            ),
                        )
                    self._conn.commit()
                imported = True
                logger.info(
                    "🗃️ Migrados %d snapshots de equity para o TradeStore",
                    len(portfolio_history),
                )
        except Exception:
            logger.exception("🗃️ Falha na migração do estado JSON para o TradeStore")

        return imported

    # ----------------------------------------------------------------- helpers

    @staticmethod
    def _row_to_trade(r: sqlite3.Row) -> Dict[str, Any]:
        """Mapeia uma linha de `trades` para o dict do trade_history in-memory."""
        try:
            ai = json.loads(r["ai_consultive"]) if r["ai_consultive"] else {}
        except (ValueError, TypeError):
            ai = {}
        rec: Dict[str, Any] = {
            "timestamp": r["opened_at"],
            "symbol": r["symbol"],
            "signal": r["signal"],
            "side": r["side"],
            "qty": r["qty"],
            "value": r["value"],
            "entry_price": r["entry_price"],
            "stop_loss": r["stop_loss"],
            "take_profit": r["take_profit"],
            "strategy_name": r["strategy_name"],
            "strategy_type": r["strategy_type"],
            "double_first": bool(r["double_first"]),
            "ai_consultive": ai,
        }
        if r["status"] == "closed" or r["exit_price"] is not None:
            rec.update(
                {
                    "exit_price": r["exit_price"],
                    "exit_time": r["exit_at"],
                    "pnl_gross": r["pnl_gross"],
                    "pnl_net": r["pnl_net"],
                    "fees": r["fees"],
                    "close_reason": r["close_reason"],
                    "mfe_pct": (r["mfe_pct"] if "mfe_pct" in r.keys() else None),
                    "mae_pct": (r["mae_pct"] if "mae_pct" in r.keys() else None),
                }
            )
        return rec

    def close(self) -> None:
        try:
            with self._lock:
                self._conn.close()
        except Exception:
            logger.exception("🗃️ Falha ao fechar o TradeStore")
