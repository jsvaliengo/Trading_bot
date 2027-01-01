"""
Web Push a cada trade fechado e a cada disparo/liberação do freio de mercado (docs/PLATAFORMA.md §7). Opt-in por usuário: o navegador assina
(`POST /api/push/subscribe`) e recebe os trades fechados das contas DELE (admin não recebe de clientes).

Thread daemon do dashboard (padrão de credits/daily_report) a cada EVERY_S: para cada conta ativa com bot/worker,
lê os trades fechados com `exit_at` depois do cursor da conta (memória + runtime/push_cursor.json, pra não
re-enviar após restart; cursor inicial = agora) e manda `pywebpush.webpush` a cada assinatura do dono.
404/410 do push service → assinatura apagada; outro erro → fail_count (apaga em MAX_FAILS). Tudo fail-open.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Set, Union

from flask import Flask, current_app, jsonify, request, send_from_directory

from ..core.config import config
from . import auth, fx
from .auth import login_required

logger = logging.getLogger(__name__)

EVERY_S = 10.0
MAX_FAILS = 5
CURSOR_FILE = "push_cursor.json"

_cursor: Dict[str, str] = {}          # account_id → maior exit_at já notificado
_warned: Set[int] = set()             # assinaturas que já geraram WARNING neste processo


def enabled() -> bool:
    return bool(getattr(config, "WEBPUSH_ENABLED", False)) and bool(getattr(config, "WEBPUSH_VAPID_PUBLIC", "")) \
        and bool(getattr(config, "WEBPUSH_VAPID_PRIVATE", ""))


def register(app: Flask) -> None:
    @app.route("/sw.js")
    def service_worker():   # servido na raiz: o escopo do service worker é a origem inteira, não /static/
        return send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")

    @app.route("/api/push/subscribe", methods=["POST", "PATCH", "DELETE"])
    @login_required
    def subscribe():
        body = request.get_json(silent=True) or {}
        endpoint = str(body.get("endpoint") or "")[:2048]
        if not endpoint.startswith("https://"):
            return jsonify({"ok": False, "error": "endpoint inválido"}), 400
        platform, user = current_app.config["PLATFORM"], auth.current_user()
        if request.method == "DELETE":
            platform.push_unsubscribe(user["id"], endpoint)
            return jsonify({"ok": True})
        currency = "BRL" if body.get("currency") == "BRL" else "USD"
        if request.method == "PATCH":   # o painel abriu ou trocou de moeda: só a assinatura da própria pessoa muda
            platform.push_set_currency(user["id"], endpoint, currency)
            return jsonify({"ok": True})
        keys = body.get("keys") or {}
        if not keys.get("p256dh") or not keys.get("auth"):
            return jsonify({"ok": False, "error": "chaves da assinatura ausentes"}), 400
        platform.push_subscribe(user["id"], endpoint, str(keys["p256dh"])[:256], str(keys["auth"])[:256], currency)
        return jsonify({"ok": True})


def brl(usd: float, rate: float, signed: bool = False) -> str:
    """Igual ao fmt._brl do main.js: −R$ 1.234,56 (espaço fixo; o que arredonda para zero sai sem sinal)."""
    v = usd * rate
    sign = "" if abs(v) < 0.005 else "−" if v < 0 else "+" if signed else ""
    return f"{sign}R$\u00a0" + f"{abs(v):,.2f}".translate(str.maketrans(",.", ".,"))


def _money(v: float, rate: Optional[float] = None) -> str:
    if rate:
        return brl(v, rate, signed=True)
    return f"{'+' if v >= 0 else '−'}${abs(v):.2f}".replace(".", ",")


def _cursor_path() -> str:
    return os.path.join(str(getattr(config, "RUNTIME_DIR", "runtime")), CURSOR_FILE)


def _load_cursor() -> None:
    if _cursor or not os.path.exists(_cursor_path()):
        return
    try:
        with open(_cursor_path(), encoding="utf-8") as fh:
            _cursor.update({str(k): str(v) for k, v in json.load(fh).items()})
    except Exception as exc:
        logger.warning(f"🔔 push_cursor.json ilegível, começando de agora: {exc}")


def _send(platform, sub: Dict[str, Any], payload: Dict[str, Any], send) -> None:
    """`body` com dinheiro é função da cotação: real para assinatura em BRL; None (em dólar, ou sem cotação) = dólar."""
    from pywebpush import WebPushException
    if callable(payload["body"]):
        payload = {**payload, "body": payload["body"](fx.usd_brl()["usd_brl"] if sub["currency"] == "BRL" else None)}
    try:
        send({"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}, json.dumps(payload),
             vapid_private_key=config.WEBPUSH_VAPID_PRIVATE, vapid_claims={"sub": config.WEBPUSH_CONTACT or "mailto:admin@localhost"},
             ttl=3600, timeout=10)
        platform.push_mark(sub["id"], True)
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None) if isinstance(exc, WebPushException) else None
        if status in (404, 410):
            platform.push_delete(sub["id"])
            return
        platform.push_mark(sub["id"], False, MAX_FAILS)
        if sub["id"] not in _warned:
            _warned.add(sub["id"])
            logger.warning(f"🔔 Push pro usuário {sub['user_id']} falhou (assinatura {sub['id']}): {str(exc)[:200]}")


def notify_admins(platform, body: Union[str, Callable[[Optional[float]], str]], tag: str, url: str = "/", send=None) -> int:
    """Push para todos os admins ativos com assinatura (alerta da plataforma, ex.: cliente sem crédito). Devolve envios."""
    if not enabled():
        return 0
    if send is None:
        from pywebpush import webpush as send
    n = 0
    for u in platform.users():
        if u["role"] != "admin" or not u["active"]:
            continue
        for sub in platform.push_subscriptions_for(u["id"]):
            _send(platform, sub, {"title": "Orbe", "body": body, "url": url, "tag": tag}, send)
            n += 1
    return n


def _fresh(key: str, items, ts_of, now: str):
    """(itens com ts > cursor[key], cursor mudou). 1ª vez posiciona o cursor em agora: nada do passado."""
    if key not in _cursor:
        _cursor[key] = now
        return [], True
    new = [i for i in items if ts_of(i) > _cursor[key]]
    if not new:
        return [], False
    _cursor[key] = max(ts_of(i) for i in new)
    return new, True


def tick(app, send=None) -> int:
    """Uma passagem: notifica os trades fechados novos de cada conta com bot/worker ao dono. Devolve quantos envios fez."""
    from .accounts import worker_runtime_dir
    if send is None:
        from pywebpush import webpush as send
    _load_cursor()
    platform, now = app.config["PLATFORM"], datetime.now(timezone.utc).isoformat()
    sent, changed = 0, False
    for acc in platform.all_accounts():
        if not acc.get("active") or (acc["id"] not in app.config["BOTS"] and worker_runtime_dir(acc["id"]) is None):
            continue
        key = str(acc["id"])
        try:
            handle = app.config["ACCOUNT_HANDLE"](acc)
            store = getattr(handle, "trade_store", None)
            if store is None:
                continue
            demo = getattr(config, "BITGET_DEMO", False) if acc["id"] in app.config["BOTS"] else acc.get("environment") == "demo"
            prefix = "DEMO · " if demo else ""
            payloads = []
            # trades fechados novos (cursor = maior exit_at já avisado)
            new, fresh = _fresh(key, store.closed_trades_since(48.0), lambda t: str(t.get("exit_at") or ""), now)
            changed = changed or fresh
            for t in new:
                head, pnl, tail = f"{prefix}Fechou {str(t['symbol']).removesuffix('USDT')} {t['side']} ", float(t.get("pnl_net") or 0), f" · conta {acc['label']}"
                body = lambda rate, head=head, pnl=pnl, tail=tail: head + _money(pnl, rate) + tail   # noqa: E731
                payloads.append({"title": "Orbe", "body": body, "url": "/", "tag": f"trade-{acc['id']}-{t['id']}"})
            # freio de mercado: eventos trip/release novos do bot/worker (bot_state.breaker.last_events)
            events = [e for e in ((getattr(handle, "breaker", None) or {}).get("last_events") or []) if e.get("kind") in ("trip", "release")]
            new, fresh = _fresh(f"breaker:{key}", events, lambda e: str(e.get("ts") or ""), now)
            changed = changed or fresh
            hold = float(getattr(config, "MARKET_BREAKER_HOLD_MINUTES", 120) or 120)
            for e in new:
                body = (f"{prefix}Freio de mercado: {e['reason']}. Sem rodadas novas por {hold / 60:g} h · conta {acc['label']}"
                        if e["kind"] == "trip" else f"{prefix}Freio de mercado liberado: {e['reason']} · conta {acc['label']}")
                payloads.append({"title": "Orbe", "body": body, "url": "/", "tag": f"breaker-{acc['id']}-{e['ts']}"})
            subs = platform.push_subscriptions_for(acc["user_id"]) if payloads else []
            for payload in payloads:
                for sub in subs:
                    _send(platform, sub, payload, send)
                    sent += 1
        except Exception as exc:
            logger.warning(f"🔔 Push da conta {acc['id']}: passagem falhou: {str(exc)[:200]}")
    if changed:
        try:
            with open(_cursor_path(), "w", encoding="utf-8") as fh:
                json.dump(_cursor, fh)
        except OSError as exc:
            logger.warning(f"🔔 Não deu pra gravar {CURSOR_FILE}: {exc}")
    return sent


def start_daemon(app, every_s: float = EVERY_S) -> threading.Thread:
    def run():
        while True:
            time.sleep(every_s)
            try:
                tick(app)
            except Exception as exc:
                logger.warning(f"🔔 Web Push: passagem falhou: {str(exc)[:200]}")
    t = threading.Thread(target=run, name="webpush-notify", daemon=True)
    t.start()
    return t
