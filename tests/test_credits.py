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
    assert "fmt.money(c.balance) + (inBrl()" in js   # chip: moeda principal, com o equivalente quando em R$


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
                   "low": False, "notice": None, "ledger": [], "pending_charges": [],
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


def test_charge_demo_flag_consumes_only_cycles_closed_after_enabling(monkeypatch, tmp_path):
    """TRADING_BOT_CREDITS_CHARGE_DEMO: demo passa a usar o credit_pct cadastrado, mas a 1ª passada só grava o marco
    `credits_since` no control.json (nada retroativo); ciclo fechado depois do marco e fora da carência é cobrado."""
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    store.set_account_environment(aid, "demo")
    monkeypatch.setattr(credits.config, "CREDITS_CHARGE_DEMO", True, raising=False)
    now = datetime.now(timezone.utc)
    out = credits.settle_credits(store, aid, str(d), now=now - timedelta(hours=4))   # "ligou" há 4 h: os ciclos de 5 h e 3 h atrás...
    assert out["ledger"] == [] and out["credit_pct"] == 20.0 and out["demo"] is True and out["level"] == "bad"
    assert cf._raw_control(str(d))["credits_since"] == (now - timedelta(hours=4)).isoformat()
    assert cf.read_control(str(d))["new_cycles"] is False   # saldo 0 com pct 20 trava como conta prod
    out = credits.settle_credits(store, aid, str(d), now=now)   # ...só o de 3 h (depois do marco, fora da carência) é cobrado
    consumed = [(e["ref"].split("@")[0], e["amount"]) for e in out["ledger"] if e["kind"] == "consume"]
    assert consumed == [("2", pytest.approx(0.25))]
    assert client.get(f"/api/live?account={aid}").get_json()["credits"]["demo"] is True   # badge DEMO fica
    monkeypatch.setattr(credits.config, "CREDITS_CHARGE_DEMO", False, raising=False)
    out = credits.settle_credits(store, aid, str(d))   # flag off: isenta de novo (sem consumo novo, trava reabre)
    assert out["credit_pct"] == 0.0 and out["level"] == "exempt" and cf.read_control(str(d))["new_cycles"] is True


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
    assert [(c["amount_brl"], c["status"], c["expires_at"]) for c in pend] == [(50.0, "pending", "2099-01-01T00:00:00+00:00")]
    # vencida e ainda não marcada pelo daemon: some do painel; paga esperando cotação fica (o crédito está a caminho)
    store.create_pix_charge(aid, "pay_3", 60.0, "ref3", "payload", "", "2000-01-01T00:00:00+00:00")
    paid = store.create_pix_charge(aid, "pay_4", 80.0, "ref4", "payload", "", "2000-01-01T00:00:00+00:00")
    store.update_pix_charge(paid, status="paid_pending_fx", net_brl=78.01)
    pend = credits.summary(store, aid)["pending_charges"]
    assert [(c["amount_brl"], c["status"]) for c in pend] == [(50.0, "pending"), (80.0, "paid_pending_fx")]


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
    """Conta demo: UMA faixa em largura total no topo (não mais um selo dentro do card de saldo nem um chip ao lado do
    título); a parte "créditos não são consumidos" só aparece quando a conta demo é isenta."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert "c.demo" in js and "$('demo-strip').hidden = false" in js and "$('demo-strip-x')" in js and "'kpi-demo'" not in js
    assert 'id="demo-strip" hidden' in html and "<b>Conta DEMO</b>, valores fictícios" in html and "data-acct-env=" in html
    assert 'id="demo-strip-x" hidden> · Créditos não são consumidos' in html and 'id="kpi-demo"' not in html
    # Mesa: faixa em largura total logo abaixo da barra do topo, antes da manchete e dos KPIs
    assert html.index('</header>') < html.index('id="demo-strip"') < html.index('class="headline"')


def test_buy_credits_modal_markup():
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "Comprar créditos" in js and "id=\"pix-copy\">Copiar" in js and "/api/pix/credits?amount_brl=" in js
    assert "addEventListener('click', buyCredits)" in js   # o chip de créditos abre o modal


def test_buy_credits_modal_warns_purpose_and_no_refund():
    """Antes de pagar, o modal diz para que serve o crédito, que ele não é saldo da Bitget e que não há reembolso
    (TERMOS §4 e §8). Os dois fluxos (Asaas e PIX estático) usam o mesmo aviso e o visual .buy-modal, com pele
    própria na Órbita e na Mesa."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "<b>Para que serve:</b> pagar o serviço" in js and "${pct}% do lucro líquido sai daqui" in js
    assert "<b>Não é saldo para operar:</b> o crédito não vai para a Bitget" in js
    assert "<b>Sem reembolso:</b> créditos comprados não são devolvidos, nem se você encerrar o serviço." in js
    assert js.count("+ buyWarn()") == 2 and js.count("cls: 'buy-modal'") == 2
    # Asaas: "Gerar cobrança PIX" é o botão principal do rodapé e o modal segue aberto com o QR (stay)
    assert "submit: 'Gerar cobrança PIX', stay: true, onSubmit: gen" in js and "if (!fmStay) closeForm(out ?? true);" in js
    assert "não são devolvidos" in open("docs/TERMOS.md", encoding="utf-8").read()
    for layout in ("orbita", "mesa"):
        css = open(f"trading_bot/web/static/css/{layout}.css", encoding="utf-8").read()
        assert ".buy-warn {" in css and ".buy-modal .buy-in input {" in css and ".form-fields .buy-ack" in css


def test_pix_on_the_way_notices_until_the_credit_lands():
    """Cobrança Asaas em aberto (pending na validade ou paid_pending_fx): aviso no topo da página, no topo do card
    Créditos e no modal de compra; o selo do topo e o Resumo de agora trocam "Comprar créditos" por "PIX a caminho".
    Quando a cobrança sai da lista com recarga `asaas:` no extrato, o aviso vira "Crédito lançado" por 12 s."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert 'id="pix-banner" hidden role="status" aria-live="polite"' in html and html.index('id="pause-banner"') < html.index('id="pix-banner"')
    tile = html[html.index('id="tile-credits"'):]
    assert tile.index('id="st-credits-pend" hidden') < tile.index('class="kpi-ic"')   # faixa no topo do card
    assert "renderCreditsTile(c); renderPixPending(c);" in js and "const n = observer ? null : (pixNote(c) || pixDone);" in js
    assert "Se você já pagou, o crédito entra em alguns minutos, assim que o banco confirmar." in js
    assert "head: `Pagamento de ${brl} recebido.`, body: 'O crédito entra na sua conta em alguns minutos.'" in js
    assert "head: 'Crédito lançado!'" in js and "String(e.ref || '').startsWith('asaas:')" in js and "until: Date.now() + 12000" in js
    assert "Se você já pagou, não pague de novo" in js and js.count("const body = buyPending() + buyPick(") == 2
    assert "`créditos ${bal} · PIX a caminho`" in js and "mas o seu PIX já está a caminho: o crédito entra em alguns minutos" in js
    assert "'PIX recebido: crédito em minutos'" in js
    for layout in ("orbita", "mesa"):
        css = open(f"trading_bot/web/static/css/{layout}.css", encoding="utf-8").read()
        assert ".banner.pix-banner {" in css and ".tile-credits .cr-pend {" in css and ".buy-pend {" in css


def test_buy_credits_pix_only_after_confirming_the_three_points():
    """Gerar o PIX (Asaas ou estático) abre a confirmação por cima do modal de compra: valor + os 3 pontos em 1ª pessoa,
    cada um com caixa a marcar; "Confirmar e gerar PIX" nasce desligado e só libera com as 3 marcadas. Voltar não gera
    nada, e o Esc da confirmação não fecha o modal de compra de baixo."""
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    assert 'id="buy-confirm" role="alertdialog"' in html and 'id="buy-confirm-ok" disabled>Confirmar e gerar PIX' in html
    assert html.index('id="form-modal"') < html.index('id="buy-confirm"')
    assert js.count("if (!(await buyConfirm(v))) return;") == 2   # os dois fluxos, antes de qualquer cobrança/QR
    gen_asaas = js[js.index("async function buyCreditsAsaas"):js.index("async function buyCreditsStatic")]
    assert gen_asaas.index("await buyConfirm(v)") < gen_asaas.index("apiPost('/api/pix/charges'")
    gen_static = js[js.index("async function buyCreditsStatic"):]
    assert gen_static.index("await buyConfirm(v)") < gen_static.index("/api/pix/credits?amount_brl=")
    for point in ("O crédito paga o serviço.", "O crédito não é saldo para operar.", "Não há reembolso.",
                  "Ele não vai para a Bitget e não soma ao meu saldo de lá.", "Créditos comprados não são devolvidos, nem se eu encerrar o serviço."):
        assert point in js
    assert "bcOk.disabled = [...bcAcks.querySelectorAll('input')].some(i => !i.checked);" in js
    assert "e.stopPropagation(); closeBuyConfirm(false);" in js and "(!bc || bc.hidden)) closeForm(null);" in js
    assert ".modal.buy-confirm { z-index:101; }" in open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()


# ---------- aviso fixo de créditos baixos (saldo ≤ US$ 2) ----------
@pytest.mark.parametrize("balance, notice, level", [(2.01, None, "ok"), (2.0, "low", "warn"), (0.01, "low", "bad"), (0.0, "blocked", "bad"), (-0.3, "blocked", "bad")])
def test_notice_at_two_dollars(monkeypatch, tmp_path, balance, notice, level):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    store.add_credit(aid, "topup", 5.0, "manual", "")
    store.add_credit(aid, "consume", round(5.0 - balance, 4), "x@1", "")
    out = credits.summary(store, aid)
    assert (out["balance"], out["notice"], out["level"]) == (pytest.approx(balance), notice, level)   # semáforo nunca verde com o aviso na tela
    store.set_credit_pct(aid, 0)
    assert credits.summary(store, aid)["notice"] is None   # conta que não paga créditos
    store.set_credit_pct(aid, 20)
    store.add_credit(aid, "topup", 10.0, "manual", "")
    assert credits.summary(store, aid)["notice"] is None   # recarga: some


def test_notice_matches_the_real_gate(monkeypatch, tmp_path):
    """Saldo zerado pelo assistente de IA não trava o robô: o aviso não pode dizer que ele parou."""
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    store.add_credit(aid, "topup", 1.0, "manual", "")
    store.add_credit(aid, "consume", 1.5, "ia:1:1", "")
    out = credits.settle_credits(store, aid, str(d))   # rodadas consomem 0,85 de 1,00
    assert out["notice"] == "empty" and cf.read_control(str(d))["new_cycles"] is not False
    store.add_credit(aid, "consume", 0.2, "y@1", "")
    out = credits.settle_credits(store, aid, str(d))
    assert out["notice"] == "blocked" and cf.read_control(str(d))["new_cycles"] is False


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
    assert status.index('id="tile-next-bar"') < status.index('id="tile-credits"')   # último tile da linha de KPIs
    assert 'id="tile-stop"' not in status   # o stop de portfólio foi para o painel de risco
    for marker in ('<span class="tl">Créditos</span>', 'id="st-credits"', 'id="st-credits-r"', 'id="st-credits-f"', 'id="st-credits-bar"'):
        assert marker in status, marker
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    for marker in ("function renderCreditsTile(c)", "renderCreditsTile(c);", "`≈ ${c.cycles_left} rodadas`", "consumo médio ${fmt.money(c.avg_cycle_cost)}/rodada",
                   "'sem rodadas cobradas ainda'", "'Sem crédito: o robô não abre rodada nova'", "t.hidden = !c || c.level === 'exempt'; if (t.hidden) return;",
                   "c.level === 'bad' ? 'neg' : c.level === 'warn' ? 'warn' : ''", "if (c && c.level !== 'exempt') buyCredits();"):
        assert marker in js, marker
    assert "'conta isenta de créditos'" not in js   # isento = card oculto, sem texto
    css = open("trading_bot/web/static/css/shell.css", encoding="utf-8").read()
    assert ".kpi-bar.warn i { background:var(--warn); }" in css and ".tile .kpi-bar {" in css
    # card clicável: selo "Comprar créditos →" só para o dono, papel de botão e teclado; a linha de tiles não tem a sombra
    # do .status (o realce inset vazava como uma linha reta por cima dos cantos arredondados)
    assert 'id="st-credits-cta" hidden>Comprar créditos' in status
    assert "t.classList.toggle('is-link', !observer)" in js and "$('st-credits-cta').hidden = observer;" in js
    assert "el.setAttribute('role', 'button'); el.tabIndex = 0;" in js and "e.key === 'Enter' || e.key === ' '" in js
    assert ".tile-credits.is-link:hover { border-color:var(--accent);" in css and ".tile-credits.is-link:focus-visible {" in css
    assert "gap:14px; margin:0; overflow:visible; box-shadow:none; }" in css


# ---------- página Créditos (admin): /api/admin/credits, alerta push, markup ----------
def _ledger_at(store, aid, days_ago, kind, amount, ref):
    """Lançamento com ts no passado (add_credit só sabe 'agora')."""
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    with store._lock, store._conn:
        store._conn.execute("INSERT INTO credit_ledger (account_id, ts, kind, amount, ref, note) VALUES (?, ?, ?, ?, ?, '')",
                            (aid, ts, kind, amount, ref))


def test_admin_credits_overview_totals_rows_and_403(monkeypatch, tmp_path):
    """GET /api/admin/credits (só admin): conta 1 (isenta) fora; demo marcada sem cobrança; hoje/7d/30d somados por dia do
    ledger; `ia:` conta no consumo mas não nas rodadas; dias restantes = saldo ÷ média diária de 7 dias."""
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    store = app.config["PLATFORM"]
    monkeypatch.setattr(credits, "admin_cache", {"at": float("-inf"), "data": None})
    _ledger_at(store, aid, 40, "topup", 50.0, "pix")          # recarga fora da janela de 30 dias (mas é a "última recarga")
    _ledger_at(store, aid, 35, "consume", 1.0, "1@x")          # fora de 30d
    _ledger_at(store, aid, 10, "consume", 2.0, "2@x")          # só 30d
    _ledger_at(store, aid, 3, "consume", 3.0, "3@x")           # 7d + 30d
    _ledger_at(store, aid, 0, "consume", 0.5, "4@x")           # hoje
    _ledger_at(store, aid, 0, "consume", 0.25, "ia:chat-1")    # IA: consome, não é rodada
    store.set_account_environment(plain, "demo")
    assert client.get("/api/admin/credits").status_code == 403   # maria não é admin
    admin = app.test_client()
    _login(admin)
    body = admin.get("/api/admin/credits").get_json()
    rows = {r["id"]: r for r in body["accounts"]}
    assert set(rows) == {aid, plain} and body["updated_at"]   # conta 1 (credit_pct 0) fica fora
    w = rows[aid]
    assert w["balance"] == pytest.approx(50 - 6.75) and w["level"] == "ok" and w["demo"] is False
    assert (w["consumed_today"], w["consumed_7d"], w["consumed_30d"]) == (pytest.approx(0.75), pytest.approx(3.75), pytest.approx(5.75))
    assert w["rounds_30d"] == 3 and w["topups_30d"] == 0.0 and w["last_topup"]["amount"] == 50.0 and w["last_topup"]["ts"] < w["last_consume_ts"]
    assert w["avg_cycle_cost"] == pytest.approx(6.5 / 4) and w["cycles_left"] == int(43.25 // 1.625)
    assert w["days_left"] == pytest.approx(round(43.25 / (3.75 / 7), 1)) and w["pending_charges"] == []
    demo = rows[plain]
    assert demo["demo"] is True and demo["level"] == "exempt" and demo["balance"] == 0.0 and demo["days_left"] is None and demo["last_topup"] is None
    t = body["totals"]
    assert t["accounts"] == 2 and t["balance"] == pytest.approx(43.25) and t["consumed_7d"] == pytest.approx(3.75)
    assert (t["warn"], t["bad"], t["exhausted"]) == (0, 0, 0)
    # cache de 10 s: nova cobrança não aparece até a recarga (que zera o cache) ou o prazo
    _ledger_at(store, aid, 0, "consume", 40.0, "5@x")
    assert admin.get("/api/admin/credits").get_json()["accounts"][0]["balance"] == pytest.approx(43.25)
    credits.admin_cache["at"] = float("-inf")
    body = admin.get("/api/admin/credits").get_json()
    assert body["accounts"][0]["level"] == "bad" and body["totals"]["bad"] == 1 and body["totals"]["exhausted"] == 0   # 3,25 = 6,5% da recarga


def test_admin_push_when_account_enters_bad_only_once(monkeypatch, tmp_path):
    """settle_credits avisa os admins por Web Push quando a conta ENTRA em bad; não repete; 1ª observação só registra."""
    from trading_bot.web import webpush
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    monkeypatch.setattr(credits, "_last_level", {})
    calls = []
    monkeypatch.setattr(webpush, "notify_admins", lambda platform, body, tag, url="/", send=None: calls.append((body(None), tag, url, body(5.0))) or 1)
    store.add_credit(aid, "topup", 10.0, "manual", "")
    credits.settle_credits(store, aid, str(d))            # 10 − 0,85 = 9,15 → ok (registra)
    assert calls == []
    store.add_credit(aid, "consume", 8.5, "x@1", "")      # 0,65 = 6,5% → bad
    credits.settle_credits(store, aid, str(d))
    assert calls[0][0].endswith("(saldo $0.65)") and calls[0][3].endswith("(saldo R$\u00a03,25)")   # admin em dólar / em real
    assert len(calls) == 1 and "6.5% da recarga" in calls[0][0] and calls[0][1] == f"credits-bad-{aid}" and calls[0][2] == "/#credits"
    credits.settle_credits(store, aid, str(d))            # continua bad: sem repetir
    assert len(calls) == 1
    store.add_credit(aid, "topup", 10.0, "manual", "")    # ok de novo…
    credits.settle_credits(store, aid, str(d))
    store.add_credit(aid, "consume", 11.0, "x@2", "")     # …e zera: avisa outra vez, agora "sem crédito"
    credits.settle_credits(store, aid, str(d))
    assert len(calls) == 2 and "sem crédito" in calls[1][0]
    # notify_admins real: só admins assinados recebem
    monkeypatch.undo()
    monkeypatch.setattr(webpush, "enabled", lambda: True)
    store.push_subscribe(1, "https://push.example/admin", "P", "A")
    store.push_subscribe(store.account(aid)["user_id"], "https://push.example/maria", "P", "A")
    sent = []
    assert webpush.notify_admins(store, "oi", "t", "/#credits", send=lambda sub, data, **kw: sent.append(sub["endpoint"])) == 1
    assert sent == ["https://push.example/admin"]


def test_admin_credits_page_markup_and_js():
    html = open("trading_bot/web/templates/dashboard.html", encoding="utf-8").read()
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert 'href="#credits" data-page="credits" title="Créditos"' in html and 'class="page" data-page="credits"' in html
    assert 'id="credits-table"' in html and 'id="credits-attn"' in html and 'id="credits-totals"' in html and 'data-sort="days_left"' in html
    assert "fetch('/api/admin/credits'" in js and "function renderCredits(" in js and "async function creditsTopup(" in js
    assert js.count("creditsTopup(") == 3 and "data-ledger=" in js and "Extrato de ${name}" in js and "DEMO · Sem consumo" in js
    assert "creditsVisible(name === 'credits')" in js and "lvl-${esc(c.level)}" in js
