"""
Supervisor em runtime dos workers por conta (fase 3, docs/PLATAFORMA.md §4).

Thread daemon do dashboard (padrão de credits/webpush) a cada EVERY_S: reconcilia desejado × real.
Desejado = conta ativa, com chaves, última checagem ok, fora do processo (id ∉ BOTS) e com o marcador
`runtime/accounts/N/worker.enabled`. Real = screens `bot-accN` vivos (`screen -ls`). Falta → `scripts/start_worker.sh N`
(o mesmo que o update_server.sh usa; o worker lê as chaves do platform.db, nada passa por argumento). Sobra
(marcador removido ou conta inativa) → `screen -S bot-accN -X quit` (o bot trata SIGHUP como shutdown limpo e
salva o estado). Teto MAX_WORKERS por servidor: além dele não lança (WARNING) e a conta fica "queued_full".
Durante o deploy o update_server.sh mantém `runtime/deploy.lock`; o supervisor pula o ciclo para não relançar
um worker entre o quit e o relançamento do deploy.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, Set

from ..core.config import config

logger = logging.getLogger(__name__)

EVERY_S = 30.0
DEPLOY_LOCK_MAX_AGE_S = 600.0   # deploy.lock esquecido (deploy abortado sem trap) deixa de travar depois disto
_SCREEN_RE = re.compile(r"\.bot-acc(\d+)\s")
_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "start_worker.sh")


def _runtime_dir() -> str:
    return os.path.abspath(str(getattr(config, "RUNTIME_DIR", "runtime")))


def marker_path(account_id: int) -> str:
    return os.path.join(_runtime_dir(), "accounts", str(int(account_id)), "worker.enabled")


def set_marker(account_id: int, enabled: bool) -> bool:
    """Cria/remove `worker.enabled`; devolve True se algo mudou. O supervisor faz o resto no próximo ciclo."""
    path = marker_path(account_id)
    if enabled and not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()
        return True
    if not enabled and os.path.exists(path):
        os.remove(path)
        return True
    return False


def max_workers() -> int:
    return int(getattr(config, "MAX_WORKERS", 15))


def running_workers(run=subprocess.run) -> Set[int]:
    """Contas com screen `bot-accN` vivo. Sem screen instalado (ou erro) = nenhum."""
    try:
        out = run(["screen", "-ls"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"🧰 Supervisor: screen -ls falhou: {exc}")
        return set()
    # screen -ls devolve 1 quando não há sessão: a saída, não o código, é o que vale
    return {int(m) for m in _SCREEN_RE.findall(out.stdout or "")}


def worker_state(acc: Dict[str, Any], running: Set[int], free_slots: int, in_process: Iterable[int] = ()) -> str:
    """running | starting | queued_full | disabled | readonly — o que a página Clientes mostra por conta."""
    if acc["id"] in set(in_process):
        return "running"
    if not (acc.get("has_keys") and acc.get("last_check_ok")):
        return "readonly"
    if not os.path.exists(marker_path(acc["id"])):
        return "disabled"
    if acc["id"] in running:
        return "running"
    return "starting" if free_slots > 0 else "queued_full"


def _deploy_in_progress() -> bool:
    lock = os.path.join(_runtime_dir(), "deploy.lock")
    try:
        return time.time() - os.path.getmtime(lock) < DEPLOY_LOCK_MAX_AGE_S
    except OSError:
        return False


def reconcile(platform, in_process: Iterable[int] = (), run=subprocess.run) -> Dict[str, Any]:
    """Uma passagem: lança o que falta (até o teto), derruba o que sobra. Nunca levanta; devolve o que fez."""
    done: Dict[str, Any] = {"started": [], "stopped": [], "queued": [], "skipped": False}
    if _deploy_in_progress():
        done["skipped"] = True
        return done
    skip = set(in_process)
    accounts = {a["id"]: a for a in platform.all_accounts() if a["id"] not in skip}
    enabled = {aid for aid in accounts if accounts[aid]["active"] and os.path.exists(marker_path(aid))}
    # checagem falhando de passagem não derruba um worker já vivo: só marcador/ativa mandam parar
    wanted = {aid for aid in enabled if accounts[aid]["has_keys"] and accounts[aid]["last_check_ok"]}
    running = running_workers(run)

    for aid in sorted(running - enabled):
        logger.info(f"🧰 Supervisor: desligando worker da conta {aid} (marcador removido ou conta inativa)")
        try:
            run(["screen", "-S", f"bot-acc{aid}", "-X", "quit"], capture_output=True, text=True, timeout=10)
            done["stopped"].append(aid)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning(f"🧰 Supervisor: quit do bot-acc{aid} falhou: {exc}")

    free = max_workers() - len(running - set(done["stopped"]))
    for aid in sorted(wanted - running):
        if free <= 0:
            done["queued"].append(aid)
            continue
        logger.info(f"🧰 Supervisor: ligando worker da conta {aid}")
        try:
            res = run(["bash", _SCRIPT, str(int(aid))], capture_output=True, text=True, timeout=30,
                      env={**os.environ, "PYTHON_BIN": sys.executable, "RUNTIME_DIR": _runtime_dir()})
            if res.returncode != 0:
                raise RuntimeError((res.stderr or res.stdout or "").strip()[:200])
            done["started"].append(aid)
            free -= 1
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            logger.warning(f"🧰 Supervisor: lançamento do worker da conta {aid} falhou: {exc} — tenta no próximo ciclo")
    if done["queued"]:
        logger.warning(f"🧰 Supervisor: servidor cheio ({max_workers()}/{max_workers()}); na fila: {done['queued']}")
    return done


def start_daemon(app, every_s: float = EVERY_S) -> threading.Thread:
    def run():
        while True:
            time.sleep(every_s)
            try:
                reconcile(app.config["PLATFORM"], app.config["BOTS"])
            except Exception as exc:
                logger.warning(f"🧰 Supervisor: passagem falhou: {str(exc)[:200]}")
    t = threading.Thread(target=run, name="worker-supervisor", daemon=True)
    t.start()
    return t
