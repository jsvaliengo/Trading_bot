"""
Avisos de segurança ao dono: ataque ao login e administrador novo. Usa o push que os admins já recebem
(webpush.notify_admins) e o log. O envio sai em thread própria e nunca levanta: o login não espera nem cai por ele.

As regras de bloqueio continuam em auth.LoginRateLimiter; aqui só se observa a falha. O texto digitado no campo de
usuário pode ser uma senha por engano: não vai para o aviso nem para o log, e em memória fica só o hash.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Deque, Dict, Tuple
from zoneinfo import ZoneInfo

from . import webpush
from .auth import LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS

logger = logging.getLogger(__name__)

# Cada endereço (e cada usuário) para em 5 erros: 15 na mesma janela são 3 deles no limite.
SPREAD_FAILURES, SPREAD_SOURCES = 15, 3
CODE_FAILURES, CODE_WINDOW_S = 5, 3600.0   # janela maior que a do bloqueio do código (5 min)
GAP_S = 3600.0                             # intervalo mínimo entre avisos do mesmo tipo

_clock = time.monotonic


def _name(user: Dict[str, Any]) -> str:
    """Nome para a tela bloqueada do celular: sem o domínio do e-mail; nome que parece CPF ou telefone vira o número do usuário."""
    name = str(user["username"]).split("@")[0]
    return name if sum(c.isdigit() for c in name) < 8 else f"nº {user['id']}"


def _send(platform, kind: str, text: Callable[[], str]) -> None:
    def run():
        try:
            body = text()
            logger.warning(f"🛡️ {body}")
            webpush.notify_admins(platform, body, f"security-{kind}-{int(time.time())}", "/#users")
        except Exception as exc:
            logger.warning(f"🛡️ Aviso de segurança ({kind}) falhou: {str(exc)[:200]}")
    try:
        threading.Thread(target=run, name="security-alert", daemon=True).start()
    except RuntimeError as exc:   # servidor sem thread livre
        logger.warning(f"🛡️ Aviso de segurança ({kind}) não saiu: {exc}")


def new_admin(platform, user: Dict[str, Any], by: Dict[str, Any]) -> None:
    """`user` acabou de virar administrador pela mão de `by`."""
    when = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m às %H:%M")
    _send(platform, f"admin-{user['id']}", lambda: (
        f"O usuário {_name(user)} agora é administrador e vê todas as contas. Quem fez: {_name(by)}, em {when}. "
        "Se você não autorizou, tire esse acesso em Usuários e troque sua senha."))


class LoginWatch:
    """Falhas de login recentes, em memória de tamanho fixo (as últimas SPREAD_FAILURES e, por usuário real, CODE_FAILURES)."""

    def __init__(self, platform) -> None:
        self._platform = platform
        self._lock = threading.Lock()
        self._failures: Deque[Tuple[float, int, int]] = deque(maxlen=SPREAD_FAILURES)   # (quando, hash do IP, hash do usuário digitado)
        self._codes: Dict[int, Deque[float]] = {}
        self._sent: Dict[str, float] = {}

    def _alert(self, kind: str, text: Callable[[], str]) -> None:
        with self._lock:
            now = _clock()
            if now - self._sent.get(kind, float("-inf")) < GAP_S:
                return
            self._sent[kind] = now
        _send(self._platform, kind, text)

    def password_failed(self, ip: str, typed: str, locked: bool) -> None:
        """Senha errada; `locked` = esta falha fechou o login para o endereço ou para o usuário."""
        now = _clock()
        with self._lock:
            self._failures.append((now, hash(ip), hash(typed)))
            recent = [f for f in self._failures if now - f[0] <= LOGIN_WINDOW_SECONDS]
        ips, names = len({f[1] for f in recent}), len({f[2] for f in recent})
        if len(recent) == SPREAD_FAILURES and max(ips, names) >= SPREAD_SOURCES:
            self._alert("spread", lambda: (
                f"Possível ataque ao login: {SPREAD_FAILURES} senhas erradas em menos de {LOGIN_WINDOW_SECONDS // 60} minutos (endereços de internet: {ips}, "
                f"usuários tentados: {names}). Confira se todos usam senha forte e o código do autenticador."))
        if locked:
            self._alert("lock", lambda: self._lock_text(typed))

    def _lock_text(self, typed: str) -> str:
        user = self._platform.user_by_name(typed)   # na thread do aviso, fora do tempo de resposta do login
        start = f"Login bloqueado por {LOGIN_WINDOW_SECONDS // 60} minutos após {LOGIN_MAX_FAILURES} senhas erradas, a última "
        if user is None:
            return start + "com um usuário que não existe. Pode ser engano. Se repetir, confira se todos usam senha forte e o código do autenticador."
        return start + f"no usuário {_name(user)}. Pergunte se foi essa pessoa. Se não foi, peça que use senha forte e o código do autenticador."

    def code_failed(self, user_id: int) -> None:
        """Senha certa e código do autenticador errado: o sinal mais grave, porque a senha já é conhecida."""
        now = _clock()
        with self._lock:
            times = self._codes.setdefault(user_id, deque(maxlen=CODE_FAILURES))
            times.append(now)
            if len(times) < CODE_FAILURES or now - times[0] > CODE_WINDOW_S:
                return
        # intervalo por usuário: o aviso de uma conta não esconde o de outra, e só entra aqui quem já tem a senha
        self._alert(f"2fa-{user_id}", lambda: (
            f"Atenção: alguém acertou a senha do usuário {_name(self._platform.user(user_id))} e errou o código do autenticador {CODE_FAILURES} vezes. "
            "Pergunte agora se foi essa pessoa. Se não foi, a senha vazou: troque em Usuários."))
