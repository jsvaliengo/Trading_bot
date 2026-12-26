"""
PIX automático via Asaas (docs/PLATAFORMA.md §4b): cobrança dinâmica por conta + webhook + poller.

Fluxo: o cliente pede R$ X no modal → `POST /api/pix/charges` cria (ou reaproveita) o `customer` do Asaas da
conta (CPF obrigatório), cria a cobrança `billingType PIX` e busca o QR → linha em `pix_charges` (status
`pending`, válida 30 min pro painel). O Asaas avisa em `POST /api/pix/webhook` (header `asaas-access-token`
= TRADING_BOT_ASAAS_WEBHOOK_TOKEN); o handler deduplica por `event.id`, RE-CONSULTA a cobrança na API (nunca
confia no payload) e credita pelo valor LÍQUIDO (`netValue`, já sem a tarifa do Asaas) convertido pela cotação
do painel (`fx.usd_brl`). Sem cotação → `paid_pending_fx`, o poller credita depois. Idempotência em 3 camadas:
`event.id` (asaas_webhook_events), `asaas_payment_id` único e `ref asaas:<pay_id>` único no ledger.
Respostas do webhook: 401 só pra token errado; 500 só pra erro nosso/transitório (o Asaas retenta); tudo o mais 200
(evento repetido, não é nosso, ainda não pago) pra nunca interromper a fila do Asaas.
"""
from __future__ import annotations

import hmac
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

import requests
from flask import Flask, current_app, jsonify, request

from ..core.config import config
from . import auth, credits, fx
from .auth import admin_required, login_required

logger = logging.getLogger(__name__)

MAX_TOPUP_BRL = 5000.0
PIX_FEE_BRL = 1.99              # tarifa do Asaas por PIX recebido (TERMOS §4): só para a estimativa na tela; o crédito usa o netValue da API
CHARGE_TTL_S = 30 * 60          # validade da cobrança no painel/poller (o QR do Asaas vale mais; pagamento tardio ainda credita)
POLL_MIN_AGE_S = 120            # o poller só consulta cobranças com > 2 min (o webhook é o caminho rápido)
TIMEOUT_S = 15
CREDIT_EVENTS = ("PAYMENT_RECEIVED",)   # conta Asaas PF: CONFIRMED pode ficar em cautela até 72 h e ser estornado; só credita no RECEIVED
PAID_STATUSES = ("RECEIVED",)
BASE_URL = {False: "https://api.asaas.com/v3", True: "https://api-sandbox.asaas.com/v3"}
_BR = ZoneInfo("America/Sao_Paulo")


class AsaasError(RuntimeError):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"Asaas HTTP {status}: {body[:200]}")
        self.status = status


def cpf_digits(raw: Any) -> Optional[str]:
    """11 dígitos do CPF se os dígitos verificadores batem (aceita pontuação); None se inválido."""
    d = re.sub(r"\D", "", str(raw or ""))
    if len(d) != 11 or d == d[0] * 11:
        return None
    for n in (9, 10):
        s = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        if (s * 10 % 11) % 10 != int(d[n]):
            return None
    return d


class AsaasClient:
    """Cliente mínimo da API v3 (`access_token` no header; sem SDK oficial em Python)."""

    def __init__(self, api_key: str, sandbox: bool = False) -> None:
        self._base = BASE_URL[bool(sandbox)]
        self._headers = {"access_token": api_key, "User-Agent": "trading-bot-platform", "Content-Type": "application/json"}

    def _call(self, method: str, path: str, **kw: Any) -> Dict[str, Any]:
        resp = requests.request(method, self._base + path, headers=self._headers, timeout=TIMEOUT_S, **kw)
        if resp.status_code >= 400:
            raise AsaasError(resp.status_code, re.sub(r"\d{11}", "***", resp.text))   # sem CPF no log
        return resp.json() if resp.text else {}

    def find_customer_by_external_reference(self, ext: str) -> Optional[str]:
        data = self._call("GET", "/customers", params={"externalReference": ext, "limit": 1}).get("data") or []
        return str(data[0]["id"]) if data else None

    def create_customer(self, name: str, cpf: str, ext: str) -> str:
        return str(self._call("POST", "/customers", json={"name": name, "cpfCnpj": cpf, "externalReference": ext,
                                                          "notificationDisabled": True})["id"])

    def create_pix_payment(self, customer_id: str, value: float, description: str, external_reference: str, due_date: str) -> Dict[str, Any]:
        return self._call("POST", "/payments", json={"customer": customer_id, "billingType": "PIX", "value": round(value, 2),
                                                     "dueDate": due_date, "description": description,
                                                     "externalReference": external_reference})

    def get_pix_qr(self, payment_id: str) -> Dict[str, Any]:
        """{payload, encodedImage, expirationDate}."""
        return self._call("GET", f"/payments/{payment_id}/pixQrCode")

    def get_payment(self, payment_id: str) -> Dict[str, Any]:
        return self._call("GET", f"/payments/{payment_id}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def credit_paid_charge(platform, charge: Dict[str, Any], payment: Dict[str, Any], rate: Optional[float]) -> Dict[str, Any]:
    """Credita UMA cobrança paga: líquido (`netValue`, fallback `value`) / cotação → topup com ref `asaas:<pay_id>`
    (índice único: repetido → add_credit False, nada dobra). Sem cotação → `paid_pending_fx` e o poller volta.
    Reaplica a trava new_cycles na hora. Usado pelo webhook e pelo poller; o `payment` deve vir da API, não do webhook."""
    pay_id = str(payment.get("id") or charge["asaas_payment_id"])
    value = float(payment.get("value") or charge["amount_brl"])
    net = float(payment.get("netValue") or value)
    if not rate:
        platform.update_pix_charge(charge["id"], status="paid_pending_fx", net_brl=net, last_event=str(payment.get("status") or ""))
        logger.warning(f"🪙 Conta {charge['account_id']}: PIX {pay_id} pago (R$ {net:.2f}) mas sem cotação; crédito fica pro poller")
        return platform.pix_charge(charge["id"])
    usdt = round(net / rate, 4)
    ref = f"asaas:{pay_id}"
    note = f"PIX Asaas R$ {value:.2f} (líquido R$ {net:.2f}) @ {rate:.4f} → {usdt:.4f} USDT"
    if platform.add_credit(charge["account_id"], "topup", usdt, ref, note, amount_brl=net, rate=rate):
        logger.info(f"🪙 Conta {charge['account_id']}: {note}")
    platform.update_pix_charge(charge["id"], status="paid", net_brl=net, paid_at=_now().isoformat(), credited_ref=ref,
                               last_event=str(payment.get("status") or ""))
    try:
        from .accounts import worker_runtime_dir
        credits.settle_credits(platform, charge["account_id"], worker_runtime_dir(charge["account_id"]))
    except Exception as exc:   # o crédito já está no ledger; a trava religa no próximo tick do daemon
        logger.warning(f"⚠️ Conta {charge['account_id']}: liquidar após PIX falhou: {exc}")
    return platform.pix_charge(charge["id"])


def reconcile_pending_charges(platform, client) -> None:
    """Tick do daemon de créditos: expira `pending` vencidas, consulta as com > 2 min na API (webhook perdido/fila
    interrompida) e tenta de novo as `paid_pending_fx`. Nunca levanta."""
    if client is None:
        return
    now = _now()
    for ch in platform.pix_charges_open():
        try:
            if ch["status"] == "paid_pending_fx":
                credit_paid_charge(platform, ch, {"id": ch["asaas_payment_id"], "value": ch["amount_brl"], "netValue": ch["net_brl"]},
                                   fx.usd_brl()["usd_brl"])
                continue
            if datetime.fromisoformat(ch["expires_at"]) < now:
                platform.update_pix_charge(ch["id"], status="expired")
                continue
            if datetime.fromisoformat(ch["created_at"]) > now - timedelta(seconds=POLL_MIN_AGE_S):
                continue
            pay = client.get_payment(ch["asaas_payment_id"])
            if pay.get("status") in PAID_STATUSES:
                credit_paid_charge(platform, ch, pay, fx.usd_brl()["usd_brl"])
            else:
                platform.update_pix_charge(ch["id"], last_event=str(pay.get("status") or ""))
        except Exception as exc:
            logger.warning(f"⚠️ Cobrança PIX {ch['id']} ({ch['asaas_payment_id']}): reconciliação falhou: {exc}")


def _bad(msg: str, status: int = 400):
    return jsonify({"ok": False, "error": msg}), status


def _public(ch: Dict[str, Any], platform) -> Dict[str, Any]:
    if ch["status"] == "pending" and datetime.fromisoformat(ch["expires_at"]) < _now():
        platform.update_pix_charge(ch["id"], status="expired")
        ch = {**ch, "status": "expired"}
    credited = platform.credit_by_ref(ch["account_id"], ch["credited_ref"]) if ch["credited_ref"] else None
    return {"ok": True, "charge_id": ch["id"], "status": ch["status"], "amount_brl": ch["amount_brl"], "net_brl": ch["net_brl"],
            "credited_usdt": credited, "expires_at": ch["expires_at"]}


def register(app: Flask) -> None:
    if "ASAAS_CLIENT" not in app.config:   # testes injetam um fake antes
        app.config["ASAAS_CLIENT"] = AsaasClient(config.ASAAS_API_KEY, config.ASAAS_SANDBOX) if config.ASAAS_API_KEY else None

    @app.before_request
    def _csrf_on_pix_posts():   # o webhook (/api/pix/webhook) fica de fora: autentica pelo token do Asaas
        if request.method == "POST" and request.path.startswith("/api/pix/charges") and not auth.csrf_ok():
            return _bad("Sessão expirada, recarregue a página.", 400)

    @app.route("/api/accounts/<int:account_id>/cpf", methods=["POST"])
    @admin_required
    def account_cpf(account_id: int):
        """{cpf}: valida dígitos verificadores, guarda só dígitos; vazio não apaga (CPF é obrigatório). Nunca volta inteiro (só mascarado)."""
        store = current_app.config["PLATFORM"]
        if store.account(account_id) is None:
            return _bad("conta não existe", 404)
        cpf = cpf_digits((request.get_json(silent=True) or {}).get("cpf"))
        if cpf is None:
            return _bad("CPF obrigatório (11 dígitos, com dígito verificador válido)")
        store.set_account_cpf(account_id, cpf)
        logger.info(f"🧩 Conta {account_id}: CPF cadastrado por {auth.current_user()['username']!r}")
        return jsonify({"ok": True, "account": store.account(account_id)})

    @app.route("/api/pix/charges", methods=["POST"])
    @login_required
    def create_charge():
        from .accounts import _owned
        client, store = current_app.config["ASAAS_CLIENT"], current_app.config["PLATFORM"]
        if client is None:
            return _bad("PIX automático não configurado", 404)
        mine = [a for a in store.accounts_for(auth.current_user()["id"]) if a["active"]]   # sem ?account: a 1ª do usuário (como o painel)
        try:
            account_id = int(request.args.get("account") or (mine[0]["id"] if mine else 0))
        except ValueError:
            return _bad("conta inválida")
        acc = _owned(store, account_id)
        if acc is None:
            return _bad("conta não existe", 404)
        try:
            amount = round(float((request.get_json(silent=True) or {}).get("amount_brl")), 2)
        except (TypeError, ValueError):
            return _bad("valor inválido")
        if not credits.MIN_TOPUP_BRL <= amount <= MAX_TOPUP_BRL:
            return _bad(f"recarga entre R$ {credits.MIN_TOPUP_BRL:.2f} e R$ {MAX_TOPUP_BRL:.2f}".replace(".", ","))
        cpf = store.account_cpf(account_id)
        if not cpf:
            return _bad("cadastre o CPF", 400)
        try:
            customer = acc.get("asaas_customer_id")
            if not customer:
                ext = f"acct:{account_id}"
                owner = store.user(acc["user_id"]) or {}
                customer = client.find_customer_by_external_reference(ext) or client.create_customer(
                    owner.get("display_name") or owner.get("username") or acc["label"], cpf, ext)
                store.set_asaas_customer(account_id, customer)
            ext_ref = f"credits:{account_id}:{uuid.uuid4()}"
            pay = client.create_pix_payment(customer, amount, "Créditos Orbe", ext_ref, datetime.now(_BR).strftime("%Y-%m-%d"))
            qr = client.get_pix_qr(str(pay["id"]))
        except (AsaasError, requests.RequestException, KeyError) as exc:
            logger.warning(f"⚠️ Conta {account_id}: cobrança PIX no Asaas falhou: {exc}")
            return _bad("Asaas indisponível; tente de novo", 502)
        expires = (_now() + timedelta(seconds=CHARGE_TTL_S)).isoformat()
        cid = store.create_pix_charge(account_id, str(pay["id"]), amount, ext_ref, str(qr.get("payload") or ""),
                                      str(qr.get("encodedImage") or ""), expires)
        logger.info(f"🪙 Conta {account_id}: cobrança PIX {pay['id']} de R$ {amount:.2f} criada (#{cid})")
        return jsonify({"ok": True, "charge_id": cid, "amount_brl": amount, "payload": qr.get("payload") or "",
                        "qr_image": f"data:image/png;base64,{qr.get('encodedImage') or ''}", "expires_at": expires}), 201

    @app.route("/api/pix/charges/<int:charge_id>")
    @login_required
    def charge_status(charge_id: int):
        from .accounts import _owned
        store = current_app.config["PLATFORM"]
        ch = store.pix_charge(charge_id)
        if ch is None or _owned(store, ch["account_id"]) is None:
            return _bad("cobrança não existe", 404)
        return jsonify(_public(ch, store))

    @app.route("/api/pix/webhook", methods=["POST"])
    def webhook():
        token = config.ASAAS_WEBHOOK_TOKEN
        if not token or not hmac.compare_digest(request.headers.get("asaas-access-token", ""), token):
            logger.warning(f"🔐 Webhook Asaas recusado (token {'ausente no env' if not token else 'errado'}) de {request.remote_addr}")
            return _bad("token inválido", 401)
        client, store = current_app.config["ASAAS_CLIENT"], current_app.config["PLATFORM"]
        body = request.get_json(silent=True) or {}
        event, payment = str(body.get("event") or ""), body.get("payment") or {}
        event_id, pay_id = str(body.get("id") or ""), str(payment.get("id") or "")
        if event_id and not store.record_webhook_event(event_id, event, pay_id):
            return jsonify({"ok": True, "duplicate": True})
        if client is None or event not in CREDIT_EVENTS or payment.get("billingType") != "PIX":
            return jsonify({"ok": True, "ignored": True})
        ch = store.pix_charge_by_payment(pay_id, str(payment.get("externalReference") or ""))
        if ch is None:
            logger.info(f"ℹ️ Webhook Asaas {event} para cobrança {pay_id!r} que não é nossa; ignorado")
            return jsonify({"ok": True, "ignored": True})
        if ch["status"] != "paid":
            try:
                fresh = client.get_payment(pay_id)   # nunca credita pelo payload: re-consulta status/valor na API
                if fresh.get("status") in PAID_STATUSES:
                    credit_paid_charge(store, ch, fresh, fx.usd_brl()["usd_brl"])
                else:
                    store.update_pix_charge(ch["id"], last_event=f"{event}:{fresh.get('status')}")
                    logger.info(f"ℹ️ Webhook Asaas {event} mas a API diz {fresh.get('status')} para {pay_id}; sem crédito")
            except Exception as exc:   # erro nosso/transitório: 500 pro Asaas retentar (até 15×)
                logger.warning(f"⚠️ Webhook Asaas {event_id} ({pay_id}) falhou: {exc}")
                return _bad("erro interno; retente", 500)
        if event_id:
            store.mark_webhook_processed(event_id)
        return jsonify({"ok": True})
