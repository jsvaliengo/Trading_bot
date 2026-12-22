"""
Rotas do assistente da conta (docs/PLATAFORMA.md §6): POST /api/assistant e GET /api/assistant/history.

Guardrails aqui, antes de qualquer chamada ao modelo: flag `TRADING_BOT_ASSISTANT_ENABLED` (off → 404),
`login_required` + CSRF no POST, escopo da conta por `account_bot()` (404 se a conta não é do usuário),
rate limit e cobrança em `ai_billing` (429/402: 20 grátis/dia, depois ledger de créditos), 1 pedido em voo por
usuário (409). `scope: "operator"` (só admin, 403 senão) troca ferramentas/system/modelo pelo agente do operador
(ai/operator.py), que lê SÓ a conta exibida (?account=N, dono ou admin; 404 senão), e grava a conversa com
account_id 0; admin é isento de cobrança. `scope: "onboarding"` (qualquer
usuário logado, sem conta/bot) usa o agente de boas-vindas (ai/onboarding.py, só a ferramenta docs) com account_id -1:
`decide` não acha conta → nunca cobra crédito, mas a cota de 20/dia vale (429, nunca 402). A chamada ao
modelo roda num ThreadPoolExecutor(2) do módulo: mais que 2 ao mesmo tempo enfileira, sem ocupar
todos os workers do Flask. Erro do provedor → 502 e nada é gravado (a mensagem não conta na cota).
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional

from flask import Flask, abort, current_app, jsonify, request

from ..ai import daily_report, onboarding, operator, pricing
from ..ai.assistant import MODEL, AccountTools, AnthropicProvider, Assistant
from ..core.config import config
from ..observability.log_redaction import redact
from . import ai_billing, auth
from .auth import login_required

logger = logging.getLogger(__name__)

DAILY_QUOTA = ai_billing.FREE_PER_DAY   # mensagens grátis do usuário por dia UTC; depois cobra do ledger (ai_billing)
MESSAGE_MAX_CHARS = 2000

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="assistant")
_busy: set = set()
_busy_lock = threading.Lock()


def _bad(msg: str, status: int) -> Any:
    return jsonify({"ok": False, "error": msg}), status


_AGENTS = {0: ("OPERATOR_PROVIDER", operator), onboarding.ACCOUNT_ID: ("ONBOARDING_PROVIDER", onboarding)}   # account_id → agente


def _provider(account_id: int) -> Optional[Any]:
    """Provider injetado (testes) ou o SDK com a chave do env; None sem chave. Operador e onboarding = Haiku."""
    key_name, module = _AGENTS.get(account_id, ("ASSISTANT_PROVIDER", None))
    injected = current_app.config.get(key_name)
    if injected is not None:
        return injected
    key = str(getattr(config, "ANTHROPIC_API_KEY", "") or "")
    if not key:
        return None
    return AnthropicProvider(key) if module is None else module.AnthropicOperatorProvider(key)


def report_provider() -> Optional[Any]:
    """Provider do relatório diário (Haiku): injetado (testes) ou o SDK com a chave do env; None sem chave."""
    injected = current_app.config.get("REPORT_PROVIDER")
    if injected is not None:
        return injected
    key = str(getattr(config, "ANTHROPIC_API_KEY", "") or "")
    return daily_report.AnthropicReportProvider(key) if key else None


def _operator_target(platform, user) -> int:
    """Conta que o operador diagnostica: ?account=N (o fetch do painel anexa a conta exibida) ou a 1ª ativa do
    usuário. Nunca confia no id do cliente: 404 se não existe ou não é do usuário (admin: qualquer, uma por pedido)."""
    raw = request.args.get("account")
    try:
        aid = int(raw) if raw else next((a["id"] for a in platform.accounts_for(user["id"]) if a["active"]), 0)
    except ValueError:
        abort(400)
    acc = platform.account(aid)
    if acc is None or (acc["user_id"] != user["id"] and user["role"] != "admin"):
        abort(404)
    return aid


def register(app: Flask) -> None:

    def scoped() -> tuple:
        """(bot, account_id, user) já validados; 404 com a flag desligada ou conta que não é do usuário.
        scope=operator (body no POST, query no GET): só admin (403), bot None e account_id 0;
        scope=onboarding: qualquer usuário, bot None e account_id -1 (sem tocar em account_bot)."""
        if not bool(getattr(config, "ASSISTANT_ENABLED", False)):
            abort(404)
        user = auth.current_user()
        scope = (request.get_json(silent=True) or {}).get("scope") if request.method == "POST" else request.args.get("scope")
        if scope == "operator":
            if user["role"] != "admin":
                abort(403)
            return None, 0, user
        if scope == "onboarding":
            return None, onboarding.ACCOUNT_ID, user
        bot = app.config["ACCOUNT_BOT"]()          # 400/404 como as demais rotas de conta
        raw = request.args.get("account")
        account_id = int(raw) if raw else next(a["id"] for a in app.config["PLATFORM"].accounts_for(user["id"]) if a["active"])
        return bot, account_id, user

    @app.route("/api/assistant", methods=["POST"])
    @login_required
    def assistant_post():
        bot, account_id, user = scoped()
        target = _operator_target(app.config["PLATFORM"], user) if account_id == 0 else None
        if not auth.csrf_ok():
            return _bad("Sessão expirada, recarregue a página.", 400)
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        message = str(body.get("message") or "").strip()[:MESSAGE_MAX_CHARS]
        if not message:
            return _bad("mensagem vazia", 400)
        platform = app.config["PLATFORM"]
        conversation_id = body.get("conversation_id")
        if conversation_id is not None:
            try:
                conversation_id = int(conversation_id)
            except (TypeError, ValueError):
                return _bad("conversation_id inválido", 400)
            if platform.conversation(conversation_id, user["id"], account_id) is None:
                return _bad("conversa não existe", 404)
        wait = ai_billing.retry_after(user["id"])
        if wait:
            return jsonify({"ok": False, "error": "muitas mensagens; aguarde um instante"}), 429, {"Retry-After": str(wait)}
        bill = ai_billing.decide(platform, user, account_id)   # operador (0) é admin → exempt; onboarding (-1) sem conta → só cota
        if bill["error"]:
            return _bad(bill["error"], bill["status"])
        provider = _provider(account_id)
        if provider is None:
            return _bad("assistente indisponível (sem chave configurada)", 502)
        with _busy_lock:
            if user["id"] in _busy:
                return _bad("aguarde a resposta anterior", 409)
            _busy.add(user["id"])
        try:
            history = platform.messages(conversation_id) if conversation_id is not None else []
            if account_id == onboarding.ACCOUNT_ID:
                assistant = Assistant(provider, onboarding.OnboardingTools(), onboarding.SYSTEM_PROMPT, onboarding.TOOL_SCHEMAS)
            elif bot is None:
                assistant = Assistant(provider, operator.OperatorTools(platform, target),
                                      operator.SYSTEM_PROMPT.format(account_id=target), operator.TOOL_SCHEMAS)
            else:
                assistant = Assistant(provider, AccountTools(bot, platform, account_id))
            try:
                out = _EXECUTOR.submit(assistant.ask, history, message).result()
            except Exception as exc:
                logger.warning(f"🤖 Assistente conta {account_id} usuário {user['id']}: provedor falhou: {redact(str(exc))[:300]}")
                return _bad("o assistente não respondeu; tente de novo em instantes", 502)
        finally:
            with _busy_lock:
                _busy.discard(user["id"])
        if conversation_id is None:
            conversation_id = platform.create_conversation(user["id"], account_id, message[:80])
        platform.add_message(conversation_id, "user", message)
        model = operator.MODEL if bot is None else MODEL   # onboarding usa o modelo do operador
        cost = pricing.cost_usd(model, out["usage"]["input_tokens"], out["usage"]["output_tokens"], out["usage"].get("cache_read_input_tokens", 0))
        message_id = platform.add_message(conversation_id, "assistant", out["reply"], out["tool_calls"],
                                          out["usage"]["input_tokens"], out["usage"]["output_tokens"], model, cost)
        charged = ai_billing.charge(platform, account_id, conversation_id, message_id, model, out["usage"], cost) if bill["mode"] == "paid" else 0.0
        logger.info(f"🤖 Assistente conta {account_id} usuário {user['id']}: conversa {conversation_id} ferramentas={out['tool_calls']} "
                    f"tokens in={out['usage']['input_tokens']} out={out['usage']['output_tokens']} custo={cost} cobrado={charged}")
        free_remaining = None if bill["free_remaining"] is None else max(0, bill["free_remaining"] - 1)
        billing = {"free_remaining": free_remaining, "charged_usdt": charged,
                   "balance": round(platform.credit_balance(account_id), 4) if bill["mode"] == "paid" else bill["balance"]}
        return jsonify({"ok": True, "conversation_id": conversation_id, "reply": out["reply"], "tool_calls": out["tool_calls"],
                        "usage": out["usage"], "remaining_today": free_remaining, "billing": billing})

    @app.route("/api/assistant/history")
    @login_required
    def assistant_history():
        _, account_id, user = scoped()
        raw = request.args.get("conversation_id")
        if not raw:
            return jsonify({"ok": True, "conversation_id": None, "messages": []})
        try:
            conversation_id = int(raw)
        except ValueError:
            return _bad("conversation_id inválido", 400)
        if app.config["PLATFORM"].conversation(conversation_id, user["id"], account_id) is None:
            return _bad("conversa não existe", 404)
        rows = app.config["PLATFORM"].messages(conversation_id, 50)
        return jsonify({"ok": True, "conversation_id": conversation_id,
                        "messages": [{k: m[k] for k in ("id", "ts", "role", "content", "tool_calls")} for m in rows]})

    @app.route("/api/report/daily")
    @login_required
    def report_daily():
        """Resumo de ontem (ou de ?day=) da conta: gravado, ou gerado agora (1 chamada ao modelo; fallback sem IA
        não grava). ?force=1 só para admin: regenera e substitui."""
        bot, account_id, user = scoped()
        day = request.args.get("day") or daily_report.yesterday()
        try:
            daily_report.day_bounds(day)
        except ValueError:
            return _bad("day inválido (YYYY-MM-DD)", 400)
        force = request.args.get("force") == "1"
        if force and user["role"] != "admin":
            return _bad("só o operador regenera o relatório", 403)
        try:
            out = _EXECUTOR.submit(daily_report.generate, bot, app.config["PLATFORM"], account_id, day, report_provider(), force).result()
        except Exception as exc:
            logger.warning(f"📝 Relatório conta {account_id} dia {day}: {redact(str(exc))[:300]}")
            return _bad("relatório indisponível no momento", 502)
        return jsonify({"ok": True, **out})
