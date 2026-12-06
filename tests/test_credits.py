"""Créditos pré-pagos (fase 3, PR 6): consumo derivado dos ciclos positivos do trades.db da conta (carência 1 h,
idempotente), recarga admin via API, trava new_cycles no control.json, conta 1 isenta, throttle do /api/live."""
from datetime import datetime, timedelta, timezone

import pytest

from trading_bot.core import control_file as cf
from trading_bot.core.trade_store import TradeStore
from trading_bot.web import credits, fx
from tests.test_dashboard import _dashboard_config, _login, _post, _worker_account  # noqa: F401  (autouse: platform.db no tmp)


def _cycle(ts, pnl, hours_ago, symbol="ADAUSDT"):
    now = datetime.now(timezone.utc)
    ts.record_open({"timestamp": (now - timedelta(hours=hours_ago + 2)).isoformat(), "symbol": symbol, "side": "LONG",
                    "entry_price": 0.5, "qty": 100.0, "strategy_name": "martingale_hedge", "strategy_type": "martingale_hedge"})
    ts.record_close(symbol=symbol, side="LONG", entry_price=0.5, exit_price=0.51, exit_at=(now - timedelta(hours=hours_ago)).isoformat(),
                    pnl_gross=pnl, pnl_net=pnl, fees=0.0, close_reason="Martingale TP", strategy_name="martingale_hedge")


def _setup(monkeypatch, tmp_path):
    """Conta da maria com worker: 2 ciclos positivos antigos (3.0 e 1.25), 1 negativo antigo, 1 positivo recente (<1 h)."""
    monkeypatch.setattr(credits, "_last_settle", {})
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    ts = TradeStore(str(d / "trades.prod.mainnet.db"))
    for pnl, hours_ago in ((3.0, 5), (1.25, 3), (-2.0, 2), (9.0, 0.5)):
        _cycle(ts, pnl, hours_ago)
    ts.close()
    return app, client, aid, plain, d


def test_settle_consumes_only_old_positive_cycles_and_is_idempotent(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    assert store.account(aid)["credit_pct"] == 20.0 and store.account(1)["credit_pct"] == 0.0
    out = credits.settle_credits(store, aid, str(d))
    consumed = sorted((e["ref"].split("@")[0], e["amount"]) for e in out["ledger"] if e["kind"] == "consume")
    assert consumed == [("1", pytest.approx(0.6)), ("2", pytest.approx(0.25))]   # 20% de 3.0 e de 1.25; negativo e recente ficam fora
    assert all("@20" in e["ref"] for e in out["ledger"])   # ref = id@opened_at: um trades.db resetado não reaproveita a chave
    assert out["balance"] == pytest.approx(-0.85) and out["exhausted"] is True
    again = credits.settle_credits(store, aid, str(d))
    assert len([e for e in again["ledger"] if e["kind"] == "consume"]) == 2 and again["balance"] == pytest.approx(-0.85)


def test_topup_api_admin_only_and_balance(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    assert _post(client, f"/api/accounts/{aid}/credits", {"amount": 10}).status_code == 403   # maria não é admin
    admin = app.test_client()
    _login(admin)
    r = _post(admin, f"/api/accounts/{aid}/credits", {"amount": 10, "note": "PIX", "credit_pct": 25})
    assert r.status_code == 200 and r.get_json()["credit_pct"] == 25.0
    assert r.get_json()["balance"] == pytest.approx(10 - 0.75 - 0.3125)   # recarga liquida na hora, já com 25%
    assert _post(admin, f"/api/accounts/{aid}/credits", {"amount": -1}).status_code == 400
    assert _post(admin, f"/api/accounts/{aid}/credits", {"amount": 0, "credit_pct": 101}).status_code == 400
    g = client.get(f"/api/accounts/{aid}/credits").get_json()   # dona vê o próprio saldo e extrato
    assert g["balance"] == pytest.approx(8.9375) and [e["kind"] for e in g["ledger"]] == ["consume", "consume", "topup"]
    assert g["ledger"][-1]["note"] == "PIX" and g["low"] is False and g["exhausted"] is False


RATE = {"usd_brl": 5.62, "source": "binance", "pair": "USDT/BRL", "fetched_at": "2026-11-28T12:00:00+00:00"}


def test_topup_in_brl_converts_at_current_rate(monkeypatch, tmp_path):
    """R$ 56,20 @ 5,62 → 10 USDT no ledger (kind topup, ref pix, R$ e cotação guardados); saldo liquida com 20%."""
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(fx, "usd_brl", lambda: RATE)
    admin = app.test_client()
    _login(admin)
    r = _post(admin, f"/api/accounts/{aid}/credits", {"amount_brl": 56.2, "note": "PIX 28/11"})
    assert r.status_code == 200
    assert r.get_json()["topup"] == {"amount_brl": 56.2, "rate": 5.62, "amount_usdt": 10.0}
    assert r.get_json()["balance"] == pytest.approx(10 - 0.6 - 0.25)   # 20% dos ciclos 3.0 e 1.25
    g = client.get(f"/api/accounts/{aid}/credits").get_json()
    assert g["rate_brl"] == 5.62
    row = g["ledger"][-1]
    assert (row["kind"], row["amount"], row["amount_brl"], row["rate"], row["ref"]) == ("topup", 10.0, 56.2, 5.62, "pix")
    assert row["note"] == "PIX R$ 56.20 @ 5.6200 (binance, 2026-11-28T12:00:00+00:00) → 10.0000 USDT · PIX 28/11"
    assert _post(admin, f"/api/accounts/{aid}/credits", {"amount_brl": -5}).status_code == 400


def test_topup_in_brl_without_rate_is_503_and_writes_nothing(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)   # conftest: fx offline, cache vazio → usd_brl None
    admin = app.test_client()
    _login(admin)
    r = _post(admin, f"/api/accounts/{aid}/credits", {"amount_brl": 56.2, "credit_pct": 0})
    assert r.status_code == 503 and r.get_json()["error"] == "cotação indisponível; tente de novo"
    g = client.get(f"/api/accounts/{aid}/credits").get_json()
    assert g["ledger"] == [] and g["balance"] == 0 and g["rate_brl"] is None
    assert app.config["PLATFORM"].account(aid)["credit_pct"] == 0.0   # o percentual antes da cotação já valeu (como amount 0)


def test_topup_in_usdt_keeps_working_without_brl_columns(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    admin = app.test_client()
    _login(admin)
    r = _post(admin, f"/api/accounts/{aid}/credits", {"amount": 10, "note": "manual"})
    assert r.status_code == 200 and r.get_json()["topup"] is None
    row = client.get(f"/api/accounts/{aid}/credits").get_json()["ledger"][-1]
    assert (row["kind"], row["amount"], row["amount_brl"], row["rate"], row["ref"], row["note"]) == ("topup", 10.0, None, None, "manual", "manual")


def test_credits_modal_takes_brl():
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "label: 'Valor em R$'" in js and "amount_brl:" in js and "avançado: valor em USDT" in js
    assert "fmt._brl(c.balance)" in js   # chip: equivalente em R$ com o toggle


def test_gate_writes_new_cycles_only_when_it_changes(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    writes = []
    real = cf.write_control
    monkeypatch.setattr(cf, "write_control", lambda rd, **f: writes.append(f) or real(rd, **f))
    credits.settle_credits(store, aid, str(d))
    assert writes == [{"new_cycles": False}] and cf.read_control(str(d))["new_cycles"] is False
    credits.settle_credits(store, aid, str(d))
    assert len(writes) == 1   # já estava False: não reescreve
    admin = app.test_client()
    _login(admin)
    assert _post(admin, f"/api/accounts/{aid}/credits", {"amount": 5}).get_json()["exhausted"] is False
    assert writes[-1] == {"new_cycles": True} and cf.read_control(str(d))["new_cycles"] is True and len(writes) == 2
    credits.settle_credits(store, aid, str(d))
    assert len(writes) == 2


def test_account_one_and_zero_pct_never_consume_nor_gate(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    out = credits.settle_credits(store, 1, str(d))   # mesmo com um runtime_dir cheio de ciclos
    assert out == {"balance": 0.0, "credit_pct": 0.0, "demo": store.account(1)["environment"] == "demo", "exhausted": False,
                   "low": False, "ledger": [], "pending_charges": [],
                   "avg_cycle_cost": None, "cycles_left": None, "last_topup_usd": None, "pct_of_topup": None, "level": "exempt"}
    store.set_credit_pct(aid, 0)
    assert credits.settle_credits(store, aid, str(d))["ledger"] == [] and cf.read_control(str(d))["new_cycles"] is True
    admin = app.test_client()
    _login(admin)
    own = admin.get("/api/live").get_json()["credits"]   # conta 1 (bot do processo): resumo sem consumo, card mostra "isenta"
    assert own["credit_pct"] == 0 and own["level"] == "exempt"


def test_demo_account_never_consumes_and_reopens_gate(monkeypatch, tmp_path):
    """Conta demo opera dinheiro fictício: ciclo positivo não debita, saldo 0 não fecha new_cycles (e reabre trava antiga)."""
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    cf.write_control(str(d), new_cycles=False)   # trava herdada de quando a conta era prod
    store.set_account_environment(aid, "demo")
    out = credits.settle_credits(store, aid, str(d))
    assert out["ledger"] == [] and out["balance"] == 0.0 and out["exhausted"] is False and out["demo"] is True and out["credit_pct"] == 0.0
    assert cf.read_control(str(d))["new_cycles"] is True
    assert client.get(f"/api/live?account={aid}").get_json()["credits"]["demo"] is True
    store.set_account_environment(aid, "prod")   # de volta a prod: debita e trava como antes
    out = credits.settle_credits(store, aid, str(d))
    assert len([e for e in out["ledger"] if e["kind"] == "consume"]) == 2 and out["demo"] is False
    assert cf.read_control(str(d))["new_cycles"] is False


def test_live_includes_credits_and_settles_once_per_minute(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    clock = [1000.0]
    monkeypatch.setattr(credits, "_clock", lambda: clock[0])
    calls = []
    real = credits.settle_credits
    monkeypatch.setattr(credits, "settle_credits", lambda *a, **k: calls.append(1) or real(*a, **k))
    c = client.get(f"/api/live?account={aid}").get_json()["credits"]
    assert c["exhausted"] is True and c["credit_pct"] == 20.0 and c["balance"] == pytest.approx(-0.85)
    clock[0] += 30
    assert client.get(f"/api/live?account={aid}").get_json()["credits"]["balance"] == pytest.approx(-0.85)
    assert len(calls) == 1
    clock[0] += 31
    client.get(f"/api/live?account={aid}")
    assert len(calls) == 2
    assert "credits" not in client.get(f"/api/live?account={plain}").get_json()   # conta sem worker: nada


def test_low_balance_flag_and_settle_all_skips_account_one(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    store.add_credit(aid, "topup", 5.5, "manual", "")
    (tmp_path / "rt" / "accounts" / "1").mkdir()
    (tmp_path / "rt" / "accounts" / "1" / "worker.enabled").write_text("")
    credits.settle_all(store)
    out = credits.summary(store, aid)
    assert out["balance"] == pytest.approx(4.65) and out["low"] is True and out["exhausted"] is False   # < max(5, 2×0.6)
    assert store.credit_ledger(1) == [] and cf.read_control(str(d))["new_cycles"] is True
    # cobrança PIX em aberto da conta aparece no summary (Atividade recente); a de outra conta não
    store.create_pix_charge(aid, "pay_1", 50.0, "ref1", "payload", "", "2099-01-01T00:00:00+00:00")
    store.create_pix_charge(plain, "pay_2", 70.0, "ref2", "payload", "", "2099-01-01T00:00:00+00:00")
    pend = credits.summary(store, aid)["pending_charges"]
    assert [(c["amount_brl"], c["status"]) for c in pend] == [(50.0, "pending")]


# ---- compra de créditos pelo cliente: BR Code PIX + QR (trading_bot/web/pix.py, GET /api/pix/credits) ----
SAMPLE_KEY = "9bb5fa79-b376-4fc8-875b-f922c532c38b"   # dado de teste: reproduz o copia-e-cola de referência do operador
SAMPLE = ("00020101021126700014br.gov.bcb.pix0136" + SAMPLE_KEY + "0208Creditos520400005303986540550.005802BR"
          "5920JOSIAS DE S VALIENGO6007DIADEMA62070503***6304F67D")


def test_br_code_reproduces_reference_sample():
    from trading_bot.web import pix
    assert pix.br_code(SAMPLE_KEY, "JOSIAS DE S VALIENGO", "DIADEMA", 50.0) == SAMPLE
    assert pix.br_code(SAMPLE_KEY, "Josias de S Valiengo", "diadema", 50).endswith("6304F67D")   # normaliza nome/cidade
    long = pix.br_code(SAMPLE_KEY, "Nome Com Acentuação Muito Grande Mesmo", "São José dos Campos", 123.4)
    assert "5925NOME COM ACENTUACAO MUITO" in long and "6015SAO JOSE DOS CA" in long and "5406123.40" in long


def test_pix_credits_route(monkeypatch, tmp_path):
    from trading_bot.core.config import config as cfg
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cfg, "PIX_KEY", "", raising=False)
    assert client.get("/api/pix/credits?amount_brl=50").status_code == 404   # sem chave no env: nada a mostrar
    monkeypatch.setattr(cfg, "PIX_KEY", SAMPLE_KEY, raising=False)
    monkeypatch.setattr(cfg, "PIX_NAME", "JOSIAS DE S VALIENGO", raising=False)
    monkeypatch.setattr(cfg, "PIX_CITY", "DIADEMA", raising=False)
    r = client.get("/api/pix/credits?amount_brl=49.99")
    assert r.status_code == 400 and r.get_json()["error"] == "recarga mínima R$ 50,00"
    assert client.get("/api/pix/credits?amount_brl=abc").status_code == 400
    r = client.get("/api/pix/credits?amount_brl=50")
    assert r.status_code == 200
    j = r.get_json()
    assert j["code"] == SAMPLE and j["amount_brl"] == 50.0 and j["key"] == SAMPLE_KEY and j["name"] == "JOSIAS DE S VALIENGO"
    assert j["qr_svg"].startswith("<svg") and "</svg>" in j["qr_svg"]
    assert app.test_client().get("/api/pix/credits?amount_brl=50").status_code == 401   # anônimo


def test_topup_below_minimum_is_400(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(fx, "usd_brl", lambda: RATE)
    admin = app.test_client()
    _login(admin)
    r = _post(admin, f"/api/accounts/{aid}/credits", {"amount_brl": 49.9})
    assert r.status_code == 400 and r.get_json()["error"] == "recarga mínima R$ 50,00"
    assert client.get(f"/api/accounts/{aid}/credits").get_json()["ledger"] == []


def test_demo_badges_in_js_and_html():
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert "c.demo" in js and "DEMO · sem consumo de créditos" in js and "'kpi-demo'" in js
    assert 'id="kpi-demo" hidden' in html and "DEMO · valores fictícios" in html and "data-acct-env=" in html


def test_buy_credits_modal_markup():
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "Comprar créditos" in js and "id=\"pix-copy\">Copiar" in js and "/api/pix/credits?amount_brl=" in js
    assert "addEventListener('click', buyCredits)" in js   # o chip de créditos abre o modal


# ---------- card "Créditos" da visão geral: gauge() puro + campos no summary ----------
def _led(*rows):
    """[(kind, amount[, ref])...] do mais antigo pro mais novo → ledger como credit_ledger() devolve (mais novo primeiro)."""
    return [{"kind": r[0], "amount": r[1], "ref": (r[2] if len(r) > 2 else "")} for r in reversed(rows)]


def test_gauge_without_history_and_exempt():
    assert credits.gauge([], 0.0, 20.0, None) == {"avg_cycle_cost": None, "cycles_left": None, "last_topup_usd": None, "pct_of_topup": None, "level": "bad"}
    assert credits.gauge(_led(("topup", 50.0)), 50.0, 20.0, 50.0) == {"avg_cycle_cost": None, "cycles_left": None, "last_topup_usd": 50.0, "pct_of_topup": 100.0, "level": "ok"}
    assert credits.gauge(_led(("topup", 50.0), ("consume", 1.0)), 49.0, 0.0, 50.0)["level"] == "exempt"   # admin (pct 0) e demo (_pct → 0)
    assert credits.gauge(_led(("topup", 50.0), ("consume", 1.0, "ia:abc")), 49.0, 20.0, 50.0)["avg_cycle_cost"] is None   # assistente não é rodada


def test_gauge_average_of_last_30_rounds_and_cycles_left():
    rows = [("topup", 100.0)] + [("consume", 1.0)] * 5 + [("consume", 0.48)] * 30   # os 5 de 1.0 ficam fora da janela de 30
    g = credits.gauge(_led(*rows)[:50], 80.6, 20.0, 100.0)   # como o summary: só 50 linhas, recarga vem do DB
    assert g["avg_cycle_cost"] == pytest.approx(0.48) and g["cycles_left"] == 167 and g["last_topup_usd"] == 100.0 and g["level"] == "ok"
    assert credits.gauge(_led(("topup", 10.0), ("consume", 0.5)), -1.0, 20.0, 10.0)["cycles_left"] == 0   # saldo negativo nunca dá rodada


@pytest.mark.parametrize("balance, level", [(7.6, "ok"), (7.5, "warn"), (5.01, "warn"), (5.0, "bad"), (0.0, "bad"), (-0.2, "bad")])
def test_gauge_levels_at_15_10_and_zero(balance, level):
    g = credits.gauge(_led(("topup", 20.0), ("topup", 50.0), ("consume", 0.5)), balance, 20.0, 50.0)   # referência = recarga mais recente (50)
    assert g["last_topup_usd"] == 50.0 and g["pct_of_topup"] == pytest.approx(balance / 50 * 100, abs=0.01) and g["level"] == level


def test_gauge_without_topup_uses_peak_balance_seen():
    g = credits.gauge(_led(("consume", 0.6), ("consume", 0.25)), -0.85, 20.0, None)   # só consumo: saldo nunca passou de 0
    assert g["last_topup_usd"] is None and g["pct_of_topup"] is None and g["level"] == "bad"


def test_summary_carries_gauge_fields(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    out = credits.settle_credits(app.config["PLATFORM"], aid, str(d))   # consumos 0.6 e 0.25, sem recarga
    assert (out["avg_cycle_cost"], out["cycles_left"], out["last_topup_usd"], out["pct_of_topup"], out["level"]) == (pytest.approx(0.425), 0, None, None, "bad")
    live = client.get(f"/api/live?account={aid}").get_json()["credits"]
    assert live["level"] == "bad" and live["avg_cycle_cost"] == pytest.approx(0.425)


def test_credits_kpi_card_in_overview_html_and_js():
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    status = html.split('id="status"')[1].split("</section>")[0]
    assert status.index('id="tile-stop"') < status.index('id="tile-credits"')   # último tile da linha de KPIs
    for marker in ('<span class="tl">Créditos</span>', 'id="st-credits"', 'id="st-credits-r"', 'id="st-credits-f"', 'id="st-credits-bar"'):
        assert marker in status, marker
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    for marker in ("function renderCreditsTile(c)", "renderCreditsTile(c);", "`≈ ${c.cycles_left} rodadas`", "consumo médio ${fmt.money(c.avg_cycle_cost)}/rodada",
                   "'sem rodadas cobradas ainda'", "'sem crédito: o robô não abre rodada nova'", "'DEMO · sem consumo de créditos'", "setTile('st-credits', 'sem consumo'",
                   "c.level === 'bad' ? 'neg' : c.level === 'warn' ? 'warn' : ''", "if (c && c.level !== 'exempt') buyCredits();"):
        assert marker in js, marker
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert ".kpi-bar.warn i { background:var(--warn); }" in css and ".tile .kpi-bar {" in css
