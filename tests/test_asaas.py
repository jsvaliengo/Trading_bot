"""PIX automático via Asaas (trading_bot/web/asaas.py): cobrança dinâmica por conta (CPF obrigatório), webhook autenticado com
dedupe e re-consulta na API, crédito pelo líquido convertido pela cotação, poller de pendentes, CPF. Cliente falso: sem rede."""
from datetime import datetime, timedelta, timezone

import pytest

from trading_bot.core import control_file as cf
from trading_bot.core.config import config as cfg
from trading_bot.web import asaas, credits, fx
from tests.test_credits import RATE, _setup
from tests.test_dashboard import _accept_terms, _dashboard_config, _login, _post  # noqa: F401  (autouse: platform.db no tmp)

TOKEN = "t" * 32
CPF = "529.982.247-25"   # CPF de exemplo com dígitos verificadores válidos (não é de pessoa real)


class FakeAsaas:
    def __init__(self):
        self.customers, self.payments, self.calls, self.down = {}, {}, [], False

    def find_customer_by_external_reference(self, ext):
        self.calls.append(("find", ext))
        return next((cid for cid, c in self.customers.items() if c["ext"] == ext), None)

    def create_customer(self, name, cpf, ext):
        self.calls.append(("customer", name, cpf, ext))
        cid = f"cus_{len(self.customers) + 1}"
        self.customers[cid] = {"name": name, "cpf": cpf, "ext": ext}
        return cid

    def create_pix_payment(self, customer_id, value, description, external_reference, due_date):
        self.calls.append(("payment", customer_id, value, description, external_reference, due_date))
        pid = f"pay_{len(self.payments) + 1}"
        self.payments[pid] = {"id": pid, "customer": customer_id, "value": value, "netValue": round(value - 1.99, 2),
                              "status": "PENDING", "billingType": "PIX", "externalReference": external_reference, "dueDate": due_date}
        return dict(self.payments[pid])

    def get_pix_qr(self, payment_id):
        self.calls.append(("qr", payment_id))
        return {"payload": f"00020126...{payment_id}", "encodedImage": "iVBORw0KGgo=", "expirationDate": "2027-11-28 23:59:59"}

    def get_payment(self, payment_id):
        self.calls.append(("get", payment_id))
        if self.down:
            raise asaas.AsaasError(503, "down")
        if payment_id not in self.payments:
            raise asaas.AsaasError(404, "not found")
        return dict(self.payments[payment_id])

    def pay(self, payment_id, status="RECEIVED"):
        self.payments[payment_id]["status"] = status


def _asaas_setup(monkeypatch, tmp_path, cpf=CPF):
    monkeypatch.setattr(cfg, "ASAAS_WEBHOOK_TOKEN", TOKEN, raising=False)
    monkeypatch.setattr(fx, "usd_brl", lambda: RATE)
    app, client, aid, plain, d = _setup(monkeypatch, tmp_path)
    fake = FakeAsaas()
    app.config["ASAAS_CLIENT"] = fake
    if cpf:
        app.config["PLATFORM"].set_account_cpf(aid, asaas.cpf_digits(cpf))
    return app, client, aid, d, fake


def _event(pay, event="PAYMENT_RECEIVED", eid="evt_1"):
    return {"id": eid, "event": event, "dateCreated": "2026-11-28 12:00:00", "payment": pay}


def _hook(app, body, token=TOKEN):
    return app.test_client().post("/api/pix/webhook", json=body, headers={"asaas-access-token": token})


def test_cpf_digits():
    assert asaas.cpf_digits(CPF) == "52998224725" and asaas.cpf_digits("52998224725") == "52998224725"
    assert asaas.cpf_digits("529.982.247-26") is None and asaas.cpf_digits("111.111.111-11") is None
    assert asaas.cpf_digits("1234") is None and asaas.cpf_digits("") is None and asaas.cpf_digits(None) is None


def test_create_charge_happy_path(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path)
    r = _post(client, "/api/pix/charges", {"amount_brl": 100})   # sem ?account: 1ª conta ativa da maria
    assert r.status_code == 201, r.get_json()
    j = r.get_json()
    assert j["charge_id"] == 1 and j["amount_brl"] == 100.0 and j["payload"] == "00020126...pay_1"
    assert j["qr_image"] == "data:image/png;base64,iVBORw0KGgo=" and j["expires_at"]
    assert (datetime.fromisoformat(j["expires_at"]) - datetime.now(timezone.utc)) > timedelta(minutes=29)
    kinds = [c[0] for c in fake.calls]
    assert kinds == ["find", "customer", "payment", "qr"]   # lookup falhou → cria cliente com CPF só-dígitos
    assert fake.calls[1][1:] == ("maria", "52998224725", f"acct:{aid}")
    assert fake.calls[2][2:5] == (100.0, "Créditos Orbe", fake.payments["pay_1"]["externalReference"])
    assert fake.payments["pay_1"]["externalReference"].startswith(f"credits:{aid}:")
    store = app.config["PLATFORM"]
    ch = store.pix_charge(1)
    assert (ch["account_id"], ch["asaas_payment_id"], ch["status"], ch["amount_brl"]) == (aid, "pay_1", "pending", 100.0)
    assert store.account(aid)["asaas_customer_id"] == "cus_1" and store.account(aid)["cpf"] == "***.982.247-**"
    # segunda cobrança reaproveita o customer guardado
    assert _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 50}).status_code == 201
    assert [c[0] for c in fake.calls[4:]] == ["payment", "qr"]
    g = client.get("/api/pix/charges/1").get_json()
    assert g["status"] == "pending" and g["credited_usdt"] is None and g["amount_brl"] == 100.0
    assert client.get("/api/me").get_json()["asaas"] is True
    admin = app.test_client()
    _login(admin)
    assert admin.get("/api/pix/charges/1").status_code == 200 and admin.get("/api/pix/charges/9").status_code == 404
    other = app.test_client()
    assert other.get("/api/pix/charges/1").status_code == 401


def test_create_charge_validation(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path, cpf=None)
    r = _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 100})
    assert r.status_code == 400 and r.get_json()["error"] == "cadastre o CPF"
    app.config["PLATFORM"].set_account_cpf(aid, "52998224725")
    assert _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 49.99}).status_code == 400
    assert _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 5000.01}).status_code == 400
    assert _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": "abc"}).status_code == 400
    assert _post(client, "/api/pix/charges?account=1", {"amount_brl": 100}).status_code == 404   # conta do admin: não é da maria
    assert _post(client, "/api/pix/charges?account=null", {"amount_brl": 100}).status_code == 400
    assert client.post(f"/api/pix/charges?account={aid}", json={"amount_brl": 100}).status_code == 400   # sem CSRF
    assert fake.calls == []
    app.config["ASAAS_CLIENT"] = None
    assert _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 100}).status_code == 404   # Asaas desligado
    assert client.get("/api/me").get_json()["asaas"] is False


def test_webhook_credits_net_value_once(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    credits.settle_credits(store, aid, str(d))
    assert cf.read_control(str(d))["new_cycles"] is False   # ciclos antigos consumiram 0,85 sem saldo
    _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 100})
    pay = fake.payments["pay_1"]
    assert _hook(app, _event(pay), token="errado").status_code == 401
    assert _hook(app, _event(pay)).status_code == 200 and store.credit_ledger(aid)[0]["kind"] == "consume"   # API diz PENDING: nada
    fake.pay("pay_1", "RECEIVED")
    r = _hook(app, _event({**pay, "status": "RECEIVED", "value": 999999}, "PAYMENT_RECEIVED", "evt_2"))   # payload adulterado
    assert r.status_code == 200 and r.get_json() == {"ok": True}
    row = store.credit_ledger(aid)[0]
    assert (row["kind"], row["ref"], row["amount_brl"], row["rate"]) == ("topup", "asaas:pay_1", 98.01, 5.62)
    assert row["amount"] == pytest.approx(round(98.01 / 5.62, 4))   # líquido da API (100 − 1,99), não o valor do webhook
    assert row["note"] == f"PIX Asaas R$ 100.00 (líquido R$ 98.01) @ 5.6200 → {round(98.01 / 5.62, 4):.4f} USDT"
    assert cf.read_control(str(d))["new_cycles"] is True   # trava religou na hora
    ch = store.pix_charge(1)
    assert ch["status"] == "paid" and ch["credited_ref"] == "asaas:pay_1" and ch["paid_at"] and ch["net_brl"] == 98.01
    # evento repetido, e evento novo RECEIVED pro mesmo pagamento: nenhum crédito a mais
    assert _hook(app, _event(pay, "PAYMENT_RECEIVED", "evt_2")).get_json() == {"ok": True, "duplicate": True}
    fake.pay("pay_1", "RECEIVED")
    assert _hook(app, _event(pay, "PAYMENT_RECEIVED", "evt_3")).status_code == 200
    assert len([e for e in store.credit_ledger(aid) if e["kind"] == "topup"]) == 1
    g = client.get(f"/api/pix/charges/1?account={aid}").get_json()
    assert g["status"] == "paid" and g["credited_usdt"] == pytest.approx(round(98.01 / 5.62, 4)) and g["net_brl"] == 98.01


def test_webhook_ignores_foreign_and_non_pix(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path)
    r = _hook(app, _event({"id": "pay_x", "status": "RECEIVED", "billingType": "PIX", "value": 10}))
    assert r.status_code == 200 and r.get_json()["ignored"] is True
    assert _hook(app, _event({"id": "pay_y", "status": "RECEIVED", "billingType": "BOLETO"}, eid="evt_2")).status_code == 200
    assert _hook(app, _event({"id": "pay_z"}, "PAYMENT_REFUNDED", "evt_3")).status_code == 200
    assert _hook(app, {}).status_code == 200 and app.test_client().post("/api/pix/webhook", json={}).status_code == 401
    monkeypatch.setattr(cfg, "ASAAS_WEBHOOK_TOKEN", "", raising=False)
    assert _hook(app, _event({"id": "pay_x"}), token="").status_code == 401   # sem token no env: recusa tudo
    assert app.config["PLATFORM"].credit_ledger(aid) == [] and ("get", "pay_x") not in fake.calls


def test_webhook_transient_error_is_500_and_retry_works(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path)
    _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 60})
    fake.pay("pay_1")
    pay = fake.payments["pay_1"]
    fake.down = True
    assert _hook(app, _event(pay)).status_code == 500
    fake.down = False
    assert _hook(app, _event(pay)).status_code == 200   # mesmo event.id reenviado pelo Asaas: ainda não processado → credita
    assert app.config["PLATFORM"].pix_charge(1)["status"] == "paid"


def test_fx_unavailable_then_poller_credits(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 100})
    fake.pay("pay_1")
    monkeypatch.setattr(fx, "usd_brl", lambda: dict(fx.EMPTY))
    assert _hook(app, _event(fake.payments["pay_1"])).status_code == 200
    ch = store.pix_charge(1)
    assert ch["status"] == "paid_pending_fx" and ch["net_brl"] == 98.01 and store.credit_ledger(aid) == []
    credits.settle_all(store, fake)   # cotação ainda fora: continua pendente
    assert store.pix_charge(1)["status"] == "paid_pending_fx"
    monkeypatch.setattr(fx, "usd_brl", lambda: RATE)
    gets = fake.calls.count(("get", "pay_1"))
    credits.settle_all(store, fake)
    ch = store.pix_charge(1)
    assert ch["status"] == "paid" and store.credit_by_ref(aid, "asaas:pay_1") == pytest.approx(round(98.01 / 5.62, 4))
    assert fake.calls.count(("get", "pay_1")) == gets   # credita pelo líquido já guardado, sem nova consulta


def test_poller_expires_old_and_credits_missed_webhook(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 100})
    _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 70})
    _post(client, f"/api/pix/charges?account={aid}", {"amount_brl": 80})
    asaas.reconcile_pending_charges(store, fake)
    assert [c[0] for c in fake.calls if c[0] == "get"] == []   # todas < 2 min: nem consulta
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    store.update_pix_charge(1, created_at=old)
    store.update_pix_charge(2, created_at=old, expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    fake.pay("pay_1")
    asaas.reconcile_pending_charges(store, fake)
    assert store.pix_charge(1)["status"] == "paid" and store.pix_charge(2)["status"] == "expired" and store.pix_charge(3)["status"] == "pending"
    assert store.credit_by_ref(aid, "asaas:pay_1") == pytest.approx(round(98.01 / 5.62, 4))
    assert client.get(f"/api/pix/charges/2?account={aid}").get_json()["status"] == "expired"
    store.update_pix_charge(3, expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    assert client.get(f"/api/pix/charges/3?account={aid}").get_json()["status"] == "expired"   # o GET do painel também expira
    fake.pay("pay_3")
    assert _hook(app, _event(fake.payments["pay_3"])).status_code == 200   # pagamento tardio: ainda credita
    assert store.pix_charge(3)["status"] == "paid"
    asaas.reconcile_pending_charges(store, None)   # Asaas desligado: no-op


def test_cpf_route_and_account_create(monkeypatch, tmp_path):
    app, client, aid, d, fake = _asaas_setup(monkeypatch, tmp_path, cpf=None)
    store = app.config["PLATFORM"]
    assert _post(client, f"/api/accounts/{aid}/cpf", {"cpf": CPF}).status_code == 403   # maria não é admin
    admin = app.test_client()
    _login(admin)
    assert _post(admin, f"/api/accounts/{aid}/cpf", {"cpf": "123"}).status_code == 400
    r = _post(admin, f"/api/accounts/{aid}/cpf", {"cpf": CPF})
    assert r.status_code == 200 and r.get_json()["account"]["cpf"] == "***.982.247-**" and r.get_json()["account"]["has_cpf"] is True
    assert store.account_cpf(aid) == "52998224725" and "52998224725" not in str(client.get("/api/accounts").get_json())
    assert _post(admin, f"/api/accounts/{aid}/cpf", {"cpf": ""}).status_code == 400 and store.account_cpf(aid) == "52998224725"   # vazio não apaga
    keys = {"api_key": "k", "api_secret": "s", "passphrase": "p"}
    r = _post(admin, "/api/accounts", {"label": "nova", "cpf": CPF, **keys})
    assert r.status_code == 201 and r.get_json()["account"]["has_cpf"] is True
    assert _post(admin, "/api/accounts", {"label": "ruim", "cpf": "000", **keys}).status_code == 400
    r = _post(admin, "/api/accounts", {"label": "sem", **keys})   # CPF obrigatório
    assert r.status_code == 400 and "CPF obrigatório" in r.get_json()["error"]
    _accept_terms(client)
    assert _post(client, "/api/accounts", {"label": "maria", "cpf": CPF, **keys}).status_code == 201   # cliente informa o próprio CPF


def test_buy_credits_modal_uses_asaas_flow():
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "Gerar cobrança PIX" in js and "/api/pix/charges/${" in js and "apiPost('/api/pix/charges'" in js
    assert "Pagamento recebido!" in js and "cadastrar seu CPF" in js and "label: 'CPF'" in js
