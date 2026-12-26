"""rollback_server.sh: encerra o standby órfão de um deploy interrompido antes de trocar o código, e nunca o motor
ativo. Os processos são `sleep` de verdade; pgrep/ps/flock são falsos, /proc é uma pasta."""

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_deploy_handoff_script import _fake_proc, _Orphan
from tests.test_supervisor_scripts import _write_exec

ROLLBACK = Path(__file__).resolve().parent.parent / "scripts" / "rollback_server.sh"
BOT = "python -m trading_bot.core.bot"
WORKER = "python -m trading_bot.core.worker 3"


@pytest.fixture
def rollback(tmp_path):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    _write_exec(fakebin / "pgrep", 'printf "%s\\n" $FAKE_PIDS\n')
    _write_exec(fakebin / "ps", 'if [[ "$2" == "ppid=" ]]; then echo "$FAKE_WRAPPER"; else echo "bash run_bot_loop.sh"; fi\n')
    _write_exec(fakebin / "flock", 'echo "$4" >> "$FAKE_LOG"; exit "${FAKE_FLOCK_RC:-75}"\n')
    project, backup = tmp_path / "proj", tmp_path / "backup"
    for d in (project / "runtime" / "accounts" / "3", backup / "scripts"):
        d.mkdir(parents=True)
    _write_exec(backup / "scripts" / "update_server.sh", 'echo "UPDATE git=$SKIP_GIT_PULL tests=$SKIP_TESTS"\n')
    procs = []

    def proc():
        procs.append(_Orphan())
        return procs[-1]

    def run(pids, wrapper, **extra):
        env = {**os.environ, "PATH": f"{fakebin}:{os.environ['PATH']}", "PROC_DIR": str(tmp_path / "proc"),
               "PROJECT_DIR": str(project), "BACKUP_DIR": str(backup), "FAKE_LOG": str(tmp_path / "flock.log"),
               "FAKE_PIDS": " ".join(str(p.pid) for p in pids), "FAKE_WRAPPER": str(wrapper.pid), **extra}
        env.pop("SKIP_TESTS", None)
        return subprocess.run(["bash", str(ROLLBACK)], env=env, capture_output=True, text=True, timeout=60)

    yield run, proc, project
    for p in procs:
        p.kill()


@pytest.mark.parametrize("cmd,rt", [(BOT, "runtime"), (WORKER, "runtime/accounts/3")])
def test_orphan_standby_is_stopped_and_the_active_engine_is_not(rollback, tmp_path, cmd, rt):
    run, proc, project = rollback
    engine, orphan, wrapper = proc(), proc(), proc()
    for p in (engine, orphan):   # o motor ativo também já foi standby: o ambiente inicial dele diz STANDBY=1
        _fake_proc(tmp_path, p.pid, cmd)
    (project / rt / "engine.lock").write_text(f"pid={engine.pid} started_at=x\n")
    res = run([engine, orphan], wrapper)
    assert res.returncode == 0, res.stdout + res.stderr
    assert engine.alive() and not orphan.alive() and not wrapper.alive()
    assert set((tmp_path / "flock.log").read_text().split()) == {str(project / rt / "engine.lock")}
    assert "UPDATE git=1 tests=1" in res.stdout


@pytest.mark.parametrize("case", ["lock livre", "sem flock", "dono morto", "dono desconhecido", "sem ambiente de standby"])
def test_without_proof_no_process_is_signaled(rollback, tmp_path, case):
    run, proc, project = rollback
    engine, suspect, wrapper = proc(), proc(), proc()
    _fake_proc(tmp_path, suspect.pid, BOT, standby=case != "sem ambiente de standby")
    if case == "dono morto":
        engine.kill()
    (project / "runtime" / "engine.lock").write_text("" if case == "dono desconhecido" else f"pid={engine.pid} started_at=x\n")
    rc = {"lock livre": "0", "sem flock": "127"}.get(case, "75")
    res = run([suspect], wrapper, FAKE_FLOCK_RC=rc)
    assert res.returncode == 0, res.stdout + res.stderr
    assert suspect.alive() and wrapper.alive()
