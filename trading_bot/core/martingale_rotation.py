"""Troca automática de moedas do martingale (docs/MARTINGALE_HEDGE.md, "Troca automática"): com a chave da conta ligada, a
pior moeda em operação que saiu das melhores do ranking é drenada, uma por vez, e a melhor daquele momento ocupa a vaga
quando ela fecha. Só mexe em marca de drenagem e em vaga: nenhuma ordem sai daqui."""
from __future__ import annotations

import logging
import math
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple

from ..services.martingale_pair_score import (
    _COLOR_RANK, COINTECH2U_SHEET, rank_pairs, rank_score, sheet_row_index, strategy_universe, universe_loaded,
)
from .config import config

if TYPE_CHECKING:
    from .martingale import MartingaleRunner

logger = logging.getLogger(__name__)

MIN_SCORE_GAP = 0.25   # mesma cor: a candidata precisa de nota ao menos isto menor (menos disso é ruído do ranking)
NO_CONTRACT = "a corretora não informou o contrato"   # swap_refusal sem leitura: não prova que a moeda não serve
DOUBT_ROUNDS = 2       # rodadas de nota que a moeda saindo espera por uma que ficou sem leitura; depois decide sem ela
LOG_SIZE = 6           # acontecimentos guardados para o cartão da página Moedas
WHY = {"back": "voltou às melhores do ranking", "off": "a troca automática foi desligada", "blocked": "a moeda foi bloqueada",
       "owner": "o dono decidiu o destino da moeda", "other": "o dono mandou outra moeda sair", "stop": "stop de portfólio",
       "gone": "a moeda saiu da vaga"}


class AccountSwitch:
    """Chave liga/desliga da conta no platform.db (cache de 30 s), igual no processo do painel e no worker. Falha de leitura
    mantém o último valor (o do bot_state no restart, via `on`) e avisa 1 vez até voltar a ler. A subclasse diz `read` (método do
    PlatformStore) e `label` (nome no log)."""
    read = label = ""

    def __init__(self, store_factory: Callable[[], Any], account_id: int, ttl: float = 30.0):
        self._factory, self._store, self.account_id, self.ttl = store_factory, None, account_id, ttl
        self.on = False
        self._read_at = -math.inf
        self._warned = False

    def get(self) -> bool:
        now = time.monotonic()
        if now - self._read_at < self.ttl:
            return self.on
        self._read_at = now
        try:
            if self._store is None:
                self._store = self._factory()
            on = bool(getattr(self._store, self.read)(self.account_id))
            if on != self.on:
                logger.info(f"🔄 Conta {self.account_id}: {self.label} {'ligada' if on else 'desligada'} pelo dono")
            self.on, self._warned = on, False
        except Exception as exc:
            if not self._warned:
                logger.warning(f"⚠️ Chave de {self.label} da conta {self.account_id} ilegível ({exc}); mantendo {self.on}")
                self._warned = True
        return self.on


class AccountAutoRotate(AccountSwitch):
    read, label = "account_auto_rotate", "troca automática"


class Rotation:
    """`coin` = a moeda saindo pela troca automática ("" = nenhuma). Ela está em runner.drain e segura a própria vaga até a
    substituta entrar, então restart, pausa e freio no meio não deixam vaga vazia. Persistida no bot_state (state/load)."""

    def __init__(self, runner: "MartingaleRunner", store_factory: Callable[[], Any], account_id: int):
        self.runner = runner
        self.switch = AccountAutoRotate(store_factory, account_id)
        self.on = False                          # chave ligada E seleção automática ativa; atualizada a cada tick (sync)
        self.coin = ""
        self.since: Dict[str, float] = {}        # par → epoch em que ocupou a vaga (state antigo: conta da 1ª leitura)
        self.log: List[Dict[str, Any]] = []      # últimos começo/cancelamento/entrada, o mais novo no fim
        self.view: Optional[Dict[str, Any]] = None   # última comparação com o ranking (painel); None = ainda sem ranking
        self.ahead: Set[str] = set()             # moedas que estavam à frente de `coin` na última avaliação (_doubt)
        self.doubts: Dict[str, float] = {}       # moeda sem leitura → epoch da 1ª avaliação sem ela (_unsure)
        self._off_key: Any = None                # desligada: com que ranking, pares e faixa `view` foi feita

    # ---- persistência e painel ----
    def state(self) -> Dict[str, Any]:
        return {"on": self.switch.on, "coin": self.coin, "since": dict(self.since), "log": list(self.log)}

    def load(self, state: Dict[str, Any]) -> None:
        self.switch.on = bool(state.get("on"))
        self.coin = str(state.get("coin") or "")
        self.since = {str(s): float(t) for s, t in (state.get("since") or {}).items()}
        self.log = [dict(e) for e in state.get("log") or []][-LOG_SIZE:]

    def payload(self) -> Dict[str, Any]:
        return {"on": self.on, "auto_pairs": bool(config.MARTINGALE_AUTO_PAIRS), "coin": self.coin, "view": self.view, "log": list(self.log)}

    # ---- começo e fim ----
    def _note(self, kind: str, coin: str, **extra: str) -> None:
        self.log = (self.log + [{"at": time.time(), "kind": kind, "coin": coin, **extra}])[-LOG_SIZE:]

    def cancel(self, why: str) -> None:
        """A moeda volta à operação normal (a marca de drenagem era da troca automática)."""
        coin, self.coin = self.coin, ""
        if not coin:
            return
        if coin not in self.runner._fixed_drain():
            self.runner.drain.discard(coin)
        self._note("cancel", coin, why=why)
        self.runner._announce(f"troca automática de {coin} cancelada: {WHY[why]}")

    def owner_acted(self, symbol: str, *, keep: bool) -> None:
        """Manter, Drenar ou Trocar do dono em `symbol` vence: quem chama cuida da drenagem. Manter dá a espera de novo."""
        if keep:
            self.since[symbol] = time.time()
        if symbol == self.coin:
            self.coin = ""
            self._note("cancel", symbol, why="owner")
            logger.info(f"🎰 Martingale: troca automática de {symbol} cancelada: {WHY['owner']}")

    def sync(self) -> None:
        """Todo tick, mesmo pausado: relê a chave, marca desde quando cada par está na vaga e desfaz a troca que não vale mais."""
        r, now = self.runner, time.time()
        self.on = self.switch.get() and bool(config.MARTINGALE_AUTO_PAIRS)
        self.since = {s: self.since.get(s, now) for s in list(r.pairs)}
        coin = self.coin
        if not coin:
            return
        if coin not in r.pairs:
            self.cancel("gone")
        elif coin in r.swaps or coin not in r.drain:   # ação do dono por fora de owner_acted (state salvo no meio dela)
            self.owner_acted(coin, keep=coin not in r.drain)
        elif coin in r._fixed_drain() or not r._can_add(coin):
            self.cancel("blocked")
        elif not self.on:
            self.cancel("off")
        elif self._other_leaving():
            self.cancel("other")

    def _other_leaving(self) -> bool:
        r = self.runner
        out = r.excluded
        return bool(r.swaps) or any(s != self.coin and s in out for s in list(r.pairs))

    # ---- comparação com o ranking ----
    def review(self, equity: float, *, act: bool) -> None:
        """Compara os pares em operação com as melhores do ranking. `act` = a seleção roda neste tick (não pausado, sem freio):
        só então começa, cancela ou conclui. Desligada, só mostra ao painel o que faria. Nunca levanta pro tick."""
        if not act and not self.on:
            self.view = self._off_key = None
            return
        try:
            self._review(equity, act)
        except Exception as exc:
            logger.warning(f"⚠️ Martingale: troca automática não avaliada neste tick ({exc})")

    def _review(self, equity: float, act: bool) -> None:
        r = self.runner
        scores = r.score_cache.get()["scores"] if r.score_cache else {}
        if not scores:
            self.view = None
            return
        row = sheet_row_index(equity)
        if not self.on:   # só o cartão usa: refaz quando algo muda (e a cada minuto, pela espera de 6 h), nunca indo à corretora
            key = (scores, list(r.pairs), row, int(time.time() // 60))
            if key == self._off_key:
                return
            self._off_key = key
        else:
            self._off_key = None
        ready = getattr(r.bot.exchange, "contracts_ready", None)
        readable = ready(self.on) if ready else self.on
        if self.on and not readable:
            return   # sem a lista de contratos nenhuma decisão é confiável: não começa, não cancela e não conclui
        # o par em operação entra no ranking mesmo fora do universo (tickers indisponíveis encolhem o universo)
        names = {b + "USDT" for b in strategy_universe(r.bot.exchange)} | set(r.pairs)
        order = rank_pairs({s: scores.get(s, {"color": "unknown"}) for s in names})
        out, chosen = r.excluded, set(r.swaps.values())

        def color(s: str) -> str:
            return str(scores.get(s, {}).get("color", "unknown"))

        def eligible(s: str) -> bool:
            if s in r.pairs:
                return s == self.coin or s not in out
            return color(s) != "unknown" and s not in out and s not in chosen and not r.swap_refusal(s, readable)

        occupied = r.occupied()
        slots = COINTECH2U_SHEET[row][8] if row is not None else occupied
        best: List[str] = []
        for sym in order:
            if len(best) >= slots:
                break
            if eligible(sym):
                best.append(sym)

        if act and self.on and self.coin:
            if self.coin in best:
                ahead = set(best[:best.index(self.coin)])
                if len(ahead | self._unsure(scores, names)) < slots:   # mesmo contando as que não deu para ler, ela está entre as melhores
                    self.cancel("back")
            elif self._flat(self.coin):
                self._finish([s for s in order if s not in r.pairs and eligible(s)], drop=occupied > slots)
        enters = next((s for s in best if s not in r.pairs), "")
        leaves, wait = self.coin, ""
        if not leaves and enters:
            leaves, wait = self._weakest([s for s in reversed(order) if s in r.pairs and s not in best and s not in out],
                                         enters, scores)
            wait = self._hold(row is not None and occupied == slots) or wait
            if act and self.on and leaves and not wait:
                self._start(leaves, enters, order)
        unsure: Set[str] = set()
        if self.coin:
            before = {s for s in order[:order.index(self.coin)] if eligible(s)}
            unsure = self._unsure(scores, names) - before
            self.ahead = before | unsure
        self.view = {"slots": slots, "best": best, "leaves": leaves, "enters": enters, "wait": wait,
                     "unsure": sorted(unsure) if self.coin in best else [],   # é por elas que a moeda saindo ainda espera
                     "ranks": {s: order.index(s) + 1 for s in {*r.pairs, *best} if color(s) != "unknown"}}

    def _was_ahead(self) -> Set[str]:
        """Depois de reinício só se sabe da moeda que motivou a troca (no log) e das outras em operação."""
        return self.ahead or {str(e.get("to") or "") for e in self.log[-1:]} | set(self.runner.pairs) - {self.coin}

    def _unsure(self, scores: Dict[str, Dict[str, Any]], names: Set[str]) -> Set[str]:
        """As que estavam à frente e seguem sem leitura, cada uma por no máximo DOUBT_ROUNDS rodadas de nota: sem prazo, uma
        moeda que nunca mais fosse avaliada seguraria a vaga da que já fechou. A leitura que volta zera o prazo."""
        now, limit = time.time(), DOUBT_ROUNDS * config.MARTINGALE_SCORE_REFRESH_MINUTES * 60
        self.doubts = {s: self.doubts.get(s, now) for s in self._was_ahead() | set(self.doubts) if self._doubt(s, scores, names)}
        return {s for s, since in self.doubts.items() if now - since < limit}

    def _doubt(self, sym: str, scores: Dict[str, Dict[str, Any]], names: Set[str]) -> bool:
        """`sym` estava à frente e sumiu do ranking por falta de leitura (nota, universo ou contrato), não por ter piorado?
        Lista de contratos lida (contracts_ready) em que ela não está é resposta: foi deslistada."""
        r = self.runner
        if not sym or sym in r.excluded:
            return False
        if sym not in r.pairs:
            why = r.swap_refusal(sym)
            if why:
                return why == NO_CONTRACT and not hasattr(r.bot.exchange, "contracts_ready")
            if sym not in names:   # fora do universo: só vale como saída se ele foi lido e a rodada de nota já a tirou também
                return sym in scores or not universe_loaded(r.bot.exchange)
        return str(scores.get(sym, {}).get("color", "unknown")) == "unknown"

    def _weakest(self, worst_first: List[str], enters: str, scores: Dict[str, Dict[str, Any]]) -> Tuple[str, str]:
        """(moeda, "") que pode sair; senão a pior colocada e o que falta: "margin" ou "age"."""
        held = ("", "")
        new = scores[enters]
        for sym in worst_first:
            sc = scores.get(sym) or {}
            old_score, new_score = rank_score(sc), rank_score(new)
            if old_score is None or new_score is None:
                continue   # sem avaliação não dá para dizer que perdeu a posição
            better = _COLOR_RANK[new["color"]] < _COLOR_RANK[sc["color"]] or old_score - new_score >= MIN_SCORE_GAP - 1e-9
            old_enough = time.time() - self.since.get(sym, time.time()) >= config.MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES * 60
            if better and old_enough:
                return sym, ""
            held = held if held[0] else (sym, "age" if better else "margin")
        return held

    def _hold(self, fits: bool) -> str:
        """O que impede começar qualquer troca agora; "" = nada."""
        bot = self.runner.bot
        if bot.paused:
            return "paused"
        if self.runner.breaker.active:
            return "breaker"
        if not getattr(bot, "allow_new_cycles", True):
            return "credit"
        if self._other_leaving():
            return "leaving"
        return "" if fits else "slots"

    def _flat(self, sym: str) -> bool:
        return not self.runner._has_open_leg(self.runner.pairs[sym])

    def _start(self, sym: str, enters: str, order: List[str]) -> None:
        self.coin, self.ahead, self.doubts = sym, set(), {}
        self.runner.drain.add(sym)
        self._note("start", sym, to=enters)
        self.runner._announce(f"troca automática: {sym} começou a sair ({order.index(sym) + 1}º no ranking; {enters} é {order.index(enters) + 1}º). "
                              "As posições fecham no alvo e só então entra a melhor do ranking")

    def _finish(self, candidates: List[str], *, drop: bool) -> None:
        """A moeda fechou: entra a melhor de agora no lugar. `drop` = a faixa encolheu e a vaga dela não existe mais. Sem
        candidata que caiba ela continua na vaga, sem abrir nada, e tenta de novo no próximo tick."""
        r, coin = self.runner, self.coin
        new = None if drop else r._take(candidates, time.time())
        if new is None and not drop:
            return
        if self.coin != coin:   # o dono decidiu o destino dela enquanto a nova entrava (o painel roda noutra thread): vale o dele
            if new is not None:
                del r.pairs[new]   # ainda sem ordem: a base só abre no fim do tick
            return
        del r.pairs[coin]   # a marca de drenagem fica: _release_drained conta a espera antes de ela voltar a ser opção
        self.coin = ""
        if new is None:
            self._note("exit", coin)
            r._announce(f"troca automática: {coin} fechou e saiu; a faixa da banca pede menos moedas")
            return
        self._note("enter", coin, to=new)
        r._announce(f"troca automática: {coin} fechou e {new} entrou na vaga")
