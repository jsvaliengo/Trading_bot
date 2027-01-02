"""
BotStatePersistence — (de)serialização do estado do bot <-> payload do state JSON.

Extraído de bot.py (Fase 2, slice A). Agrupa o mapeamento PURO entre os
atributos do TradingBot e o dict persistido no state file. Deliberadamente
NÃO faz:
- I/O de arquivo (responsabilidade do StateManager);
- chamadas a exchange/TradeStore/Binance (orquestração fica em bot.load_state,
  que mistura baseline diário, rollover de dia UTC e migração do store).

O objetivo é encolher o bot.py e isolar um seam testável: dado o bot, produz o
payload; dado o dict bruto do state, normaliza known_positions.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .config import config
from .trade_store import trading_day

# Marcador do update_server.sh (epoch em segundos) no RUNTIME_DIR da conta: "este stop é um deploy".
DEPLOY_RESUME_MARKER = "deploy_resume.lock"
STANDBY_READY_FILE = "standby.ready"   # pid do processo novo do deploy esperando o lock de motor
DEPLOY_RESUME_MAX_AGE_S = 15 * 60
_CLOCK_SKEW_S = 60


def deploy_resume_paused(state: Any, marker_ts: Optional[float], now: float) -> Optional[bool]:
    """`paused` salvo se o boot vem de um deploy limpo e recente; None = seguir START_PAUSED.

    Exige: marcador recente, estado gravado pelo stop() gracioso (clean_shutdown) DEPOIS do
    marcador e `saved_at` (UTC) recente. Qualquer dúvida → None (volta pausado como antes).
    """
    if marker_ts is None or not isinstance(state, dict):
        return None
    if state.get("clean_shutdown") is not True or not isinstance(state.get("paused"), bool):
        return None
    try:
        saved = datetime.fromisoformat(str(state.get("saved_at")))
    except ValueError:
        return None
    if saved.tzinfo is None:   # saved_at antigo (hora local sem fuso): não dá p/ comparar com segurança
        return None
    saved_ts = saved.timestamp()
    if not -_CLOCK_SKEW_S <= now - marker_ts <= DEPLOY_RESUME_MAX_AGE_S:
        return None
    if not -_CLOCK_SKEW_S <= now - saved_ts <= DEPLOY_RESUME_MAX_AGE_S:
        return None
    if saved_ts < marker_ts - _CLOCK_SKEW_S:   # parada limpa de antes deste deploy (este pode ter sido SIGKILL)
        return None
    return state["paused"]


class BotStatePersistence:
    """Mapeia estado do bot para/de o payload JSON do state file."""

    def __init__(self, bot):
        self._bot = bot

    # --------------------------------------------------------------- known_positions

    @staticmethod
    def serialize_known_positions(known_positions: Any) -> Dict[str, Any]:
        """
        Converte known_positions para forma serializável em JSON.
        O único campo não-JSON-nativo é last_seen (datetime) → ISO string.
        """
        out: Dict[str, Any] = {}
        for key, payload in (known_positions or {}).items():
            if not isinstance(payload, dict):
                continue
            entry = dict(payload)
            # datetimes → ISO. entry_time DEVE persistir: sem ele, o fechamento
            # server-side não tem janela p/ o income e somava o histórico do par
            # (#196). last_seen é volátil mas também serializado.
            for field in ('last_seen', 'entry_time'):
                value = entry.get(field)
                if isinstance(value, datetime):
                    entry[field] = value.isoformat()
            out[key] = entry
        return out

    @staticmethod
    def deserialize_known_positions(raw: Any) -> Dict[str, Any]:
        """Desserializa known_positions do state (last_seen ISO → datetime)."""
        if not isinstance(raw, dict):
            return {}
        out: Dict[str, Any] = {}
        for key, payload in raw.items():
            if not isinstance(payload, dict):
                continue
            entry = dict(payload)
            for field in ('last_seen', 'entry_time'):
                value = entry.get(field)
                if isinstance(value, str):
                    try:
                        entry[field] = datetime.fromisoformat(value)
                    except ValueError:
                        entry[field] = datetime.now() if field == 'last_seen' else None
            out[key] = entry
        return out

    # ----------------------------------------------------------------- build payload

    def build_payload(self) -> Dict[str, Any]:
        """Monta payload serializável para persistência de estado.

        `trade_history` e `portfolio_history` NÃO entram aqui — moram no
        TradeStore (SQLite), que guarda o histórico COMPLETO. O state JSON só
        carrega estado quente (contadores, posições, peaks). Ver trade_store.py.
        """
        bot = self._bot
        return {
            'version': '1.9',  # trade_history/portfolio_history movidos p/ SQLite (trade_store)
            'saved_at': datetime.now(timezone.utc).isoformat(),
            'clean_shutdown': bool(getattr(bot, '_clean_shutdown', False)),   # só o stop() gracioso grava True
            'start_time': bot.start_time.isoformat() if isinstance(bot.start_time, datetime) else bot.start_time,
            'initial_capital': bot.initial_capital,
            'paused': bool(getattr(bot, 'paused', False)),   # lido pelo painel da conta (WorkerAccount)
            'closed_trades_count': bot.closed_trades_count,
            'total_pnl': bot.total_pnl,
            'daily_realized_pnl': bot.daily_realized_pnl,
            'daily_date': trading_day(),
            'pnl_by_symbol': bot.pnl_by_symbol,
            'trades_win_count': bot.trades_win_count,
            'trades_loss_count': bot.trades_loss_count,
            'trades_win_total': bot.trades_win_total,
            'trades_loss_total': bot.trades_loss_total,
            'total_fees_paid': bot.total_fees_paid,
            'daily_pnl_binance_baseline': float(getattr(bot, 'daily_pnl_binance_baseline', 0.0)),
            'daily_baseline_date': getattr(bot, '_daily_baseline_date', None),
            'peak_prices': bot.peak_prices,
            'adverse_prices': dict(getattr(bot, 'adverse_prices', {}) or {}),
            'trail_floors': dict(getattr(bot, 'trail_floors', {}) or {}),
            'trailing_activated': bot.trailing_activated,
            # Cooldowns de reentrada (symbol -> epoch do último loss). Persiste
            # para um deploy não zerar o anti-churn no meio de uma maré de losses.
            'symbol_reentry_cooldowns': dict(getattr(bot, 'symbol_reentry_cooldowns', {}) or {}),
            # known_positions persistido pra não perder custom_tp/sl, strategy e
            # range_mid_price no restart — antes, restart recriava entries só com
            # campos básicos vindos da API, zerando a proteção customizada.
            'known_positions': self.serialize_known_positions(bot.known_positions),
            'double_first_used': bot.double_first_used,
            'kill_switch': bot.kill_switch.to_state() if getattr(bot, 'kill_switch', None) else {},
            'max_drawdown_from_peak_percent': float(
                getattr(config, 'MAX_DRAWDOWN_FROM_PEAK_PERCENT', 0.0) or 0.0
            ),
            'sentiment_mode_enabled': bool(bot.sentiment_mode_enabled),
            'invert_signals': bool(bot.invert_signals),
            'last_daily_performance_report_date': bot.last_daily_performance_report_date,
            'last_transfer_check_ts_ms': int(bot.last_transfer_check_ts_ms or 0),
            'processed_transfer_ids': bot.processed_transfer_ids[
                -max(100, int(config.CAPITAL_TRANSFER_TRACKED_IDS_LIMIT)):
            ],
            'disabled_pairs': list(getattr(config, 'DISABLED_PAIRS', []) or []),
            'binance_coin_list': list(getattr(config, 'BINANCE_COIN_LIST', []) or []),
            'strategy_profiles': list(getattr(config, 'STRATEGY_PROFILES', []) or []),
            # Forward test Donchian: o pico inclui não-realizado e o rebuild pelo SQLite
            # só vê realizado; sem isto um restart zerava um drawdown aberto.
            'donchian_peak_equity': (
                float(bot.peak_equity or 0.0) if getattr(bot, 'donchian', None) is not None else None
            ),
            'martingale_peak_equity': (
                float(bot.martingale.peak or 0.0) if getattr(bot, 'martingale', None) is not None else None
            ),
            # stop de portfólio disparado e ainda com perna fora da leitura: o reinício continua fechando
            'martingale_stop_pending': bool(getattr(getattr(bot, 'martingale', None), '_stop_pending', False)),
            # transferências já descontadas do pico: no mesmo save que o pico, senão um restart aplicaria duas vezes
            'martingale_transfers': (
                bot.martingale.transfer_state() if getattr(bot, 'martingale', None) is not None else None
            ),
            # nível/último fill/média por perna: sem isto o restart inferia o nível e usava o preço
            # atual como último fill (deslocava o degrau a cada deploy).
            'martingale_legs': (
                bot.martingale.snapshot()["pairs"] if getattr(bot, 'martingale', None) is not None else None
            ),
            # resto do snapshot (params em uso, base, pico, drenagem): o painel monta a escada da conta com worker daqui
            'martingale_view': (
                {k: v for k, v in bot.martingale.snapshot().items() if k != "pairs"}
                if getattr(bot, 'martingale', None) is not None else None
            ),
            # conjunto atual de pares (seleção automática pelo ranking): prevalece sobre a env no boot
            'martingale_pairs': (
                list(bot.martingale.pairs) if getattr(bot, 'martingale', None) is not None else None
            ),
            # última moeda inicial do painel já aplicada: escolha diferente no platform.db = troca pedida pelo dono
            'martingale_start_coins': (
                bot.martingale.applied_start if getattr(bot, 'martingale', None) is not None else None
            ),
            # só o /drain de runtime: a PAIR_BLACKLIST vem do config e é unida no boot (não fica presa no state)
            'martingale_drain_pairs': (
                sorted(bot.martingale.drain - set(config.PAIR_BLACKLIST or []))
                if getattr(bot, 'martingale', None) is not None else None
            ),
            # drenada já fechada → quando: a espera antes de voltar a ser opção sobrevive ao restart
            'martingale_drain_closed': (
                dict(bot.martingale.drain_closed) if getattr(bot, 'martingale', None) is not None else None
            ),
            # Trocar: drenada → moeda que o dono escolheu para a vaga dela (a troca continua depois do restart)
            'martingale_swaps': (
                dict(bot.martingale.swaps) if getattr(bot, 'martingale', None) is not None else None
            ),
            # troca automática: chave lida por último, moeda saindo e desde quando cada par ocupa a vaga
            'martingale_rotation': (
                bot.martingale.rotation.state() if getattr(bot, 'martingale', None) is not None else None
            ),
            # ordem pronta no alvo: chave, ordens paradas na corretora (o restart as reconhece) e o resultado acumulado
            'martingale_target_orders': (
                bot.martingale.targets.state() if getattr(bot, 'martingale', None) is not None else None
            ),
            # moedas bloqueadas pelo dono (fonte = platform.db): cópia pro restart não liberar moeda com o banco ilegível
            'martingale_blocked_pairs': (
                sorted(bot.martingale.blocklist.symbols) if getattr(bot, 'martingale', None) is not None else None
            ),
            'martingale_blocked_all': bot.martingale.blocklist.all if getattr(bot, 'martingale', None) is not None else None,
            # freio de mercado (lido pelo painel/Web Push da conta com worker)
            'breaker': bot.martingale.breaker.payload() if getattr(bot, 'martingale', None) is not None else None,
        }
