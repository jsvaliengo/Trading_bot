"""
2FA por app autenticador (TOTP, RFC 6238): ativação, desativação e o 2º passo do login.

O segredo só existe no servidor: provisório na sessão durante a ativação (`totp_setup`) e, confirmado,
cifrado em `users.totp_secret_enc` (mesmo Fernet das chaves de exchange). 10 códigos de recuperação são
mostrados UMA vez; só os hashes ficam no banco. Ver docs/PLATAFORMA.md § 8.
"""

from __future__ import annotations

import logging
import secrets

import pyotp
import segno
from flask import Flask, current_app, jsonify, redirect, render_template, request, session

from ..core.config import config
from . import auth
from .auth import login_required

logger = logging.getLogger(__name__)

ISSUER = "Orbe"


def _bad(msg: str, status: int = 400):
    return jsonify({"ok": False, "error": msg}), status


def _recovery_codes(n: int = 10) -> list[str]:
    return [f"{secrets.token_hex(5)[:5]}-{secrets.token_hex(5)[:5]}" for _ in range(n)]


def register(app: Flask) -> None:

    @app.before_request
    def _csrf_on_2fa_posts():
        if request.method == "POST" and request.path.startswith("/api/2fa/") and not auth.csrf_ok():
            return _bad("Sessão expirada, recarregue a página.", 400)

    @app.route("/api/2fa/setup", methods=["POST"])
    @login_required
    def setup():
        """Segredo novo só na sessão (nada gravado ainda) + URI otpauth e QR em SVG para o app autenticador."""
        user = auth.current_user()
        if user.get("totp_enabled"):
            return _bad("2FA já está ativo. Desative antes de cadastrar um novo app.", 409)
        secret = pyotp.random_base32()
        session["totp_setup"] = secret
        uri = pyotp.TOTP(secret).provisioning_uri(name=user["username"], issuer_name=ISSUER)
        qr = segno.make(uri, error="m").svg_inline(scale=4, dark="#000", light="#fff")
        return jsonify({"ok": True, "uri": uri, "secret": secret, "qr_svg": qr})

    @app.route("/api/2fa/enable", methods=["POST"])
    @login_required
    def enable():
        """Confirma o código do app contra o segredo provisório; só então grava segredo + códigos de recuperação."""
        user = auth.current_user()
        if user.get("totp_enabled"):   # outra sessão já ativou: não troca o app cadastrado
            return _bad("2FA já está ativo. Desative antes de cadastrar um novo app.", 409)
        secret = session.get("totp_setup")
        if not secret:
            return _bad("Comece pelo QR code (sessão de ativação não encontrada).")
        code = str((request.get_json(silent=True) or {}).get("code") or "").strip().replace(" ", "")
        if not pyotp.TOTP(secret).verify(code, valid_window=1):
            return _bad("Código não confere. Confira a hora do celular e tente o próximo código.", 401)
        codes = _recovery_codes()
        current_app.config["PLATFORM"].enable_totp(int(user["id"]), secret, codes)
        session.pop("totp_setup", None)
        logger.info(f"🔐 2FA ativado para {user['username']!r}")
        return jsonify({"ok": True, "recovery": codes})

    @app.route("/api/2fa/disable", methods=["POST"])
    @login_required
    @auth.require_2fa_code
    def disable():
        """Senha atual no corpo + código válido no header X-2FA-Code (require_2fa_code)."""
        user = auth.current_user()
        store = current_app.config["PLATFORM"]
        if not user.get("totp_enabled"):
            return _bad("2FA já está desligado.", 409)
        if error := auth.current_password_error(user, str((request.get_json(silent=True) or {}).get("password") or "")):
            return _bad(*error)
        store.disable_totp(int(user["id"]))
        logger.warning(f"🔓 2FA desativado para {user['username']!r}")
        return jsonify({"ok": True})

    @app.route("/login/2fa", methods=["POST"])
    def login_2fa():
        """2º passo do login: sessão pendente (senha ok) + código do app ou de recuperação → sessão de verdade."""
        user_id = session.get(auth.PENDING_KEY)
        if not user_id or not auth.session_alive():   # sem passo 1, ou a senha mudou depois dele
            session.clear()
            return redirect("/login")
        ip = auth.client_ip()
        limiter = current_app.config["TWOFA_LIMITER"]
        keys = (ip, f"2fa:user:{user_id}")
        store = current_app.config["PLATFORM"]
        error, status = "Código inválido. Tente o próximo código do app ou um código de recuperação.", 401
        if not auth.csrf_ok():
            error, status = "Sessão expirada, tente de novo.", 400
        elif limiter.blocked(*keys):
            logger.warning(f"2FA bloqueado por rate limit: ip={ip} user_id={user_id}")
            error, status = "Muitas tentativas. Aguarde 5 minutos.", 429
        elif limiter.attempt(keys, lambda: auth.twofa_ok(int(user_id), request.form.get("code", "")[:64])):
            found = store.user(int(user_id))
            if found is None or not found.get("active", True):
                session.clear()
                return redirect("/login")
            next_, remember = session.get("2fa_next") or "/", bool(session.get("2fa_remember"))
            auth.start_session(found, remember)
            logger.info(f"Login no dashboard (2FA): usuário={found['username']!r} ip={ip}")
            return redirect(auth.safe_next(next_))
        else:
            logger.warning(f"2FA falhou: user_id={user_id} ip={ip}")
        return render_template("login.html", error=error, next="/", csrf_token=auth.csrf_token(), username="", pending=True, blocked=status == 429,
                               environment="testnet" if getattr(config, "USE_TESTNET", False) else "mainnet"), status
