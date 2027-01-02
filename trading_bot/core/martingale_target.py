"""Ordem pronta no alvo (docs/ORDEM_NO_ALVO.md): com a chave da conta ligada, quando o preço chega perto do alvo de uma perna o
robô deixa parada na corretora a ordem limite que a fecha, com a taxa de maker. Se o alvo bater e ela não preencher em
MARTINGALE_TARGET_ORDER_WAIT_SECONDS, o fechamento é a mercado. Alvo batido sempre fecha: o preço voltar na espera não o desfaz.

Aqui só se decide QUANDO a ordem existe. Quem garante que ela não atrapalhe um fechamento (stop, manual, qualquer outro) é o cliente
da corretora, que a cancela antes de toda ordem de fechar (BitgetConnection.release_target_order)."""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Tuple

from .config import config
from .martingale_rotation import AccountSwitch

if TYPE_CHECKING:
    from .martingale import Leg, MartingaleRunner

logger = logging.getLogger(__name__)

FAR_FACTOR = 2.0       # a ordem sai quando o preço se afasta do alvo mais que isto × a distância em que ela entra
SENT_S = 10.0          # enviada e ainda desconhecida pela corretora depois disto: não entrou
FILLED_S = 30.0        # ordem e leitura de posições discordam (preenchida com a perna aberta, ou o contrário): tempo para se acertarem
RETRY_S = 15.0         # ordem recusada: espera antes de tentar de novo
CLEAN_RETRY_S = 60.0   # conferência de ordens esquecidas que falhou
GIVE_UP_PCT = 0.05     # na espera, o preço voltou mais que isto (%) para trás do alvo: fecha a mercado já


class AccountTargetOrder(AccountSwitch):
    read, label = "account_target_order", "ordem pronta no alvo"


def gap_pct(price: float, side: str, target: float) -> float:
    """Quanto falta para o alvo, em % do preço (negativo = já passou)."""
    return (target - price) * (1 if side == "LONG" else -1) / price * 100.0


def covers(order: Dict[str, Any], qty: float) -> bool:
    """A ordem é da perna inteira? Preenchendo agora, a leitura de posições (mais velha) fica no meio do caminho."""
    return (order["qty"] - order["filled"]) * (1 - 1e-6) <= qty <= order["qty"] * (1 + 1e-6)


def same_target(a: float, b: float) -> bool:
    return abs(a - b) <= b * 1e-6


class TargetOrders:
    """`sync` roda a cada tick; `due` a cada perna aberta, e `follow` na que não vai fechar agora; `clear` antes de um degrau ou de
    uma base; `settle` no monitor, quando a perna sumiu da leitura. Nenhum deles levanta. Com a chave desligada e sem ordem
    pendente, nada disso vai à corretora."""

    def __init__(self, runner: "MartingaleRunner", store_factory: Callable[[], Any], account_id: int):
        self.runner = runner
        self.switch = AccountTargetOrder(store_factory, account_id)
        self.armed = False               # pode pôr ordem nova: ligada, salva como ligada e sem ordem esquecida na corretora
        self.stats: Dict[str, float] = self._zero()
        self._saved: Dict[str, Any] = {}   # ordens do bot_state, até o cliente recebê-las (_restore)
        self._clean = False              # já conferiu, neste processo, se ficou ordem sem registro
        self._clean_at = float("-inf")
        self._was_on = False             # "ligada" já foi gravada no bot_state: só então uma queda deixa rastro para a limpeza
        self._retry_at: Dict[str, float] = {}
        self._done_at: Dict[str, float] = {}
        self._hit: Dict[str, Tuple[float, float, float]] = {}   # alvo batido, esperando a ordem: (quando, alvo, preço a mercado ali)

    @staticmethod
    def _zero() -> Dict[str, float]:
        """fills = fechamentos inteiros pela ordem; market = pelo mercado com a chave ligada; saved = taxa poupada; missed = o que o
        robô teria ganho a mais fechando a mercado quando notou o fechamento (negativo: o preço já tinha voltado)."""
        return {"since": 0.0, "fills": 0, "market": 0, "usd": 0.0, "saved": 0.0, "missed": 0.0}

    @property
    def ex(self) -> Any:
        return self.runner.bot.exchange

    @property
    def supported(self) -> bool:
        return hasattr(self.ex, "place_target_order")

    # ---- persistência e painel ----
    def state(self) -> Dict[str, Any]:
        orders = self._saved or (self.ex.target_orders() if self.supported else {})
        return {"on": self.switch.on, "orders": orders, "stats": dict(self.stats)}

    def load(self, state: Dict[str, Any]) -> None:
        self.switch.on = self._was_on = bool(state.get("on"))
        self._saved = {str(k): dict(o) for k, o in (state.get("orders") or {}).items()}
        self.stats = {**self._zero(), **{k: v for k, v in (state.get("stats") or {}).items() if k in self._zero()}}

    def payload(self) -> Dict[str, Any]:
        live = self.ex.target_orders() if self.supported else {}
        return {"on": self.switch.on, "supported": self.supported, "demo": bool(getattr(self.ex, "demo", False)),
                "near": config.MARTINGALE_TARGET_ORDER_NEAR_PERCENT,
                "wait": config.MARTINGALE_TARGET_ORDER_WAIT_SECONDS, "stats": dict(self.stats),
                "live": [{"symbol": o["symbol"], "side": o["side"], "price": o["price"]} for o in live.values()]}

    # ---- a cada tick ----
    def sync(self) -> None:
        """Relê a chave, devolve ao cliente as ordens do restart, limpa as esquecidas e, desligada, tira as que houver."""
        try:
            self._sync()
        except Exception as exc:
            self.armed = False
            logger.warning(f"⚠️ Martingale: ordem no alvo sem efeito neste tick ({exc})")

    def _restore(self) -> None:
        """Devolve ao cliente as ordens do bot_state. Também no settle: depois do restart o monitor roda antes do 1º sync."""
        self.ex.on_target_fill = self._note_fill
        if self._saved:
            self.ex.load_target_orders(self._saved)
            self._saved = {}

    def _sync(self) -> None:
        on, was_on = self.switch.get(), self._was_on
        self._was_on = on
        if not self.supported:
            self.armed = False
            return
        ex = self.ex
        self._restore()
        now = time.monotonic()
        if not self._clean and (on or was_on) and now - self._clean_at >= CLEAN_RETRY_S:
            self._clean_at = now
            ex.cancel_forgotten_targets()
            self._clean = True
        self.armed = on and was_on and self._clean
        if self.armed and not self.stats["since"]:
            self.stats["since"] = time.time()
        if not on:
            for order in list(ex.target_orders().values()):
                ex.release_target_order(order["symbol"], order["side"])

    def due(self, symbol: str, leg: "Leg", qty: float, price: float, target: float, hit: bool) -> bool:
        """Fecha a perna a mercado agora? Sem ordem na corretora, é `hit` (o alvo bateu), como sempre. Com ela, só depois da
        espera, ou antes se o preço voltar; a marca fica até a perna fechar, e um fechamento que falhou é repetido."""
        key, now = f"{symbol}_{leg.side}", time.monotonic()
        mark = self._hit.get(key)
        late = bool(mark) and now - mark[0] > config.MARTINGALE_TARGET_ORDER_WAIT_SECONDS + FILLED_S
        if mark and (not same_target(mark[1], target) or (late and not hit)):
            del self._hit[key]   # outra rodada ou outro tamanho; ou o robô parou no meio, e vale só o preço de agora
            mark = None
        if not (hit or mark):
            return False
        try:
            waited = now - mark[0] if mark else 0.0
            if (waited < config.MARTINGALE_TARGET_ORDER_WAIT_SECONDS and gap_pct(price, leg.side, target) <= GIVE_UP_PCT
                    and self._resting(symbol, leg.side, qty, target)):
                if not mark:
                    self._hit[key] = (now, target, self._market_price(symbol, leg.side))
                return False
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: espera da ordem no alvo de {leg.side} {symbol} interrompida ({exc})")
        return True

    def _resting(self, symbol: str, side: str, qty: float, target: float) -> bool:
        """A ordem está na corretora, no alvo de agora, e cobre a perna inteira?"""
        order = self.ex.target_order(symbol, side) if self.supported and self.armed else None
        if order and order["state"] == "sent":
            order = self.ex.refresh_target_order(symbol, side)
        return bool(order and order["state"] in ("live", "partially_filled") and covers(order, qty) and same_target(order["target"], target))

    def follow(self, symbol: str, leg: "Leg", qty: float, price: float, target: float) -> None:
        """Perna aberta que não vai fechar neste tick: põe, mantém ou tira a ordem. `qty` = tamanho na leitura deste tick."""
        try:
            if self.supported:
                self._follow(symbol, leg, qty, price, target)
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: ordem no alvo de {leg.side} {symbol} não avaliada ({exc})")

    def _follow(self, symbol: str, leg: "Leg", qty: float, price: float, target: float) -> None:
        ex, key, near = self.ex, f"{symbol}_{leg.side}", config.MARTINGALE_TARGET_ORDER_NEAR_PERCENT
        gap, order = gap_pct(price, leg.side, target), ex.target_order(symbol, leg.side)
        if order is None:
            self._done_at.pop(key, None)
            same = abs(qty - leg.qty) <= 1e-9 * max(qty, leg.qty)   # a leitura já mostra o último degrau
            closing = key in self.runner.bot.closing_keys   # o painel está fechando esta perna agora
            if self.armed and same and not closing and gap <= near and time.monotonic() >= self._retry_at.get(key, 0.0):
                if ex.place_target_order(symbol, leg.side, qty, target) is None:
                    self._retry_at[key] = time.monotonic() + RETRY_S
                else:
                    logger.info(f"🎯 Martingale: ordem de fechamento de {leg.side} {symbol} parada no alvo ({target:.6g})")
            return

        if order["state"] == "sent" or not covers(order, qty):
            order = ex.refresh_target_order(symbol, leg.side) or order
        if order["state"] == "filled" and time.monotonic() - self._done_at.setdefault(key, time.monotonic()) < FILLED_S:
            return   # a leitura ainda vai mostrar a perna fechada; quem registra é o monitor (settle)
        unknown = order["state"] == "sent" and time.time() - order["at"] >= SENT_S
        keep = (self.armed and covers(order, qty) and not unknown and order["state"] not in ("filled", "canceled")
                and gap <= near * FAR_FACTOR and same_target(order["target"], target))
        if not keep:
            if order["state"] == "canceled" and not order["filled"]:
                self._retry_at[key] = time.monotonic() + RETRY_S   # a corretora a tirou (entraria como taker)
            ex.release_target_order(symbol, leg.side)

    def clear(self, symbol: str, side: str, *, closed: bool = False) -> bool:
        """Tira a ordem antes de um degrau (ela cobre só o tamanho antigo) ou de uma base nova. False = não abra nada neste tick:
        a corretora não confirmou ou, com a perna ainda aberta (`closed` False), a ordem acabou de fechá-la."""
        try:
            self._hit.pop(f"{symbol}_{side}", None)   # a rodada acabou, ou a perna vai mudar de tamanho e de alvo
            if not self.supported or self.ex.target_order(symbol, side) is None:
                return True
            order = self.ex.release_target_order(symbol, side)
            return order is None or order["state"] == "canceled" or (closed and order["state"] == "filled")
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: ordem no alvo de {side} {symbol} não cancelada ({exc})")
            return False

    # ---- fechamentos ----
    def settle(self, missing: Dict[str, Dict[str, Any]]) -> List[str]:
        """Pernas que sumiram da leitura porque a ordem no alvo as fechou: registra como qualquer fechamento no alvo. Devolve as
        chaves que o monitor não deve tratar agora: as registradas e, por até FILLED_S, as que têm ordem cuja situação não deu para
        ler (sem isto sairiam com preço aproximado). As outras seguem o caminho de sempre (_confirm_closes)."""
        done: List[str] = []
        for key, info in missing.items() if self.supported else ():
            try:
                self._restore()
                symbol, side = info["symbol"], info["side"]
                if self.ex.target_order(symbol, side) is None:
                    continue
                order = self.ex.take_filled_target(symbol, side)
                if not order:
                    left = self.ex.target_order(symbol, side)
                    if left and left["state"] not in ("filled", "canceled") and time.monotonic() - self._done_at.setdefault(key, time.monotonic()) < FILLED_S:
                        done.append(key)
                    continue
                self._done_at.pop(key, None)
                plan = self.runner.pairs.get(symbol)
                level = plan.legs[side].level if plan else 1
                pos = {"symbol": symbol, "side": side, "entry_price": float(info["entry_price"]), "quantity": order["closedQty"]}
                if self.runner.bot.execution_engine.close_position_with_notification(pos, f"Martingale TP nível {level}", order):
                    self.runner.bot.positions.close(key)
                    done.append(key)
            except Exception as exc:   # segue pelo caminho de sempre, que confere os fills
                logger.warning(f"⚠️ {key}: fechamento pela ordem no alvo não registrado aqui ({exc})")
        return done

    def _note_fill(self, order: Dict[str, Any]) -> None:
        """Resultado de uma ordem que preencheu (inteira ou em parte), chamado pelo cliente uma vez por ordem."""
        st, usd = self.stats, order["filled"] * order["avg"]
        taker = float((getattr(self.runner.bot, "commission_rates", None) or {}).get("taker_rate") or 0.0006)
        st["usd"] += usd
        st["saved"] += usd * taker - order["fee"]
        if order["state"] != "filled":
            return
        st["fills"] += 1
        mark = self._hit.get(f"{order['symbol']}_{order['side']}")   # preencheu na espera: sem ela, teria saído quando o alvo bateu
        self._compare(mark[2] if mark else self._market_price(order["symbol"], order["side"]), order["side"], order["price"], order["filled"])

    def _market_price(self, symbol: str, side: str) -> float:
        """Onde um fechamento a mercado sairia agora: long pelo comprador, short pelo vendedor. 0 = não dá para saber."""
        if getattr(self.ex, "demo", False):
            return 0.0   # o ticker público é o do mercado real; o simulador tem o preço dele
        try:
            ticker = self.ex.get_symbol_ticker(symbol)
            return float(ticker.get("bid" if side == "LONG" else "ask") or ticker.get("price") or 0)
        except Exception as exc:
            logger.warning(f"⚠️ {side} {symbol}: preço a mercado não lido para a estimativa da ordem no alvo ({exc})")
            return 0.0

    def _compare(self, market: float, side: str, got: float, qty: float) -> None:
        """Anota o que o robô teria ganho a mais fechando em `market` em vez de `got`."""
        if market > 0 and got > 0:
            self.stats["missed"] -= gap_pct(market, side, got) / 100.0 * market * qty

    def count_market(self, symbol: str, side: str, qty: float, fills_before: float) -> None:
        """O robô fechou no alvo: conta como mercado se a ordem não o fechou inteiro, com o que a espera custou ou rendeu."""
        mark = self._hit.pop(f"{symbol}_{side}", None)
        if self.armed and self.stats["fills"] == fills_before:
            self.stats["market"] += 1
            if mark:
                self._compare(mark[2], side, self._market_price(symbol, side), qty)
