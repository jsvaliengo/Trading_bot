"""Relatório narrativo diário (PR B): coleta por código no dia de trading anterior, prosa do provider fake gravada
1× por conta/dia, fallback sem IA não gravado, escopo por account_bot, flag, passagem diária do daemon."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from trading_bot.ai import daily_report as dr
from trading_bot.ai.assistant import FakeProvider
from trading_bot.core.config import config as global_config
from trading_bot.core.trade_store import TradeStore, trading_day_start
from tests.test_dashboard import _dashboard_config, _login, _worker_account  # noqa: F401  (autouse: platform.db no tmp)

REPLY = "ONTEM\nTrês ciclos fecharam, líquido 1,30 USDT.\nATENÇÃO\nNada.\nHOJE\nO robô está pausado; Retomar religa as entradas."


def _text(text=REPLY):
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(input_tokens=900, output_tokens=80))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(global_config, "ASSISTANT_ENABLED", True, raising=False)
    monkeypatch.setattr(dr, "_done_day", None)


def _setup(monkeypatch, tmp_path, provider):
    """Conta da maria com worker: 3 ciclos fechados ONTEM (2 ganhos, 1 perda) + 1 fechado HOJE."""
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    app.config["REPORT_PROVIDER"] = provider
    today = trading_day_start()
    ts = TradeStore(str(d / "trades.prod.mainnet.db"))
    for pnl, fee, exit_at in ((1.2, 0.10, today - timedelta(hours=12)), (0.5, 0.05, today - timedelta(hours=6)),
                              (-0.4, 0.02, today - timedelta(hours=1)), (9.0, 0.3, today)):
        ts.record_open({"opened_at": (exit_at - timedelta(hours=2)).isoformat(), "symbol": "ADAUSDT", "side": "LONG",
                        "entry_price": 0.5, "qty": 100.0, "strategy_name": "martingale_hedge"})
        ts.record_close(symbol="ADAUSDT", side="LONG", entry_price=0.5, exit_price=0.51, exit_at=exit_at.isoformat(),
                        pnl_gross=pnl + fee, pnl_net=pnl, fees=fee, close_reason="Take Profit", strategy_name="martingale_hedge")
    ts.close()
    (d / "restart.log").write_text(f"[{dr.yesterday()} 03:00:00] Iniciando bot (backoff=5s)\n[{dr.yesterday()} 03:10:00] Bot saiu code=1\n"
                                   f"[{dr.yesterday()} 03:10:05] Iniciando bot (backoff=10s)\n[2020-01-01 00:00:00] Iniciando bot (backoff=5s)\n")
    return app, client, aid, plain, d


def test_collect_counts_only_yesterday_with_best_worst_fees_credits_restarts(monkeypatch, tmp_path, on):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, FakeProvider([]))
    platform = app.config["PLATFORM"]
    platform.add_credit(aid, "topup", 10.0, "t1")
    platform.add_credit(aid, "consume", 0.24, "c1")   # ts = agora (hoje): não entra no consumo de ontem
    with app.app_context():
        bot = app.config["ACCOUNT_HANDLE"](platform.account(aid))
    facts = dr.collect(bot, platform, aid, dr.yesterday())
    t = facts["closed_trades"]
    assert (t["count"], t["wins"], t["losses"]) == (3, 2, 1) and t["pnl_net"] == pytest.approx(1.3) and t["fees"] == pytest.approx(0.17)
    assert t["best"] == {"symbol": "ADAUSDT", "side": "LONG", "pnl_net": 1.2} and t["worst"]["pnl_net"] == -0.4
    assert facts["paused"] is True and facts["restarts"] == 2
    assert facts["credits"] == {"balance": 9.76, "low": False, "exhausted": False, "consumed_on_day": 0.0}
    assert set(facts) == {"account_id", "day", "currency", "closed_trades", "open_legs", "equity_now", "paused", "credits", "restarts", "account_day"}
    assert set(facts["account_day"]) == {"net", "realized", "fees", "funding"}   # mesmo extrato do card Hoje / Análise da conta
    # texto sem IA a partir dos mesmos fatos: três títulos + o líquido
    txt = dr.fallback_text(facts)
    assert all(b in txt for b in dr.BLOCKS) and "1.30 USDT" in txt and "reiniciou 2 vez(es)" in txt and "pausado" in txt
    assert f"extrato da corretora, o dia fechou em {facts['account_day']['net']:.2f} USDT" in txt
    # vocabulário leigo: "rodada", nunca "ciclo"/"nível"/"perna"/"PnL"
    assert "rodada" in txt and not any(w in txt.lower() for w in ("ciclo", "nível", "perna", "pnl"))


def test_get_generates_once_then_serves_stored_and_force_is_admin_only(monkeypatch, tmp_path, on):
    provider = FakeProvider([_text(), _text("ONTEM\nde novo\nATENÇÃO\nnada\nHOJE\nnada")])
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, provider)
    r = client.get(f"/api/report/daily?account={aid}")
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["content"] == REPLY and body["fallback"] is False and body["model"] == dr.MODEL and body["day"] == dr.yesterday()
    call = provider.calls[0]
    assert call["system"] == dr.SYSTEM_PROMPT and "tools" not in call and f'"account_id": {aid}' in call["messages"][0]["content"]
    # prompt leigo: glossário compartilhado com o assistente + proibição de sugerir parâmetro + títulos exatos
    assert "Sem jargão" in call["system"] and "qualquer parâmetro do robô" in call["system"] and "Nada a fazer hoje" in call["system"]
    row = app.config["PLATFORM"].report(aid, dr.yesterday())
    assert (row["model"], row["input_tokens"], row["output_tokens"]) == (dr.MODEL, 900, 80) and '"closed_trades"' in row["facts_json"]
    # 2ª leitura vem do banco, sem chamar o modelo; force como usuária comum → 403, sem chamada
    assert client.get(f"/api/report/daily?account={aid}").get_json()["content"] == REPLY
    assert client.get(f"/api/report/daily?account={aid}&force=1").status_code == 403
    assert len(provider.calls) == 1
    assert client.get(f"/api/report/daily?account={aid}&day=ontem").status_code == 400
    # admin regenera a própria conta (1): substitui a linha
    admin = app.test_client()
    _login(admin)
    app.config["PLATFORM"].save_report(1, dr.yesterday(), "x", "velho", "{}")
    assert admin.get("/api/report/daily").get_json()["content"] == "velho"
    assert admin.get("/api/report/daily?force=1").get_json()["content"].startswith("ONTEM\nde novo")
    assert app.config["PLATFORM"].report(1, dr.yesterday())["content"].startswith("ONTEM\nde novo") and len(provider.calls) == 2


def test_provider_failure_returns_code_fallback_and_stores_nothing(monkeypatch, tmp_path, on):
    class Boom:
        def create(self, **kw):
            raise RuntimeError("api down sk-ant-secret")
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, Boom())
    body = client.get(f"/api/report/daily?account={aid}").get_json()
    assert body["fallback"] is True and body["model"] == "" and all(b in body["content"] for b in dr.BLOCKS) and "1.30 USDT" in body["content"]
    assert app.config["PLATFORM"].report(aid, dr.yesterday()) is None
    # resposta sem os três títulos também cai no fallback (e não grava)
    app.config["REPORT_PROVIDER"] = FakeProvider([_text("só prosa solta")])
    assert client.get(f"/api/report/daily?account={aid}").get_json()["fallback"] is True
    assert app.config["PLATFORM"].report(aid, dr.yesterday()) is None
    assert dr.render(None, {"account_id": 1, "day": "2026-11-27"})["content"].startswith("ONTEM\nSem dado de rodadas fechadas.")


def test_scope_and_flag(monkeypatch, tmp_path):
    provider = FakeProvider([_text()])
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, provider)
    assert client.get(f"/api/report/daily?account={aid}").status_code == 404   # flag off
    assert "report-card" not in client.get("/").get_data(as_text=True)
    monkeypatch.setattr(global_config, "ASSISTANT_ENABLED", True, raising=False)
    assert client.get("/api/report/daily?account=1").status_code == 404        # maria não é dona da conta 1
    assert provider.calls == []
    html = client.get("/").get_data(as_text=True)
    assert 'id="report-card"' in html and 'id="report-regen"' not in html      # link regenerar só para admin
    admin = app.test_client()
    _login(admin)
    assert 'id="report-regen"' in admin.get("/").get_data(as_text=True)


def test_daemon_tick_once_per_day_after_0010_for_bot_accounts(monkeypatch, tmp_path, on):
    provider = FakeProvider([_text(), _text()])
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, provider)
    start = trading_day_start()
    assert dr.tick(app, lambda: provider, now=start + timedelta(minutes=5)) == 0 and provider.calls == []
    assert dr.tick(app, lambda: provider, now=start + timedelta(minutes=11)) == 2          # conta 1 (bot do processo) + conta com worker
    assert sorted({int(c["messages"][0]["content"].split('"account_id": ')[1].split(",")[0]) for c in provider.calls}) == [1, aid]
    assert app.config["PLATFORM"].report(aid, dr.yesterday())["content"] == REPLY and app.config["PLATFORM"].report(plain, dr.yesterday()) is None
    assert dr.tick(app, lambda: provider, now=start + timedelta(hours=5)) == 0 and len(provider.calls) == 2   # 1 passagem por dia
    # dia seguinte: nova passagem, mas o relatório de ontem já gravado não chama o modelo de novo
    monkeypatch.setattr(dr, "_done_day", None)
    assert dr.tick(app, lambda: provider, now=start + timedelta(minutes=11)) == 0 and len(provider.calls) == 2
