"""Aceite dos termos de uso: o cliente aceita a versão vigente de docs/TERMOS.md antes de conectar uma conta nova.

O servidor manda: a versão sai do próprio arquivo e a hora é a daqui (platform.terms_acceptances). Só `POST /api/accounts`
feito pelo cliente exige o aceite; conta que já existe, o robô dela e o cadastro feito pelo operador não passam por aqui.
"""
import logging
import re
from typing import Any, Dict, Optional

from flask import Flask, current_app, jsonify, request

from ..ai.assistant import _DOCS
from . import auth
from .auth import login_required

logger = logging.getLogger(__name__)

_VERSION = re.compile(r"^\*\*Versão (\S+) — (\d{2}/\d{2}/\d{4})\*\*", re.M)


def current() -> Optional[Dict[str, str]]:
    """{version, date} dos termos vigentes; None se o arquivo sumiu ou perdeu a linha da versão."""
    try:
        m = _VERSION.search((_DOCS / "TERMOS.md").read_text(encoding="utf-8"))
    except OSError:
        return None
    return {"version": m.group(1), "date": m.group(2)} if m else None


def status(store, user_id: int) -> Optional[Dict[str, Any]]:
    """Versão vigente + quando este usuário a aceitou (None = ainda não)."""
    terms = current()
    return {**terms, "accepted_at": store.terms_accepted_at(user_id, terms["version"])} if terms else None


def register(app: Flask) -> None:

    @app.route("/api/me/terms", methods=["POST"])   # CSRF: users._csrf_on_platform_posts cobre /api/me/
    @login_required
    def accept_terms():
        store, user, terms = current_app.config["PLATFORM"], auth.current_user(), current()
        if terms is None:
            return jsonify({"ok": False, "error": "termos indisponíveis agora; tente de novo"}), 503
        # a versão lida na tela precisa ser a vigente: termos trocados no meio da leitura pedem leitura nova
        if str((request.get_json(silent=True) or {}).get("version") or "") != terms["version"]:
            return jsonify({"ok": False, "error": "os termos mudaram; leia a versão atual antes de aceitar"}), 409
        store.accept_terms(int(user["id"]), terms["version"])
        logger.info(f"📄 Usuário {user['username']!r} aceitou os termos {terms['version']}")
        return jsonify({"ok": True, "terms": status(store, int(user["id"]))})
