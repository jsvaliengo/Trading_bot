"""
Consumo da Bitget somado de todos os robôs do servidor (só admin): dado da página Clientes + aviso Web Push na subida
de nível. Passar do limite por IP bloqueia todos os robôs juntos por ~5 min (sem degrau e sem stop).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, Iterable

from ..core.config import config
from ..infra import bitget_usage

logger = logging.getLogger(__name__)

# A doc da Bitget (classic e UTA, 28/12/26) publica 8.000/IP/min; medimos contra 6.000 para avisar com folga.
LIMIT_PER_MIN = 6000
WARN_PCT, CRIT_PCT = 60, 80
REARM_PCT = 50          # o push só volta a valer depois de cair abaixo disto: oscilar em torno de 60% não repete aviso
BLOCKED_MIN = 5         # 429 avulso é o limite por segundo de UMA rota; bloqueio = a maioria das consultas recusada
FRESH_S = 30.0          # arquivo de worker mais velho que isto = robô parado, não soma
EVERY_S = 15.0
_RANK = {"ok": 0, "warn": 1, "bad": 2}
_announced = {"rank": 0}


def _workers() -> Dict[int, Dict[str, Any]]:
    """Contagem recente de cada worker; arquivo ausente, velho ou ilegível fica fora."""
    base, out = os.path.join(str(getattr(config, "RUNTIME_DIR", "runtime")), "accounts"), {}
    for name in os.listdir(base) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, name, bitget_usage.FILE), encoding="utf-8") as fh:
                row = json.load(fh)
            if abs(time.time() - row["at"]) <= FRESH_S:
                out[int(name)] = {"rpm": int(row["rpm"]), "refused": int(row["refused"]), "refused_at": row["refused_at"]}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def _message(level: str, blocked: bool) -> str:
    if blocked:
        return ("A Bitget está recusando as consultas por excesso. Os robôs podem ficar uns 5 minutos sem enxergar o mercado, sem abrir "
                "degrau e sem stop. Acompanhe as posições no app da Bitget e não ligue contas novas.")
    if level == "bad":
        return ("Consumo muito perto do limite. Não ligue contas novas e feche os painéis abertos que ninguém está usando. Se continuar "
                "subindo, desligue um robô que esteja sem posição aberta. Passando do limite, a Bitget bloqueia todos os robôs por uns 5 minutos.")
    if level == "warn":
        return "Consumo alto. Não ligue contas novas até este número baixar."
    return "Consumo normal. Não precisa fazer nada."


def overview(running: Iterable[int] = ()) -> Dict[str, Any]:
    """Soma do último minuto. `running` = workers vivos: os que não publicaram contagem vão em `missing` (a soma está incompleta)."""
    workers = _workers()
    rows = [bitget_usage.snapshot(), *workers.values()]
    rpm, refused = sum(r["rpm"] for r in rows), sum(r["refused"] for r in rows)
    pct = rpm / LIMIT_PER_MIN * 100
    blocked = refused >= BLOCKED_MIN and refused * 2 >= rpm
    level = "bad" if blocked or pct >= CRIT_PCT else "warn" if pct >= WARN_PCT else "ok"
    return {"rpm": rpm, "limit": LIMIT_PER_MIN, "pct": round(pct, 1), "accounts": len(rows), "missing": len(set(running) - set(workers)),
            "refused": refused, "refused_at": max((r["refused_at"] for r in rows if r["refused_at"]), default=None),
            "blocked": blocked, "level": level, "message": _message(level, blocked)}


def check(platform) -> bool:
    """Loga e manda push aos admins quando o nível SOBE além do último avisado. Devolve se avisou."""
    from . import webpush
    now = overview()
    rank = _RANK[now["level"]]
    if rank <= _announced["rank"]:
        if rank == 0 and now["pct"] < REARM_PCT:
            _announced["rank"] = 0
        return False
    _announced["rank"] = rank
    usage = f"{now['rpm']} de {LIMIT_PER_MIN} consultas por minuto ({now['pct']:.0f}%)"
    logger.warning(f"🚦 Consumo da Bitget: {usage}, {now['accounts']} contas, {now['refused']} recusadas. {now['message']}")
    webpush.notify_admins(platform, f"Consultas à Bitget: {usage}. {now['message']}", "bitget-usage", "/#clients")
    return True


def start_daemon(platform, every_s: float = EVERY_S) -> threading.Thread:
    def run():
        while True:
            time.sleep(every_s)
            try:
                check(platform)
            except Exception as exc:
                logger.warning(f"🚦 Consumo da Bitget: passagem falhou: {str(exc)[:200]}")
    t = threading.Thread(target=run, name="bitget-usage-alert", daemon=True)
    t.start()
    return t
