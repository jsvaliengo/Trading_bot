"""Martingale/DCA com hedge estilo CoinTech2u (docs/MARTINGALE_HEDGE.md).

Regras da pesquisa pré-registrada (scripts/backtest_v2/MARTINGALE_PREREG.md, variante V3,
a única que não liquidou a conta): por par, duas pernas independentes (LONG e SHORT) em
hedge mode. Cada perna abre a ordem base B a mercado; quando o preço anda X% contra o
ÚLTIMO fill, adiciona B×m^k a mercado; fecha a perna inteira em média×(1±TP) e reabre na
base. A partir do nível N−1 não adiciona mais. Stop de portfólio OBRIGATÓRIO: equity ≤
pico×(1−STOP) fecha tudo e PAUSA o bot (humano retoma; a simulação reiniciava sozinha e
mesmo assim foi a zero em 44–73 stops).

`MartingaleRunner` liga isso ao bot no tick do monitor e substitui todo o caminho do
pullback (análise, IA, TP/SL/trailing por ordem, kill switches, rotação de pares).
"""
from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
from dataclasses import astuple, dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..execution.engine import _fill_price, _round_qty_for_min_notional
from ..services.market_breaker import SYMBOL as BREAKER_SYMBOL
from ..services.market_breaker import BreakerConfig, MarketBreaker
from ..services.martingale_pair_score import (COINTECH2U_RED, COINTECH2U_SHEET, PairScoreCache, rank_pairs, sheet_coins,
                                              sheet_row_index, strategy_universe)
from ..services.pair_blocklist import AccountBlocklist
from ..services.strategy_profiles import AccountProfile, profile_row
from .config import config
from .equity import simulated_balance
from .martingale_rotation import NO_CONTRACT, Rotation
from .martingale_target import TargetOrders

if TYPE_CHECKING:
    from .bot import TradingBot

logger = logging.getLogger(__name__)

STRATEGY_TYPE = "martingale_hedge"
SIDES = ("LONG", "SHORT")
STALE_READ_GRACE_SECONDS = 30.0   # até aqui após um fill, leitura da exchange com qty menor é stale
ZERO_EQUITY_LOG_SECONDS = 600.0   # equity 0 repetida (tick a cada ~2 s): 1 aviso por motivo, re-aviso a cada 10 min
BASE_REJECT_LIMIT = 3             # bases rejeitadas seguidas (qualquer código) até tratar o par como indisponível
ADD_RETRY_BACKOFF_S = 300.0       # adição de nível recusada pela exchange: espera antes de tentar de novo
DRAIN_TEXT = "o que está aberto continua até o último degrau e fecha no alvo (moeda bloqueada só espera o alvo); outra moeda só entra quando ela fechar, e a drenada fica de fora por algumas horas antes de voltar a ser opção"
SWAP_TEXT = "o que está aberto continua até o último degrau e fecha no alvo; a moeda escolhida só entra quando ela fechar"
BASE_RETRY_BACKOFF_S = 300.0      # base recusada por falta de margem, ou com a outra perna aberta: idem
# Saque/depósito × stop de portfólio (docs/MARTINGALE_HEDGE.md, "Saque e depósito")
TRANSFER_QUERY_TIMEOUT_S = 3.0      # extrato consultado antes de disparar o stop: não espera mais que isto por tick
TRANSFER_CONFIRM_SECONDS = 20.0     # queda da carteira que explicaria o stop: prazo total pro registro aparecer; depois dispara
TRANSFER_LOOKBACK_MS = 600_000      # essa consulta relê 10 min antes do último tick sem stop
TRANSFER_SKEW_MS = 2_000            # relógio da corretora × hora em que o tick viu a carteira mudar
TRANSFER_LAG_MS = 60_000            # registro mais novo que isto sem mudança na carteira: espera o saldo refletir
MARKS_MAX = 100                     # mudanças da carteira guardadas (fills, funding, transferências) pro registro atrasado
WALLET_EPS = 0.01                   # US$: abaixo disto é ruído de arredondamento
# Falta de margem/saldo por corretora: Bitget 40762/43012/40754, OKX 51008/51127/51131, Binance -2018/-2019
MARGIN_ERROR_CODES = {"40762", "43012", "40754", "51008", "51127", "51131", "-2018", "-2019"}
_MARGIN_ERROR_TEXT = re.compile(r"insufficient\b.*\b(balance|margin|fund)|(margin|balance)\b.*\binsufficient|exceeds the balance", re.I)


# ───────────────────────── matemática da escada (puras, testadas) ─────────────────────────
def ladder_sum(m: float, n: int, double_first: bool = False) -> float:
    """S = Σ_{k=0}^{n−1} m^k: notional da escada completa em múltiplos de B.
    `double_first` (CoinTech2u "Double First Order"): a 1ª ordem vale 2B, as demais seguem."""
    n = max(int(n), 0)
    return float(sum(m ** k for k in range(n))) + (1.0 if double_first and n > 0 else 0.0)


def base_notional(*, capital: float, leverage: float, n_pairs: int, m: float, n: int,
                  double_first: bool = False) -> float:
    """B = capital × alavancagem × 0,5 / (n_pares × 2 × S): todas as escadas cheias ao
    mesmo tempo usam 50% do capital como margem (sizing do pré-registro)."""
    if capital <= 0 or n_pairs <= 0 or n <= 0:
        return 0.0
    return capital * leverage * 0.5 / (n_pairs * 2 * ladder_sum(m, n, double_first))


def fixed_base_notional(first_order_usdt: float, leverage: float, is_notional: bool) -> float:
    """Perfil planilha: B fixo a partir da "1ª ordem" em USDT (margem × alavancagem, ou o
    próprio valor quando a planilha é lida como notional)."""
    return float(first_order_usdt) * (1.0 if is_notional else float(leverage))


def level_notional(base: float, m: float, k: int, double_first: bool = False) -> float:
    return base * (2.0 if double_first and k == 0 else m ** k)


def add_fill(avg: float, qty: float, price: float, add_qty: float) -> Tuple[float, float]:
    """Novo (preço médio, quantidade) depois de um fill a `price` de `add_qty`."""
    total = qty + add_qty
    if total <= 0:
        return avg, qty
    return (avg * qty + price * add_qty) / total, total


def next_trigger(last_fill: float, side: str, step_pct: float) -> float:
    """Preço que dispara a próxima adição: X% contra o último fill."""
    x = step_pct / 100.0
    return last_fill * (1 - x) if side == "LONG" else last_fill * (1 + x)


def add_triggered(price: float, side: str, trigger: float) -> bool:
    return price <= trigger if side == "LONG" else price >= trigger


def tp_price(avg: float, side: str, tp_pct: float) -> float:
    t = tp_pct / 100.0
    return avg * (1 + t) if side == "LONG" else avg * (1 - t)


def tp_hit(price: float, side: str, target: float) -> bool:
    return price >= target if side == "LONG" else price <= target


def breakeven_price(avg: float, side: str, fee_rate: float) -> float:
    """Preço em que a perna sai no zero-a-zero líquido: média ± taker de ida e volta."""
    f = 2.0 * fee_rate
    return avg * (1 + f) if side == "LONG" else avg * (1 - f)


def leg_pnl_at(price: float, avg: float, qty: float, side: str, fee_rate: float) -> float:
    """P&L líquido da perna (qty em moedas) se sair a mercado em `price`: medido do empate, então já desconta
    a taker de entrada (a unrealizedPL da Bitget não inclui) e a de saída. Mesma conta da régua do dashboard."""
    return (price - breakeven_price(avg, side, fee_rate)) * qty * (1 if side == "LONG" else -1)


def leg_stop_price(mark: Optional[float], side: str, room_usdt: Optional[float],
                   qty_long: float, qty_short: float) -> Optional[float]:
    """Preço em que o stop de portfólio dispara se SÓ este par andar (outros pares parados):
    folga até o piso ÷ exposição líquida do par na direção que perde pra esta perna.
    shortcut: aproximação — ignora fees e o P&L dos outros pares; None quando o hedge
    cobre (a outra perna é maior), sem folga, ou se o preço cairia abaixo de zero."""
    net = qty_long - qty_short if side == "LONG" else qty_short - qty_long
    if not mark or net <= 0 or not room_usdt or room_usdt <= 0:
        return None
    px = mark - room_usdt / net if side == "LONG" else mark + room_usdt / net
    return px if px > 0 else None


def infer_level(notional: float, base: float, m: float, n: int, double_first: bool = False) -> int:
    """Fills já feitos numa perna encontrada na exchange sem estado (restart): menor
    k com B×S_k ≥ 90% do notional (tolera arredondamento de step/minNotional)."""
    if base <= 0:
        return 1
    for k in range(1, max(int(n), 1) + 1):
        if base * ladder_sum(m, k, double_first) >= 0.9 * notional:
            return k
    return int(n)


def portfolio_stop_floor(peak: float, stop_pct: float, stop_usdt: float = 0.0) -> float:
    """Equity que dispara o stop: pico − STOP_LOSS_USDT quando setado (planilha), senão pico × (1 − %)."""
    return peak - stop_usdt if stop_usdt > 0 else peak * (1 - stop_pct / 100.0)


def portfolio_stop_hit(equity: float, peak: float, stop_pct: float, stop_usdt: float = 0.0) -> bool:
    return peak > 0 and equity <= portfolio_stop_floor(peak, stop_pct, stop_usdt)


def peak_after_transfer(peak: float, equity_before: float, amount: float, by_percent: bool) -> float:
    """Pico do stop depois de um saque (amount < 0) ou depósito, com a queda acumulada até ali intacta na régua do
    stop em uso: em $, desloca o pico pelo valor (pico − equity não muda); em %, escala pico e equity juntos
    (equity ÷ pico não muda). Descontar dólares no stop em % aumentaria a queda percentual e dispararia sozinho."""
    if by_percent and equity_before > 0:
        return max(0.0, peak * (equity_before + amount) / equity_before)
    return max(0.0, peak + amount)


def is_margin_error(err: Optional[Exception]) -> bool:
    """A exchange recusou a ordem por falta de margem (condição da conta, não do símbolo)?"""
    return err is not None and (str(getattr(err, "code", "")) in MARGIN_ERROR_CODES or bool(_MARGIN_ERROR_TEXT.search(str(err))))


def _platform_store():
    """platform.db do processo (mesma resolução do dashboard/worker); import tardio: web.platform não depende do config."""
    from ..web.platform import PlatformStore
    path = config.PLATFORM_DB_PATH or os.path.join(config.RUNTIME_DIR, "platform.db")
    return PlatformStore(path, config.PLATFORM_SECRET or config.DASHBOARD_SECRET_KEY)


def _pct_away(px: Optional[float], mark: Optional[float]) -> Optional[float]:
    """Distância % do mark até `px` (negativa = abaixo do preço atual)."""
    return (px - mark) / mark * 100.0 if (px and mark) else None


LEG_STATE = ("level", "last_fill", "avg", "qty", "last_add_ts", "base")   # persistido no bot_state


@dataclass
class Leg:
    symbol: str
    side: str
    level: int = 0            # fills já feitos (0 = sem posição)
    last_fill: float = 0.0
    # Média/qty locais (incidente 08/11/26): a leitura da exchange no tick seguinte ao fill
    # ainda pode estar stale; só a substitui quando já reflete a qty local.
    avg: float = 0.0
    qty: float = 0.0
    last_add_ts: float = 0.0  # epoch do último fill: intervalo mínimo entre adições
    base: float = 0.0         # B com que o ciclo abriu (FOLLOW_SHEET troca a base só pra ciclo novo); 0 = runner.base
    add_retry_at: float = 0.0  # monotonic até o qual uma adição recusada não é retentada (não persiste)

    def reset(self) -> None:
        self.level, self.last_fill, self.avg, self.qty, self.base, self.add_retry_at = 0, 0.0, 0.0, 0.0, 0.0, 0.0


@dataclass
class WalletMark:
    """A carteira mudou entre dois ticks (fill, funding, transferência). Guarda o antes, pra refazer o pico quando o
    registro da transferência chegar, mesmo atrasado ou depois de um reinício."""
    seen_ms: int              # tick que viu a mudança
    equity: float             # equity do tick anterior
    peak: float               # pico antes da mudança
    delta: float              # quanto a carteira mudou
    high: float               # maior equity vista daqui até a próxima mudança
    flow: float = 0.0         # parte de `delta` já confirmada como transferência


@dataclass
class PairPlan:
    symbol: str
    info: Dict[str, Any]
    legs: Dict[str, Leg] = field(default_factory=dict)
    since: float = 0.0        # epoch em que ocupou a vaga (cooldown de troca); 0 = par inicial


def build_ladder(snap: Dict[str, Any], positions: List[Dict[str, Any]], equity: Optional[float] = None) -> Dict[str, Any]:
    """`snap` (MartingaleRunner.snapshot(), do runner ou do bot_state de um worker) + escada por perna pro dashboard:
    nível, média, próxima adição e TP (com % até o mark), stop de portfólio em $ e folga em %. `positions` no formato
    do dashboard (symbol, side, entry_price, quantity, mark_price, unrealized_pnl_usd). Sem `params` (conta sem robô,
    state antigo) degrau/alvo/stop saem None: só o que a posição e o nível salvo dizem."""
    out, p = dict(snap), snap.get("params") or {}
    step, tp_pct, max_levels = p.get("step_percent"), p.get("tp_percent"), p.get("max_levels")
    room = None
    if p:
        stop_eq = portfolio_stop_floor(snap["peak_equity"], p["portfolio_stop_percent"], p["stop_loss_usdt"])
        out["portfolio_stop_equity"] = stop_eq
        room = equity - stop_eq if equity and stop_eq > 0 else None   # piso ≤ 0: o saldo acaba antes, não há folga nem preço de stop
        out["portfolio_stop_room_pct"] = room / equity * 100.0 if room is not None else None
    fee = float(p.get("taker_rate", 0.0005))
    by_key = {f"{x.get('symbol')}_{x.get('side')}": x for x in positions}
    legs = []
    for sym, sides in (snap.get("pairs") or {}).items():
        for side in SIDES:
            if side not in sides:
                continue
            leg, pos = sides[side], by_key.get(f"{sym}_{side}")
            row: Dict[str, Any] = {"symbol": sym, "side": side, "level": leg.get("level"), "max_levels": max_levels,
                                   "avg_price": None, "quantity": None, "notional": None, "mark_price": None,
                                   "unrealized_pnl_usd": None, "next_add_price": None, "next_add_pct": None,
                                   "tp_price": None, "tp_pct": None, "breakeven_price": None, "stop_price": None,
                                   "tp_pnl_usd": None, "next_add_pnl_usd": None}
            if pos is not None:
                avg, qty = float(pos.get("entry_price") or 0), float(pos.get("quantity") or 0)
                mark = float(pos.get("mark_price") or 0) or None
                row.update(avg_price=avg or None, quantity=qty or None, notional=qty * (mark or avg) if qty else None,
                           mark_price=mark, unrealized_pnl_usd=pos.get("unrealized_pnl_usd"))
                if p:
                    other = by_key.get(f"{sym}_{'SHORT' if side == 'LONG' else 'LONG'}") or {}
                    oqty = float(other.get("quantity") or 0)
                    level = leg.get("level") or infer_level(avg * qty, snap["base_notional"], p["multiplier"], max_levels,
                                                            p["double_first"])
                    tp = tp_price(avg, side, tp_pct) if avg else None
                    nxt = next_trigger(leg.get("last_fill") or avg, side, step) if avg and level < max_levels else None
                    row.update(level=level, next_add_price=nxt, next_add_pct=_pct_away(nxt, mark),
                               tp_price=tp, tp_pct=_pct_away(tp, mark),
                               breakeven_price=breakeven_price(avg, side, fee) if avg else None,
                               stop_price=leg_stop_price(mark, side, room, *((qty, oqty) if side == "LONG" else (oqty, qty))),
                               tp_pnl_usd=leg_pnl_at(tp, avg, qty, side, fee) if tp and qty else None,
                               next_add_pnl_usd=leg_pnl_at(nxt, avg, qty, side, fee) if nxt and qty else None)
            legs.append(row)
    out["legs"] = legs
    return out


def set_pair_drain(bot: Any, symbol: str, on: bool, via: str) -> List[str]:
    """Drena/mantém um par ATIVO do martingale e grava o state na hora (painel da conta 1 e control.json do worker).
    LookupError sem martingale; ValueError se o par não é ativo ou se a blacklist da plataforma o segura."""
    runner = getattr(bot, "martingale", None)
    if runner is None or not hasattr(runner, "drain"):
        raise LookupError("martingale não ativo nesta conta")
    if symbol not in runner.pairs and (on or symbol not in runner.swaps):   # Manter também desfaz a troca de quem já fechou
        raise ValueError("símbolo não é um par ativo do martingale")
    if not on and symbol in (config.PAIR_BLACKLIST or []):
        raise ValueError(f"{symbol} está na blacklist da plataforma: não sai da drenagem")
    runner.rotation.owner_acted(symbol, keep=not on)
    (runner.drain.add if on else runner.drain.discard)(symbol)
    runner.drop_swap(symbol)   # Drenar sem destino e Manter valem por cima de uma troca pedida antes
    try:
        bot.save_state()
    except Exception as exc:
        logger.warning(f"⚠️ Falha ao salvar estado após drain via {via}: {exc}")
    runner._announce(f"{symbol} entrou na drenagem ({via}): {DRAIN_TEXT}" if on else f"{symbol} saiu da drenagem ({via})")
    return sorted(runner.drain)


def set_pair_swap(bot: Any, symbol: str, target: str, via: str) -> List[str]:
    """Trocar: drena `symbol` com destino escolhido pelo dono. A vaga fica reservada para `target`, que entra quando
    `symbol` fechar, no lugar da escolha do ranking. Chamar de novo muda o destino. Devolve os pares drenando.
    LookupError sem martingale; ValueError com o motivo se a troca não pode ser feita agora."""
    runner = getattr(bot, "martingale", None)
    if runner is None or not hasattr(runner, "swaps"):
        raise LookupError("martingale não ativo nesta conta")
    if symbol not in runner.pairs and symbol not in runner.swaps:
        raise ValueError("símbolo não é um par ativo do martingale")
    if symbol in runner.pairs and not runner._can_add(symbol):
        raise ValueError(f"{symbol[:-4]} está bloqueada: libere a moeda na página Moedas antes de trocar")
    if target == symbol or target in runner.pairs:
        raise ValueError(f"o robô já opera {target[:-4]}: escolha outra moeda")
    if target in [dst for src, dst in list(runner.swaps.items()) if src != symbol]:
        raise ValueError(f"{target[:-4]} já é o destino de outra troca")
    if runner.swaps.get(target, symbol) != symbol:   # voltar atrás (A → B e agora B → A) pode: drop_swap desfaz a primeira
        raise ValueError(f"{target[:-4]} está sendo trocada por {runner.swaps[target][:-4]}: cancele essa troca antes ou escolha outra moeda")
    if target[:-4] not in strategy_universe(bot.exchange):
        raise ValueError(f"{target[:-4]} está fora das moedas da estratégia")
    why = runner.swap_refusal(target)
    if why:
        raise ValueError(f"não dá para trocar por {target[:-4]}: {why}")
    runner.drain.discard(target)   # escolher a moeda vale como Manter: não espera a drenagem dela (swap_refusal já barrou a fixa)
    runner.rotation.owner_acted(symbol, keep=False)
    runner.drop_swap(symbol)
    runner.drain.add(symbol)
    runner.swaps[symbol] = target
    try:
        bot.save_state()
    except Exception as exc:
        logger.warning(f"⚠️ Falha ao salvar estado após troca via {via}: {exc}")
    runner._announce(f"troca {symbol} → {target} pedida ({via}): {SWAP_TEXT}")
    return sorted(runner.drain)


class _AllSymbols(frozenset):
    """`in` sempre verdadeiro: marca "bloquear todas, inclusive as novas" (vale até pra moeda que entrar depois)."""

    def __contains__(self, _symbol: object) -> bool:
        return True


_ALL_SYMBOLS = _AllSymbols()


# ───────────────────────── runner ao vivo ─────────────────────────
class MartingaleRunner:
    """Uma passada por tick do monitor: stop de portfólio primeiro, depois por par e
    perna: TP → adição → abertura da base. Idempotente: posição existente na exchange
    não abre de novo; estado de perna perdido (restart) é inferido do notional."""

    def __init__(self, bot: "TradingBot"):
        self.bot = bot
        self.enabled = False
        self.base: float = 0.0
        # em uso (env, ou linha da planilha com FOLLOW_SHEET); start() recarrega da config
        self.first_order: float = config.MARTINGALE_FIRST_ORDER_USDT
        self.double_first: bool = config.MARTINGALE_DOUBLE_FIRST
        self.stop_usdt: float = config.MARTINGALE_STOP_LOSS_USDT
        self.stop_pct: float = config.MARTINGALE_PORTFOLIO_STOP_PERCENT   # perfis em % trocam este e zeram stop_usdt
        # perfil de estratégia da conta (platform.db; conta 1 no processo principal, worker injeta o id)
        account_id = self.account_id = int(os.getenv("TRADING_BOT_ACCOUNT_ID", "1") or 1)
        self.profile = AccountProfile(_platform_store, account_id)
        # moedas que o DONO da conta tirou do robô (página Moedas; platform.db, relido a cada 30 s)
        self.blocklist = AccountBlocklist(_platform_store, account_id)
        # troca automática pelo ranking (chave da conta no platform.db, desligada por padrão)
        self.rotation = Rotation(self, _platform_store, account_id)
        # ordem de fechamento parada no alvo, com taxa de maker (chave da conta no platform.db, desligada por padrão)
        self.targets = TargetOrders(self, _platform_store, account_id)
        self._profile: Optional[str] = None     # perfil em uso (None = ainda não aplicado)
        self._sheet_row: Optional[int] = None
        self._stop_row: Optional[int] = None    # faixa do pico (stop)
        self.capital: float = 0.0
        self.peak: float = 0.0
        # saque/depósito fora do pico; tudo persistido no bot_state (transfer_state), no mesmo save que o pico
        self._transfers_since: int = int(time.time() * 1000)   # registro anterior a isto já está na referência do pico
        self._applied_transfers: List[str] = []
        self._marks: List[WalletMark] = []
        self._last: Optional[Tuple[int, float, float]] = None   # último tick: (ms, carteira, equity)
        self._last_ok: Optional[Tuple[int, float]] = None        # último tick sem stop: (ms, carteira)
        self._stop_hit_at: Optional[float] = None                # monotonic do 1º tick da sequência com o piso cruzado
        self.pairs: Dict[str, PairPlan] = {}
        self.saved_legs: Dict[str, Dict[str, Dict[str, Any]]] = {}   # do bot_state, aplicado em start()
        self.saved_pairs: List[str] = []                              # idem: conjunto atual de pares
        # moeda inicial escolhida pelo dono no painel (platform.db, relida a cada 30 s); sem escolha não há par default
        self.applied_start: Optional[List[str]] = None   # última escolha já aplicada (bot_state): troca = escolha ≠ esta
        self.awaiting_start = False                      # sem escolha e sem par herdado: pausado, ranking não escolhe
        self._choice: Optional[List[str]] = None
        self._choice_at = -math.inf
        self._choice_store = None
        self._choice_warned = False
        # env ∪ state (/drain) ∪ PAIR_BLACKLIST; não abre base. A perna aberta segue até o alvo em vez de fechar à
        # força: a drenada pelo operador continua adicionando, a da blacklist não (_can_add). Zerado, o par sai.
        self.drain: set = self._fixed_drain()
        self.drain_closed: Dict[str, float] = {}   # drenada já fechada → epoch; a marca sai no fim da espera (_release_drained)
        # Trocar (set_pair_swap): drenada → moeda que o dono quer na vaga dela. A entrada sai quando a escolhida abre a 1ª posição
        self.swaps: Dict[str, str] = {}
        self._swap_rejected: set = set()       # escolhidas cuja 1ª ordem a corretora recusou BASE_REJECT_LIMIT vezes
        self._swap_wait: Dict[str, str] = {}   # drenada já fechada → por que a escolhida ainda não entrou (painel e 1 aviso)
        self.score_cache: Optional[PairScoreCache] = None             # dono do score (dashboard lê daqui)
        # freio de mercado (services/market_breaker.py): cada processo mede o BTC sozinho; ativo = sem base/par novo
        self.breaker = MarketBreaker(
            BreakerConfig(config.MARKET_BREAKER_ENABLED, config.MARKET_BREAKER_DROP_15M_PCT,
                          config.MARKET_BREAKER_DROP_1H_PCT, config.MARKET_BREAKER_HOLD_MINUTES),
            lambda: float(self.bot.exchange.get_symbol_ticker(BREAKER_SYMBOL).get("price") or 0))
        self._breaker_logged: set = set()
        self.stops = 0
        self._no_candidate_logged_at = 0.0
        self._zero_equity: Optional[str] = None   # motivo do último aviso de equity 0 (None = equity lida > 0)
        self._zero_equity_logged_at = -math.inf
        self._no_credit_logged: set = set()   # pares já avisados de "sem crédito" (1 log por par até liberar)
        self._saved_legs: Optional[Tuple[Any, ...]] = None   # pernas e trocas no último save (_save_if_moved)
        self._base_rejects: Dict[str, int] = {}   # rejeições seguidas da ordem base por par (zera ao abrir)
        self._base_retry_at: Dict[str, float] = {}   # par → monotonic até o qual a base não é retentada
        self._held: set = set()   # símbolos com posição na última leitura da exchange (start e cada tick), com os de _unseen
        # "SYM_LADO" que o bot rastreia e a leitura do tick não trouxe: aberta até o monitor confirmar o fechamento
        self._unseen: set = set()
        self._stop_pending = False   # stop de portfólio disparou e perna fora da leitura não fechou: repete até fechar tudo

    @staticmethod
    def _fixed_drain() -> set:
        """Drenagem que só sai pela config (env e blacklist da plataforma)."""
        return set(config.MARTINGALE_DRAIN_PAIRS or []) | set(config.PAIR_BLACKLIST or [])

    def _release_drained(self, busy: set) -> None:
        """A marca do Drenar sai sozinha depois que a moeda passa PAIR_SWAP_COOLDOWN seguidos fora da vaga e sem posição
        na exchange; até lá não é candidata. Posição que reaparece (leitura vazia passageira) zera a contagem. Roda
        depois do _rebalance: a vaga é oferecida às outras antes, mesmo com espera 0."""
        now, wait = time.time(), config.MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES * 60
        self.drain_closed = {s: self.drain_closed.get(s, now) for s in self.drain - self._fixed_drain()
                             if s not in self.pairs and s not in busy and s not in self.swaps}   # troca pendente: a marca espera
        for sym in [s for s, closed in self.drain_closed.items() if now - closed >= wait]:
            self.drain.discard(sym)
            del self.drain_closed[sym]
            self._announce(f"{sym} fechou a drenagem e terminou a espera: volta a ser opção para o robô")

    # ---- Trocar: drenagem com destino (docs/MARTINGALE_HEDGE.md, "Trocar de moeda") ----
    def drop_swap(self, symbol: str) -> None:
        """Esquece a troca que sai de `symbol` e a que ainda ia terminar nele."""
        for src in [s for s, dst in list(self.swaps.items()) if symbol in (s, dst)]:
            self.swaps.pop(src, None)
            self._swap_wait.pop(src, None)

    def _reserved(self) -> int:
        """Vagas presas por troca: a antiga já saiu e a escolhida ainda não entrou."""
        return sum(src not in self.pairs and dst not in self.pairs for src, dst in list(self.swaps.items()))

    def occupied(self) -> int:
        """Vagas da faixa em uso, contando a que uma troca com a antiga já fechada segura para a moeda escolhida."""
        return sum(self._holds_slot(s) for s in self.pairs) + self._reserved()

    def _holds_slot(self, symbol: str) -> bool:
        """Par que ocupa vaga da faixa. Bloqueada e blacklist não ocupam, a menos que o dono já tenha dito quem entra no lugar:
        sem isto o ranking preencheria a vaga e a escolhida não caberia mais."""
        return self._can_add(symbol) or symbol in self.swaps

    def swap_refusal(self, target: str, contract: bool = True) -> str:
        """Por que `target` não pode ocupar a vaga agora; "" = pode. `contract` False não consulta o contrato na corretora."""
        ex = self.bot.exchange
        if target in self._fixed_drain():
            return "a plataforma não opera esta moeda"
        if not self._can_add(target):
            return "está bloqueada na página Moedas"
        if target in getattr(ex, "missing_symbols", ()) or target in self._swap_rejected:
            return "a corretora recusou esta moeda"
        if target in self._held:
            return "já tem posição aberta fora do robô"
        if not contract:
            return ""
        info = ex.get_symbol_info(target)
        if not info:
            return NO_CONTRACT
        first, least = level_notional(self.base, config.MARTINGALE_MULTIPLIER, 0, self.double_first), float(info.get("minNotional", 0) or 0)
        return f"a 1ª ordem (${first:.2f}) é menor que o mínimo da corretora (${least:.2f})" if first < least else ""

    def _run_swaps(self, equity: float) -> None:
        """Põe a moeda escolhida na vaga da que fechou. Pausado, sem crédito ou em modo defensivo ela só ocupa a vaga: quem
        segura a 1ª ordem é o _leg_tick. Sem poder entrar, a vaga fica reservada e o dono é avisado: o ranking não escolhe por ele."""
        for src, dst in list(self.swaps.items()):
            if src in self.pairs:
                continue                                  # ainda fechando
            if dst in self.pairs:
                self._swap_wait.pop(src, None)
                if self._has_open_leg(self.pairs[dst]):   # abriu: daqui em diante é um par como os outros
                    self.pairs[dst].since = time.time()   # e o cooldown do ranking conta daqui, não de quando esperou pausada
                    self.swaps.pop(src, None)
                continue
            why, row = self.swap_refusal(dst), sheet_row_index(equity)
            if not why and config.MARTINGALE_AUTO_PAIRS and row is not None \
                    and sum(self._holds_slot(s) for s in self.pairs) >= COINTECH2U_SHEET[row][8]:
                why = "a faixa da sua banca não tem vaga livre"
            if not why:
                self._add_pair(dst, self.bot.exchange.get_symbol_info(dst) or {}, since=time.time())
                if dst in self.pairs:
                    self._swap_wait.pop(src, None)
                    self._announce(f"{src} fechou: {dst} entrou na vaga (troca pedida por você)")
                    continue
                why = "a corretora recusou esta moeda"
            if self._swap_wait.get(src) != why:
                self._swap_wait[src] = why
                self._announce(f"{src} fechou, mas {dst} ainda não entrou: {why}. A vaga fica reservada: escolha outra moeda ou cancele a troca no painel")

    @property
    def excluded(self) -> set:
        """Pares fora de operação: drenagem do operador ∪ bloqueio do dono da conta. Pros dois: sem base, nunca
        candidato, sai da vaga com as pernas zeradas. A diferença é a adição na perna aberta (_can_add)."""
        blocked = self.blocklist.get()
        return _ALL_SYMBOLS if self.blocklist.all else self.drain | blocked

    def _can_add(self, symbol: str) -> bool:
        """Perna aberta segue a escada? Drenagem do operador não impede: sem adição a média não acompanha o preço e a
        perna não fecha nunca. Moeda bloqueada pelo dono ou na PAIR_BLACKLIST não adiciona, mesmo se também drenada."""
        blocked = self.blocklist.get()
        return not (self.blocklist.all or symbol in blocked or symbol in (config.PAIR_BLACKLIST or []))

    def snapshot(self) -> Dict[str, Any]:
        c = config
        return {
            "enabled": self.enabled, "awaiting_start": self.awaiting_start, "base_notional": self.base, "capital": self.capital,
            "peak_equity": self.peak, "portfolio_stops": self.stops,
            "draining": sorted(s for s in self.pairs if s in self.excluded),   # inclui as bloqueadas pelo dono (o painel as rotula pelo blocked_coins do /api/live)
            "swaps": [{"from": s, "to": d, "wait": self._swap_wait.get(s, "")} for s, d in list(self.swaps.items())],
            "rotation": self.rotation.payload(),
            "target_order": self.targets.payload(),
            "pairs": {s: {side: {k: getattr(leg, k) for k in LEG_STATE} for side, leg in p.legs.items()}
                      for s, p in list(self.pairs.items())},   # list(): o dashboard lê noutra thread
            "params": {
                "step_percent": c.MARTINGALE_STEP_PERCENT, "multiplier": c.MARTINGALE_MULTIPLIER,
                "tp_percent": c.MARTINGALE_TP_PERCENT, "max_levels": c.MARTINGALE_MAX_LEVELS,
                "portfolio_stop_percent": self.stop_pct, "leverage": c.MARTINGALE_LEVERAGE,
                "first_order_usdt": self.first_order, "double_first": self.double_first,
                "stop_loss_usdt": self.stop_usdt, "follow_sheet": c.MARTINGALE_FOLLOW_SHEET,
                "profile": self._profile,
                # cache do bot, não get_taker_fee_rate(): roda na thread do dashboard e o getter pode bater na API
                "taker_rate": float((getattr(self.bot, "commission_rates", None) or {}).get("taker_rate", 0.0005)),
            },
        }

    def stop_floor(self) -> float:
        """Equity que dispara o stop de portfólio no modo em uso ($ da planilha ou % do pico)."""
        return portfolio_stop_floor(self.peak, self.stop_pct, self.stop_usdt)

    def ladder(self, positions: List[Dict[str, Any]], equity: Optional[float] = None) -> Dict[str, Any]:
        """snapshot() + escada por perna pro dashboard (build_ladder)."""
        return build_ladder(self.snapshot(), positions, equity)

    # ---- startup ----
    def start(self) -> bool:
        c = config
        ex = self.bot.exchange
        logger.warning(
            f"🎰 Estratégia: martingale/DCA hedge (X={c.MARTINGALE_STEP_PERCENT:g}%, m={c.MARTINGALE_MULTIPLIER:g}, "
            f"TP={c.MARTINGALE_TP_PERCENT:g}%, N={c.MARTINGALE_MAX_LEVELS}, stop de portfólio "
            f"{c.MARTINGALE_PORTFOLIO_STOP_PERCENT:g}%, {c.MARTINGALE_LEVERAGE}x) — pesquisa: FAIL 0/360 células, "
            "só testnet (docs/MARTINGALE_HEDGE.md)"
        )
        logger.info("🛡️ Martingale: DESLIGADOS TP/SL/trailing por ordem, IA, kill switches, meta diária, "
                    "stop global, regime, rotação de pares. Única proteção: stop de portfólio.")
        # Binance recusa trocar o modo com posição aberta: set_hedge_mode devolve False
        # e a estratégia não inicia (LONG e SHORT no mesmo par exigem dual-side).
        if not ex.set_hedge_mode():
            self._refuse("Hedge mode (dual-side) indisponível — feche as posições abertas e reinicie")
            return False
        self.capital = float(ex.get_account_balance())
        if self.peak <= 0:
            self.peak = float(self.bot.drawdown_equity(self.capital))
            self._reset_transfer_reference()
        # Pares iniciais: escolha NOVA do dono no painel > conjunto do state (conta que já opera; o ranking o mantém)
        # > nada (aguarda a escolha, pausado). A env MARTINGALE_PAIRS não é mais default. Posição aberta na exchange
        # entra sempre, pra seguir gerenciada (TP/adições) mesmo fora da escolha.
        choice = self._start_choice()
        if choice and (choice != self.applied_start or not (self.saved_pairs or self.swaps)):   # troca esperando a vaga não é conta vazia
            if choice != self.applied_start:   # escolha feita com o robô desligado: mais nova que a troca salva
                self.swaps.clear()
            symbols, self.applied_start = list(choice), list(choice)
        else:
            symbols = list(self.saved_pairs)
        try:
            held = [p["symbol"] for p in ex.get_open_positions(force_refresh=True)]
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: posições abertas ilegíveis no start ({exc})")
            held = []
        self._held = set(held)
        for sym in sorted(self._held & set(getattr(ex, "missing_symbols", ()))):
            # posição aberta = o símbolo existe: a marca (falta de margem até 24/12/26) deixava a perna sem alvo no boot
            logger.warning(f"🔁 Martingale: {sym} estava marcado como inexistente, mas tem posição aberta — volta a ser gerido")
            ex.unmark_missing(sym)
        symbols = list(dict.fromkeys(symbols + held))
        self.awaiting_start = not (symbols or self.swaps)
        self.first_order, self.double_first, self.stop_usdt = (c.MARTINGALE_FIRST_ORDER_USDT, c.MARTINGALE_DOUBLE_FIRST,
                                                               c.MARTINGALE_STOP_LOSS_USDT)
        self.stop_pct = c.MARTINGALE_PORTFOLIO_STOP_PERCENT
        self._sheet_row = self._stop_row = self._profile = None
        fixed = self.first_order > 0
        if fixed:
            src = "planilha" if self._follow_sheet(self.capital, announce=False) else "env"
            self.base = fixed_base_notional(self.first_order, c.MARTINGALE_LEVERAGE, c.MARTINGALE_FIRST_ORDER_IS_NOTIONAL)
            logger.info(f"🎰 Martingale: sizing fixo ({src}) — 1ª ordem ${self.first_order:g} "
                        f"{'notional' if c.MARTINGALE_FIRST_ORDER_IS_NOTIONAL else f'de margem × {c.MARTINGALE_LEVERAGE}x'}"
                        f" = B ${self.base:.2f}{' (1ª ordem dobrada)' if self.double_first else ''}, stop ${self.stop_usdt:g}")
        if self.stop_usdt > 0.25 * self.capital:
            logger.warning(f"⚠️ Martingale: STOP_LOSS_USDT ${self.stop_usdt:g} é "
                           f"{self.stop_usdt / max(self.capital, 1e-9) * 100:.0f}% da banca "
                           f"${self.capital:.2f} (acima dos 25% do clamp do stop em %)")
        self._add_initial(symbols)
        if symbols and not self.pairs:
            self._refuse(f"nenhum par cabe na ordem base ${self.base:.2f} com capital ${self.capital:.2f}")
            return False
        if self.awaiting_start:
            self.bot.paused = True
            logger.warning("⏸️ Martingale: conta sem moeda inicial escolhida — robô pausado até o dono escolher no painel")
        if c.MARTINGALE_AUTO_PAIRS:
            # universo relido a cada rodada; os pares ativos entram sempre (vermelho em vaga precisa de score pra trocar)
            self.score_cache = PairScoreCache(
                ex, lambda: sorted({b + "USDT" for b in strategy_universe(ex) + sheet_coins(COINTECH2U_RED)} | set(self.pairs)),
                c.MARTINGALE_SCORE_REFRESH_MINUTES)
        self.enabled = True
        logger.info(f"🎰 Martingale: capital ${self.capital:.2f}, ordem base ${self.base:.2f}, "
                    f"pares {list(self.pairs)}, pico ${self.peak:.2f}")
        return True

    def _add_initial(self, symbols: List[str]) -> None:
        """Ocupa as vagas com `symbols` (start ou escolha do dono): sizing por capital divide pelos pares; com sizing
        fixo a base sobe até a 1ª ordem cobrir o minNotional do par."""
        c, ex = config, self.bot.exchange
        fixed = self.first_order > 0
        if not fixed:
            self.base = base_notional(capital=self.capital, leverage=c.MARTINGALE_LEVERAGE, n_pairs=len(symbols) or len(self.swaps),
                                      m=c.MARTINGALE_MULTIPLIER, n=c.MARTINGALE_MAX_LEVELS,
                                      double_first=self.double_first)
        for sym in symbols:
            if sym in getattr(ex, "missing_symbols", ()):   # 40034 persistido: não repete set-leverage no boot
                logger.warning(f"⏭️ Martingale: {sym} não existe nesta exchange/ambiente — pulado")
                continue
            info = ex.get_symbol_info(sym) or {}
            min_notional = float(info.get("minNotional", 0) or 0)
            first_fill = level_notional(self.base, c.MARTINGALE_MULTIPLIER, 0, self.double_first)
            if fixed and first_fill < min_notional:
                # planilha: não pula o par, sobe a base até a 1ª ordem cobrir o minNotional
                self.base = min_notional / (2.0 if self.double_first else 1.0)
                logger.warning(f"⚠️ Martingale: {sym} 1ª ordem ${first_fill:.2f} < minNotional ${min_notional:.2f} — "
                               f"base subida para ${self.base:.2f} (vale para todos os pares)")
            elif first_fill < min_notional:
                logger.warning(f"⏭️ Martingale: {sym} pulado — ordem base ${self.base:.2f} < minNotional "
                               f"${min_notional:.2f} (capital ${self.capital:.2f})")
                continue
            self._add_pair(sym, info, since=0.0)

    def _start_choice(self) -> Optional[List[str]]:
        """Moedas iniciais do dono ("ADAUSDT") no platform.db, cache de 30 s; None = não escolheu. Banco ilegível mantém
        a última leitura (avisa 1 vez)."""
        now = time.monotonic()
        if now - self._choice_at < 30.0:
            return self._choice
        self._choice_at = now
        try:
            if self._choice_store is None:
                self._choice_store = _platform_store()
            coins = self._choice_store.account_start_coins(self.account_id)
            self._choice, self._choice_warned = ([b + "USDT" for b in coins] if coins else None), False
        except Exception as exc:
            if not self._choice_warned:
                logger.warning(f"⚠️ Moeda inicial da conta {self.account_id} ilegível ({exc}); mantendo {self._choice}")
                self._choice_warned = True
        return self._choice

    def _apply_start_choice(self, busy: set) -> None:
        """Escolha nova do dono (1ª vez ou troca) vira o conjunto de pares, só com o robô pausado e todos os pares
        atuais zerados (o painel já exige; posição aberta segue gerenciada até zerar)."""
        choice = self._start_choice()
        if not choice or choice == self.applied_start or not self.bot.paused:
            return
        if any(s in busy or any(leg.level for leg in p.legs.values()) for s, p in self.pairs.items()):
            return
        self.pairs.clear()
        self._add_initial(choice)
        if not self.pairs:
            return   # nada coube/existe: tenta de novo no próximo tick (o log do _add_initial explica)
        self.applied_start, self.awaiting_start = list(choice), False
        self.drain -= set(choice) - self._fixed_drain()   # escolher a moeda vale como Manter: não espera a drenagem
        self.swaps.clear()   # a escolha nova vale por cima da troca que ainda esperava a vaga
        self._swap_wait.clear()
        self._announce(f"moeda inicial escolhida no painel: {', '.join(s[:-4] for s in self.pairs)} (opera quando o dono der play)")
        try:
            self.bot.save_state()
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: estado não salvo após a escolha da moeda inicial: {exc}")

    def _add_pair(self, sym: str, info: Dict[str, Any], *, since: float) -> None:
        """Alavancagem + plano das duas pernas (hedge mode já é da conta, setado em start())."""
        self.bot.exchange.set_leverage(sym, config.MARTINGALE_LEVERAGE)
        if sym in getattr(self.bot.exchange, "missing_symbols", ()) and sym not in self._held:
            # 40034 na margin-mode/alavancagem: nem ocupa a vaga (senão vira card "Aguardando entrada" até o tick seguinte)
            logger.warning(f"⚠️ Martingale: {sym} não existe nesta exchange/ambiente (40034) — pulado")
            return
        saved = self.saved_legs.get(sym) or {}
        self.pairs[sym] = PairPlan(sym, info, {
            side: Leg(sym, side, **{k: v for k, v in (saved.get(side) or {}).items() if k in LEG_STATE})
            for side in SIDES}, since=since)

    def _follow_sheet(self, equity: float, *, announce: bool = True) -> bool:
        """FOLLOW_SHEET + sizing fixo: 1ª ordem e double first da linha da planilha pela equity (ciclo
        novo), ajustadas ao perfil da conta (strategy_profiles); stop da linha do PICO de equity, pra não
        apertar no drawdown (stop pela equity atual subia o piso ao cruzar a fronteira de faixa e disparava
        na hora). Troca só quando a faixa ou o perfil muda; abaixo da 1ª faixa mantém o que está (env no
        start). Devolve True se os valores em uso vêm da planilha."""
        c = config
        if not (c.MARTINGALE_FOLLOW_SHEET and c.MARTINGALE_FIRST_ORDER_USDT > 0):
            return False
        row, stop_row = sheet_row_index(equity), sheet_row_index(max(self.peak, equity))
        if row is None and stop_row is None:
            return self._sheet_row is not None
        profile = self.profile.get()
        switched, changed = profile != self._profile, False
        self._profile = profile
        if row is not None and (switched or row != self._sheet_row):
            self._sheet_row, changed = row, True
            p = profile_row(profile, equity)
            self.first_order, self.double_first = p["first_order"], p["double_first"]
            self.base = fixed_base_notional(self.first_order, c.MARTINGALE_LEVERAGE, c.MARTINGALE_FIRST_ORDER_IS_NOTIONAL)
            if self.pairs:   # mesma regra do start(): a 1ª ordem (meia planilha no conservador) cobre o minNotional
                need = max(float(pl.info.get("minNotional", 0) or 0) for pl in self.pairs.values())
                self.base = max(self.base, need / (2.0 if self.double_first else 1.0))
        if stop_row is not None and (switched or stop_row != self._stop_row):
            self._stop_row, changed = stop_row, True
            p = profile_row(profile, max(self.peak, equity))
            self.stop_usdt, self.stop_pct = p["stop_usdt"], p["stop_pct"] or c.MARTINGALE_PORTFOLIO_STOP_PERCENT
        if changed:
            label = COINTECH2U_SHEET[self._sheet_row][0] if self._sheet_row is not None else "env"
            stop = f"${self.stop_usdt:g}" if self.stop_usdt > 0 else f"{self.stop_pct:g}% (piso ${self.stop_floor():.0f})"
            msg = (f"perfil {profile} ativo · planilha: faixa {label} (pico ${max(self.peak, equity):.0f} → stop {stop}) · "
                   f"1ª ordem ${self.first_order:g}, double first {'ON' if self.double_first else 'OFF'}")
            if announce:
                self._announce(msg)
            else:
                logger.info(f"🎰 Martingale: {msg}")
        return True

    def _refuse(self, why: str) -> None:
        self.enabled = False
        self.bot.paused = True
        logger.error(f"❌ Martingale NÃO iniciada: {why}. Bot pausado.")
        self.bot.telegram.send_message(f"❌ <b>MARTINGALE NÃO INICIADA</b>\n{why}\nBot pausado.")

    def _log_zero_equity(self, read_error: Optional[str]) -> None:
        """Avisa equity 0 na troca de motivo (saldo zero × falha de leitura) e no máximo a cada 10 min."""
        why = f"falha ao ler a conta: {read_error}" if read_error else "saldo zero na conta"
        now = time.monotonic()
        if why == self._zero_equity and now - self._zero_equity_logged_at < ZERO_EQUITY_LOG_SECONDS:
            return
        self._zero_equity, self._zero_equity_logged_at = why, now
        logger.warning(f"⚠️ Martingale: equity 0 ({why}) — tick adiado")

    # ---- loop ----
    def tick(self) -> None:
        try:
            self._tick()
        finally:   # também no stop de portfólio e se o ciclo levantar depois de um fill
            self._save_if_moved()

    def _tick(self) -> None:
        if not self.enabled:
            return
        bot, ex, c = self.bot, self.bot.exchange, config
        try:
            positions = ex.get_open_positions(force_refresh=True)
            wallet = float(ex.get_account_balance())
            equity = float(bot.drawdown_equity(wallet))
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: exchange indisponível ({exc}) — tick adiado")
            return
        if equity <= 0:   # Bitget/OKX devolvem 0.0 em falha de API: 0 ≤ piso dispararia o stop de portfólio
            self._log_zero_equity(getattr(ex, "account_read_error", None))
            if equity == wallet == 0 and getattr(ex, "account_read_error", "sem o campo") is None:
                self._note_equity(0.0, 0.0)   # saque total de verdade, não falha de leitura
            return
        if self._zero_equity is not None:
            logger.info(f"✅ Martingale: equity ${equity:.2f} lida — ticks retomados")
            self._zero_equity = None
        self._note_equity(wallet, equity)
        self._breaker_tick()
        self._follow_sheet(equity)   # stop novo vale já neste tick; base nova só em ciclo novo (Leg.base)
        by_key = {f"{p['symbol']}_{p['side']}": p for p in positions}
        self._unseen = {k for k in list(self.bot.known_positions) if k not in by_key}
        if self._stop_pending or portfolio_stop_hit(equity, self.peak, self.stop_pct, self.stop_usdt):
            if self._stop_pending or not self._stop_is_transfer(wallet, equity):
                self._portfolio_stop(positions, equity)
            return
        self._last_ok, self._stop_hit_at = self._last[:2], None
        busy = self._held = {k.rsplit("_", 1)[0] for k in by_key.keys() | self._unseen}
        self.targets.sync()
        self.rotation.sync()
        for sym in [s for s, p in self.pairs.items() if s in self.excluded and s != self.rotation.coin and s not in busy
                    and all(leg.level == 0 for leg in p.legs.values())]:
            del self.pairs[sym]
            why = "drenado" if sym in self.drain else "bloqueado pelo dono da conta"
            self._announce(f"{sym} {why}: ambas as pernas zeradas, par removido")
        self._apply_start_choice(busy)
        self._run_swaps(equity)   # antes do ranking: a vaga é da moeda que o dono escolheu
        if self.awaiting_start:
            bot.paused = True   # sem moeda escolhida: nem /resume do Telegram faz o ranking escolher por ele
        elif c.MARTINGALE_AUTO_PAIRS and not bot.paused and not self.breaker.active:   # defensivo: sem par novo
            self._rebalance(by_key, equity)   # antes do loop: a base do par novo abre neste tick
        else:
            self.rotation.review(equity, act=False)
        self._release_drained(busy)
        for sym, plan in list(self.pairs.items()):
            try:
                price = float(ex.get_symbol_ticker(sym).get("price") or 0)
            except Exception as exc:
                logger.warning(f"⚠️ Martingale: preço de {sym} indisponível ({exc})")
                continue
            if getattr(ex, "demo", False):
                # demo: o ticker público é do mainnet; o simulador executa/marca pelo preço DELE (LTC divergiu 3%
                # e abria/fechava em loop). Com perna aberta, usa o mark da posição; só a base vira pelo ticker.
                marks = [float(by_key[k].get("mark_price") or 0) for k in (f"{sym}_{s}" for s in SIDES) if k in by_key]
                price = next((m for m in marks if m > 0), price)
            if price <= 0:
                continue
            for side in SIDES:
                self._leg_tick(plan, plan.legs[side], by_key.get(f"{sym}_{side}"), price)

    # ---- saque/depósito: fora do pico do stop (docs/MARTINGALE_HEDGE.md, "Saque e depósito") ----
    def _note_equity(self, wallet: float, equity: float) -> None:
        """Sobe o pico e, se a carteira mudou desde o último tick, marca o antes (WalletMark)."""
        now_ms = int(time.time() * 1000)
        if self._last is not None and abs(wallet - self._last[1]) >= WALLET_EPS:
            self._marks.append(WalletMark(now_ms, self._last[2], self.peak, wallet - self._last[1], equity))
            del self._marks[:-MARKS_MAX]
        elif self._marks:
            self._marks[-1].high = max(self._marks[-1].high, equity)
        self._last = (now_ms, wallet, equity)
        self.peak = max(self.peak, equity)

    def _reset_transfer_reference(self) -> None:
        """O pico acabou de recomeçar na equity atual: transferência anterior a agora já está nele."""
        self._marks.clear()
        self._transfers_since = int(time.time() * 1000)

    def apply_transfers(self, events: List[Dict[str, Any]]) -> List[float]:
        """Tira do pico os saques/depósitos CONFIRMADOS pela corretora (get_income_history TRANSFER), uma vez por id, e
        salva. Devolve os valores aplicados. Nada aqui é inferido do saldo: sem registro, o pico não muda."""
        if simulated_balance(config):   # equity simulada (cap + realizado): transferência não entra nela
            return []
        now_ms, before, applied = int(time.time() * 1000), self.peak, []
        for ev in sorted(events, key=lambda e: int(e.get("time") or 0)):
            try:
                ts, amount = int(ev.get("time") or 0), float(ev.get("income") or 0)
            except (TypeError, ValueError):
                continue
            ev_id = self.bot._build_transfer_event_id(ev)
            if (ev.get("incomeType", "TRANSFER") != "TRANSFER" or str(ev.get("asset") or "USDT").upper() != "USDT" or not amount
                    or not math.isfinite(amount) or ts <= self._transfers_since or ev_id in self._applied_transfers):
                continue
            # a mudança da carteira que contém a transferência: mesmo sinal e valor mais próximo (pode vir somada a taxa/P&L)
            i = min((i for i, m in enumerate(self._marks) if m.seen_ms >= ts - TRANSFER_SKEW_MS
                     and (m.delta - m.flow) * amount > 0 and abs(m.delta - m.flow) >= abs(amount) / 2),
                    key=lambda i: abs(self._marks[i].delta - self._marks[i].flow - amount), default=None)
            if i is None and ts > now_ms - TRANSFER_LAG_MS:
                continue                      # o saldo ainda não refletiu: fica pra próxima consulta
            self._applied_transfers.append(ev_id)
            if i is None and amount > 0:
                continue                      # depósito sem o antes: o pico já o absorveu ao subir com a equity
            if i is None:
                # saque sem o antes (estado antigo): equity_before = pico, o ajuste que menos afrouxa nos dois modos
                self._marks.append(WalletMark(now_ms, self.peak, self.peak, amount, self._last[2] if self._last else 0.0))
                i = len(self._marks) - 1
            self._marks[i].flow += amount
            self._replay_peak(i)
            applied.append(amount)
        del self._applied_transfers[:-config.CAPITAL_TRANSFER_TRACKED_IDS_LIMIT]
        if applied:
            net = sum(applied)
            self._announce(f"{'saque' if net < 0 else 'depósito'} de ${abs(net):.2f} confirmado pela corretora: pico do stop de "
                           f"portfólio ${before:.2f} → ${self.peak:.2f}. Transferência não conta como perda nem ganho.")
            try:
                self.bot.save_state()
            except Exception as exc:
                logger.warning(f"⚠️ Martingale: estado não salvo após ajuste do pico por transferência: {exc}")
        return applied

    def _replay_peak(self, i: int) -> None:
        """Refaz o pico da i-ésima mudança da carteira em diante, com as transferências confirmadas em cada uma."""
        peak = self._marks[i].peak
        for m in self._marks[i:]:
            m.peak = peak
            peak = max(peak_after_transfer(peak, m.equity, m.flow, self.stop_usdt <= 0), m.high)
        self.peak = peak

    def _query_transfers(self) -> List[Dict[str, Any]]:
        """Transferências recentes com prazo curto (thread: o timeout HTTP do cliente é bem maior); falha ou lentidão = []."""
        since = max(self._transfers_since, (self._last_ok[0] if self._last_ok else 0) - TRANSFER_LOOKBACK_MS)
        out: List[List[Dict[str, Any]]] = []

        def run() -> None:
            try:
                out.append(self.bot.exchange.get_income_history(income_type="TRANSFER", limit=1000, start_time=since) or [])
            except Exception as exc:
                logger.warning(f"⚠️ Martingale: extrato indisponível antes do stop de portfólio ({exc})")

        t = threading.Thread(target=run, name="stop-transfers", daemon=True)
        t.start()
        t.join(TRANSFER_QUERY_TIMEOUT_S)
        return out[0] if out else []

    def _stop_is_transfer(self, wallet: float, equity: float) -> bool:
        """Piso cruzado: True adia o stop neste tick. Só (a) se um saque confirmado agora tira a equity do stop, ou (b) por
        até TRANSFER_CONFIRM_SECONDS enquanto a queda da CARTEIRA desde o último tick bom é o que cruza o piso (o saldo cai
        antes de o registro aparecer). Perda não realizada que cruza sozinha, ou prazo vencido, dispara."""
        now = time.monotonic()
        if self._stop_hit_at is None:
            self._stop_hit_at = now
        applied = self.apply_transfers(self._query_transfers())
        if applied:
            self._follow_sheet(equity)
            if not portfolio_stop_hit(equity, self.peak, self.stop_pct, self.stop_usdt):
                return True
        if self._last_ok is None:
            return False
        dropped = self._last_ok[1] + sum(applied) - wallet       # sem o que já foi confirmado
        if equity + dropped <= self.stop_floor() or time.monotonic() - self._stop_hit_at >= TRANSFER_CONFIRM_SECONDS:
            return False
        if self._stop_hit_at == now:
            logger.warning(f"⏳ Martingale: a carteira caiu ${dropped:.2f} e cruzou o piso do stop — até {TRANSFER_CONFIRM_SECONDS:g} s "
                           "para a corretora confirmar um saque; sem confirmação, o stop dispara")
        return True

    def transfer_state(self) -> Dict[str, Any]:
        return {"since_ms": self._transfers_since, "applied": list(self._applied_transfers), "last": self._last,
                "last_ok": self._last_ok, "marks": [astuple(m) for m in self._marks]}

    def load_transfer_state(self, saved: Any, saved_at: Optional[str]) -> None:
        """Do bot_state. Estado antigo, sem estes campos: o pico salvo vale como está e só conta transferência feita
        depois daquele save (inclui a janela do próprio deploy)."""
        try:
            if saved:
                marks, last, ok = [WalletMark(*m) for m in saved["marks"]], saved["last"], saved["last_ok"]
                self._transfers_since, self._applied_transfers = int(saved["since_ms"]), list(saved["applied"])
                self._marks, self._last = marks, (int(last[0]), float(last[1]), float(last[2])) if last else None
                self._last_ok = (int(ok[0]), float(ok[1])) if ok else None   # troca de processo no meio da espera: o prazo recomeça
            elif saved_at:
                self._transfers_since = int(datetime.fromisoformat(saved_at).timestamp() * 1000)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            logger.warning(f"⚠️ Martingale: histórico de transferências do estado ilegível ({exc}); conta só a partir de agora")

    def _save_if_moved(self) -> None:
        """Grava o state quando uma perna abre, sobe de nível, reconcilia a quantidade ou fecha: o painel da conta com
        worker lê posições e escada do bot_state, e o save periódico (minutos) as mostraria atrasadas. Nunca levanta
        pro tick; gravação que falha é tentada de novo no próximo."""
        legs = ({s: [(leg.level, leg.qty, leg.last_fill) for leg in p.legs.values()] for s, p in self.pairs.items()},
                dict(self.swaps), dict(self._swap_wait), self.rotation.state(), self.rotation.view, self.targets.state(), self._stop_pending)
        if legs == self._saved_legs:
            return
        try:
            if self.bot.save_state() is not False:   # save_state loga o erro e devolve False
                self._saved_legs = legs
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: estado não salvo após mudança na escada: {exc}")

    def _leg_tick(self, plan: PairPlan, leg: Leg, pos: Optional[Dict[str, Any]], price: float) -> None:
        c = config
        if pos is None:
            if f"{plan.symbol}_{leg.side}" in self._unseen:
                return   # leitura vazia não é fechamento: nem zera a perna nem abre base em cima da posição
            if not self.targets.clear(plan.symbol, leg.side, closed=True):
                return   # a ordem no alvo da rodada que fechou ainda está na corretora: cobriria parte da base nova
            leg.reset()
            if not getattr(self.bot, "allow_new_cycles", True):   # pré-pago sem crédito: só a base não reabre
                if plan.symbol not in self._no_credit_logged:
                    self._no_credit_logged.add(plan.symbol)
                    logger.info(f"🪫 Martingale: {plan.symbol} sem crédito — ciclo novo ({leg.side}) não abre")
            elif self.breaker.active:   # freio de mercado: só a base não abre (adições/TP seguem)
                if plan.symbol not in self._breaker_logged:
                    self._breaker_logged.add(plan.symbol)
                    logger.info(f"🛑 Martingale: {plan.symbol} modo defensivo — ciclo novo ({leg.side}) não abre")
            elif (not self.bot.paused and plan.symbol not in self.excluded
                  and time.monotonic() >= self._base_retry_at.get(plan.symbol, 0.0)):
                self._no_credit_logged.discard(plan.symbol)
                self._breaker_logged.discard(plan.symbol)
                self._open(plan, leg, price, k=0)
            return
        ex_avg, ex_qty = float(pos["entry_price"]), float(pos["quantity"])
        if leg.level == 0:          # restart sem estado: a média da exchange é o último fill conhecido
            leg.level = infer_level(ex_avg * ex_qty, leg.base or self.base, c.MARTINGALE_MULTIPLIER, c.MARTINGALE_MAX_LEVELS,
                                    self.double_first)
            leg.last_fill, leg.avg, leg.qty = ex_avg, ex_avg, ex_qty
            logger.info(f"🔁 Martingale: {leg.side} {plan.symbol} recuperada da exchange (nível {leg.level}, "
                        f"média {ex_avg}, qty {ex_qty})")
        elif ex_qty >= leg.qty - 1e-9 or time.time() - leg.last_add_ts >= STALE_READ_GRACE_SECONDS:
            leg.avg, leg.qty = ex_avg, ex_qty   # exchange já reflete o fill (ou passou a janela): reconcilia
        target, fills = tp_price(leg.avg, leg.side, c.MARTINGALE_TP_PERCENT), self.targets.stats["fills"]
        # com ordem no alvo, o fechamento a mercado a espera por uns segundos; o close_position a cancela e fecha o que faltar
        if self.targets.due(plan.symbol, leg, ex_qty, price, target, tp_hit(price, leg.side, target)):
            if self.bot.close_position(pos, f"Martingale TP nível {leg.level}"):
                leg.reset()
                self.targets.count_market(plan.symbol, leg.side, ex_qty, fills)
            return
        self.targets.follow(plan.symbol, leg, ex_qty, price, target)
        if (not self.bot.paused and self._can_add(plan.symbol) and leg.level < c.MARTINGALE_MAX_LEVELS
                and time.time() - leg.last_add_ts >= c.MARTINGALE_MIN_ADD_INTERVAL_SECONDS
                and time.monotonic() >= leg.add_retry_at
                and add_triggered(price, leg.side, next_trigger(leg.last_fill, leg.side, c.MARTINGALE_STEP_PERCENT))
                and self.targets.clear(plan.symbol, leg.side)):
            self._open(plan, leg, price, k=leg.level)

    # ---- seleção automática de pares (docs/MARTINGALE_HEDGE.md, "Seleção automática") ----
    def _rebalance(self, by_key: Dict[str, Dict[str, Any]], equity: float) -> None:
        """Par vermelho zerado (ambas as pernas) → melhor candidato verde/amarelo; par vermelho com
        perna aberta sai no zero-a-zero (RED_EXIT_AT_BREAKEVEN); nº de vagas = moedas da faixa da
        planilha; vaga livre sem verde/amarelo vai pro 1º vermelho do ranking. Sem score, nada muda. Com a troca automática
        ligada, as duas saídas por cor dão lugar a ela (Rotation) nos pares em operação: nunca duas regras tirando moeda."""
        c = config
        scores = self.score_cache.get()["scores"] if self.score_cache else {}
        if not scores:
            return
        self.rotation.review(equity, act=True)
        out = self.excluded                                                # drenando ou bloqueado pelo dono: uma leitura por passada
        normal = lambda: sum(s not in out for s in self.pairs)             # noqa: E731  em operação
        # a drenada pelo operador segura a vaga até zerar (a perna segue até o último degrau: a substituta somaria na
        # mesma margem); bloqueada e blacklist não ocupam. Pode passar de `slots`: ninguém sai, só não entra par novo.
        # A troca com a antiga já fechada também segura a vaga, até a moeda escolhida entrar.
        active = self.occupied
        row = sheet_row_index(equity)
        slots = COINTECH2U_SHEET[row][8] if row is not None else active()
        busy = {k.rsplit("_", 1)[0] for k in by_key.keys() | self._unseen}   # símbolo com posição na exchange
        order = rank_pairs({b + "USDT": scores.get(b + "USDT", {"color": "unknown"}) for b in strategy_universe(self.bot.exchange)})
        pos = {s: i for i, s in enumerate(order)}
        color = lambda s: scores.get(s, {}).get("color", "unknown")  # noqa: E731
        missing = getattr(self.bot.exchange, "missing_symbols", ())   # contrato inexistente neste ambiente (40034)
        chosen = set(self.swaps.values())              # destino de troca só entra na vaga da moeda que ele substitui
        free = [s for s in order if s not in self.pairs and s not in busy and s not in out and s not in missing and s not in chosen]
        candidates = [s for s in free if color(s) in ("green", "yellow")]
        reds = [s for s in free if color(s) == "red"]      # só pra vaga livre: 1º do ranking mesmo vermelho
        now = time.time()
        # zerada = exchange sem posição E perna local já resetada (leitura vazia transitória não troca par)
        flat = sorted((s for s, p in self.pairs.items() if s not in busy and s not in out and s not in chosen
                       and all(leg.level == 0 for leg in p.legs.values())),
                      key=lambda s: -pos.get(s, len(order)))  # pior 1º
        for sym in flat:
            if normal() <= slots:
                break
            del self.pairs[sym]
            self._announce(f"soltando vaga de {sym} (faixa da planilha pede {slots} moeda(s))")
        for sym in flat:
            if self.rotation.on or active() > slots:   # drenadas em excesso: trocar traria par novo sem caber
                break
            if sym not in self.pairs or color(sym) != "red" or now - self.pairs[sym].since < c.MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES * 60:
                continue
            new = self._take(candidates, now)
            if new is None:
                break
            del self.pairs[sym]
            self._announce(f"trocando slot {sym} → {new} ({sym[:-4]} vermelho: {'; '.join(scores[sym].get('reasons') or [])}; "
                           f"{new[:-4]} {'verde' if color(new) == 'green' else 'amarelo'}, {pos[new] + 1}º no ranking)")
        if c.MARTINGALE_RED_EXIT_AT_BREAKEVEN:
            # Par vermelho com perna aberta quase nunca zera (a perna que bate TP reabre na hora):
            # no zero-a-zero fecha as duas a mercado e cede a vaga. Só mexe em posição presente na
            # leitura; o candidato é só espiado até o fechamento confirmar.
            for sym in sorted((s for s in self.pairs if s in busy), key=lambda s: -pos.get(s, len(order))):
                if color(sym) != "red" or now - self.pairs[sym].since < c.MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES * 60:
                    continue
                if sym in self.swaps:   # o dono escolheu o destino e pediu para fechar no alvo, não a mercado
                    continue
                if self.rotation.on and self._can_add(sym):   # em operação ou drenada: sai no alvo, pela troca automática ou pelo dono
                    continue
                if sym not in out and active() > slots:   # idem; a drenada vermelha sai mesmo assim e libera a vaga
                    continue
                if any(f"{sym}_{side}" in self._unseen for side in SIDES):   # fecharia só um lado e soltaria o par com o outro aberto
                    continue
                open_legs = [by_key[k] for k in (f"{sym}_{side}" for side in SIDES) if k in by_key]
                pnl = sum(float(p.get("unrealized_pnl") or 0) for p in open_legs)
                if pnl < c.MARTINGALE_RED_EXIT_MIN_PNL_USDT:
                    continue
                new = self._peek(candidates)
                if new is None:
                    break
                self._announce(f"fechando {sym} no zero-a-zero ({pnl:+.2f}$) para liberar vaga: {sym[:-4]} vermelho "
                               f"({'; '.join(scores[sym].get('reasons') or [])}); candidato {new[:-4]} "
                               f"{'verde' if color(new) == 'green' else 'amarelo'} {pos[new] + 1}º")
                for p in open_legs:
                    if not self.bot.close_position(p, "Martingale: par vermelho saindo no zero-a-zero"):
                        logger.error(f"❌ Martingale: fechamento de {p['side']} {sym} falhou — par mantido na vaga")
                        break
                    self.pairs[sym].legs[p["side"]].reset()
                else:
                    del self.pairs[sym]
                    if sym in out:               # a vaga livre abaixo a reocupa, se couber
                        continue
                    new = self._take(candidates, now)
                    if new is not None:
                        self._announce(f"trocando slot {sym} → {new} ({new[:-4]} {pos[new] + 1}º no ranking)")
        while active() < slots:
            new = self._take(candidates, now)
            if new is not None:
                self._announce(f"ocupando vaga livre com {new} ({pos[new] + 1}º no ranking; faixa pede {slots} moeda(s))")
                continue
            new = self._take(reds, now)
            if new is None:
                if now - self._no_candidate_logged_at >= 3600:   # tick é ~2s; avisa 1×/hora
                    self._no_candidate_logged_at = now
                    logger.info(f"🎰 Martingale: faixa pede {slots} moeda(s), {active()} ativa(s) — nenhuma verde/amarela elegível no score")
                break
            self._announce(f"ocupando vaga livre com {new} ({pos[new] + 1}º no ranking, vermelho: "
                           f"{'; '.join(scores[new].get('reasons') or [])}; faixa pede {slots} moeda(s))")

    def _peek(self, candidates: List[str]) -> Optional[str]:
        """1º candidato cuja 1ª ordem cobre o minNotional (descarta os que não cabem); não ocupa vaga."""
        c = config
        first_fill = level_notional(self.base, c.MARTINGALE_MULTIPLIER, 0, self.double_first)
        while candidates:
            info = self.bot.exchange.get_symbol_info(candidates[0]) or {}
            if first_fill >= float(info.get("minNotional", 0) or 0):
                return candidates[0]
            logger.info(f"⏭️ Martingale: candidato {candidates[0]} pulado — 1ª ordem ${first_fill:.2f} < minNotional {info.get('minNotional')}")
            candidates.pop(0)
        return None

    def _take(self, candidates: List[str], now: float) -> Optional[str]:
        """Próximo candidato que cabe e existe na exchange; já entra em self.pairs."""
        while (sym := self._peek(candidates)) is not None:
            candidates.pop(0)
            self._add_pair(sym, self.bot.exchange.get_symbol_info(sym) or {}, since=now)
            if sym in self.pairs:
                return sym
        return None

    def _breaker_tick(self) -> None:
        """Amostra o BTC e, em trip/release, loga 1 linha, avisa no Telegram e salva o state (o worker expõe o
        evento ao dashboard/Web Push pelo bot_state). Nunca levanta pro tick."""
        try:
            ev = self.breaker.tick()
        except Exception as exc:
            logger.warning(f"⚠️ Freio de mercado: avaliação falhou ({exc})")
            return
        if ev is None:
            return
        hold = self.breaker.cfg.hold_minutes
        msg = (f"🛑 Freio de mercado: {ev['reason']}. Sem rodadas novas por {hold:g} min." if ev["kind"] == "trip"
               else f"✅ Freio de mercado liberado: {ev['reason']}.")
        logger.warning(msg)
        self.bot.telegram.send_message(msg)
        try:
            self.bot.save_state()
        except Exception as exc:
            logger.warning(f"⚠️ Freio de mercado: estado não salvo: {exc}")

    def _announce(self, msg: str) -> None:
        logger.info(f"🎰 Martingale: {msg}")
        self.bot.telegram.send_message(f"🎰 <b>Martingale</b>: {msg}")

    def _portfolio_stop(self, positions: List[Dict[str, Any]], equity: float) -> None:
        floor = self.stop_floor()
        unseen = [dict(p) for k, p in list(self.bot.known_positions.items()) if k in self._unseen]
        positions = positions + unseen
        logger.error(f"🛑 Martingale: STOP DE PORTFÓLIO — equity ${equity:.2f} ≤ piso ${floor:.2f} "
                     f"(pico ${self.peak:.2f}). Fechando {len(positions)} posição(ões) e pausando o bot.")
        failed = [p for p in positions if not (self.bot._close_unread if p in unseen else self.bot.close_position)(p, "Stop de portfólio")
                  or (p in unseen and self.bot.awaiting_close(p))]
        resumed = self._stop_pending
        if any(resumed or p in unseen for p in failed):   # fora da leitura: o stop só termina com ela fechada
            self.bot.paused = True
            if not self._stop_pending:
                self._stop_pending = True
                self._announce(f"stop de portfólio disparou, mas a corretora não mostra nem confirmou o fechamento de {', '.join(p['symbol'] + ' ' + p['side'] for p in failed)}. "
                               "Robô pausado e tentando fechar a cada ciclo.")
            return
        self._stop_pending = False
        self.stops += 1
        for plan in self.pairs.values():
            for leg in plan.legs.values():
                leg.reset()
        self.bot.paused = True
        dropped = [f"{src[:-4]} → {dst[:-4]}" for src, dst in list(self.swaps.items())]
        self.swaps.clear()                        # quem retomar decide de novo; a moeda de saída segue drenada
        self._swap_wait.clear()
        self.rotation.cancel("stop")
        peak, self.peak = self.peak, equity       # próximo ciclo (se um humano retomar) mede do zero
        self._reset_transfer_reference()
        self.bot.telegram.send_message(
            f"🛑 <b>MARTINGALE — STOP DE PORTFÓLIO</b>\nEquity ${equity:.2f} caiu ${peak - equity:.2f} "
            f"do pico ${peak:.2f}. " + ("Todas as posições estão fechadas" if resumed else f"{len(positions) - len(failed)} posição(ões) fechadas a mercado")
            + (f", {len(failed)} FALHARAM ({', '.join(p['symbol'] + ' ' + p['side'] for p in failed)}) — verifique na exchange"
               if failed else "")
            + (".\nA corretora chegou a não mostrar posição: confira no app se restou alguma parte" if unseen or resumed else "")
            + (f".\nTroca cancelada: {', '.join(dropped)}" if dropped else "")
            + ".\nBot PAUSADO: retome com /resume só depois de decidir se continua."
        )

    # ---- execução ----
    def _has_open_leg(self, plan: PairPlan) -> bool:
        """Par com posição na exchange ou perna aberta neste tick: nunca sai da escada (a perna ficaria sem alvo)."""
        return plan.symbol in self._held or any(leg.level > 0 for leg in plan.legs.values())

    def _open(self, plan: PairPlan, leg: Leg, price: float, *, k: int) -> bool:
        """Fill do nível k (0 = base) a mercado. Atualiza o estado da perna (média/qty locais
        a partir do próprio fill; a exchange reconcilia quando refletir a qty)."""
        bot, ex, c = self.bot, self.bot.exchange, config
        sym, side = plan.symbol, leg.side
        if sym in getattr(ex, "missing_symbols", ()):
            # 40034 na margin-mode/alavancagem/ordem: o demo da Bitget não tem este contrato; sem isto
            # a vaga repetia a ordem a cada tick (AAVE/ARB, 04/12/26). _rebalance não o escolhe de novo.
            if not self._has_open_leg(plan) and self.pairs.pop(sym, None) is not None:
                logger.warning(f"⚠️ Martingale: {sym} não existe nesta exchange/ambiente (40034) — vaga liberada")
            return False
        # ciclo novo (k=0) nasce com a base atual; adições seguem a base com que a escada abriu
        base = self.base if k == 0 else (leg.base or self.base)
        notional = level_notional(base, c.MARTINGALE_MULTIPLIER, k, self.double_first)
        qty = _round_qty_for_min_notional(notional / price, price, plan.info)
        if qty <= 0:
            return False
        what = "abrindo base" if k == 0 else f"adicionando nível {k}"
        logger.info(f"🎰 Martingale: {what} {side} {sym} qty {qty} (~${qty * price:.2f}) @ ~{price}")
        order = ex.place_market_order(symbol=sym, side="BUY" if side == "LONG" else "SELL",
                                      position_side=side, quantity=qty)
        if not order:
            if k > 0:
                # 45121 (mark vs market) no LINK SHORT, 05/12/26: sem isto a adição era retentada a cada tick.
                leg.add_retry_at = time.monotonic() + ADD_RETRY_BACKOFF_S
                logger.warning(f"⚠️ Martingale: {side} {sym} adição nível {k} recusada — nova tentativa em "
                               f"{ADD_RETRY_BACKOFF_S / 60:.0f} min")
                return False
            logger.error(f"❌ Martingale: ordem {what} {side} {sym} falhou")
            held = self._has_open_leg(plan)
            no_margin = is_margin_error(getattr(ex, "last_order_error", None))
            if no_margin or (held and self._base_rejects.get(sym, 0) + 1 >= BASE_REJECT_LIMIT):
                self._base_rejects.pop(sym, None)
                self._base_retry_at[sym] = time.monotonic() + BASE_RETRY_BACKOFF_S
                logger.warning(f"⚠️ Martingale: {'sem margem livre para' if no_margin else 'exchange recusou'} a base {side} {sym} "
                               f"(~${qty * price:.2f}) — nova tentativa em {BASE_RETRY_BACKOFF_S / 60:.0f} min"
                               + ("; o alvo da posição aberta no par segue valendo" if held else ""))
                return False
            # Genérico pros códigos que não tratamos um a um (40805 "Unsupported operation" no CRV,
            # 05/12/26): a base que a exchange recusa seguidas vezes não vai abrir no tick seguinte.
            self._base_rejects[sym] = self._base_rejects.get(sym, 0) + 1
            if self._base_rejects[sym] >= BASE_REJECT_LIMIT:
                mark = getattr(ex, "_mark_missing", None)   # Bitget persiste; _rebalance não o escolhe de novo
                if mark:
                    mark(sym)
                if sym in self.swaps.values():   # sem isto a troca a recolocaria na vaga a cada tick
                    self._swap_rejected.add(sym)
                self.pairs.pop(sym, None)
                self._base_rejects.pop(sym, None)
                logger.warning(f"⚠️ Martingale: {sym} base rejeitada {BASE_REJECT_LIMIT}× seguidas — vaga liberada")
            return False
        fill = _fill_price(order, price, f"Martingale {what} {side} {sym}")
        if k == 0:
            leg.reset()
            leg.base = base
            self._base_rejects.pop(sym, None)
            self._base_retry_at.pop(sym, None)
        leg.add_retry_at = 0.0
        leg.avg, leg.qty = add_fill(leg.avg, leg.qty, fill, float(order.get("executedQty") or 0) or qty)
        # Degrau medido do pior entre fill e mark: um fill acima do mercado (book raso do testnet,
        # 08/11/26) deixaria o próximo gatilho já satisfeito no tick seguinte.
        leg.last_fill = min(fill, price) if side == "LONG" else max(fill, price)
        leg.level, leg.last_add_ts = k + 1, time.time()
        if k == 0:
            bot.ledger.record_trade_opened(
                symbol=sym, signal=f"MARTINGALE_{side}", side=side, quantity=qty,
                order_size=qty * fill / max(float(c.MARTINGALE_LEVERAGE), 1.0), entry_price=fill,
                stop_loss=None, take_profit=tp_price(fill, side, c.MARTINGALE_TP_PERCENT),
                strategy_name=STRATEGY_TYPE, strategy_type=STRATEGY_TYPE,
            )
            bot.positions.open(symbol=sym, side=side, entry_price=fill, quantity=qty,
                               strategy_name=STRATEGY_TYPE, strategy_type=STRATEGY_TYPE)
            bot.telegram.send_trade_alert(symbol=sym, action=f"OPEN_{side}", price=fill, quantity=qty,
                                          strategy_name=STRATEGY_TYPE)
        logger.info(f"✅ Martingale: {side} {sym} nível {leg.level}/{c.MARTINGALE_MAX_LEVELS} @ {fill}; "
                    f"próxima adição em {next_trigger(leg.last_fill, side, c.MARTINGALE_STEP_PERCENT):.6g}")
        return True
