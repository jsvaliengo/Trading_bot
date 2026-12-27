"""Lock de motor da conta: flock exclusivo no LOCK_FILE_PATH do RUNTIME_DIR da conta.

Invariante: só o processo que segura este lock envia, cancela ou edita ordem (os clientes de exchange
chamam `require_held` em toda escrita). No deploy sem buraco o processo novo espera em standby
neste lock enquanto o antigo ainda opera; o kernel solta o lock quando o antigo sai.
"""

from __future__ import annotations

import fcntl
import os
import time
from datetime import datetime
from typing import Callable, Iterable, List, Optional, TextIO, Tuple

_held: Optional[Tuple[TextIO, str]] = None   # (handle, caminho) do lock que ESTE processo segura
_legacy: List[TextIO] = []   # locks por rede das versões sem engine.lock (acquire_legacy)


class EngineLockNotHeld(RuntimeError):
    """Escrita na exchange sem o lock de motor: outro processo pode estar operando a conta."""


def _same_file(fh: TextIO, path: str) -> bool:
    try:
        a, b = os.fstat(fh.fileno()), os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def holder_info(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def acquire(path: str, wait: bool = False, should_stop: Callable[[], bool] = lambda: False,
            poll_s: float = 0.1) -> Optional[TextIO]:
    """Pega o lock. wait=False: uma tentativa. wait=True: tenta a cada poll_s até pegar ou should_stop().

    Polling (não flock bloqueante) para o SIGTERM interromper a espera: o handler só marca a parada.
    Reabre o arquivo a cada tentativa e confere o inode: lock pego num arquivo já apagado não vale.
    """
    global _held
    if _held is not None:
        if _held[1] == path and _same_file(_held[0], path):
            return _held[0]
        raise RuntimeError(f"este processo já segura outro lock de motor: {_held[1]}")
    while True:
        if wait and should_stop():   # antes de tentar: standby mandado parar nunca pega o lock, nem se ele soltou agora
            return None
        fh = open(path, "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
        else:
            if _same_file(fh, path):
                fh.seek(0)
                fh.truncate()
                fh.write(f"pid={os.getpid()} started_at={datetime.now().isoformat()}\n")
                fh.flush()
                _held = (fh, path)
                return fh
            fh.close()   # o dono anterior apagou o arquivo: tenta de novo no arquivo novo
            continue
        if not wait:
            return None
        time.sleep(poll_s)


def acquire_legacy(paths: Iterable[str], timeout_s: float = 5.0) -> bool:
    """Segura também os locks por rede das versões anteriores ao engine.lock: num rollback (ou no 1º deploy) o código
    antigo só respeita esses. Só o dono do engine.lock chama, sempre nesta ordem: quem espera em standby não os segura.
    False = um motor antigo ainda opera (solte com release()). Espera um pouco: na saída do dono anterior o kernel
    solta os locks um de cada vez."""
    deadline = time.monotonic() + timeout_s
    for path in paths:
        if _held is not None and path == _held[1]:   # TRADING_BOT_LOCK_FILE_NAME com o nome antigo: já é nosso
            continue
        while True:
            fh = open(path, "a+")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fh.close()
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.1)
                continue
            if _same_file(fh, path):
                fh.seek(0)
                fh.truncate()
                fh.write(f"pid={os.getpid()} started_at={datetime.now().isoformat()}\n")   # o antigo loga o Holder
                fh.flush()
                _legacy.append(fh)
                break
            fh.close()   # o motor antigo apagou o arquivo ao sair: tenta de novo no novo
    return True


def release() -> None:
    """Solta o lock. Apaga o arquivo ANTES de soltar: quem esperava no inode velho reabre o novo (sem 2 donos)."""
    global _held
    if _held is None:
        return
    fh, path = _held
    _held = None
    while _legacy:   # sem apagar o arquivo: o código antigo não confere o inode
        _legacy.pop().close()
    if _same_file(fh, path):
        try:
            os.unlink(path)
        except OSError:
            pass
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    fh.close()


def held() -> bool:
    return _held is not None and _same_file(*_held)


def require_held(action: str) -> None:
    """Guarda central das escritas na exchange (ordem, cancelamento, alavancagem, modo)."""
    if not held():
        raise EngineLockNotHeld(f"{action} recusado: este processo não segura o lock de motor da conta")
