"""
Consultas à Bitget por minuto, por processo. A corretora limita por IP e todas as contas saem do mesmo: o painel
soma a contagem dele com a que cada worker grava em `runtime/accounts/N/bitget_usage.json` (web/api_usage.py).

Contamos aqui porque a Bitget não informa o consumo do IP: o header `x-mbx-used-remain-limit` é o saldo POR SEGUNDO
de cada rota (conferido em 28/12/26: 19 em toda resposta, de rotas diferentes).
Nada daqui pode atrasar ou derrubar um pedido: a contagem é em memória e o arquivo sai numa thread própria.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

WINDOW_S = 60.0
WRITE_EVERY_S = 10.0
FILE = "bitget_usage.json"

_clock = time.monotonic
_lock = threading.Lock()
_calls: Deque[float] = deque()
_refused: Deque[float] = deque()   # respostas HTTP 429
_logged: Dict[str, float] = {}     # último aviso de 429 por rota
_state: Dict[str, Any] = {"refused_at": None, "failed": False}


def _add(times: Deque[float]) -> None:
    now = _clock()
    with _lock:
        times.append(now)
        while times[0] <= now - WINDOW_S:
            times.popleft()


def _fail(exc: Exception) -> None:
    if not _state["failed"]:
        _state["failed"] = True
        logger.warning(f"⚠️ Medição de consultas à Bitget falhou (os pedidos seguem normais): {exc}")


def _refusal(args: tuple) -> None:
    _add(_refused)
    _state["refused_at"] = time.time()
    # só o caminho: a query pode levar dado da conta
    path = next((urlsplit(a).path for a in args if isinstance(a, str) and a.startswith("http")), "?")
    if _clock() - _logged.get(path, float("-inf")) >= WINDOW_S:
        _logged[path] = _clock()
        logger.warning(f"🚦 Bitget recusou consulta por excesso (429) em {path}; {len(_calls)} consultas deste processo no último minuto")


def send(request: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Faz `request(*args, **kwargs)` contando a tentativa (mesmo sem resposta) e o 429; devolve ou levanta o que ela der."""
    try:
        _add(_calls)
    except Exception as exc:
        _fail(exc)
    resp = request(*args, **kwargs)
    try:
        if getattr(resp, "status_code", None) == 429:
            _refusal(args)
    except Exception as exc:
        _fail(exc)
    return resp


def snapshot() -> Dict[str, Any]:
    """{at, rpm, refused, refused_at} deste processo; rpm e refused = últimos 60 s."""
    since = _clock() - WINDOW_S
    with _lock:
        rpm, refused = (sum(t > since for t in times) for times in (_calls, _refused))
    return {"at": time.time(), "rpm": rpm, "refused": refused, "refused_at": _state["refused_at"]}


def write(runtime_dir: str) -> None:
    path = os.path.join(runtime_dir, FILE)
    with open(f"{path}.tmp", "w", encoding="utf-8") as fh:
        json.dump(snapshot(), fh)
    os.replace(f"{path}.tmp", path)


def start_writer(runtime_dir: str) -> threading.Thread:
    """Thread do worker que publica a contagem para o painel."""
    def run():
        while True:
            try:
                write(runtime_dir)
            except Exception as exc:
                _fail(exc)
            time.sleep(WRITE_EVERY_S)
    t = threading.Thread(target=run, name="bitget-usage", daemon=True)
    t.start()
    return t
