"""Cobrança do assistente (PR D): tabela de preços, 20 grátis/dia → 402 sem saldo → débito idempotente no ledger,
admin e conta com credit_pct 0 isentos, rate limit 10/min, IA nunca escreve control.json nem trava ciclos."""
import pytest

from trading_bot.ai import assistant as ai
from trading_bot.ai import pricing
from trading_bot.core import control_file as cf
from trading_bot.web import ai_billing, assistant_routes, credits
from trading_bot.core.config import config as global_config
from tests.test_assistant import _setup, _text
from tests.test_dashboard import _dashboard_config, _login, _post, _worker_account  # noqa: F401  (autouse: platform.db no tmp)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    """Flag ligada, sem pedido em voo e sem rate limit herdado de outro teste (dict do processo)."""
    monkeypatch.setattr(global_config, "ASSISTANT_ENABLED", True, raising=False)
    monkeypatch.setattr(assistant_routes, "_busy", set())
    monkeypatch.setattr(ai_billing, "_hits", {})


def _seed(store, aid, n=20):
    uid = store.user_by_name("maria")["id"]
    cid = store.create_conversation(uid, aid)
    for _ in range(n):
        store.add_message(cid, "user", "x")
    return uid, cid


def _consumes(store, aid):
    return [e for e in store.credit_ledger(aid) if e["kind"] == "consume"]


def test_cost_usd_known_models_and_unknown():
    assert pricing.cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000) == pytest.approx(12.0)
    assert pricing.cost_usd("claude-haiku-5-5", 1000, 1000, cache_read_tokens=1000) == pytest.approx(0.00061)
    assert pricing.cost_usd("claude-sonnet-5-5", 100, 20) == pytest.approx(0.0004)
    assert pricing.cost_usd("gpt-oops", 1000, 1000) is None and pricing.cost_usd("", 1, 1) is None


def test_free_then_402_then_charge_idempotent(monkeypatch, tmp_path):
    provider = ai.FakeProvider([_text("ok"), _text("ok", in_t=100_000, out_t=10_000)])   # 2ª resposta = a cobrada
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, provider)
    store = app.config["PLATFORM"]
    uid, cid = _seed(store, aid, 19)
    r = _post(client, f"/api/assistant?account={aid}", {"message": "20ª grátis"})        # ainda dentro da cota: não cobra
    assert r.status_code == 200 and r.get_json()["billing"] == {"free_remaining": 0, "charged_usdt": 0.0, "balance": None}
    assert _consumes(store, aid) == [] and store.credit_balance(aid) == 0.0
    r = _post(client, f"/api/assistant?account={aid}", {"message": "21ª sem saldo"})
    assert r.status_code == 402 and "recarregue créditos" in r.get_json()["error"] and len(provider.calls) == 1
    assert not (d / cf.CONTROL_FILE).exists()                                              # 402 é só do chat
    store.add_credit(aid, "topup", 5.0, "manual", "PIX")
    r = _post(client, f"/api/assistant?account={aid}", {"message": "21ª paga"})
    assert r.status_code == 200 and len(provider.calls) == 2
    body = r.get_json()
    # custo Sonnet 100k in + 10k out = 0,20 + 0,10 = 0,30 → ×2 = 0,60 USDT
    assert body["billing"] == {"free_remaining": 0, "charged_usdt": 0.6, "balance": 4.4}
    rows = _consumes(store, aid)
    msg = store.messages(body["conversation_id"])[-1]
    assert len(rows) == 1 and rows[0]["ref"] == f"ia:{body['conversation_id']}:{msg['id']}" and rows[0]["amount"] == pytest.approx(0.6)
    assert "assistente IA (110000 tokens, claude-sonnet-5-5)" in rows[0]["note"]
    assert msg["model"] == "claude-sonnet-5-5" and msg["cost_usd"] == pytest.approx(0.3)
    # repetir a cobrança do mesmo id não dobra (índice único do ledger)
    assert ai_billing.charge(store, aid, body["conversation_id"], msg["id"], "claude-sonnet-5-5", {"input_tokens": 1, "output_tokens": 1}, 0.3) == 0.0
    assert len(_consumes(store, aid)) == 1 and store.credit_balance(aid) == pytest.approx(4.4)
    # modelo sem preço → cobra o mínimo
    assert ai_billing.charge(store, aid, cid, 999, "modelo-x", {"input_tokens": 5, "output_tokens": 5}, None) == 0.01
    assert store.credit_balance(aid) == pytest.approx(4.39)


def test_admin_unlimited_and_never_charged(monkeypatch, tmp_path):
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, ai.FakeProvider([_text("ok")]))
    store = app.config["PLATFORM"]
    assert ai_billing.decide(store, {"id": 1, "role": "admin"}, aid)["mode"] == "exempt"
    admin = app.test_client()
    _login(admin)
    cid = store.create_conversation(1, 1)
    for _ in range(25):
        store.add_message(cid, "user", "x")
    r = _post(admin, "/api/assistant?account=1", {"message": "26ª do operador"})
    assert r.status_code == 200 and r.get_json()["billing"] == {"free_remaining": None, "charged_usdt": 0.0, "balance": None}
    assert _consumes(store, 1) == []


def test_zero_pct_account_keeps_quota_but_never_charges(monkeypatch, tmp_path):
    provider = ai.FakeProvider([_text("ok")] * 2)
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, provider)
    store = app.config["PLATFORM"]
    store.set_credit_pct(aid, 0)
    store.add_credit(aid, "topup", 5.0, "manual", "")
    _seed(store, aid, 20)
    r = _post(client, f"/api/assistant?account={aid}", {"message": "21ª"})
    assert r.status_code == 429 and "mensagens por dia" in r.get_json()["error"] and provider.calls == []
    assert _consumes(store, aid) == [] and store.credit_balance(aid) == 5.0


def test_rate_limit_11th_post_in_a_minute_is_429(monkeypatch, tmp_path):
    provider = ai.FakeProvider([_text("ok")] * 11)
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path, provider)
    now = [1000.0]
    monkeypatch.setattr(ai_billing, "_clock", lambda: now[0])
    for i in range(10):
        assert _post(client, f"/api/assistant?account={aid}", {"message": f"m{i}"}).status_code == 200
    r = _post(client, f"/api/assistant?account={aid}", {"message": "11ª"})
    assert r.status_code == 429 and 1 <= int(r.headers["Retry-After"]) <= 61 and len(provider.calls) == 10
    now[0] += 61
    assert _post(client, f"/api/assistant?account={aid}", {"message": "depois"}).status_code == 200


def test_ia_consumption_never_gates_new_cycles(monkeypatch, tmp_path):
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    store = app.config["PLATFORM"]
    store.add_credit(aid, "topup", 1.0, "manual", "")
    store.add_credit(aid, "consume", 1.5, "ia:1:1", "assistente IA")
    assert store.credit_balance(aid) == pytest.approx(-0.5) and store.credit_balance(aid, trading_only=True) == pytest.approx(1.0)
    out = credits.settle_credits(store, aid, str(d))
    assert out["balance"] == pytest.approx(-0.5) and out["exhausted"] is True          # o chip mostra sem saldo...
    assert cf.read_control(str(d))["new_cycles"] is not False                           # ...mas o robô não trava
    store.add_credit(aid, "consume", 1.2, "ciclo-x", "ciclo")                            # consumo do robô, sim, trava
    credits.settle_credits(store, aid, str(d))
    assert cf.read_control(str(d))["new_cycles"] is False
