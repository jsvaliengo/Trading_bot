"""O stop que o painel mostra é o que o robô usa (portfolio_stop_floor): conta do processo, conta com worker e textos."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from trading_bot.ai.assistant import AccountTools
from trading_bot.core import martingale as mg
from trading_bot.core.config import config
from trading_bot.web import accounts, data as dash


def _runner(peak, stop_pct, stop_usdt):
    """MartingaleRunner de verdade só com os campos que snapshot()/stop_floor() leem."""
    r = mg.MartingaleRunner.__new__(mg.MartingaleRunner)
    r.rotation = r.targets = SimpleNamespace(payload=lambda: {})
    r.__dict__.update(bot=SimpleNamespace(), enabled=True, base=5.0, capital=peak, peak=peak, stops=0, pairs={}, first_order=5.0,
                      awaiting_start=False, double_first=True, stop_usdt=stop_usdt, stop_pct=stop_pct, _profile="aggressive", swaps={}, _swap_wait={})
    return r


def _worker(tmp_path, peak):
    (tmp_path / "bot_state.demo.json").write_text(json.dumps({"martingale_peak_equity": peak}), encoding="utf-8")
    return accounts.WorkerAccount(MagicMock(), str(tmp_path), account_id=7)


# perfil, pico, saldo, stop % e $ que o runner usa nessa faixa, disparo
CASES = [("aggressive", 116.27, 115.03, 20.0, 300.0, -183.73), ("aggressive", 1000.0, 950.0, 20.0, 480.0, 520.0),
         ("moderate", 116.27, 115.03, 25.0, 0.0, 87.2025), ("conservative", 116.27, 115.03, 15.0, 0.0, 98.8295)]


@pytest.mark.parametrize("profile, peak, equity, pct, usd, floor", CASES)
def test_panel_stop_is_the_robot_stop_for_runner_and_worker(tmp_path, profile, peak, equity, pct, usd, floor):
    runner = _runner(peak, pct, usd)
    assert runner.stop_floor() == mg.portfolio_stop_floor(peak, pct, usd) == pytest.approx(floor)
    store = SimpleNamespace(account_profile=lambda _id: profile)
    summary = {"last_balance": equity}
    own = accounts.portfolio_stop(store, SimpleNamespace(), {"summary": summary, "martingale": runner.ladder([], equity)})
    worker = accounts.portfolio_stop(store, _worker(tmp_path, peak), {"summary": summary, "martingale": None})
    assert own == worker and own["rule"] == ("usd" if usd else "pct")
    assert own["limit_usd"] == pytest.approx(peak - floor, abs=0.01)
    if floor <= 0:   # o saldo acaba antes: nada de piso negativo, % ou "Faltam"
        assert own["effective"] is False and own["floor_usd"] is own["limit_pct"] is own["room_usd"] is None
        assert not mg.portfolio_stop_hit(0.01, peak, pct, usd)
    else:
        assert own["effective"] is True and own["floor_usd"] == pytest.approx(floor, abs=0.01)
        assert own["room_usd"] == pytest.approx(equity - floor, abs=0.01)
        assert mg.portfolio_stop_hit(floor, peak, pct, usd) and not mg.portfolio_stop_hit(floor + 0.01, peak, pct, usd)


def test_worker_peak_follows_a_balance_above_the_saved_state(tmp_path):
    store = SimpleNamespace(account_profile=lambda _id: "moderate")
    s = accounts.portfolio_stop(store, _worker(tmp_path, 100.0), {"summary": {"last_balance": 120.0}})
    assert (s["peak_usd"], s["floor_usd"], s["room_usd"]) == (120.0, 90.0, 30.0)


def test_no_data_gives_no_stop_and_the_20_percent_rule_is_donchian_only(monkeypatch):
    assert accounts.portfolio_stop(None, SimpleNamespace(), {"summary": {}, "martingale": {"portfolio_stop_equity": -300.0, "peak_equity": 0.0}}) is None
    bot = SimpleNamespace(trade_store=SimpleNamespace(closed_trades=lambda *_: []), peak_equity=100.0, martingale=_runner(116.27, 20.0, 300.0))
    monkeypatch.setattr(config, "STRATEGY", "martingale_hedge")
    ft = dash.collect_forward_test(bot, {"last_balance": 60.0})   # queda de 48%: não há regra de 20% para reprovar
    assert ft["dd_limit_pct"] is ft["dd_room_usd"] is ft["dd_floor_equity"] is None and ft["verdict"] != "failed"
    monkeypatch.setattr(config, "STRATEGY", "donchian_4h")
    assert dash.collect_forward_test(bot, {"last_balance": 60.0})["dd_limit_pct"] == 20.0
    # motivo da pausa: a parada em 20% não existe no martingale
    paused = SimpleNamespace(paused=True, martingale=_runner(100.0, 20.0, 300.0), last_drawdown_equity=50.0)
    assert "drawdown" not in dash.collect_health(paused, {"paused": True})["paused_reason"]


def test_ladder_has_no_room_nor_leg_stop_price_when_the_balance_ends_first():
    pos = [{"symbol": "ADAUSDT", "side": "LONG", "entry_price": 1.0, "quantity": 1000.0, "mark_price": 1.0}]
    def stop_price(usd):
        r = _runner(116.27, 20.0, usd)
        r.pairs = {"ADAUSDT": mg.PairPlan("ADAUSDT", {}, {"LONG": mg.Leg("ADAUSDT", "LONG", level=1, last_fill=1.0, avg=1.0, qty=1000.0)})}
        r.drain, r.blocklist = set(), SimpleNamespace(get=lambda: set(), all=False)
        out = r.ladder(pos, 115.03)
        return out["portfolio_stop_room_pct"], out["legs"][0]["stop_price"]
    assert stop_price(300.0) == (None, None)
    room, price = stop_price(60.0)
    assert room > 0 and price == pytest.approx(1.0 - (115.03 - 56.27) / 1000)


def test_assistant_reads_the_real_stop(monkeypatch):
    monkeypatch.setattr(dash, "collect_summary", lambda _bot: {"last_balance": 115.03})
    monkeypatch.setattr(dash, "collect_positions", lambda _bot: [])
    tools = AccountTools(SimpleNamespace(martingale=_runner(116.27, 20.0, 300.0)), SimpleNamespace(), 1)
    stop = tools.tool_estado()["stop_de_portfolio"]
    assert stop["effective"] is False and stop["limit_usd"] == 300.0 and stop["floor_usd"] is None


@pytest.mark.parametrize("usd, pct, effective", [(300.0, 20.0, False), (0.0, 20.0, True)])
def test_worker_below_the_first_band_shows_the_same_stop_as_the_runner(tmp_path, usd, pct, effective):
    """Saldo < $90: o runner fica com o stop do env; o worker grava os params em uso e o painel mostra o mesmo aviso."""
    runner = _runner(60.0, pct, usd)
    runner.drain, runner.blocklist = set(), SimpleNamespace(get=lambda: set(), all=False)
    summary, store = {"last_balance": 55.0}, SimpleNamespace(account_profile=lambda _id: "moderate")
    own = accounts.portfolio_stop(store, SimpleNamespace(), {"summary": summary, "martingale": runner.ladder([], 55.0)})
    (tmp_path / "bot_state.demo.json").write_text(json.dumps({"martingale_peak_equity": 60.0, "martingale_view": runner.snapshot()}), encoding="utf-8")
    worker = accounts.portfolio_stop(store, accounts.WorkerAccount(MagicMock(), str(tmp_path), account_id=7), {"summary": summary})
    assert own == worker and own["effective"] is effective
    # worker antigo, sem os params gravados: não afirma nada
    assert accounts.portfolio_stop(store, _worker(tmp_path, 60.0), {"summary": summary}) is None


def _refusal(monkeypatch, profile, *, peak=0.0, equity=0.0, read=True):
    monkeypatch.setattr(accounts, "collect_summary", lambda _h: {"last_balance": equity, "available_balance": equity if read else None})
    return accounts.stop_refusal(SimpleNamespace(_state={"martingale_peak_equity": peak}), profile)


def test_profile_whose_dollar_stop_can_never_fire_is_refused(monkeypatch):
    why = _refusal(monkeypatch, "aggressive", peak=116.27, equity=115.03)
    assert "$300,00" in why and "$116,27" in why and "Moderado" in why and "Conservador" in why
    assert _refusal(monkeypatch, "aggressive", peak=360.0, equity=350.0)            # stop = pico: piso 0, não dispara
    assert _refusal(monkeypatch, "aggressive", peak=360.01, equity=350.0) is None
    assert _refusal(monkeypatch, "aggressive", peak=500.0, equity=100.0) is None    # piso $80 existe, mesmo com saldo menor que o stop
    assert _refusal(monkeypatch, "aggressive", equity=50.0)                          # abaixo da 1ª faixa vale o menor stop da planilha
    for pct in ("moderate", "conservative"):                                         # % do pico é sempre menor que o saldo
        assert _refusal(monkeypatch, pct, peak=50.0, equity=50.0) is None
        assert _refusal(monkeypatch, pct, read=False) is None
    # saldo que não veio da corretora agora (caiu no último valor guardado) ou zerado: não dá pra afirmar que dispara
    for unknown in ({"equity": 5000.0, "peak": 5000.0, "read": False}, {"equity": 0.0, "peak": 5000.0}):
        assert "saldo" in _refusal(monkeypatch, "aggressive", **unknown)
    assert accounts.stop_refusal(None, "aggressive")                                 # conta sem chaves


def test_profile_picked_by_balance_always_has_a_stop_that_fires():
    """Automático (conta nova): abaixo de 2.000 é % e, a partir daí, o stop em $ cabe em qualquer saldo."""
    from trading_bot.services.strategy_profiles import default_profile_for, profile_row
    for eq in range(1, 20000):
        row = profile_row(default_profile_for(eq), eq)
        assert row is None or row["stop_pct"] or row["stop_usdt"] < eq
