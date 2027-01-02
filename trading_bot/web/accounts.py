"""
Plataforma › Contas: rotas JSON do painel + cliente só-leitura da Bitget para contas sem bot.

Segredos: secret/passphrase nunca voltam ao browser (só `key_last4`); "Testar conexão" devolve a
mensagem da corretora, nunca a chave. Conta sem bot neste processo vira um `ReadOnlyAccount`:
o mesmo shape que `collect_*` lê do bot (exchange, known_positions, paused...), alimentado pela
Bitget com as chaves da conta. Só leitura: Pausar/Retomar/Fechar respondem 409 nessas contas.
Conta com worker próprio (`runtime/accounts/N/`, fase 3) vira um `WorkerAccount`: estado e trades vêm dos
arquivos do worker e Pausar/Retomar/Fechar escrevem `control.json` (docs/PLATAFORMA.md §4).
"""

from __future__ import annotations

import glob
import json
import logging
import os
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from flask import Flask, current_app, jsonify, request

from ..core import control_file
from ..core.bot_state_serde import BotStatePersistence
from ..core.config import config
from ..core.martingale import portfolio_stop_floor
from ..infra.bitget_client import FUTURES_WRITE_AUTHORITIES, KEY_PERMISSION_MSG, KEY_WITHDRAW_MSG, key_can_withdraw
from ..services.martingale_pair_score import (COINTECH2U_RED, COINTECH2U_SHEET, rank_pairs, rank_score, sheet_row_index,
                                              strategy_universe)
from ..services.strategy_profiles import NEW_ACCOUNT_PROFILE, PROFILES, STOP_PCT, default_profile_for, profile_row
from . import auth, credits, fx, terms, worker_supervisor
from .data import _martingale_peak, _pair_scores, collect_summary
from .auth import admin_required, login_required
from .platform import ENVIRONMENTS

logger = logging.getLogger(__name__)

EXCHANGES = ("bitget",)
POSITIONS_TTL_S = 5.0
STATE_TTL_S = 2.0        # releitura do bot_state.*.json do worker
WORKER_STALE_S = 300.0   # log do worker parado há mais que isto = não está rodando (mesmo piso do heartbeat)
ACK_TIMEOUT_S = 15.0     # espera pelo ack de um comando em control_ack.json
ACK_POLL_S = 0.5


def _bad(msg: str, status: int = 400):
    return jsonify({"ok": False, "error": msg}), status


def exchange_client(exchange: str, creds: Dict[str, str], environment: str = "demo", runtime_dir: Optional[str] = None):
    """Cliente privado da exchange com as chaves da conta (sem testar no construtor), no ambiente DA CONTA."""
    if exchange != "bitget":
        raise LookupError(f"exchange {exchange!r} sem cliente de plataforma")
    from ..infra.bitget_client import BitgetConnection
    return BitgetConnection(credentials=creds, demo=environment != "prod", runtime_dir=runtime_dir)


def _key_authorities(client) -> List[str]:
    """Permissões da chave; [] = não deu pra saber (rota fora do ar não barra: a 40014 do worker segura o resto)."""
    try:
        return client.api_key_authorities()
    except Exception as exc:
        logger.warning(f"⚠️ Permissões da chave não lidas ({str(exc)[:120]}); seguindo sem elas")
        return []


def probe(exchange: str, creds: Dict[str, str], environment: str = "demo") -> Dict[str, Any]:
    """Chamadas read-only (saldo USDT-M + nº de posições + permissões da chave). {ok, equity, available, positions} ou
    {ok: False, error}; chave sem escrita em futuros = ok False com KEY_PERMISSION_MSG (o robô não conseguiria operar).
    `withdraw` = a chave permite saque (None = não conferido); quem chama decide entre recusar e avisar."""
    if not all(creds.get(k) for k in ("api_key", "api_secret", "passphrase")):
        return {"ok": False, "error": "conta sem chaves cadastradas", "withdraw": None}
    withdraw = None
    try:
        client = exchange_client(exchange, creds, environment)
        authorities = _key_authorities(client)   # antes do saldo: chave com saque é recusada mesmo sem acesso a futuros
        withdraw = key_can_withdraw(authorities)
        acct = client._fetch_account()
        positions = client.get_open_positions()
    except Exception as exc:   # BitgetApiError/ConnectionError/requests: a mensagem da corretora vai pro usuário
        return {"ok": False, "error": str(exc)[:200] or exc.__class__.__name__, "withdraw": withdraw}
    # lista vazia = não deu pra saber; só barra quando a Bitget diz quais são e falta escrita em futuros
    if authorities and not set(FUTURES_WRITE_AUTHORITIES) <= set(authorities):
        return {"ok": False, "error": KEY_PERMISSION_MSG, "withdraw": withdraw}
    return {"ok": True, "equity": acct["margin_balance"], "available": acct["available"], "positions": len(positions),
            "withdraw": withdraw}


def recheck_key_withdraw(app: Flask, acc: Dict[str, Any]) -> None:
    """Relê se a chave em uso permite saque (contas de antes da recusa, permissão mudada na Bitget). Só grava o aviso:
    não mexe na checagem, no worker nem em posições."""
    client = getattr(app.config["ACCOUNT_HANDLE"](acc), "exchange", None)
    if client is not None:
        app.config["PLATFORM"].record_key_withdraw(acc["id"], key_can_withdraw(_key_authorities(client)))


class ReadOnlyAccount:
    """Handle de uma conta sem bot: o que `collect_live/summary/positions/fills` leem de um bot, mas vindo
    direto da exchange. `known_positions` = posições abertas na corretora (cache de 5 s)."""

    readonly = True
    running = False
    paused = False
    trade_store = None
    initial_capital = 0.0
    last_known_balance = 0.0
    _positions_lock = None

    def __init__(self, exchange_client) -> None:
        self.exchange = exchange_client
        self._lock = threading.Lock()
        self._positions: Dict[str, Dict[str, Any]] = {}
        self._positions_at = float("-inf")

    @property
    def known_positions(self) -> Dict[str, Dict[str, Any]]:
        return self.exchange_positions()

    def exchange_positions(self) -> Dict[str, Dict[str, Any]]:
        """Posições na corretora agora (cache de 5 s; {} se ela não respondeu)."""
        with self._lock:
            if time.monotonic() - self._positions_at > POSITIONS_TTL_S:
                try:
                    live = self.exchange.get_open_positions() or []
                except Exception as exc:
                    logger.warning(f"Posições da conta indisponíveis na corretora: {exc}")
                    live = []
                self._positions = {f"{p['symbol']}_{p['side']}": {"symbol": p["symbol"], "side": p["side"],
                                   "entry_price": p.get("entry_price"), "quantity": p.get("quantity"),
                                   "strategy_name": "exchange", "strategy_type": "exchange"} for p in live}
                self._positions_at = time.monotonic()
            return dict(self._positions)


def worker_runtime_dir(account_id: int) -> Optional[str]:
    """`runtime/accounts/N` se a conta tem worker (marcador worker.enabled ou bot_state já gravado), senão None."""
    d = os.path.join(str(getattr(config, "RUNTIME_DIR", "runtime")), "accounts", str(account_id))
    if os.path.exists(os.path.join(d, "worker.enabled")) or glob.glob(os.path.join(d, "bot_state.*.json")):
        return d
    return None


def portfolio_stop(store, bot, live: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Piso REAL do stop de portfólio da conta: o saldo total em que o robô fecha tudo (`floor_usd`), o pico de onde
    ele é medido, o limite na regra ativa (`rule`: "usd" ou "pct") e a folga em $ até ele. `effective` False = piso ≤ 0
    (stop em $ ≥ pico): o saldo acaba antes de o robô cortar, então piso, % e folga saem None. O painel usa isto como "limite de queda" no lugar do
    limite fixo do forward test. Com o runner do martingale neste processo vem dele (`ladder`); numa conta com worker,
    a mesma conta do runner com o pico gravado pelo worker e o perfil da conta (linha da planilha pela
    max(pico, equity), como no preview da troca de perfil; abaixo da 1ª faixa, os params que o worker gravou em uso).
    None quando não dá para afirmar o piso: conta só-leitura, worker sem pico de martingale (ou, abaixo da 1ª faixa,
    sem os params) ou perfil ilegível."""
    try:
        equity = float((live.get("summary") or {}).get("last_balance") or 0.0)
    except (TypeError, ValueError):
        return None
    m = live.get("martingale") or {}
    floor, peak, stop_usdt = m.get("portfolio_stop_equity"), m.get("peak_equity"), (m.get("params") or {}).get("stop_loss_usdt") or 0.0
    if floor is None and isinstance(bot, WorkerAccount):
        try:
            peak = float(bot._state.get("martingale_peak_equity") or 0.0)
            peak = max(peak, equity) if peak > 0 else 0.0   # o runner sobe o pico a cada tick; o state é do último save
            row = profile_row(store.account_profile(bot.account_id), peak) if peak > 0 and equity > 0 else None
            if row is None:   # abaixo da 1ª faixa a planilha não decide: vale o stop com que o robô está rodando
                used = bot._state["martingale_view"]["params"]
                row = {"stop_usdt": float(used["stop_loss_usdt"]), "stop_pct": float(used["portfolio_stop_percent"])}
        except Exception:
            return None
        stop_usdt = row["stop_usdt"]
        floor = portfolio_stop_floor(peak, row["stop_pct"] or config.MARTINGALE_PORTFOLIO_STOP_PERCENT, stop_usdt)
    try:
        floor, peak = float(floor), float(peak)
    except (TypeError, ValueError):
        return None
    if not (equity > 0 and peak > 0 and floor < peak):
        return None
    ok = floor > 0
    return {"effective": ok, "rule": "usd" if stop_usdt > 0 else "pct", "peak_usd": round(peak, 2), "limit_usd": round(peak - floor, 2),
            "floor_usd": round(floor, 2) if ok else None, "limit_pct": round((peak - floor) / peak * 100.0, 1) if ok else None,
            "room_usd": round(equity - floor, 2) if ok else None}


def _usd(v: float) -> str:
    return "$" + f"{v:,.2f}".translate(str.maketrans(",.", ".,"))


def stop_refusal(handle, profile: str) -> Optional[str]:
    """Por que o stop desse perfil NUNCA dispararia nesta conta (mensagem para o dono); None = pode usar. Só o stop em $
    corre esse risco: com ele ≥ pico o piso é ≤ 0 e o saldo acaba antes (o "sem stop efetivo" de portfolio_stop). Os
    stops em % cabem em qualquer pico (abaixo da 1ª faixa vale o stop do env, e o aviso do painel cobre).
    Saldo que a corretora não devolveu agora também recusa: não dá para afirmar. Vale só para quem ESCOLHE o perfil; a conta que já está nele não é tocada."""
    if profile in STOP_PCT:
        return None
    summary = collect_summary(handle) if handle is not None else {}
    equity = summary.get("last_balance") or 0.0
    name, others = PROFILES[profile]["name"], " ou ".join(f"{PROFILES[k]['name']} ({p:g}%)" for k, p in STOP_PCT.items())
    # available_balance None = leitura da corretora falhou e last_balance é o último valor guardado
    if equity <= 0 or summary.get("available_balance") is None:
        return (f"Não deu para ler o saldo desta conta agora, então não há como garantir que o stop do {name} funcionaria. "
                f"Tente de novo com saldo na conta, ou use {others}.")
    peak = max(_martingale_peak(handle), equity)
    stop = profile_row(profile, max(peak, COINTECH2U_SHEET[0][1]))["stop_usdt"]
    if stop < peak:
        return None
    return (f"O stop do {name} nesta conta seria de {_usd(stop)}, e o maior saldo dela é {_usd(peak)}: o saldo acabaria antes de o "
            f"robô cortar a perda. Para funcionar, o stop precisa ser menor que {_usd(peak)}. Use {others}.")


def has_bot(account_id: int) -> bool:
    """Conta com bot neste processo ou worker próprio: o painel mostra os controles (data-has-bot)."""
    return account_id in current_app.config["BOTS"] or worker_runtime_dir(account_id) is not None


def _newest(pattern: str) -> Optional[str]:
    paths = glob.glob(pattern)
    return max(paths, key=os.path.getmtime) if paths else None


class WorkerAccount(ReadOnlyAccount):
    """Handle de uma conta com worker próprio (`runtime/accounts/N/`): o que `collect_*`/pnl_report leem de
    um bot, vindo dos arquivos do worker — estado do `bot_state.*.json` (cache de 2 s), trades do
    `trades.*.db` (mesmo TradeStore) — e exchange com as chaves da conta (saldo, mark price, extrato), como
    a só-leitura. Pausar/Retomar escrevem `paused` no control.json (sem ack: o worker aplica no próximo ciclo
    e salva o state); fechar posição/tudo vira comando com ack em até ACK_TIMEOUT_S."""

    readonly = False

    def __init__(self, exchange_client, runtime_dir: str, account_id: int = 0) -> None:
        super().__init__(exchange_client)
        self.runtime_dir = runtime_dir
        self.account_id = account_id
        self._state_cache: Dict[str, Any] = {}
        self._state_at = float("-inf")
        self._store = None

    @property
    def _state(self) -> Dict[str, Any]:
        with self._lock:
            if time.monotonic() - self._state_at > STATE_TTL_S:
                path = _newest(os.path.join(self.runtime_dir, "bot_state.*.json"))
                try:
                    with open(path, encoding="utf-8") as f:
                        raw = json.load(f)
                except (TypeError, OSError, ValueError):   # sem state ainda / escrita em curso
                    raw = None
                if isinstance(raw, dict):
                    self._state_cache = raw
                self._state_at = time.monotonic()
            return self._state_cache

    @property
    def trade_store(self):
        if self._store is None:
            path = _newest(os.path.join(self.runtime_dir, "trades.*.db"))
            if path is not None:   # não cria o .db no lugar do worker: sem arquivo = sem histórico ainda
                from ..core.trade_store import TradeStore
                self._store = TradeStore(path)
        return self._store

    @property
    def paused(self) -> bool:
        return bool(self._state.get("paused", True))   # worker nasce pausado (START_PAUSED)

    @paused.setter
    def paused(self, value: bool) -> None:
        control_file.write_control(self.runtime_dir, paused=bool(value))

    @property
    def breaker(self) -> Optional[Dict[str, Any]]:
        return self._state.get("breaker")

    @property
    def defensive(self) -> bool:
        return bool((self._state.get("breaker") or {}).get("manual"))

    @defensive.setter
    def defensive(self, on: bool) -> None:
        control_file.write_control(self.runtime_dir, defensive=bool(on))

    @property
    def running(self) -> bool:
        log = _newest(os.path.join(self.runtime_dir, "trading_bot.*.log"))
        return log is not None and time.time() - os.path.getmtime(log) < WORKER_STALE_S

    @property
    def known_positions(self) -> Dict[str, Dict[str, Any]]:
        """Posições do bot_state + as que a corretora já mostra e o worker ainda não gravou."""
        return {**self.exchange_positions(), **BotStatePersistence.deserialize_known_positions(self._state.get("known_positions"))}

    @property
    def start_time(self) -> Optional[datetime]:
        try:
            return datetime.fromisoformat(self._state["start_time"])
        except (KeyError, TypeError, ValueError):
            return None

    @property
    def peak_equity(self) -> float:
        return float(self._state.get("martingale_peak_equity") or self._state.get("donchian_peak_equity") or 0.0)

    initial_capital = property(lambda self: float(self._state.get("initial_capital") or 0.0))
    total_pnl = property(lambda self: float(self._state.get("total_pnl") or 0.0))
    daily_realized_pnl = property(lambda self: float(self._state.get("daily_realized_pnl") or 0.0))
    closed_trades_count = property(lambda self: int(self._state.get("closed_trades_count") or 0))
    martingale_legs = property(lambda self: dict(self._state.get("martingale_legs") or {}))   # {sym: {side: {level, qty, …}}}
    peak_prices = property(lambda self: dict(self._state.get("peak_prices") or {}))
    trail_floors = property(lambda self: dict(self._state.get("trail_floors") or {}))
    trailing_activated = property(lambda self: dict(self._state.get("trailing_activated") or {}))

    def _command(self, cmd: str, **fields: Any) -> str:
        """Escreve o comando no control.json e espera o ack do worker, de que devolve o aviso (se houver). RuntimeError com o erro do worker;
        TimeoutError se não respondeu em ACK_TIMEOUT_S (worker parado ou ciclo lento)."""
        cmd_id = control_file.append_command(self.runtime_dir, cmd, **fields)
        deadline = time.monotonic() + ACK_TIMEOUT_S
        while True:
            ack = control_file.find_ack(self.runtime_dir, cmd_id)
            if ack is not None:
                if not ack.get("ok"):
                    raise RuntimeError(str(ack.get("error") or "o worker recusou o comando"))
                with self._lock:   # espera a leitura em curso, que senão regravaria o cache com o dado de antes
                    self._state_at = self._positions_at = float("-inf")   # o worker já gravou o efeito: a próxima leitura não usa o cache
                    self.exchange.invalidate_positions_cache()
                return str(ack.get("note") or "")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"o worker da conta não respondeu em {ACK_TIMEOUT_S:.0f} s (comando {cmd} fica na fila)")
            time.sleep(ACK_POLL_S)

    def _close_all_positions_daily_target(self, reason: str) -> None:
        self._command("close_all", reason=reason)

    def close_position_manual(self, symbol: str, reason: str = "Manual (dashboard)", side: Optional[str] = None) -> bool | str:
        return self._command("close_position", symbol=symbol, side=side, reason=reason) or True

    def drain_pair(self, symbol: str, on: bool) -> List[str]:
        """Drenar/Manter no worker (validação e save do lado de lá); devolve os pares drenando."""
        self._command("drain" if on else "undrain", symbol=symbol)
        return list((self._state.get("martingale_view") or {}).get("draining") or [])

    @property
    def swapping(self) -> List[str]:
        """Pares com troca pedida, inclusive os que já fecharam e só esperam a moeda escolhida entrar."""
        return list(self._state.get("martingale_swaps") or {})

    def swap_pair(self, symbol: str, to: str) -> List[str]:
        """Trocar no worker (é ele que confere a moeda de destino); devolve os pares drenando."""
        self._command("swap", symbol=symbol, to=to)
        return list((self._state.get("martingale_view") or {}).get("draining") or [])


def _owned(store, account_id: int) -> Optional[Dict[str, Any]]:
    """Conta se existe e é do usuário logado (admin: qualquer); None caso contrário."""
    acc = store.account(account_id)
    user = auth.current_user()
    if acc is None or (acc["user_id"] != user["id"] and user["role"] != "admin"):
        return None
    return acc


def _check_and_auto_profile(store, account_id: int, result: Dict[str, Any]) -> None:
    """Grava a checagem e, enquanto o usuário não escolheu perfil (auto=1), define o perfil pela banca.
    Checagem ok numa conta fora do processo liga o marcador do worker (nasce pausado; o supervisor sobe o screen)."""
    store.record_account_check(account_id, result["ok"], "" if result["ok"] else result["error"])
    store.record_key_withdraw(account_id, result.get("withdraw"))
    profile = default_profile_for(result.get("equity")) if result["ok"] else None
    if profile and store.account(account_id)["strategy_profile_auto"]:
        store.set_account_profile(account_id, profile, auto=True)
    if result["ok"] and account_id not in current_app.config["BOTS"] and worker_supervisor.set_marker(account_id, True):
        logger.info(f"🧰 Conta {account_id}: worker.enabled criado (chaves ok) — o supervisor sobe o worker pausado")


def process_scores() -> Dict[str, Any]:
    """Score das moedas de um bot DESTE processo com runner do martingale (dado público de mercado, igual pra toda
    conta): a mesma fonte da Planilha (data._pair_scores), inclusive quando o runner não montou o cache dele
    (start recusado, ex. banca zerada). Sem runner devolve vazio: a página Moedas lista sem a avaliação."""
    for bot in current_app.config["BOTS"].values():
        if getattr(bot, "martingale", None) is not None:
            return _pair_scores(bot)
    return {"scores": {}, "updated_at": None}


def _process_universe():
    """Universo de moedas (martingale_pair_score.strategy_universe) visto pela exchange de um bot deste processo; a
    lista de contratos e o volume são públicos, iguais pra toda conta. Sem bot: as moedas da planilha."""
    for bot in current_app.config["BOTS"].values():
        if getattr(bot, "exchange", None) is not None:
            return strategy_universe(bot.exchange)
    return strategy_universe(None)


def blocklist_payload(store, acc: Dict[str, Any]) -> Dict[str, Any]:
    """Página Moedas: as moedas que o robô pode escolher (com a avaliação e a posição no ranking, quando há score),
    quais o dono bloqueou. `avoided` = moedas que a estratégia já não opera (informativo): as
    vermelhas fixas e as da PAIR_BLACKLIST da plataforma, que por isso também não aparecem como opção. Moeda bloqueada
    que saiu do universo (volume caiu) continua na lista, pra poder ser liberada."""
    sc = process_scores()
    blocked = store.account_blocked(acc["id"])
    coins = sorted(set(_process_universe()) | set(blocked))
    scores = {c: sc["scores"].get(c + "USDT") or {"color": "unknown"} for c in coins}
    order = [s[:-4] for s in rank_pairs({c + "USDT": scores[c] for c in coins})]
    rank = {c: i + 1 for i, c in enumerate(c for c in order if rank_score(scores[c]) is not None)}
    return {"ok": True, "blocked": blocked, "all": store.account_blocked_all(acc["id"]),
            "coins": [{"coin": c, "color": scores[c].get("color", "unknown"), "reasons": list(scores[c].get("reasons") or []),
                       "rank": rank.get(c)} for c in coins],
            "avoided": [p[:-4] for p in config.PAIR_BLACKLIST or [] if p.endswith("USDT")] + list(COINTECH2U_RED),
            "scores_updated_at": sc["updated_at"],
            "auto_rotate": store.account_auto_rotate(acc["id"]), "target_order": store.account_target_order(acc["id"]),
            "has_bot": has_bot(acc["id"]), "can_edit": acc["user_id"] == auth.current_user()["id"]}


def start_coin_status(store, account_id: int, bot) -> Optional[Dict[str, Any]]:
    """Moeda inicial da conta com robô de martingale (bot deste processo ou worker). `needed` = o dono ainda não escolheu
    e o robô não tem par herdado (conta nova): o painel abre o aviso e trava o play. None sem robô de martingale."""
    runner = getattr(bot, "martingale", None)
    if runner is not None and hasattr(runner, "awaiting_start"):
        pairs, waiting = list(runner.pairs), bool(runner.awaiting_start)
    elif isinstance(bot, WorkerAccount):
        pairs = list(bot._state.get("martingale_pairs") or [])
        view = bot._state.get("martingale_view") or {}
        # worker que ainda não salvou state (conta nova) também espera; já iniciado, quem diz é o runner (vaga reservada por troca não espera)
        waiting = not pairs and not (view.get("enabled") and view.get("awaiting_start") is False)
    else:
        return None
    chosen = store.account_start_coins(account_id)
    return {"chosen": chosen, "pairs": pairs, "needed": chosen is None and waiting}


def _sheet_slots(handle) -> int:
    """Vagas da faixa da planilha pela banca atual (mínimo 1; sem banca legível, 1)."""
    try:
        row = sheet_row_index(collect_summary(handle).get("last_balance"))
    except Exception:
        row = None
    return int(COINTECH2U_SHEET[row][8]) if row is not None else 1


def _keys(body: Dict[str, Any]) -> Optional[Dict[str, str]]:
    keys = {k: str(body.get(k) or "").strip() for k in ("api_key", "api_secret", "passphrase")}
    return keys if all(keys.values()) else None


def register(app: Flask) -> None:
    app.config.setdefault("HANDLES", {})   # account_id → ReadOnlyAccount (descartado ao trocar as chaves)

    @app.route("/api/accounts")
    @login_required
    def list_accounts():
        store, user = current_app.config["PLATFORM"], auth.current_user()
        rows = store.all_accounts() if user["role"] == "admin" else store.accounts_for(user["id"])
        # conta do bot deste processo segue BITGET_DEMO (a coluna do banco não é editável nela)
        bot_env = "demo" if getattr(config, "BITGET_DEMO", False) else "prod"
        return jsonify({"accounts": [{**a, "has_bot": has_bot(a["id"]),
                                      "worker_enabled": os.path.exists(worker_supervisor.marker_path(a["id"])),
                                      **({"environment": bot_env} if a["id"] in current_app.config["BOTS"] else {})}
                                     for a in rows]})

    @app.route("/api/accounts", methods=["POST"])
    @login_required
    def create_account():
        store, user = current_app.config["PLATFORM"], auth.current_user()
        body = request.get_json(silent=True) or {}
        exchange = str(body.get("exchange") or "bitget").lower()
        if exchange not in EXCHANGES:
            return _bad("exchange não suportada")
        keys = _keys(body)
        if keys is None:
            return _bad("API key, secret e passphrase são obrigatórios")
        owner = int(body.get("user_id") or user["id"]) if user["role"] == "admin" else int(user["id"])
        if store.user(owner) is None:
            return _bad("dono não existe", 404)
        if user["role"] != "admin":   # o operador cadastra pelo cliente sem aceitar por ele
            accepted = terms.status(store, owner)
            if accepted is None:
                return _bad("termos de uso indisponíveis agora; tente de novo", 503)
            if not accepted["accepted_at"]:
                return _bad("leia e aceite os termos de uso antes de conectar a conta", 409)
        environment = str(body.get("environment") or "demo").lower()
        if environment not in ENVIRONMENTS:
            return _bad("ambiente precisa ser demo ou prod")
        from .asaas import cpf_digits
        cpf = cpf_digits(body.get("cpf"))   # obrigatório: sem CPF a compra de créditos por PIX trava
        if cpf is None:
            return _bad("CPF obrigatório (11 dígitos, com dígito verificador válido)")
        result = probe(exchange, keys, environment)
        if result.get("withdraw"):
            return _bad(KEY_WITHDRAW_MSG)
        try:
            account_id = store.create_account(owner, exchange, str(body.get("label") or "").strip()[:64],
                                              environment=environment, profile=NEW_ACCOUNT_PROFILE, **keys)
        except RuntimeError as exc:   # sem segredo da plataforma: não dá pra cifrar
            return _bad(str(exc), 503)
        store.set_account_cpf(account_id, cpf)
        _check_and_auto_profile(store, account_id, result)
        logger.info(f"🧩 Conta {account_id} ({exchange}) criada para o usuário {owner} por {user['username']!r}")
        return jsonify({"ok": True, "account": store.account(account_id)}), 201

    @app.route("/api/accounts/<int:account_id>/label", methods=["POST"])
    @login_required
    def account_label(account_id: int):
        store = current_app.config["PLATFORM"]
        if _owned(store, account_id) is None:
            return _bad("conta não existe", 404)
        label = str((request.get_json(silent=True) or {}).get("label") or "").strip()[:64]
        if not label:
            return _bad("rótulo vazio")
        store.set_account_label(account_id, label)
        return jsonify({"ok": True, "account": store.account(account_id)})

    @app.route("/api/accounts/<int:account_id>/environment", methods=["POST"])
    @login_required
    def account_environment(account_id: int):
        store = current_app.config["PLATFORM"]
        if _owned(store, account_id) is None:
            return _bad("conta não existe", 404)
        if account_id in current_app.config["BOTS"]:
            return _bad("a conta do bot deste processo segue o ambiente do processo (BITGET_DEMO)")
        environment = str((request.get_json(silent=True) or {}).get("environment") or "").lower()
        if environment not in ENVIRONMENTS:
            return _bad("ambiente precisa ser demo ou prod")
        # o worker nasce com o ambiente da conta: desliga (marcador fora) e a próxima checagem ok religa no ambiente novo
        if worker_supervisor.set_marker(account_id, False):
            logger.info(f"🧰 Conta {account_id}: worker.enabled removido ao trocar ambiente — religa na próxima checagem ok")
        store.set_account_environment(account_id, environment)
        current_app.config["HANDLES"].pop(account_id, None)   # o próximo poll cria o cliente no ambiente novo
        logger.info(f"🧩 Conta {account_id} agora em {environment} por {auth.current_user()['username']!r}")
        return jsonify({"ok": True, "account": store.account(account_id)})

    @app.route("/api/accounts/<int:account_id>/profile", methods=["GET", "POST"])
    @login_required
    def account_profile(account_id: int):
        """Perfil de estratégia da conta (strategy_profiles.PROFILES). Lê quem vê a conta; troca só o dono
        (admin observando conta de terceiro → 403, regra do modo observador). O bot aplica em ≤30 s:
        stop no próximo tick, 1ª ordem só em ciclo novo."""
        store = current_app.config["PLATFORM"]
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        if request.method == "POST":
            if acc["user_id"] != auth.current_user()["id"]:
                return _bad("só o dono da conta troca o perfil", 403)
            profile = str((request.get_json(silent=True) or {}).get("profile") or "")
            # repetir a escolha que já vale não mexe no stop: não é barrada
            if profile in PROFILES and (acc["strategy_profile"], acc["strategy_profile_auto"]) != (profile, False):
                refused = stop_refusal(current_app.config["ACCOUNT_HANDLE"](acc), profile)
                if refused:
                    return _bad(refused, 409)
            try:
                store.set_account_profile(account_id, profile)
            except ValueError as exc:
                return _bad(str(exc))
            logger.info(f"🎯 Conta {account_id} agora no perfil {profile!r} por {auth.current_user()['username']!r}")
        return jsonify({"ok": True, "profile": store.account_profile(account_id), "profiles": PROFILES,
                        "auto": store.account(account_id)["strategy_profile_auto"]})

    @app.route("/api/accounts/<int:account_id>/profile/preview")
    @login_required
    def account_profile_preview(account_id: int):
        """Piso do stop que o perfil pedido teria com o pico atual, contra a equity de agora (mesma conta do runner:
        linha da planilha pela max(pico, equity)). `would_stop` True = a troca fecha tudo no próximo tick; None sem
        pico/equity (conta só-leitura, worker sem state, abaixo da 1ª faixa). `refused` = por que o POST vai recusar
        esse perfil (stop_refusal); piso, folga e would_stop saem None."""
        store = current_app.config["PLATFORM"]
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        profile = str(request.args.get("profile") or "")
        if profile not in PROFILES:
            return _bad(f"perfil desconhecido: {profile!r}")
        handle = current_app.config["ACCOUNT_HANDLE"](acc)
        peak = _martingale_peak(handle)
        equity = collect_summary(handle).get("last_balance") if handle is not None else None
        out = {"ok": True, "profile": profile, "peak_usd": peak or None, "equity_usd": equity,
               "stop_floor_usd": None, "room_usd": None, "would_stop": None, "refused": stop_refusal(handle, profile)}
        row = profile_row(profile, max(peak, equity)) if peak > 0 and equity and not out["refused"] else None
        if row is not None:
            floor = portfolio_stop_floor(peak, row["stop_pct"] or config.MARTINGALE_PORTFOLIO_STOP_PERCENT, row["stop_usdt"])
            out.update(stop_floor_usd=floor, room_usd=equity - floor, would_stop=equity <= floor)
        return jsonify(out)

    @app.route("/api/accounts/<int:account_id>/blocklist", methods=["GET", "POST"])
    @login_required
    def account_blocklist(account_id: int):
        """Moedas que o dono tirou do robô nesta conta (pair_blocklist). Lê quem vê a conta; grava só o dono (admin
        observando conta de terceiro → 403, como no perfil). O robô relê em ≤30 s: moeda bloqueada não abre nem
        aumenta posição, a que estiver aberta fecha no alvo. POST {blocked: ["ADA", ...], all: bool} substitui a lista inteira;
        all = true é "bloquear todas, inclusive as novas" (vale até pra moeda que entrar no universo depois)."""
        store = current_app.config["PLATFORM"]
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        if request.method == "POST":
            if acc["user_id"] != auth.current_user()["id"]:
                return _bad("só o dono da conta escolhe as moedas", 403)
            body = request.get_json(silent=True) or {}
            every = body.get("all", False)
            if not isinstance(every, bool):
                return _bad("all precisa ser true ou false")
            try:
                clean = store.set_account_blocked(account_id, body.get("blocked"),
                                                  set(_process_universe()) | set(store.account_blocked(account_id)), every)
            except ValueError as exc:
                return _bad(str(exc))
            logger.info(f"🚫 Conta {account_id}: moedas bloqueadas {'todas, inclusive as novas' if every else clean or 'nenhuma'} "
                        f"por {auth.current_user()['username']!r}")
        return jsonify(blocklist_payload(store, acc))

    @app.route("/api/accounts/<int:account_id>/auto_rotate", methods=["POST"])
    @login_required
    def account_auto_rotate(account_id: int):
        """Troca automática de moedas pelo ranking (core/martingale_rotation.py)."""
        return _account_switch(account_id, "a troca automática", current_app.config["PLATFORM"].set_account_auto_rotate)

    @app.route("/api/accounts/<int:account_id>/target_order", methods=["POST"])
    @login_required
    def account_target_order(account_id: int):
        """Ordem pronta no alvo (core/martingale_target.py)."""
        return _account_switch(account_id, "a ordem pronta no alvo", current_app.config["PLATFORM"].set_account_target_order)

    def _account_switch(account_id: int, label: str, save):
        """Chave do robô na conta: POST {on: bool}, só o dono (admin observando → 403). Ligar exige 2FA ativo e o código em
        X-2FA-Code; desligar, não. O robô relê em ≤30 s."""
        store = current_app.config["PLATFORM"]
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        user = auth.current_user()
        if acc["user_id"] != user["id"]:
            return _bad(f"só o dono da conta liga ou desliga {label}", 403)
        body = request.get_json(silent=True)
        on = body.get("on") if isinstance(body, dict) else None
        if not isinstance(on, bool):
            return _bad("on precisa ser true ou false")
        if on:
            if not has_bot(account_id):
                return _bad("esta conta ainda não tem robô ligado", 409)
            if not user.get("totp_enabled"):
                return _bad("ative o 2FA primeiro", 403)
            refused = auth.require_2fa_code(lambda: None)()
            if refused is not None:
                return refused
        save(account_id, on)
        logger.info(f"🔄 Conta {account_id}: {label} {'ligada' if on else 'desligada'} no painel por {user['username']!r}")
        return jsonify({"ok": True, "on": on})

    @app.route("/api/accounts/<int:account_id>/start_coins", methods=["GET", "POST"])
    @login_required
    def account_start_coins(account_id: int):
        """Moeda inicial da conta (sem par default: conta nova fica pausada até a escolha). GET: estado + moedas do
        universo (sem as bloqueadas pelo dono) + vagas da faixa. POST {coins: ["ADA"]}: dono ou admin, robô pausado e
        sem posição aberta nas moedas atuais; moeda fora do universo → 400. O robô aplica em ≤30 s e opera no play."""
        store = current_app.config["PLATFORM"]
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        handle = current_app.config["ACCOUNT_HANDLE"](acc) if has_bot(account_id) else None
        st = start_coin_status(store, account_id, handle) if handle is not None else None
        if st is None:
            return _bad("esta conta não tem robô de martingale", 409)
        slots = _sheet_slots(handle)
        blocked = set(store.account_blocked(account_id))
        if store.account_blocked_all(account_id):   # "bloquear todas, inclusive as novas": nada sobra pra escolher
            blocked |= set(_process_universe())
        if request.method == "POST":
            if not handle.paused:
                return _bad("pause o robô antes de escolher a moeda inicial", 409)
            current = set(st["pairs"]) | {c + "USDT" for c in st["chosen"] or []}
            held = sorted({k.rsplit("_", 1)[0] for k in handle.known_positions} & current)
            if held:
                return _bad(f"{', '.join(s[:-4] for s in held)} ainda tem posição aberta. Para trocar sem fechar agora, use o botão "
                            "Trocar em Posições abertas: a moeda nova entra quando esta fechar", 409)
            try:
                clean = store.set_account_start_coins(account_id, (request.get_json(silent=True) or {}).get("coins"),
                                                      set(_process_universe()) - blocked, slots)
            except ValueError as exc:
                return _bad(str(exc))
            logger.info(f"🪙 Conta {account_id}: moeda inicial {clean} por {auth.current_user()['username']!r}")
            st = start_coin_status(store, account_id, handle)
        coins = [c for c in blocklist_payload(store, acc)["coins"] if c["coin"] not in blocked]
        return jsonify({"ok": True, **st, "slots": slots, "paused": bool(handle.paused), "coins": coins})

    @app.route("/api/accounts/<int:account_id>/keys", methods=["POST"])
    @login_required
    @auth.require_2fa_code
    def account_keys(account_id: int):
        store = current_app.config["PLATFORM"]
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        keys = _keys(request.get_json(silent=True) or {})
        if keys is None:
            return _bad("API key, secret e passphrase são obrigatórios")
        withdraw = probe(acc["exchange"], keys, acc["environment"]).get("withdraw")
        if withdraw:
            return _bad(KEY_WITHDRAW_MSG)
        try:
            store.set_account_keys(account_id, **keys)
            store.record_key_withdraw(account_id, withdraw)
        except RuntimeError as exc:
            return _bad(str(exc), 503)
        current_app.config["HANDLES"].pop(account_id, None)
        logger.info(f"🔐 Chaves da conta {account_id} substituídas por {auth.current_user()['username']!r}")
        return jsonify({"ok": True, "account": store.account(account_id)})

    @app.route("/api/accounts/<int:account_id>/active", methods=["POST"])
    @login_required
    def account_active(account_id: int):
        store = current_app.config["PLATFORM"]
        if _owned(store, account_id) is None:
            return _bad("conta não existe", 404)
        active = bool((request.get_json(silent=True) or {}).get("active"))
        if not active and account_id in current_app.config["BOTS"]:
            return _bad("esta é a conta do bot deste processo; não dá pra desativar pelo painel")
        if not active and worker_supervisor.set_marker(account_id, False):
            logger.info(f"🧰 Conta {account_id}: worker.enabled removido ao desativar — o supervisor desliga o worker")
        store.set_account_active(account_id, active)
        logger.info(f"🧩 Conta {account_id} {'ativada' if active else 'desativada'} por {auth.current_user()['username']!r}")
        return jsonify({"ok": True, "account": store.account(account_id)})

    @app.route("/api/accounts/<int:account_id>/worker", methods=["POST"])
    @admin_required
    def account_worker(account_id: int):
        """Liga/desliga o marcador worker.enabled (só admin); o supervisor sobe/derruba o screen no próximo ciclo."""
        store = current_app.config["PLATFORM"]
        if store.account(account_id) is None:
            return _bad("conta não existe", 404)
        if account_id in current_app.config["BOTS"]:
            return _bad("a conta do bot deste processo não tem worker")
        enabled = bool((request.get_json(silent=True) or {}).get("enabled"))
        if worker_supervisor.set_marker(account_id, enabled):
            logger.info(f"🧰 Conta {account_id}: worker {'ligado' if enabled else 'desligado'} por {auth.current_user()['username']!r}")
        return jsonify({"ok": True, "worker_enabled": enabled})

    @app.route("/api/accounts/<int:account_id>/credits")
    @login_required
    def account_credits(account_id: int):
        """Saldo, percentual e extrato (últimos 50) dos créditos pré-pagos da conta."""
        store = current_app.config["PLATFORM"]
        if _owned(store, account_id) is None:
            return _bad("conta não existe", 404)
        return jsonify({"ok": True, **credits.summary(store, account_id), "rate_brl": fx.usd_brl()["usd_brl"]})

    @app.route("/api/accounts/<int:account_id>/credits", methods=["POST"])
    @admin_required
    def account_credits_topup(account_id: int):
        """Recarga manual (admin): {amount_brl, note, credit_pct?} após o PIX — converte pela cotação USDT/BRL do
        momento (fx.usd_brl; sem cotação → 503, nunca chuta) e lança o USDT com R$ e cotação no ledger. {amount} em
        USDT segue valendo (lançamento manual). amount 0 só troca o percentual.
        Reaplica a trava na hora: saldo > 0 religa new_cycles no control.json."""
        store = current_app.config["PLATFORM"]
        if store.account(account_id) is None:
            return _bad("conta não existe", 404)
        body = request.get_json(silent=True) or {}
        topup = None
        try:
            amount, pct = float(body.get("amount") or 0), body.get("credit_pct")
            amount_brl = float(body.get("amount_brl") or 0)
            if amount < 0 or amount_brl < 0:
                raise ValueError("valor precisa ser positivo")
            if 0 < amount_brl < credits.MIN_TOPUP_BRL:
                raise ValueError(f"recarga mínima R$ {credits.MIN_TOPUP_BRL:.2f}".replace(".", ","))
            if pct is not None:
                store.set_credit_pct(account_id, float(pct))
            note = str(body.get("note") or "")
            if amount_brl > 0:
                q = fx.usd_brl()
                rate = q["usd_brl"]
                if not rate:
                    return _bad("cotação indisponível; tente de novo", 503)
                amount = round(amount_brl / rate, 4)
                topup = {"amount_brl": amount_brl, "rate": rate, "amount_usdt": amount}
                pix = f"PIX R$ {amount_brl:.2f} @ {rate:.4f} ({q['source']}, {q['fetched_at']}) → {amount:.4f} USDT"
                store.add_credit(account_id, "topup", amount, "pix", pix + (f" · {note}" if note else ""), amount_brl=amount_brl, rate=rate)
            elif amount > 0:
                store.add_credit(account_id, "topup", amount, str(body.get("ref") or "manual"), note)
        except (TypeError, ValueError) as exc:
            return _bad(str(exc) or "valor inválido")
        credits.admin_cache["at"] = float("-inf")   # a página Créditos (admin) mostra o saldo novo na hora
        who = auth.current_user()["username"]
        logger.info(f"🪙 Conta {account_id}: recarga {amount:.2f} USDT" + (f" (R$ {amount_brl:.2f})" if topup else "")
                    + (f", pct {pct}" if pct is not None else "") + f" por {who!r}")
        return jsonify({"ok": True, **credits.settle_credits(store, account_id, worker_runtime_dir(account_id)), "topup": topup})

    @app.route("/api/pix/credits")
    @login_required
    def pix_credits():
        """Como pagar: BR Code PIX estático com valor (copia-e-cola + QR em SVG) para o cliente comprar créditos.
        ?amount_brl=X (mínimo credits.MIN_TOPUP_BRL). 404 enquanto TRADING_BOT_PIX_KEY está vazio."""
        from . import pix
        if not config.PIX_KEY:
            return _bad("chave PIX não configurada", 404)
        try:
            amount = float(request.args.get("amount_brl") or 0)
        except ValueError:
            return _bad("valor inválido")
        if amount < credits.MIN_TOPUP_BRL:
            return _bad(f"recarga mínima R$ {credits.MIN_TOPUP_BRL:.2f}".replace(".", ","))
        code = pix.br_code(config.PIX_KEY, config.PIX_NAME, config.PIX_CITY, amount)
        return jsonify({"ok": True, "amount_brl": amount, "code": code, "key": config.PIX_KEY, "name": config.PIX_NAME,
                        "qr_svg": pix.qr_svg(code)})

    @app.route("/api/accounts/<int:account_id>/test", methods=["POST"])
    @login_required
    def account_test(account_id: int):
        store = current_app.config["PLATFORM"]
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        result = probe(acc["exchange"], store.account_credentials(account_id), acc["environment"])
        # conta que já conectou só recebe o aviso; a que nunca conectou é recusada aqui, como no cadastro
        connected = acc["last_check_ok"] or account_id in current_app.config["BOTS"] or os.path.exists(worker_supervisor.marker_path(account_id))
        if result.get("withdraw") and not connected:
            result = {"ok": False, "error": KEY_WITHDRAW_MSG, "withdraw": True}
        _check_and_auto_profile(store, account_id, result)
        return jsonify({**result, "account": store.account(account_id)})
