"""Supervisor em runtime (trading_bot/web/worker_supervisor.py): reconcilia worker.enabled × screens bot-accN
com `screen -ls` e lançador falsos (nada de processo real)."""

import os
import subprocess
import time

import pytest

from trading_bot.core.config import config
from trading_bot.web import worker_supervisor as sup


def _acc(aid, active=True, keys=True, ok=True):
    return {"id": aid, "active": active, "has_keys": keys, "last_check_ok": ok}


class _Platform:
    def __init__(self, *accounts):
        self._accounts = list(accounts)

    def all_accounts(self):
        return list(self._accounts)


def _fake_run(screens, calls, fail_start=False):
    """`screen -ls` lista os screens dados; tudo o mais é registrado em `calls`."""
    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[:2] == ["screen", "-ls"]:
            body = "".join(f"\t1234.{s}\t(Detached)\n" for s in screens)
            return subprocess.CompletedProcess(cmd, 0, stdout=f"There are screens on:\n{body}", stderr="")
        if cmd[0] == "bash" and fail_start:
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="uso: start_worker.sh N")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    return run


@pytest.fixture
def rt(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "RUNTIME_DIR", str(tmp_path), raising=False)
    monkeypatch.setattr(config, "MAX_WORKERS", 15, raising=False)
    return tmp_path


def test_running_workers_parses_screen_ls_and_tolerates_missing_screen():
    run = _fake_run(["bot", "bot-acc2", "bot-acc13", "bot-acc2-old"], [])
    assert sup.running_workers(run) == {2, 13}

    def boom(cmd, **kw):
        raise FileNotFoundError("screen")
    assert sup.running_workers(boom) == set()


def test_reconcile_starts_missing_stops_extra_and_leaves_alive_alone(rt):
    for aid in (2, 3, 5):
        sup.set_marker(aid, True)
    platform = _Platform(_acc(1), _acc(2), _acc(3), _acc(4), _acc(5, active=False), _acc(6, ok=False))
    calls = []
    # 2 já vivo (não relança); 3 falta (lança); 4 sem marcador mas vivo (derruba); 5 inativa com marcador e viva (derruba);
    # 6 checagem falhou e sem marcador (nada); 7 vivo sem conta (derruba)
    done = sup.reconcile(platform, in_process={1}, run=_fake_run(["bot", "bot-acc2", "bot-acc4", "bot-acc5", "bot-acc7"], calls))
    assert done == {"started": [3], "stopped": [4, 5, 7], "queued": [], "skipped": False}
    starts = [c for c in calls if c[0] == "bash"]
    assert len(starts) == 1 and starts[0][1].endswith("scripts/start_worker.sh") and starts[0][2] == "3"
    assert [c for c in calls if c[-1] == "quit"] == [["screen", "-S", f"bot-acc{n}", "-X", "quit"] for n in (4, 5, 7)]


def test_reconcile_keeps_worker_alive_when_only_the_check_failed(rt):
    sup.set_marker(2, True)
    calls = []
    done = sup.reconcile(_Platform(_acc(2, ok=False)), run=_fake_run(["bot-acc2"], calls))
    assert done["stopped"] == [] and done["started"] == []
    # e sem screen vivo, checagem falhando não lança
    done = sup.reconcile(_Platform(_acc(2, ok=False)), run=_fake_run([], calls))
    assert done["started"] == [] and not [c for c in calls if c[0] == "bash"]


def test_reconcile_respects_max_workers_and_queues_the_rest(rt, monkeypatch):
    monkeypatch.setattr(config, "MAX_WORKERS", 3, raising=False)
    for aid in (2, 3, 4, 5):
        sup.set_marker(aid, True)
    calls = []
    done = sup.reconcile(_Platform(*(_acc(a) for a in (2, 3, 4, 5))), run=_fake_run(["bot-acc2", "bot-acc3"], calls))
    assert done["started"] == [4] and done["queued"] == [5]
    # um quit libera vaga na mesma passagem
    calls = []
    sup.set_marker(2, False)
    done = sup.reconcile(_Platform(*(_acc(a) for a in (2, 3, 4, 5))), run=_fake_run(["bot-acc2", "bot-acc3", "bot-acc4"], calls))
    assert done == {"started": [5], "stopped": [2], "queued": [], "skipped": False}


def test_reconcile_launch_failure_is_a_warning_not_an_exception(rt, caplog):
    sup.set_marker(2, True)
    with caplog.at_level("WARNING"):
        done = sup.reconcile(_Platform(_acc(2)), run=_fake_run([], [], fail_start=True))
    assert done["started"] == [] and "conta 2 falhou" in caplog.text


def test_reconcile_skips_cycle_while_deploy_lock_is_fresh(rt):
    sup.set_marker(2, True)
    lock = rt / "deploy.lock"
    lock.write_text("1")
    calls = []
    assert sup.reconcile(_Platform(_acc(2)), run=_fake_run([], calls))["skipped"] is True and calls == []
    os.utime(lock, (time.time() - 700, time.time() - 700))   # lock esquecido por deploy abortado: ignora
    assert sup.reconcile(_Platform(_acc(2)), run=_fake_run([], calls))["started"] == [2]


def test_worker_state_covers_every_state(rt):
    sup.set_marker(2, True)
    assert sup.worker_state(_acc(1), set(), 5, in_process={1}) == "running"
    assert sup.worker_state(_acc(2), {2}, 5) == "running"
    assert sup.worker_state(_acc(2), set(), 5) == "starting"
    assert sup.worker_state(_acc(2), set(), 0) == "queued_full"
    assert sup.worker_state(_acc(3), set(), 5) == "disabled"
    assert sup.worker_state(_acc(2, ok=False), set(), 5) == "readonly"
    assert sup.worker_state(_acc(2, keys=False), set(), 5) == "readonly"


def test_set_marker_is_idempotent_and_reports_changes(rt):
    assert sup.set_marker(9, True) is True and os.path.exists(rt / "accounts" / "9" / "worker.enabled")
    assert sup.set_marker(9, True) is False
    assert sup.set_marker(9, False) is True and not os.path.exists(rt / "accounts" / "9" / "worker.enabled")
    assert sup.set_marker(9, False) is False
