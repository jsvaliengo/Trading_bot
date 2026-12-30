"""Troca automática de moedas do martingale (docs/MARTINGALE_HEDGE.md, "Troca automática")."""
# ruff: noqa: F811  (fixtures importadas do test_martingale_hedge e pedidas como argumento)
from __future__ import annotations

import json
import random
from types import SimpleNamespace

import pytest
from test_martingale_hedge import (  # noqa: F401  (fixtures autouse)
    BLOCKED, ROTATE, _clock, _Ex, _fake_platform_store, _no_add_interval, _no_transfer_wait, _one_slot_auto, _open_leg,
    _runner, _tick_at,
)

from trading_bot.core import martingale as mg
from trading_bot.core.config import config

H = 3600.0
ETH, HYPE, ADA, LINK = "ETHUSDT", "HYPEUSDT", "ADAUSDT", "LINKUSDT"


@pytest.fixture(autouse=True)
def _universe(monkeypatch):
    """Universo e contratos fixos; a chave e os bloqueios do banco falso são relidos a cada tick."""
    coins = [s[:-4] for s in (ETH, HYPE, ADA, LINK, "BTCUSDT", "XRPUSDT", "BNBUSDT")]
    for mod in ("trading_bot.core.martingale", "trading_bot.core.martingale_rotation"):
        monkeypatch.setattr(f"{mod}.strategy_universe", lambda ex: [c for c in coins if c + "USDT" not in getattr(ex, "missing_symbols", ())])


def _rank(r, **coins):
    """ETH=("yellow", 1.0): cor e nota (menor = melhor)."""
    scores = {c + "USDT": {"color": color, "vol_pct": 5.0 * note, "adx": 0.0, "max_move_pct": 0.0, "volume_usd": 2e8, "reasons": []}
              for c, (color, note) in coins.items()}
    r.score_cache = SimpleNamespace(get=lambda: {"scores": scores, "updated_at": None})


def _two(on=True, *, opened=True, age=7 * H, clock=None, ex=None, **rank):
    """Banca de 2 vagas com ETH e HYPE em uso; no ranking, ADA passou HYPE com folga."""
    ROTATE["on"] = on
    ex = ex or _Ex(balance=300.0, min_notional=0.5)
    bot, r = _runner(ex, (ETH, HYPE))
    _fast(r)
    _rank(r, **(rank or dict(ETH=("yellow", 1.0), ADA=("yellow", 1.2), LINK=("red", 2.0), HYPE=("red", 3.0))))
    if opened:
        for sym in (ETH, HYPE):
            _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0, sym=sym)
            _open_leg(ex, r, "LONG", avg=100.0, last_fill=100.0, sym=sym)
    r.rotation.since = {s: (clock[0] if clock else 0.0) - age for s in r.pairs}
    return ex, bot, r


def _fast(r):
    r.rotation.switch.ttl = r.blocklist.ttl = 0.0


def _restart(bot, ex, path):
    """O _restart da suíte do martingale com a mesma escolha inicial do dono (a dele troca a escolha para ADA)."""
    from test_martingale_hedge import START
    from test_martingale_hedge import _bot as new_bot
    bot.kill_switch, bot._state_file_path = None, str(path)
    assert bot.save_state() is not False
    chosen = list(START["coins"])
    bot2 = new_bot(ex)
    START["coins"] = chosen
    bot2.kill_switch, bot2._state_file_path = None, str(path)
    r2 = bot2.martingale = mg.MartingaleRunner(bot2)
    assert bot2.load_state() is True and r2.start()
    bot2.paused = False
    return bot2, r2


def _close(ex, r, sym):
    """O alvo das duas pernas de `sym`: some da corretora e a perna local zera."""
    ex.positions = [p for p in ex.positions if p["symbol"] != sym]
    for leg in r.pairs[sym].legs.values():
        leg.reset()


def _kinds(r):
    return [(e["kind"], e["coin"][:-4], e.get("to", e.get("why", ""))[:4]) for e in r.rotation.log]


# ───────────── desligada ─────────────
def test_off_by_default_changes_nothing_but_shows_what_it_would_do(_clock):
    ex, bot, r = _two(on=False, clock=_clock, ETH=("yellow", 1.0), ADA=("yellow", 1.2), LINK=("yellow", 2.0), HYPE=("yellow", 3.0))
    _tick_at(ex, r, 100.0, n=3)
    assert r.drain == set() and list(r.pairs) == [ETH, HYPE] and ex.orders == [] and r.rotation.log == []
    p = r.snapshot()["rotation"]
    assert p["on"] is False and p["coin"] == "" and p["view"] == {
        "slots": 2, "best": [ETH, ADA], "leaves": HYPE, "enters": ADA, "wait": "", "unsure": [], "ranks": {ETH: 1, ADA: 2, HYPE: 4}}


def test_off_keeps_the_red_breakeven_exit_and_on_replaces_it_with_the_target(_clock):
    """A regra antiga (vermelha no zero-a-zero fecha a mercado) segue valendo desligada; ligada, quem tira é a troca, no alvo."""
    ex, bot, r = _two(on=False, clock=_clock)
    r.pairs[HYPE].since = 0.0
    r.tick()
    assert {(s, why) for s, _, why in bot.closed} == {(HYPE, "Martingale: par vermelho saindo no zero-a-zero")} and ADA in r.pairs
    ex, bot, r = _two(on=True, clock=_clock)
    _tick_at(ex, r, 100.0, n=3)
    assert bot.closed == [] and ex.orders == [] and r.rotation.coin == HYPE and list(r.pairs) == [ETH, HYPE]


@pytest.mark.parametrize("blocked", [True, False])
def test_on_keeps_the_red_exit_only_for_the_coin_the_owner_blocked(_clock, blocked):
    ex, bot, r = _two(on=True, clock=_clock)
    r.pairs[HYPE].since = 0.0
    BLOCKED["coins"] = ["HYPE"] if blocked else []
    r.tick()
    assert {s for s, _, _ in bot.closed} == ({HYPE} if blocked else set())


# ───────────── começo ─────────────
def test_worst_coin_leaves_at_the_target_and_the_best_of_that_moment_takes_the_slot(_clock):
    ex, bot, r = _two(clock=_clock)
    _tick_at(ex, r, 100.0, n=3)
    assert r.rotation.coin == HYPE and r.drain == {HYPE} and _kinds(r) == [("start", "HYPE", "ADAU")] and ex.orders == []
    _rank(r, ETH=("yellow", 1.0), LINK=("yellow", 1.1), ADA=("yellow", 1.2), HYPE=("red", 3.0))   # LINK passou ADA no caminho
    _tick_at(ex, r, 98.9)                                      # SHORT no alvo; a LONG segue
    assert (HYPE, "SHORT", "Martingale TP nível 1") in bot.closed and HYPE in r.pairs and LINK not in r.pairs
    n = len(ex.orders)
    r.tick()
    assert all(o["symbol"] != HYPE for o in ex.orders[n:])     # a perna que fechou não reabre
    _tick_at(ex, r, 101.1, n=2)                                # LONG no alvo
    assert list(r.pairs) == [ETH, LINK] and r.rotation.coin == "" and _kinds(r)[-1] == ("enter", "HYPE", "LINK")
    assert all(why.startswith("Martingale TP") for _, _, why in bot.closed)
    assert HYPE in r.excluded                                  # e fica de fora pela espera do Drenar
    _clock[0] += 6 * H + 1
    r.tick()
    assert HYPE not in r.drain


@pytest.mark.parametrize("ada,starts", [(("red", 2.74), True), (("red", 2.75), True), (("red", 2.76), False), (("yellow", 2.99), True)])
def test_same_colour_needs_a_quarter_point_and_a_better_colour_does_not(_clock, ada, starts):
    ex, bot, r = _two(clock=_clock, ETH=("yellow", 1.0), HYPE=("red", 3.0), ADA=ada)
    r.tick()
    assert (r.rotation.coin == HYPE) is starts
    if not starts:
        assert r.rotation.view["leaves"] == HYPE and r.rotation.view["wait"] == "margin"


def test_six_hours_in_the_slot_before_leaving(_clock):
    ex, bot, r = _two(clock=_clock, age=6 * H - 60)
    r.tick()
    assert r.rotation.coin == "" and r.rotation.view["wait"] == "age"
    _clock[0] += 61
    r.tick()
    assert r.rotation.coin == HYPE


def test_one_at_a_time_worst_first(_clock):
    ex, bot, r = _two(clock=_clock, ADA=("green", 0.5), LINK=("green", 0.6), ETH=("red", 2.0), HYPE=("red", 3.0))
    _tick_at(ex, r, 100.0, n=4)
    assert r.drain == {HYPE}
    _close(ex, r, HYPE)
    r.tick()
    assert set(r.pairs) == {ETH, ADA} and r.rotation.coin == ETH and r.rotation.view["enters"] == LINK   # só depois da 1ª entrar
    assert _kinds(r) == [("start", "HYPE", "ADAU"), ("enter", "HYPE", "ADAU"), ("start", "ETH", "LINK")]


@pytest.mark.parametrize("gate", ["paused", "breaker", "credit", "drained", "swap", "blocked", "auto_pairs", "slots"])
def test_does_not_start_when_something_holds_it(_clock, monkeypatch, gate):
    ex, bot, r = _two(clock=_clock)
    wait = {"drained": "leaving", "swap": "leaving", "blocked": "leaving"}.get(gate, gate)
    if gate == "paused":
        bot.paused = True
    elif gate == "breaker":
        r.breaker.until = _clock[0] + 9 * H
        monkeypatch.setattr(type(r.breaker), "active", property(lambda self: True))
    elif gate == "credit":
        bot.allow_new_cycles = False
    elif gate == "drained":
        mg.set_pair_drain(bot, ETH, True, "dashboard")
    elif gate == "swap":
        mg.set_pair_swap(bot, ETH, "BNBUSDT", "dashboard")
    elif gate == "blocked":
        BLOCKED["coins"] = ["ETH"]
    elif gate == "auto_pairs":
        monkeypatch.setattr(config, "MARTINGALE_AUTO_PAIRS", False)
    elif gate == "slots":
        ex.balance = 200.0                                     # faixa de 1 vaga com 2 moedas abertas
        r.peak = 200.0
        _rank(r, ADA=("green", 0.1), ETH=("yellow", 1.0), HYPE=("red", 3.0))
    _tick_at(ex, r, 100.0, n=3)
    assert r.rotation.coin == "" and HYPE not in r.drain and _kinds(r) == []
    if gate != "auto_pairs":
        assert r.rotation.view["wait"] == wait


def test_blocked_missing_and_too_small_coins_are_not_candidates(_clock):
    """ADA bloqueada, LINK sem contrato, BNB abaixo do mínimo, BTC com posição de fora: sobra XRP."""
    ex = _Ex(balance=300.0, min_notional=0.5)
    ex.missing_symbols = {LINK}
    ex.min_notionals["BNBUSDT"] = 1e6
    ex.positions.append({"symbol": "BTCUSDT", "side": "LONG", "entry_price": 100.0, "quantity": 1.0, "unrealized_pnl": 0.0, "mark_price": 100.0})
    ex, bot, r = _two(clock=_clock, ex=ex, ADA=("green", 0.1), LINK=("green", 0.2), BNB=("green", 0.3), BTC=("green", 0.4),
                      ETH=("yellow", 1.0), XRP=("yellow", 1.5), HYPE=("red", 3.0))
    r.pairs.pop("BTCUSDT", None)                               # posição que não é do robô (o start a adotaria)
    BLOCKED["coins"] = ["ADA"]
    r.tick()
    assert r.rotation.view["best"] == [ETH, "XRPUSDT"] and r.rotation.view["enters"] == "XRPUSDT" and r.rotation.coin == HYPE


def test_coin_without_score_never_leaves_and_never_enters(_clock):
    ex, bot, r = _two(clock=_clock, ETH=("yellow", 1.0), ADA=("yellow", 1.1))   # HYPE sem avaliação
    r.tick()
    assert r.rotation.coin == ""
    ex, bot, r = _two(clock=_clock, ETH=("yellow", 1.0), HYPE=("red", 3.0))     # nenhuma candidata avaliada
    r.tick()
    assert r.rotation.coin == "" and r.rotation.view["enters"] == ""


# ───────────── cancelamento e ações do dono ─────────────
def test_cancels_when_the_coin_is_back_among_the_best_without_margin(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    _rank(r, ETH=("yellow", 1.0), HYPE=("yellow", 1.19), ADA=("yellow", 1.2), LINK=("red", 2.0))
    r.tick()
    assert r.rotation.coin == "" and r.drain == set() and _kinds(r)[-1] == ("cancel", "HYPE", "back")
    _close(ex, r, HYPE)
    r.tick()
    assert [o["symbol"] for o in ex.orders] == [HYPE, HYPE]    # voltou a abrir ciclos


def test_keep_gives_six_hours_then_it_may_leave_again(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    mg.set_pair_drain(bot, HYPE, False, "dashboard")
    _tick_at(ex, r, 100.0, n=2)
    assert r.rotation.coin == "" and r.drain == set() and _kinds(r)[-1] == ("cancel", "HYPE", "owne") and r.rotation.view["wait"] == "age"
    _clock[0] += 6 * H
    r.tick()
    assert r.rotation.coin == HYPE


@pytest.mark.parametrize("action", ["drain", "swap"])
def test_owner_drain_or_swap_on_the_leaving_coin_becomes_manual_and_survives_turning_off(_clock, action):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    if action == "drain":
        mg.set_pair_drain(bot, HYPE, True, "dashboard")
    else:
        mg.set_pair_swap(bot, HYPE, "BNBUSDT", "dashboard")
    ROTATE["on"] = False
    _tick_at(ex, r, 100.0, n=2)
    assert r.rotation.coin == "" and r.drain == {HYPE} and bool(r.swaps) is (action == "swap")
    if action == "swap":
        _close(ex, r, HYPE)
        r.tick()
        assert set(r.pairs) == {ETH, "BNBUSDT"}                # a escolhida pelo dono, não a melhor do ranking


@pytest.mark.parametrize("action", ["drain", "swap"])
def test_owner_sending_another_coin_out_cancels_the_rotation(_clock, action):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    if action == "drain":
        mg.set_pair_drain(bot, ETH, True, "dashboard")
    else:
        mg.set_pair_swap(bot, ETH, "BNBUSDT", "dashboard")
    _tick_at(ex, r, 100.0, n=3)
    assert r.drain == {ETH} and r.rotation.coin == "" and _kinds(r)[-1] == ("cancel", "HYPE", "othe")


def test_turning_off_midway_returns_the_coin_to_normal(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    ROTATE["on"], bot.paused = False, True                     # vale até pausado
    r.tick()
    assert r.rotation.coin == "" and r.drain == set() and _kinds(r)[-1] == ("cancel", "HYPE", "off")


def test_blocking_the_leaving_coin_hands_it_to_the_block(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    BLOCKED["coins"] = ["HYPE"]
    _tick_at(ex, r, 100.0, n=2)
    assert r.rotation.coin == "" and r.drain == set() and HYPE in r.excluded and _kinds(r)[-1] == ("cancel", "HYPE", "bloc")


def test_portfolio_stop_cancels(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    r.stop_usdt, r.stop_pct, r.peak = 0.0, 20.0, 1000.0
    r._follow_sheet = lambda *a, **k: True
    r.tick()
    assert r.stops == 1 and bot.paused and r.rotation.coin == "" and r.drain == set() and _kinds(r)[-1] == ("cancel", "HYPE", "stop")


def test_telegram_drain_and_undrain_count_as_the_owner(_clock):
    from trading_bot.services.telegram_commands import TelegramCommandHandler
    ex, bot, r = _two(clock=_clock)
    r.tick()
    h = TelegramCommandHandler.__new__(TelegramCommandHandler)
    h.bot, h.config, h.send_message, h._persist_runtime_state = bot, config, lambda *a, **k: None, lambda: None
    h.cmd_drain([HYPE], undrain=True)
    r.tick()
    assert r.rotation.coin == "" and r.rotation.view["wait"] == "age"


def test_telegram_drain_on_the_leaving_coin_becomes_manual_and_survives_turning_off(_clock):
    from trading_bot.services.telegram_commands import TelegramCommandHandler
    ex, bot, r = _two(clock=_clock)
    r.tick()
    assert r.rotation.coin == HYPE
    h = TelegramCommandHandler.__new__(TelegramCommandHandler)
    h.bot, h.config, h.send_message, h._persist_runtime_state = bot, config, lambda *a, **k: None, lambda: None
    h.cmd_drain([HYPE])
    assert r.rotation.coin == "" and _kinds(r)[-1] == ("cancel", "HYPE", "owne")
    ROTATE["on"] = False
    r.tick()
    assert r.drain == {HYPE}                                   # a marca agora é do dono: desligar a chave não a tira


# ───────────── leitura que falha não vale como "voltou às melhores" ─────────────
@pytest.mark.parametrize("failure", ["contract", "all_contracts", "universe", "score"])
def test_failed_read_never_cancels_nor_opens_a_base_on_the_leaving_coin(_clock, monkeypatch, failure):
    rank = dict(ETH=("yellow", 1.0), ADA=("yellow", 1.2), LINK=("red", 3.5), HYPE=("red", 3.0))
    ex, bot, r = _two(clock=_clock, **rank)
    r.tick()
    ex.positions = [p for p in ex.positions if (p["symbol"], p["side"]) != (HYPE, "SHORT")]
    r.pairs[HYPE].legs["SHORT"].reset()                        # com a troca cancelada, abriria base nova aqui
    r.tick()
    with monkeypatch.context() as m:
        if failure == "contract":
            info = ex.get_symbol_info
            m.setattr(ex, "get_symbol_info", lambda s: {} if s == ADA else info(s))
        elif failure == "all_contracts":
            m.setattr(ex, "contracts_ready", lambda renew: False, raising=False)
        elif failure == "universe":
            m.setattr("trading_bot.core.martingale_rotation.strategy_universe", lambda ex: ["ETH", "HYPE"])
        else:
            _rank(r, **{k: v for k, v in rank.items() if k != "ADA"})
        _tick_at(ex, r, 100.0, n=3)
        assert r.rotation.coin == HYPE and ex.orders == [] and _kinds(r) == [("start", "HYPE", "ADAU")]
    _rank(r, **{**rank, "ADA": ("red", 3.1)})                  # leitura completa: ADA piorou mesmo
    r.tick()
    assert r.rotation.coin == "" and _kinds(r)[-1] == ("cancel", "HYPE", "back")


def test_failed_read_right_after_a_restart_does_not_cancel_either(_clock, tmp_path):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    bot, r = _restart(bot, ex, tmp_path / "bot_state.json")
    _fast(r)
    _rank(r, ETH=("yellow", 1.0), HYPE=("red", 3.0))           # a nota de ADA, que motivou a troca, não veio
    r.tick()
    assert r.rotation.coin == HYPE


@pytest.mark.parametrize("closed", [True, False])
def test_the_wait_for_a_missing_score_ends_after_two_rounds(_clock, closed):
    """A nota da moeda que motivou a troca nunca mais vem: a que sai não segura a vaga sem operar para sempre."""
    ex, bot, r = _two(clock=_clock)
    r.tick()
    if closed:
        _close(ex, r, HYPE)
    missing = dict(ETH=("yellow", 1.0), HYPE=("red", 3.0), LINK=("red", 3.5))
    limit, t0 = 2 * config.MARTINGALE_SCORE_REFRESH_MINUTES * 60, _clock[0]
    _rank(r, **missing)
    for step in (0, limit / 2, limit - 60):
        _clock[0] = t0 + step
        r.tick()
        assert r.rotation.coin == HYPE and ex.orders == [] and r.rotation.payload()["view"]["unsure"] == [ADA]
    if not closed:                                             # a leitura voltou: o prazo da próxima falha começa do zero
        _rank(r, **missing, ADA=("yellow", 1.2))
        r.tick()
        assert r.rotation.coin == HYPE and r.rotation.view["unsure"] == []
        _rank(r, **missing)
        _clock[0] += 60
        r.tick()
        t0 = _clock[0]
        _clock[0] = t0 + limit - 60
        r.tick()
        assert r.rotation.coin == HYPE
    _clock[0] = t0 + limit
    r.tick()
    assert r.rotation.coin == "" and _kinds(r)[-1] == ("cancel", "HYPE", "back") and HYPE not in r.drain


@pytest.mark.parametrize("listed", [True, False])
def test_absent_from_a_contract_list_that_was_read_is_an_answer(_clock, monkeypatch, listed):
    """A moeda que motivou a troca foi deslistada: a que saía volta a operar já, sem esperar prazo."""
    rank = dict(ETH=("yellow", 1.0), ADA=("yellow", 1.2), HYPE=("red", 3.0), LINK=("red", 3.5))
    ex, bot, r = _two(clock=_clock, **rank)
    monkeypatch.setattr(ex, "contracts_ready", lambda renew: True, raising=False)
    r.tick()
    assert r.rotation.coin == HYPE
    _close(ex, r, HYPE)
    info = ex.get_symbol_info
    if not listed:
        monkeypatch.setattr(ex, "get_symbol_info", lambda s: {} if s == ADA else info(s))
    r.tick()
    assert _kinds(r)[-1] == (("enter", "HYPE", "ADAU") if listed else ("cancel", "HYPE", "back"))


def test_a_coin_that_really_left_the_universe_does_not_block_the_cancel(_clock, monkeypatch):
    ex, bot, r = _two(clock=_clock, ETH=("yellow", 1.0), ADA=("yellow", 1.2), HYPE=("red", 3.0))
    r.tick()
    monkeypatch.setattr("trading_bot.core.martingale_rotation.strategy_universe", lambda ex: ["ETH", "HYPE"])
    _rank(r, ETH=("yellow", 1.0), HYPE=("red", 3.0))
    r.tick()
    assert r.rotation.coin == "" and _kinds(r)[-1] == ("cancel", "HYPE", "back")


def test_off_never_asks_the_exchange_and_redoes_the_view_only_when_something_changes(_clock, monkeypatch):
    ex, bot, r = _two(on=False, clock=_clock, ETH=("yellow", 1.0), ADA=("yellow", 1.2), HYPE=("yellow", 3.0))
    asked = []
    monkeypatch.setattr(ex, "get_symbol_info", lambda s: asked.append(s) or {})
    _clock[0] = 60_000.0
    _tick_at(ex, r, 100.0, n=5)
    first = r.rotation.view
    assert asked == [] and first["enters"] == ADA
    _tick_at(ex, r, 100.0)
    assert r.rotation.view is first                            # nada mudou: não recalcula
    _rank(r, ETH=("yellow", 1.0), LINK=("yellow", 1.1), HYPE=("yellow", 3.0))
    _tick_at(ex, r, 100.0)
    assert asked == [] and r.rotation.view["enters"] == LINK


# ───────────── gravação e corrida com o painel ─────────────
def test_start_and_cancel_are_saved_in_the_same_tick(_clock, tmp_path):
    ex, bot, r = _two(clock=_clock)
    bot.kill_switch, bot._state_file_path = None, str(tmp_path / "s.json")
    saved = lambda: json.loads((tmp_path / "s.json").read_text())["martingale_rotation"]   # noqa: E731
    r.tick()
    assert saved()["coin"] == HYPE and [e["kind"] for e in saved()["log"]] == ["start"]
    _rank(r, ETH=("yellow", 1.0), HYPE=("yellow", 1.1), ADA=("yellow", 1.2), LINK=("red", 2.0))
    r.tick()
    assert saved()["coin"] == "" and [e["kind"] for e in saved()["log"]] == ["start", "cancel"]


@pytest.mark.parametrize("action,pairs", [("keep", {ETH, HYPE}), ("drain", {ETH, ADA}), ("swap", {ETH, "BNBUSDT"})])
def test_owner_acting_while_the_new_coin_enters_wins(_clock, action, pairs):
    """O painel roda noutra thread: a ação cai durante a chamada de alavancagem da que está entrando."""
    ex, bot, r = _two(clock=_clock)
    r.tick()
    _close(ex, r, HYPE)
    acted = []

    def leverage(sym, _l):
        if not acted:
            acted.append(sym)
            if action == "swap":
                mg.set_pair_swap(bot, HYPE, "BNBUSDT", "dashboard")
            else:
                mg.set_pair_drain(bot, HYPE, action == "drain", "dashboard")
        return True
    ex.set_leverage = leverage
    r.tick()
    assert acted == [ADA] and set(r.pairs) == {ETH, HYPE}      # a que entrava saiu de novo, sem ordem
    assert all(o["symbol"] == HYPE for o in ex.orders) and r.rotation.coin == ""
    _tick_at(ex, r, 100.0, n=3)
    assert set(r.pairs) == pairs and r.occupied() == 2


def test_on_suspends_the_market_exit_and_the_instant_red_swap(_clock):
    """Ligada: drenar a que já sai não a fecha a mercado, e o par vermelho já zerado não é trocado na hora."""
    ex, bot, r = _two(clock=_clock)
    r.tick()
    mg.set_pair_drain(bot, HYPE, True, "dashboard")
    _tick_at(ex, r, 100.0, n=3)
    assert bot.closed == [] and HYPE in r.pairs and r.drain == {HYPE}
    for on in (True, False):
        ex, bot, r = _two(on=on, opened=False, clock=_clock, age=0.0)   # 6 h na vaga ainda não passaram para a troca automática
        bot.allow_new_cycles = False                                    # as pernas ficam zeradas
        r.tick()
        assert (HYPE in r.pairs) is on


# ───────────── conclusão ─────────────
def test_slot_is_held_until_a_coin_can_enter(_clock):
    """Pausado ou sem candidata que caiba: a moeda fechada fica na vaga sem abrir nada, e a conta nunca fica sem moeda."""
    ex, bot, r = _two(clock=_clock)
    r.tick()
    _close(ex, r, HYPE)
    bot.paused = True
    _tick_at(ex, r, 100.0, n=2)
    assert HYPE in r.pairs and ex.orders == []
    bot.paused = False
    ex.min_notionals.update({ADA: 1e6, LINK: 1e6})
    _rank(r, ETH=("yellow", 1.0), ADA=("yellow", 1.2), LINK=("red", 2.0))   # HYPE sem nota e nada cabe: ela volta a ser das 2 melhores
    _tick_at(ex, r, 100.0)
    assert r.rotation.coin == "" and HYPE in r.pairs
    ex, bot, r = _two(clock=_clock)
    r.tick()
    _close(ex, r, HYPE)
    ex.set_leverage.side_effect = lambda sym, _l: ex.__dict__.setdefault("missing_symbols", set()).add(sym)   # 40034 ao entrar
    r.tick()
    assert HYPE in r.pairs and set(r.pairs) == {ETH, HYPE}


def test_sheet_row_shrinks_while_leaving_drops_the_slot(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    ex.balance = 250.0                                         # faixa de 1 vaga, sem bater o stop
    r.peak = 250.0
    _tick_at(ex, r, 100.0, n=2)
    assert r.rotation.coin == HYPE
    _close(ex, r, HYPE)
    r.tick()
    assert list(r.pairs) == [ETH] and r.rotation.coin == "" and _kinds(r)[-1] == ("exit", "HYPE", "")


def test_sheet_row_grows_while_leaving_never_exceeds_the_slots(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    ex.balance = r.peak = 500.0                                # 4 vagas
    _tick_at(ex, r, 100.0, n=2)
    assert len(r.pairs) <= 4 and set(r.pairs) >= {ETH, ADA, LINK}


def test_below_the_first_row_nothing_starts_and_a_running_one_still_swaps_one_for_one(_clock):
    ex, bot, r = _two(clock=_clock)
    r.tick()
    ex.balance = r.peak = 80.0
    _close(ex, r, HYPE)
    r.tick()
    assert set(r.pairs) == {ETH, ADA}
    r.rotation.since = {s: 0.0 for s in r.pairs}
    _rank(r, ETH=("green", 0.1), LINK=("green", 0.2), ADA=("red", 3.0))
    r.tick()
    assert r.rotation.coin == "" and r.rotation.view["wait"] == "slots"


# ───────────── persistência ─────────────
@pytest.mark.parametrize("account_id", ["1", "3"])
@pytest.mark.parametrize("stage", ["before", "leaving", "one_leg", "closed", "entered", "kept", "cancelled"])
def test_restart_at_every_stage(_clock, monkeypatch, tmp_path, account_id, stage):
    monkeypatch.setenv("TRADING_BOT_ACCOUNT_ID", account_id)
    ex, bot, r = _two(clock=_clock, age=5 * H if stage == "before" else 7 * H)
    rank = dict(ETH=("yellow", 1.0), ADA=("yellow", 1.2), LINK=("red", 2.0), HYPE=("red", 3.0))
    r.tick()
    if stage == "one_leg":
        ex.positions = [p for p in ex.positions if (p["symbol"], p["side"]) != (HYPE, "SHORT")]
        r.pairs[HYPE].legs["SHORT"].reset()
    elif stage in ("closed", "entered"):
        _close(ex, r, HYPE)
        if stage == "entered":
            r.tick()
    elif stage == "kept":
        mg.set_pair_drain(bot, HYPE, False, "dashboard")
    elif stage == "cancelled":
        for p in ex.positions:
            p["unrealized_pnl"] = -1.0                         # no prejuízo: a regra antiga, que volta a valer, não a fecha
        ROTATE["on"] = False
        r.tick()
    orders, before = len(ex.orders), (r.rotation.coin, dict(r.rotation.since), _kinds(r))
    bot, r = _restart(bot, ex, tmp_path / "bot_state.json")
    _fast(r)
    assert r.account_id == int(account_id) and (r.rotation.coin, r.rotation.since, _kinds(r)) == before and not r.awaiting_start
    r.tick()                                                   # score ainda não chegou
    assert r.rotation.coin == before[0] and len(ex.orders) == orders and (ADA in r.pairs) is (stage == "entered")
    _rank(r, **rank)
    r.tick()
    if stage == "before":
        assert r.rotation.coin == "" and r.rotation.view["wait"] == "age"
        _clock[0] += H
        r.tick()
        assert r.rotation.coin == HYPE                         # 5 h de antes do reinício + 1 h
    elif stage in ("leaving", "one_leg"):
        assert r.rotation.coin == HYPE and set(r.pairs) == {ETH, HYPE} and len(ex.orders) == orders
    elif stage in ("closed", "entered"):
        assert set(r.pairs) == {ETH, ADA} and r.rotation.coin == "" and {o["symbol"] for o in ex.orders} == {ADA}
    else:
        assert r.rotation.coin == "" and HYPE not in r.excluded
    assert bot.closed == []


def test_one_slot_account_restarted_with_the_coin_already_closed_does_not_wait_for_a_new_choice(_clock, tmp_path):
    ROTATE["on"] = True
    ex = _Ex(balance=100.0, min_notional=0.5)
    bot, r = _runner(ex, (HYPE,))
    _open_leg(ex, r, "SHORT", avg=100.0, last_fill=100.0, sym=HYPE)
    _rank(r, ADA=("green", 0.5), HYPE=("red", 3.0))
    r.rotation.since = {HYPE: 0.0}
    r.tick()
    _close(ex, r, HYPE)
    bot, r = _restart(bot, ex, tmp_path / "bot_state.json")
    assert not r.awaiting_start and list(r.pairs) == [HYPE]
    _rank(r, ADA=("green", 0.5), HYPE=("red", 3.0))
    r.tick()
    assert list(r.pairs) == [ADA] and not bot.paused


def test_old_state_loads_and_open_pairs_count_six_hours_from_the_first_tick(_clock, tmp_path):
    ex, bot, r = _two(clock=_clock)
    bot, r = _restart(bot, ex, tmp_path / "bot_state.json")
    path = tmp_path / "bot_state.json"
    state = json.loads(path.read_text())
    del state["martingale_rotation"]
    path.write_text(json.dumps(state))
    assert bot.load_state() is True
    ROTATE["on"] = True
    r.rotation.since, r.rotation.log, r.rotation.coin = {}, [], ""
    _rank(r, ETH=("yellow", 1.0), ADA=("yellow", 1.2), HYPE=("red", 3.0))
    r.tick()
    assert r.rotation.since == {ETH: _clock[0], HYPE: _clock[0]} and r.rotation.view["wait"] == "age"
    _clock[0] += 6 * H
    r.tick()
    assert r.rotation.coin == HYPE


def test_unreadable_switch_keeps_the_last_value_even_after_restart(_clock, monkeypatch, tmp_path):
    ex, bot, r = _two(clock=_clock)
    r.tick()

    def broken():
        raise OSError("database is locked")
    monkeypatch.setattr(mg, "_platform_store", broken)
    bot, r = _restart(bot, ex, tmp_path / "bot_state.json")
    r.tick()
    assert r.rotation.on is True and r.rotation.coin == HYPE


def test_worker_reads_the_switch_from_the_real_platform_db(_clock, monkeypatch, tmp_path):
    from trading_bot.web.platform import PlatformStore
    db = tmp_path / "platform.db"
    store = PlatformStore(str(db), secret="s")
    uid = store.create_user("maria", "senha-forte")
    aid = store.create_account(uid, "bitget", "c", environment="demo", api_key="k", api_secret="s", passphrase="p")
    monkeypatch.setenv("TRADING_BOT_ACCOUNT_ID", str(aid))
    monkeypatch.setattr(mg, "_platform_store", lambda: PlatformStore(str(db), secret="s"))
    from trading_bot.core.martingale_rotation import AccountAutoRotate
    sw = AccountAutoRotate(mg._platform_store, aid, ttl=0.0)
    assert store.account_auto_rotate(aid) is False and sw.get() is False
    store.set_account_auto_rotate(aid, True)
    assert sw.get() is True and PlatformStore(str(db), secret="s").account_auto_rotate(aid) is True
    with pytest.raises(KeyError):
        store.account_auto_rotate(99)


def test_review_error_never_stops_the_tick(_clock, monkeypatch):
    ex, bot, r = _two(clock=_clock)
    monkeypatch.setattr(r, "swap_refusal", lambda s: 1 / 0)
    _tick_at(ex, r, 98.9)
    assert (ETH, "SHORT", "Martingale TP nível 1") in bot.closed


# ───────────── simulação: ranking, preços, reinícios e ações do dono ao acaso ─────────────
def simulate(seed, steps, clock, tmp_path, *, on=True, actions=True):
    """Preço único e saldo ao acaso; devolve (ordens, fechamentos, trocas concluídas) e confere as invariantes a cada tick."""
    rng = random.Random(seed)
    ROTATE["on"] = on
    names = ["ETH", "HYPE", "ADA", "LINK", "BTC", "XRP", "BNB"]
    ex = _Ex(balance=300.0, min_notional=0.01)
    bot, r = _runner(ex, (ETH, HYPE))
    _fast(r)
    closed, path = [], tmp_path / f"s{seed}.json"
    levels = {n: rng.uniform(0.5, 3.0) for n in names}

    def ranking():
        for n in names:
            levels[n] = min(4.0, max(0.2, levels[n] + rng.gauss(0, 0.4)))
        _rank(r, **{n: ("green" if v < 1 else "yellow" if v < 2 else "red", v) for n, v in levels.items() if rng.random() > 0.03})
    ranking()
    price, done = 100.0, 0
    for step in range(steps):
        clock[0] += rng.choice([60, 600, 1800])
        price = min(140.0, max(70.0, price * (1 + rng.gauss(0, 0.008))))
        for p in ex.positions:
            p["mark_price"] = price
            p["unrealized_pnl"] = (price - p["entry_price"]) * p["quantity"] * (1 if p["side"] == "LONG" else -1)
        if step % 3 == 0:
            ranking()
        act = rng.random()
        if actions and act < 0.10 and r.pairs:
            sym = rng.choice(list(r.pairs))
            try:
                if act < 0.04:
                    mg.set_pair_drain(bot, sym, False, "sim")
                elif act < 0.07:
                    mg.set_pair_drain(bot, sym, True, "sim")
                else:
                    mg.set_pair_swap(bot, sym, rng.choice(names) + "USDT", "sim")
            except ValueError:
                pass
        elif actions and act < 0.13:
            BLOCKED["coins"] = rng.sample(names, rng.choice([0, 0, 1, 2]))
        elif actions and act < 0.15:
            ex.balance = rng.choice([85.0, 250.0, 300.0, 520.0])
            r.peak = ex.balance
        elif actions and act < 0.18:
            bot.paused = not bot.paused
        elif actions and act < 0.20:
            ROTATE["on"] = not ROTATE["on"]
        elif actions and act < 0.24:
            closed += bot.closed
            paused, cache = bot.paused, r.score_cache
            bot, r = _restart(bot, ex, path)
            _fast(r)
            bot.paused, r.score_cache = paused, rng.choice([cache, None])
        ex.get_symbol_info = (lambda s: {}) if rng.random() < 0.03 else type(ex).get_symbol_info.__get__(ex)   # corretora falha
        coin, taken, had, n_closed = r.rotation.coin, r.occupied(), set(r.pairs), len(bot.closed)
        _tick_at(ex, r, price)
        if r.stops:
            r.stops, bot.paused = 0, False
        # ---- invariantes ----
        rot = r.rotation
        if rot.coin:
            assert rot.coin in r.pairs and rot.coin in r.drain and rot.on and not r.swaps, step
            assert [s for s in r.pairs if s in r.excluded] == [rot.coin], (step, r.excluded)   # no máximo uma saindo
        held = {p["symbol"] for p in ex.positions}
        assert held <= set(r.pairs), (step, held, list(r.pairs))                            # nenhuma posição sem dono
        entered = [e for e in rot.log if e["kind"] == "enter" and e["at"] == clock[0]]
        if entered:
            done += 1
            slots = mg.COINTECH2U_SHEET[mg.sheet_row_index(ex.balance)][8] if mg.sheet_row_index(ex.balance) is not None else taken
            assert coin and entered[-1]["coin"] == coin and coin not in r.pairs, step
            assert r.occupied() <= max(slots, taken) and entered[-1]["to"] not in had, step
        for sym, _, why in bot.closed[n_closed:]:                                           # fechar a mercado: nunca por causa da troca
            assert why.startswith("Martingale TP") or why == "Stop de portfólio" or not rot.on \
                or sym[:-4] in BLOCKED["coins"], (step, sym, why)                               # bloqueada pelo dono: regra de sempre
        assert set(rot.since) <= had | set(r.pairs)
    return ex.orders, closed + bot.closed, done


@pytest.mark.parametrize("seed", range(6))
def test_random_simulation_keeps_the_invariants(_clock, tmp_path, seed):
    orders, closed, _ = simulate(seed, 1200, _clock, tmp_path)
    assert orders and closed


def test_simulation_really_rotates(_clock, tmp_path):
    orders, closed, done = simulate(99, 1500, _clock, tmp_path, actions=False)
    assert done >= 3
    assert not [c for c in closed if "vermelho" in c[2]]       # nenhuma saída a mercado por cor com a chave ligada
