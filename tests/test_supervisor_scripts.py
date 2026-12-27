"""Supervisor (fase 3, PR 3): update_server.sh sobe um screen bot-accN por
runtime/accounts/N/worker.enabled via run_bot_loop.sh, e a conta 1 continua igual.

Roda os scripts de verdade com screen/pgrep/pkill/python falsos no PATH (nada de
pip/pytest/processo real); cada chamada ao screen fica registrada em um arquivo.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPDATE_SERVER = PROJECT_ROOT / "scripts" / "update_server.sh"
RUN_BOT_LOOP = PROJECT_ROOT / "scripts" / "run_bot_loop.sh"
START_WORKER = PROJECT_ROOT / "scripts" / "start_worker.sh"


def _write_exec(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.parametrize("script", [UPDATE_SERVER, RUN_BOT_LOOP, START_WORKER])
def test_scripts_parse(script):
    subprocess.run(["bash", "-n", str(script)], check=True)


@pytest.fixture
def fake_env(tmp_path):
    """PROJECT_DIR isolado + binários falsos; devolve (env, screen_log)."""
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    screen_log = tmp_path / "screen.log"
    _write_exec(fakebin / "screen", f'printf "%s\\n" "$*" >> "{screen_log}"\n')
    # health check da conta 1 usa `pgrep -af` → vivo; stop_pattern usa `pgrep -f` → nada rodando.
    _write_exec(fakebin / "pgrep", '[[ "$1" == "-af" ]] && exit 0 || exit 1\n')
    _write_exec(fakebin / "pkill", "exit 0\n")
    python = _write_exec(fakebin / "python", "exit 0\n")
    (tmp_path / "requirements.txt").write_text("")
    env = {
        **os.environ,
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "PROJECT_DIR": str(tmp_path),
        "VENV_DIR": str(tmp_path),
        "PYTHON_BIN": str(python),
        "SKIP_GIT_PULL": "1",
        "SKIP_TESTS": "1",
        "HEALTHCHECK_TIMEOUT": "1",
    }
    return env, screen_log


def _run_update_server(env):
    return subprocess.run(
        ["bash", str(UPDATE_SERVER)], env=env, capture_output=True, text=True, timeout=60
    )


def _screen_starts(screen_log: Path):
    lines = screen_log.read_text().splitlines() if screen_log.exists() else []
    return [ln for ln in lines if ln.startswith("-dmS ")]


def test_no_worker_enabled_starts_only_account_1(fake_env, tmp_path):
    env, screen_log = fake_env
    (tmp_path / "runtime" / "accounts" / "2").mkdir(parents=True)  # dir sem marcador
    _write_exec(tmp_path / "bin" / "screen", f'[[ "$1" == "-ls" ]] && printf "\\t42.bot-acc2\\t(Detached)\\n"\nprintf "%s\\n" "$*" >> "{screen_log}"\n')
    res = _run_update_server(env)
    assert res.returncode == 0, res.stdout + res.stderr

    starts = _screen_starts(screen_log)
    assert len(starts) == 1
    assert starts[0].startswith("-dmS bot bash -lc ")
    assert "BOT_MODULE='trading_bot.core.bot'" in starts[0]
    assert "BOT_ARGS" not in starts[0]
    assert "-S 42.bot-acc2 -X quit" in screen_log.read_text()  # parado (pelo id exato), não relançado
    assert "Conta 2 sem worker.enabled" in res.stdout


def test_worker_enabled_starts_bot_acc2_via_wrapper(fake_env, tmp_path):
    env, screen_log = fake_env
    acc2 = tmp_path / "runtime" / "accounts" / "2"
    acc2.mkdir(parents=True)
    (acc2 / "worker.enabled").touch()
    (tmp_path / "runtime" / "accounts" / "1").mkdir()  # conta 1 nunca vira worker
    (tmp_path / "runtime" / "accounts" / "lixo").mkdir()
    res = _run_update_server(env)
    assert res.returncode == 0, res.stdout + res.stderr

    starts = _screen_starts(screen_log)
    assert [s.split()[1] for s in starts] == ["bot", "bot-acc2"]
    worker = starts[1]
    assert "BOT_MODULE='trading_bot.core.worker'" in worker
    assert "BOT_ARGS='2'" in worker
    assert f"RESTART_LOG='{acc2}/restart.log'" in worker
    assert f"'{tmp_path}/scripts/run_bot_loop.sh' >> '{acc2}/worker.out.log' 2>&1" in worker


def test_update_server_holds_deploy_lock_only_while_running(fake_env, tmp_path):
    env, screen_log = fake_env
    # o screen falso grava se o lock existia enquanto o deploy rodava
    _write_exec(tmp_path / "bin" / "screen", f'[[ -f "{tmp_path}/runtime/deploy.lock" ]] && echo LOCKED >> "{screen_log}"\nprintf "%s\\n" "$*" >> "{screen_log}"\n')
    res = _run_update_server(env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "LOCKED" in screen_log.read_text() and not (tmp_path / "runtime" / "deploy.lock").exists()


def test_start_worker_validates_n_and_is_idempotent(fake_env, tmp_path):
    env, screen_log = fake_env
    acc2 = tmp_path / "runtime" / "accounts" / "2"
    for bad in ("", "x", "1", "2; rm -rf /"):
        assert subprocess.run(["bash", str(START_WORKER), bad], env=env, capture_output=True, text=True).returncode == 2
    res = subprocess.run(["bash", str(START_WORKER), "2"], env=env, capture_output=True, text=True)
    assert res.returncode == 0 and acc2.is_dir()
    [start] = _screen_starts(screen_log)
    assert start.startswith("-dmS bot-acc2 bash -lc ") and "BOT_ARGS='2'" in start and f"RESTART_LOG='{acc2}/restart.log'" in start
    # screen já listado → não relança
    _write_exec(tmp_path / "bin" / "screen", f'[[ "$1" == "-ls" ]] && printf "\\t99.bot-acc2\\t(Detached)\\n"\nprintf "%s\\n" "$*" >> "{screen_log}"\n')
    res = subprocess.run(["bash", str(START_WORKER), "2"], env=env, capture_output=True, text=True)
    assert res.returncode == 0 and "já existe" in res.stdout and len(_screen_starts(screen_log)) == 1


def test_run_bot_loop_passes_module_and_args(tmp_path):
    # python falso grava os argumentos e mata o wrapper (senão o loop é infinito).
    args_file = tmp_path / "args.txt"
    python = _write_exec(tmp_path / "python", f'printf "%s\\n" "$@" > "{args_file}"\nkill $PPID\n')
    restart_log = tmp_path / "acc" / "restart.log"
    env = {
        **os.environ,
        "PROJECT_DIR": str(tmp_path),
        "PYTHON_BIN": str(python),
        "BOT_MODULE": "trading_bot.core.worker",
        "BOT_ARGS": "2",
        "RESTART_LOG": str(restart_log),
        "DIAG_PROCESS_PATTERN": "nunca-casa-com-nada-" + tmp_path.name,
    }
    subprocess.run(["bash", str(RUN_BOT_LOOP)], env=env, capture_output=True, timeout=30)
    assert args_file.read_text().split() == ["-m", "trading_bot.core.worker", "2"]
    assert "Iniciando bot" in restart_log.read_text()


def test_update_server_writes_resume_marker_before_stopping_and_only_for_enabled_workers(fake_env, tmp_path):
    env, screen_log = fake_env
    rt = tmp_path / "runtime"
    acc2, acc3 = rt / "accounts" / "2", rt / "accounts" / "3"
    acc2.mkdir(parents=True)
    acc3.mkdir(parents=True)
    (acc2 / "worker.enabled").touch()
    (acc3 / "deploy_resume.lock").write_text("1")   # conta desligada: marcador velho some, worker.enabled não nasce
    # o screen falso grava se o marcador da conta 1 já existia no Ctrl+C (antes de parar o bot)
    _write_exec(tmp_path / "bin" / "screen", f'[[ -f "{rt}/deploy_resume.lock" ]] && echo MARKED >> "{screen_log}"\nprintf "%s\\n" "$*" >> "{screen_log}"\n')
    res = _run_update_server(env)
    assert res.returncode == 0, res.stdout + res.stderr

    assert "MARKED" in screen_log.read_text()
    assert int((rt / "deploy_resume.lock").read_text()) > 0     # fica p/ o bot consumir no boot
    assert (acc2 / "deploy_resume.lock").exists()
    assert not (acc3 / "deploy_resume.lock").exists() and not (acc3 / "worker.enabled").exists()


def test_update_server_force_pause_leaves_no_resume_marker(fake_env, tmp_path):
    env, _ = fake_env
    rt = tmp_path / "runtime"
    acc2 = rt / "accounts" / "2"
    acc2.mkdir(parents=True)
    (acc2 / "worker.enabled").touch()
    (rt / "deploy_resume.lock").write_text("1")
    res = _run_update_server({**env, "FORCE_PAUSE": "true"})
    assert res.returncode == 0, res.stdout + res.stderr
    assert "FORCE_PAUSE ativo" in res.stdout
    assert not (rt / "deploy_resume.lock").exists() and not (acc2 / "deploy_resume.lock").exists()


def test_failed_deploy_removes_resume_markers(fake_env, tmp_path):
    env, _ = fake_env
    _write_exec(tmp_path / "bin" / "pgrep", "exit 1\n")   # bot nunca aparece → health check falha
    res = _run_update_server(env)
    assert res.returncode == 1
    assert not (tmp_path / "runtime" / "deploy_resume.lock").exists()
