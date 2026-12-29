"""
Autenticação do dashboard: sessão do login próprio, em todas as rotas.

O dashboard escuta por default só em 127.0.0.1 e o acesso real acontece via
túnel SSH ou proxy TLS. O cookie assinado leva o id de uma linha da tabela
`sessions`: sem a linha (saiu, trocou a senha, usuário desativado) ele não vale.

A senha é comparada com hmac.compare_digest pra evitar timing attacks.
"""

from __future__ import annotations

import hmac
import json
import secrets
import time
from collections import defaultdict, deque
from functools import wraps
from typing import Any, Callable, Optional
from urllib.parse import quote

import pyotp
from flask import Response, abort, current_app, jsonify, redirect, request, session
from flask.sessions import SecureCookieSessionInterface

SESSION_KEY = "auth"
SID_KEY = "sid"   # id da linha em `sessions` (platform.db)
PENDING_KEY = "2fa_pending"   # senha conferida, falta o código: ainda NÃO é sessão
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60
# Admin sem 2FA só chega aqui (ativar o 2FA e sair); o resto responde 403 até ativar.
TWOFA_FREE_PATHS = ("/", "/termos", "/api/docs/termos", "/api/me", "/api/2fa/setup", "/api/2fa/enable")
# Escritas fora do csrf_guard: login, 2º passo e logout conferem o token do form; o webhook do PIX não tem sessão (token do Asaas).
CSRF_EXEMPT = {"login", "login_2fa", "logout", "webhook"}


def _credentials_match(username: str, password: str) -> bool:
    expected_user = current_app.config.get("DASHBOARD_USERNAME", "")
    expected_pass = current_app.config.get("DASHBOARD_PASSWORD", "")
    # compare_digest exige strings de mesmo comprimento para ser realmente
    # constant-time, então usamos com bytes.
    user_ok = hmac.compare_digest(
        username.encode("utf-8"), expected_user.encode("utf-8")
    )
    pass_ok = hmac.compare_digest(
        password.encode("utf-8"), expected_pass.encode("utf-8")
    )
    # AVALIA AMBOS para não vazar comprimento via short-circuit.
    return user_ok and pass_ok


def authenticate(username: str, password: str) -> Optional[dict]:
    """Usuário autenticado ou None. Tabela `users` (hash) primeiro; se o nome não existe lá,
    compara com DASHBOARD_USERNAME/PASSWORD do .env (compatibilidade; vira o usuário 1 no seed)."""
    store = current_app.config.get("PLATFORM")
    if store is not None:
        user = store.verify_login(username, password)
        if user is not None:
            return user
        if store.user_by_name(username) is not None:
            return None   # existe na tabela e a senha não bateu: o .env não é segunda chance
    if _credentials_match(username, password):
        return {"id": 1, "username": username, "display_name": username}
    return None


def session_alive() -> bool:
    """O cookie (login completo ou à espera do código) ainda tem registro no servidor."""
    return current_app.config["PLATFORM"].session_alive(session.get(SID_KEY))


def has_session() -> bool:
    return bool(session.get(SESSION_KEY)) and session_alive()


class SessionCookies(SecureCookieSessionInterface):
    """Cookie do Flask, sem renovar sessão encerrada: a resposta atrasada de um pedido antigo regravaria o cookie morto
    por cima do novo (troca de senha)."""

    def should_set_cookie(self, app, session) -> bool:
        return super().should_set_cookie(app, session) and (session.modified or app.config["PLATFORM"].session_alive(session.get(SID_KEY)))


ANON = {"id": 0, "username": "", "display_name": "", "role": "", "active": False}


def current_user() -> dict:
    """{id, username, display_name, role, active} da sessão. Relê a linha da
    tabela a cada request: papel trocado ou usuário desativado valem na hora, sem esperar o logout."""
    user = current_app.config["PLATFORM"].user(int(session.get("user_id") or 1)) if has_session() else None
    if user is None:
        return dict(ANON)
    return {**user, "role": user.get("role") or "user", "active": bool(user.get("active", True))}


def is_admin() -> bool:
    return current_user().get("role") == "admin"


def reset_session(user_id: int) -> None:
    """Encerra a sessão deste navegador e abre outra, vazia, com registro novo no servidor."""
    end_session()
    session[SID_KEY] = current_app.config["PLATFORM"].open_session(user_id)


def end_session() -> None:
    current_app.config["PLATFORM"].close_session(session.get(SID_KEY))
    session.clear()


def set_password(user_id: int, password: str) -> None:
    """Troca a senha, o que encerra as sessões do usuário; se é a do próprio logado, este navegador segue com um registro novo."""
    store, own = current_app.config["PLATFORM"], int(current_user()["id"]) == user_id
    store.set_password(user_id, password)
    if own:
        session[SID_KEY] = store.open_session(user_id)


def start_session(found: dict, remember: bool) -> None:
    """Sessão nova (limpa o que havia, inclusive o estado pendente do 2FA) para o usuário autenticado."""
    reset_session(int(found["id"]))
    session[SESSION_KEY] = True
    session["user_id"] = int(found["id"])
    session["username"] = found["username"]
    session["display_name"] = found.get("display_name") or found["username"]
    session.permanent = remember


def twofa_ok(user_id: int, code: str) -> bool:
    """Código do app autenticador (janela ±1 passo de 30 s) ou código de recuperação (consumido). False sem 2FA ativo."""
    code = (code or "").strip().replace(" ", "")
    store = current_app.config["PLATFORM"]
    secret = store.totp_secret(user_id)
    if not secret or not code:
        return False
    if code.isdigit() and pyotp.TOTP(secret).verify(code, valid_window=1):
        return True
    return store.consume_recovery(user_id, code)


def _admin_without_2fa() -> bool:
    if not current_app.config.get("TWOFA_REQUIRE_ADMIN", True) or request.path in TWOFA_FREE_PATHS:
        return False
    user = current_user()
    return user["role"] == "admin" and not user.get("totp_enabled")


def _unauthorized_api() -> Response:
    response = jsonify({"ok": False, "error": "Autenticação requerida."})
    response.status_code = 401
    return response


def login_required(view: Callable) -> Callable:
    """Sessão válida; sem ela, 401 em /api/* e tela de login nas páginas."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not has_session():
            if request.path.startswith("/api/"):
                return _unauthorized_api()
            return redirect("/login?next=" + quote(request.full_path.rstrip("?"), safe="/"))
        if _admin_without_2fa():
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Ative o 2FA para continuar.", "need_2fa_setup": True}), 403
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def admin_required(view: Callable) -> Callable:
    """login_required + papel admin; 403 para os demais."""

    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not is_admin():
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def require_2fa_code(view: Callable) -> Callable:
    """Ação sensível: com 2FA ativo, o header `X-2FA-Code` precisa trazer um código válido (app ou recuperação).
    Sem 2FA ativo passa direto. Aplicar DEPOIS de login_required (mais perto da view)."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user.get("totp_enabled"):
            code = request.headers.get("X-2FA-Code", "")
            limiter, keys = current_app.config["TWOFA_LIMITER"], (client_ip(), f"2fa:user:{user['id']}")
            if code and limiter.blocked(*keys):
                return jsonify({"ok": False, "error": "Muitas tentativas. Aguarde 5 minutos.", "need_2fa": True}), 429
            if not code or not limiter.attempt(keys, lambda: twofa_ok(int(user["id"]), code)):
                return jsonify({"ok": False, "error": "Código do autenticador inválido.", "need_2fa": True}), 403
        return view(*args, **kwargs)

    return wrapped


def current_password_error(user: dict, password: str) -> Optional[tuple[str, int]]:
    """Senha atual pedida de novo a quem já está logado: None se confere, senão (mensagem, status). O contador por usuário
    é separado do login: errar no login de fora não impede o dono de trocar a senha."""
    limiter, keys = current_app.config["LOGIN_LIMITER"], (client_ip(), f"confirm:user:{user['id']}")
    if limiter.blocked(*keys):
        return "Muitas tentativas. Aguarde 15 minutos.", 429
    if not limiter.attempt(keys, lambda: current_app.config["PLATFORM"].verify_password(int(user["id"]), password)):
        return "senha atual não confere", 403
    return None


def safe_next(raw: str | None) -> str:
    """Só caminho relativo interno; URL absoluta, '//host' ou '\\' viram '/'."""
    raw = (raw or "").strip()
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw or ":" in raw.split("?", 1)[0]:
        return "/"
    return raw


def client_ip() -> str:
    if current_app.config.get("DASHBOARD_TRUST_PROXY"):
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.remote_addr or "?"


def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = secrets.token_hex(16)
        session["csrf"] = token
    return token


def csrf_ok() -> bool:
    """Token do form (campo `csrf`) ou do header `X-CSRF-Token` (POST JSON do painel) igual ao da sessão."""
    sent = request.form.get("csrf", "") or request.headers.get("X-CSRF-Token", "")
    return bool(sent) and hmac.compare_digest(sent, session.get("csrf", ""))


def csrf_guard() -> Optional[Response]:
    """before_request único do painel: escrita com sessão exige o token, e a recusa sai antes da rota (e do 2FA), sem efeito
    nenhum. `X-CSRF-Refused` diz ao main.js que pode renovar o token e repetir. Sem sessão, login_required responde 401."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE") or request.endpoint in CSRF_EXEMPT or not has_session() or csrf_ok():
        return None
    # texto sem \uXXXX: a página aberta antes de um deploy mostra o corpo como veio
    body = json.dumps({"ok": False, "error": "Esta página ficou desatualizada e nada foi feito. Recarregue a página e tente de novo."}, ensure_ascii=False)
    return Response(body, 400, {"X-CSRF-Refused": "1"}, mimetype="application/json")


class LoginRateLimiter:
    """Falhas por chave (IP e `user:<nome>`) em memória: >= LOGIN_MAX_FAILURES na janela bloqueia o login."""

    def __init__(self, window: float = LOGIN_WINDOW_SECONDS) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._window = window

    def _prune(self, ip: str, now: float) -> deque[float]:
        q = self._failures[ip]
        while q and now - q[0] > self._window:
            q.popleft()
        return q

    def blocked(self, *keys: str) -> bool:
        now = time.monotonic()
        return any(len(self._prune(k, now)) >= LOGIN_MAX_FAILURES for k in keys)

    def attempt(self, keys: tuple[str, ...], check: Callable[[], Any]) -> Any:
        """Resultado de `check()`. A falha é contada ANTES da conferência (pedidos em paralelo também contam) e o
        acerto zera as chaves."""
        now = time.monotonic()
        for k in keys:
            self._prune(k, now).append(now)
        result = check()
        if result:
            for k in keys:
                self._failures.pop(k, None)
        return result
