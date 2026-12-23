"""Relatório narrativo diário (PR B): coleta por código no dia de trading anterior, prosa do provider fake gravada
1× por conta/dia, fallback sem IA não gravado, escopo por account_bot, flag, passagem diária do daemon."""
from datetime import datetime, timedelta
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
    assert all(b in txt for b in dr.BLOCKS) and "1,30 USDT" in txt and "1.30 USDT" not in txt and "pausado" in txt
    assert "fechou 3 rodadas:" in txt and "rodada(s)" not in txt   # plural de verdade
    one = {**facts, "closed_trades": {**t, "count": 1, "wins": 1, "losses": 0}}
    assert "fechou 1 rodada:" in dr.fallback_text(one)
    # reinícios e dia negativo saíram da prosa: viram selos de alerta calculados por código (alerts)
    assert "reinici" not in txt and "O dia fechou com prejuízo" not in txt
    assert dr.alerts(facts) == [{"key": "restarts", "level": "warn", "title": "Robô reiniciado 2 vezes",
                                 "detail": "Em cada reinício o robô fica alguns instantes sem operar. Se repetir nos próximos dias, avise o operador."}]
    many_restarts = dr.alerts({"restarts": 25, "account_day": {"net": -12.5}})
    assert [(a["key"], a["level"], a["title"]) for a in many_restarts] == [
        ("restarts", "bad", "Robô reiniciado 25 vezes"), ("negative_day", "warn", "Dia fechou no prejuízo: -12,50 USDT")]
    assert "Avise o operador." in many_restarts[0]["detail"] and "extrato da corretora" in many_restarts[1]["detail"]
    assert dr.alerts({"restarts": 1})[0]["title"] == "Robô reiniciado 1 vez" and dr.RESTARTS_CRITICAL == 5
    # sem extrato, o dia negativo vem das rodadas fechadas; sem fatos, nenhum selo
    assert [a["key"] for a in dr.alerts({"closed_trades": {"count": 2, "pnl_net": -0.4}})] == ["negative_day"]
    assert dr.alerts({}) == [] and dr.alerts({"restarts": 0, "closed_trades": {"count": 0, "pnl_net": 0.0}}) == []
    assert "NÃO entram no texto" in dr.SYSTEM_PROMPT   # o modelo não repete o que já é selo
    assert f"extrato da corretora, o dia fechou em {dr._br(facts['account_day']['net'])} USDT" in txt
    # muitas posições fundas: uma frase só (uma por posição enchia o card, que agora fica no topo da página)
    many = {**facts, "open_legs": [{"symbol": f"C{i}USDT", "side": "LONG", "level": 3 + i} for i in range(5)]}
    att = dr.fallback_text(many).split("ATENÇÃO\n")[1].split("\nHOJE")[0]
    assert att.count("o robô já fez") == 1 and "Em 5 posições" in att and "C4USDT (aposta na alta, 7 entradas)" in att
    assert dr._br(1234.5) == "1.234,50" and dr._br(-2.1) == "-2,10" and dr._br(None) == "0,00"
    # vocabulário leigo: "rodada", nunca "ciclo"/"nível"/"perna"/"PnL"
    assert "rodada" in txt and not any(w in txt.lower() for w in ("ciclo", "nível", "perna", "pnl"))


START, EXIT, STOP = "Iniciando bot (backoff=5s)", "Bot saiu code={} após {}s. Reinício em 60s.", "INFO - 👋 Bot finalizado!"
DENIED = "ERROR - Erro ao ativar Hedge Mode: Bitget /api/v2/mix/account/set-position-mode code=40014: Incorrect permissions, need future pos write permissions"
HEDGE_OK = "INFO - ✅ Hedge Mode ativo"
BOOT = "INFO - 🤖 INICIANDO BOT DE TRADING"
STANDBY = "Iniciando bot (backoff=5s) standby"   # mesma linha do START no restart.log, mas sem BOOT: em standby o log do bot é só console
TAKEOVER = "INFO - 🔁 Standby assumiu a conta: recarregando o estado salvo pelo processo anterior"
DUPLICATE = "ERROR - ❌ Outra instância do bot já está em execução!"
DAY = "2026-12-22"


def _denied(n, first="09:43:19"):
    """n inícios recusados pela Bitget, 1 por minuto: sobe, loga a 40014 e sai com code=0 em 1 s."""
    t = datetime.fromisoformat(f"{DAY} {first}")
    return [ev for i in range(n) for at in [t + timedelta(minutes=i)]
            for ev in ((f"{at}", START), (f"{at + timedelta(seconds=1)}", DENIED), (f"{at + timedelta(seconds=1)}", EXIT.format(0, 1)))]


def _deploy(hhmmss):
    """Deploy: o bot loga a parada limpa, o wrapper morre junto (sem "Bot saiu") e o novo sobe no mesmo segundo."""
    return [(f"{DAY} {hhmmss}", STOP), (f"{DAY} {hhmmss}", START), (f"{DAY} {hhmmss}", HEDGE_OK)]


def _crash(hhmm):
    return [(f"{DAY} {hhmm}:00", EXIT.format(1, 900)), (f"{DAY} {hhmm}:05", START), (f"{DAY} {hhmm}:07", HEDGE_OK)]


def _handoff(hhmm):
    """Troca de motor (etapa C), com os tempos reais da VM dev: o novo sobe 8 s ANTES de o antigo finalizar e só loga ao assumir."""
    return [(f"{DAY} {hhmm}:24", STANDBY), (f"{DAY} {hhmm}:32", STOP), (f"{DAY} {hhmm}:32", TAKEOVER), (f"{DAY} {hhmm}:33", HEDGE_OK)]


# standby morre no aquecimento; o wrapper dele relança sem standby, que aborta porque o antigo segura o lock; no prazo o deploy para o antigo e sobe outro
DEAD_STANDBY = [(f"{DAY} 14:00:00", STANDBY), (f"{DAY} 14:00:04", EXIT.format(1, 4)),
                *[ev for s in ("14", "38") for ev in ((f"{DAY} 14:00:{s}", START), (f"{DAY} 14:00:{s}", DUPLICATE), (f"{DAY} 14:00:{s}", EXIT.format(0, 1)))]]


RUNNING = [("2026-12-20 08:00:00", START), ("2026-12-20 08:00:02", HEDGE_OK)]   # robô já rodava antes do dia
OK_START = [(f"{DAY} 10:26:00", START), (f"{DAY} 10:26:02", HEDGE_OK)]
DEPLOYS = _deploy("12:35:37") + _deploy("12:48:03") + _deploy("13:27:02") + _deploy("15:26:45")
OTHER_FAILURE = [ev for m in range(3) for ev in ((f"{DAY} 11:0{m}:00", START), (f"{DAY} 11:0{m}:01", "ERROR - Erro ao ativar Hedge Mode: timeout"),
                                                 (f"{DAY} 11:0{m}:01", "ERROR - ❌ Falha no setup da exchange!"), (f"{DAY} 11:0{m}:01", EXIT.format(0, 1)))]


@pytest.mark.parametrize("events, restarts, permission, seals", [
    (_denied(43) + OK_START + DEPLOYS, 0, "resolved", [("key_permission", "warn")]),            # 22/12: 48 inícios, nenhuma queda
    (RUNNING + DEPLOYS, 0, None, []),
    (RUNNING + _crash("09:00"), 1, None, [("restarts", "warn")]),
    (RUNNING + [ev for h in range(5) for ev in _crash(f"0{h}:30")], 5, None, [("restarts", "bad")]),
    (_denied(43) + OK_START + DEPLOYS + _crash("16:00") + _crash("17:00"), 2, "resolved", [("key_permission", "warn"), ("restarts", "warn")]),
    (RUNNING + _deploy("08:00:00") + _denied(2), 1, "open", [("key_permission", "bad"), ("restarts", "warn")]),
    (_denied(1), 0, "open", [("key_permission", "bad")]),                                         # hoje o worker para na 1ª recusa
    (RUNNING + OTHER_FAILURE, 3, None, [("restarts", "warn")]),                                    # outro motivo nunca vira "permissão"
    (RUNNING + _handoff("09:44"), 0, None, []),
    (RUNNING + [ev for h in range(5) for ev in _handoff(f"1{h}:44")], 0, None, []),                # 5 trocas no dia: nenhum selo
    (RUNNING + _handoff("09:44") + _crash("10:00"), 1, None, [("restarts", "warn")]),              # queda real do novo
    (RUNNING + _handoff("09:44") + _crash("10:00") + _handoff("11:44"), 1, None, [("restarts", "warn")]),
    (RUNNING + [(f"{DAY} 09:44:24", STANDBY), (f"{DAY} 09:44:28", EXIT.format(1, 900)), (f"{DAY} 09:44:28", TAKEOVER),
                (f"{DAY} 09:44:33", START), (f"{DAY} 09:44:33", DUPLICATE)], 1, None, [("restarts", "warn")]),   # antigo cai com o novo esperando
    (RUNNING + [(f"{DAY} 09:44:24", STANDBY), (f"{DAY} 09:45:32", TAKEOVER)], 1, None, [("restarts", "warn")]),   # antigo levou SIGKILL
    (RUNNING + [(f"{DAY} 09:44:24", STANDBY)] + _deploy("09:47:30"), 0, None, []),                 # não ficou pronto: caminho antigo
    (RUNNING + [(f"{DAY} 09:44:24", STANDBY)] + _handoff("10:44"), 0, None, []),                   # deploy abortado, o seguinte troca
    (RUNNING + DEAD_STANDBY, 1, None, [("restarts", "warn")]),                                     # antigo ainda não finalizou: na dúvida, queda
    (RUNNING + DEAD_STANDBY + _deploy("14:03:10"), 0, None, []),
    (RUNNING + _crash("09:00") + [(f"{DAY} 09:44:24", STANDBY)] + _deploy("09:47:30"), 1, None, [("restarts", "warn")]),
    (_denied(43) + OK_START + DEPLOYS + _handoff("16:44") + _crash("17:00") + _handoff("18:44"), 1, "resolved",
     [("key_permission", "warn"), ("restarts", "warn")]),
    (RUNNING + _handoff("09:44")[:3] + [(f"{DAY} 09:44:33", DENIED), (f"{DAY} 09:45:00", START)], 0, "open", [("key_permission", "bad")]),
    (RUNNING + [(f"{DAY} 09:00:00", START)], 1, None, [("restarts", "warn")]),                    # sem "Bot saiu" nem parada limpa: na dúvida, queda
])
def test_restarts_only_count_crashes_and_name_the_missing_permission(tmp_path, events, restarts, permission, seals):
    (tmp_path / "restart.log").write_text("".join(f"[{ts}] {msg.removesuffix(' standby')}\n" for ts, msg in events if msg in (START, STANDBY) or msg.startswith("Bot saiu")), encoding="utf-8")
    log = [f"{ts},500 - {BOOT if msg == START else msg}\n" for ts, msg in events if " - " in msg or msg == START]
    (tmp_path / "trading_bot.prod.mainnet.log.1").write_text("".join(log[:5]), encoding="utf-8")   # parte já rotacionada
    (tmp_path / "trading_bot.prod.mainnet.log").write_text("".join(log[5:]), encoding="utf-8")
    facts = dr._restart_facts(str(tmp_path), DAY)
    assert (facts["restarts"], facts.get("key_permission")) == (restarts, permission)
    found = dr.alerts(facts)
    assert [(a["key"], a["level"]) for a in found] == seals
    shown = " ".join(a["title"] + a["detail"] for a in found) + dr.fallback_text(facts)
    assert not any(w in shown for w in ("40014", "Hedge", "/api/", "deploy"))   # nada técnico para o cliente
    if permission == "resolved" and not restarts:
        assert "já resolvido" in shown and "operador" not in shown
    if permission == "open":
        assert dr.KEY_PERMISSION_MSG in shown and "o robô segue sozinho" not in shown


def test_unreadable_bot_log_never_hides_a_crash(tmp_path):
    starts = [f"{DAY} 08:00:00", f"{DAY} 09:00:00", f"{DAY} 10:00:00"]
    (tmp_path / "restart.log").write_text("".join(f"[{ts}] {START}\n" for ts in starts), encoding="utf-8")
    (tmp_path / "trading_bot.prod.mainnet.log").write_text(f"{DAY} 09:59:59,500 - {STOP}\n", encoding="utf-8")
    (tmp_path / "trading_bot.prod.mainnet.log.1").mkdir()   # OSError ao abrir
    assert dr._restart_facts(str(tmp_path), DAY) == {"restarts": 1}


def test_restart_log_marks_are_the_ones_the_bot_writes():
    from trading_bot.core import bot
    source = open(bot.__file__, encoding="utf-8").read()
    assert all(f'"{msg.split(" - ")[1]}"' in source for msg in (BOOT, DUPLICATE, STOP))   # o texto de TAKEOVER vive com o standby


def test_restarts_without_bot_log_count_as_crash_and_other_days_are_ignored(tmp_path):
    (tmp_path / "restart.log").write_text(f"[2026-12-21 08:00:00] {START}\n[{DAY} 09:00:00] {START}\n", encoding="utf-8")
    assert dr._restart_facts(str(tmp_path), DAY) == {"restarts": 1}
    assert dr._restart_facts(str(tmp_path), "2026-12-23") == {"restarts": 0}


def test_collect_without_restart_log_has_no_restart_facts_nor_seal(monkeypatch, tmp_path, on):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, FakeProvider([]))
    (d / "restart.log").unlink()
    with app.app_context():
        bot = app.config["ACCOUNT_HANDLE"](app.config["PLATFORM"].account(aid))
    facts = dr.collect(bot, app.config["PLATFORM"], aid, dr.yesterday())
    assert not {"restarts", "key_permission"} & set(facts)
    assert not {"restarts", "key_permission"} & {a["key"] for a in dr.alerts(facts)}


def test_get_generates_once_then_serves_stored_and_force_is_admin_only(monkeypatch, tmp_path, on):
    provider = FakeProvider([_text(), _text("ONTEM\nde novo\nATENÇÃO\nnada\nHOJE\nnada")])
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, provider)
    r = client.get(f"/api/report/daily?account={aid}")
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["content"] == REPLY and body["fallback"] is False and body["model"] == dr.MODEL and body["day"] == dr.yesterday()
    assert [(a["key"], a["level"]) for a in body["alerts"]] == [("restarts", "warn")]   # 2 reinícios ontem no restart.log
    call = provider.calls[0]
    assert call["system"] == dr.SYSTEM_PROMPT and "tools" not in call and f'"account_id": {aid}' in call["messages"][0]["content"]
    # prompt leigo: glossário compartilhado com o assistente + proibição de sugerir parâmetro + títulos exatos
    assert "Sem jargão" in call["system"] and "qualquer parâmetro do robô" in call["system"] and "Nada a fazer hoje" in call["system"]
    row = app.config["PLATFORM"].report(aid, dr.yesterday())
    assert (row["model"], row["input_tokens"], row["output_tokens"]) == (dr.MODEL, 900, 80) and '"closed_trades"' in row["facts_json"]
    # 2ª leitura vem do banco, sem chamar o modelo; force como usuária comum → 403, sem chamada
    again = client.get(f"/api/report/daily?account={aid}").get_json()
    assert again["content"] == REPLY and [a["key"] for a in again["alerts"]] == ["restarts"]   # selos saem dos fatos gravados
    assert client.get(f"/api/report/daily?account={aid}&force=1").status_code == 403
    assert len(provider.calls) == 1
    assert client.get(f"/api/report/daily?account={aid}&day=ontem").status_code == 400
    # admin regenera a própria conta (1): substitui a linha
    admin = app.test_client()
    _login(admin)
    app.config["PLATFORM"].save_report(1, dr.yesterday(), "x", "velho", "{}")
    old = admin.get("/api/report/daily").get_json()
    assert old["content"] == "velho" and old["alerts"] == []   # relatório antigo, sem fatos: sem selo
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/assistant.js", encoding="utf-8").read()
    css = open("trading_bot/web/static/css/style.css", encoding="utf-8").read()
    card = html.split('id="report-card"')[1].split("</section>")[0]
    assert card.index('id="report-alerts"') < card.index('id="report-blocks"') and 'id="report-alerts" role="status" aria-label="Alertas do dia" hidden' in card
    assert "al.hidden = !list.length;" in js and "el.querySelector('.ra-t').textContent = a.title" in js   # textContent: nada de HTML vindo do servidor
    assert ".report-alert.bad { border-color:var(--bad); background:var(--bad-soft); }" in css
    assert admin.get("/api/report/daily?force=1").get_json()["content"].startswith("ONTEM\nde novo")
    assert app.config["PLATFORM"].report(1, dr.yesterday())["content"].startswith("ONTEM\nde novo") and len(provider.calls) == 2


def test_provider_failure_returns_code_fallback_and_stores_nothing(monkeypatch, tmp_path, on):
    class Boom:
        def create(self, **kw):
            raise RuntimeError("api down sk-ant-secret")
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, Boom())
    body = client.get(f"/api/report/daily?account={aid}").get_json()
    assert body["fallback"] is True and body["model"] == "" and all(b in body["content"] for b in dr.BLOCKS) and "1,30 USDT" in body["content"]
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
