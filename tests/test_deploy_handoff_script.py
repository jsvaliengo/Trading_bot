"""update_server.sh, troca sem buraco (etapa C): sobe o novo em standby, espera standby.ready, só então para
o antigo; sem "pronto" no prazo encerra o standby e cai no caminho antigo. Processos antigo/wrapper/standby
são `sleep` de verdade (kill real); screen/pgrep/pkill/ps são falsos e registram as chamadas."""

import os
import re
import signal
import subprocess

import pytest

from tests.test_supervisor_scripts import UPDATE_SERVER, _screen_starts, _write_exec

FAKE_SCREEN = r'''
fake_proc() { mkdir -p "$PROC_DIR/$1"; printf 'TRADING_BOT_STANDBY=1\0' > "$PROC_DIR/$1/environ"; printf '%s' "$2" | tr ' ' '\0' > "$PROC_DIR/$1/cmdline"; }
printf "%s\n" "$*" >> "$FAKE_LOG"
S="$FAKE_LOG.sessions"; touch "$S"
case "$1" in
  -ls|-list) while read -r id; do printf "\t%s\t(Detached)\n" "$id"; done < "$S"; exit 0 ;;
  -dmS) echo "$RANDOM.$2" >> "$S" ;;
  -S) if [[ "$4" == quit ]]; then grep -vx "$2" "$S" > "$S.t"; mv "$S.t" "$S"; fi
      if [[ "$4" == sessionname ]]; then grep -vx "$2" "$S" > "$S.t"; echo "${2%%.*}.$5" >> "$S.t"; mv "$S.t" "$S"; fi ;;
esac
if [[ "$1" == "-dmS" && "$2" == *-next ]]; then
  kill -0 "${FAKE_OLD_PID:-999999}" 2>/dev/null && echo "OLD_ALIVE_AT_STANDBY $2" >> "$FAKE_LOG"
  [[ "$FAKE_STANDBY" == "ready" ]] || exit 0
  [[ -n "${FAKE_DEPLOY_LOCK_AT_STANDBY:-}" ]] && cat "$FAKE_RT/deploy.lock" > "$FAKE_DEPLOY_LOCK_AT_STANDBY"
  rt="$FAKE_RT"; old="${FAKE_OLD_PID:-999999}"; cmd="python -m trading_bot.core.bot"
  if [[ "$2" =~ ^bot-acc([0-9]+)-next$ ]]; then
    rt="$FAKE_RT/accounts/${BASH_REMATCH[1]}"; old="${FAKE_OLD_WORKER_PID:-999999}"
    cmd="python -m trading_bot.core.worker ${BASH_REMATCH[1]}"
  fi
  (
    me="$(sh -c 'echo $PPID')"   # pid deste subshell (bash 3.2 do macOS não tem BASHPID)
    echo "$me" >> "$FAKE_PIDS"
    fake_proc "$me" "$cmd"
    echo "$me" > "$rt/standby.ready.tmp" && mv "$rt/standby.ready.tmp" "$rt/standby.ready"
    while kill -0 "$old" 2>/dev/null; do sleep 0.1; done   # espera o lock (o antigo sair)
    rm -f "$rt/standby.ready"
    echo "TAKEOVER $2" >> "$FAKE_LOG"
    sleep 60
  ) >/dev/null 2>&1 &
fi
'''

FAKE_PGREP = r'''
if [[ "$1" == "-af" ]]; then [[ "${FAKE_HC:-ok}" == "ok" ]]; exit; fi
pat="$2"
[[ -n "${FAKE_PGREP_EXTRA:-}" && "$pat" == *core\\.bot* ]] && echo "$FAKE_PGREP_EXTRA"
if [[ "$pat" == *core\\.bot* ]] && kill -0 "${FAKE_OLD_PID:-999999}" 2>/dev/null; then echo "$FAKE_OLD_PID"; exit 0; fi
if [[ "$pat" == *core\\.worker* ]] && kill -0 "${FAKE_OLD_WORKER_PID:-999999}" 2>/dev/null; then echo "$FAKE_OLD_WORKER_PID"; exit 0; fi
exit 1
'''

FAKE_PKILL = r'''
pat="${@: -1}"
[[ "$pat" == *core\\.bot* ]] && kill "${FAKE_OLD_PID:-999999}" 2>/dev/null
[[ "$pat" == *core\\.worker* ]] && kill "${FAKE_OLD_WORKER_PID:-999999}" 2>/dev/null
exit 0
'''

FAKE_FLOCK = r'''
# flock -n -E 75 <arquivo> true: 75 = conflito (antigo segura o lock de motor)
echo "flock $*" >> "$FAKE_LOG"
[[ -n "${FAKE_CLOBBER_DEPLOY_LOCK:-}" ]] && echo 0 > "$FAKE_RT/deploy.lock"
[[ "$FAKE_LOCK" == "free" ]] && exit 0
exit 75
'''

FAKE_PS = r'''
# ps -o ppid= -p PID | ps -o args= -p PID
if [[ "$2" == "ppid=" ]]; then
  [[ -f "$FAKE_LOG.ppids" ]] && awk -v p="$4" '$1 == p {print " " $2; found=1} END {exit !found}' "$FAKE_LOG.ppids" && exit 0
  [[ "$4" == "${FAKE_OLD_PID:-x}" ]] && echo " ${FAKE_WRAPPER_PID:-}"
  [[ "$4" == "${FAKE_OLD_WORKER_PID:-x}" ]] && echo " ${FAKE_WORKER_WRAPPER_PID:-}"
  exit 0
fi
echo "bash /home/ubuntu/trading_bot/scripts/run_bot_loop.sh"
'''


class _Orphan:
    """`sleep` neto (o pai sai na hora): o init o recolhe ao morrer, como o bot cujo wrapper já saiu.
    Filho direto do pytest viraria zumbi e `kill -0` continuaria vendo."""

    def __init__(self):
        self.pid = int(subprocess.run(["bash", "-c", "sleep 120 >/dev/null 2>&1 & echo $!"],
                                      capture_output=True, text=True, check=True).stdout)

    def alive(self):
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return False
        return True

    def kill(self):
        if self.alive():
            os.kill(self.pid, signal.SIGKILL)


@pytest.fixture
def deploy(tmp_path):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    for name, body in (("screen", FAKE_SCREEN), ("pgrep", FAKE_PGREP), ("pkill", FAKE_PKILL), ("ps", FAKE_PS), ("flock", FAKE_FLOCK)):
        _write_exec(fakebin / name, body)
    python = _write_exec(fakebin / "python", "exit 0\n")
    (tmp_path / "requirements.txt").write_text("")
    rt = tmp_path / "runtime"
    rt.mkdir()
    procs = []

    def proc():
        p = _Orphan()
        procs.append(p)
        return p

    env = {
        **os.environ,
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "PROJECT_DIR": str(tmp_path), "VENV_DIR": str(tmp_path), "PYTHON_BIN": str(python),
        "SKIP_GIT_PULL": "1", "SKIP_TESTS": "1", "HEALTHCHECK_TIMEOUT": "1",
        "BOT_STOP_GRACE": "5", "STANDBY_READY_TIMEOUT": "10", "STANDBY_TAKEOVER_TIMEOUT": "5",
        "FAKE_LOG": str(tmp_path / "screen.log"), "FAKE_PIDS": str(tmp_path / "standby.pids"),
        "FAKE_RT": str(rt), "FAKE_STANDBY": "ready", "PROC_DIR": str(tmp_path / "proc"),
    }

    def run(**extra):
        return subprocess.run(["bash", str(UPDATE_SERVER)], env={**env, **extra}, capture_output=True,
                              text=True, timeout=90)

    yield run, proc, tmp_path
    for p in procs:
        p.kill()
    pids = tmp_path / "standby.pids"
    for pid in (pids.read_text().split() if pids.exists() else []):
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass


def _fake_proc(tmp_path, pid, cmdline, standby=True):
    d = tmp_path / "proc" / str(pid)
    d.mkdir(parents=True)
    (d / "environ").write_bytes(b"TRADING_BOT_STANDBY=1\0" if standby else b"HOME=/x\0")
    (d / "cmdline").write_bytes(cmdline.replace(" ", "\0").encode())


def _log(tmp_path):
    return (tmp_path / "screen.log").read_text()


def test_account_1_hands_off_only_after_standby_is_ready(deploy):
    run, proc, tmp_path = deploy
    old, wrapper = proc(), proc()
    res = run(FAKE_OLD_PID=str(old.pid), FAKE_WRAPPER_PID=str(wrapper.pid))
    out = res.stdout + res.stderr
    assert res.returncode == 0, out

    log = _log(tmp_path)
    [start] = _screen_starts(tmp_path / "screen.log")                 # nenhum "parar e subir"
    assert start.startswith("-dmS bot-next bash -lc TRADING_BOT_STANDBY=1 PROJECT_DIR=")
    assert "OLD_ALIVE_AT_STANDBY bot-next" in log                       # antigo operava enquanto o novo aquecia
    assert not old.alive() and not wrapper.alive()        # antigo + wrapper parados por pid
    assert log.index("OLD_ALIVE_AT_STANDBY") < log.index("TAKEOVER bot-next")
    assert re.search(r"^-S \d+\.bot-next -X sessionname bot$", log, re.M)
    assert not re.search(r"^-S bot\S* -X", log, re.M)                 # sempre pelo id exato pid.nome
    assert re.findall(r"\d+\.(\S+)", (tmp_path / "screen.log.sessions").read_text()) == ["bot"]
    assert "standby pronto" in out and "assumiu a conta" in out
    assert (tmp_path / "runtime" / "deploy_resume.lock").exists()     # o novo consome ao pegar o lock


def test_standby_not_ready_is_killed_and_falls_back_to_stop_and_start(deploy):
    run, proc, tmp_path = deploy
    old, wrapper = proc(), proc()
    res = run(FAKE_OLD_PID=str(old.pid), FAKE_WRAPPER_PID=str(wrapper.pid), FAKE_STANDBY="never",
              STANDBY_READY_TIMEOUT="1")
    out = res.stdout + res.stderr
    assert res.returncode == 0, out

    log = _log(tmp_path)
    assert "não ficou pronto" in out
    quit = re.search(r"^-S \d+\.bot-next -X quit$", log, re.M)
    assert quit and quit.start() < log.index("-dmS bot bash -lc PROJECT_DIR=")   # standby fora antes
    assert [s.split()[1] for s in _screen_starts(tmp_path / "screen.log")] == ["bot-next", "bot"]
    assert not old.alive()                                       # caminho antigo parou o antigo
    assert not (tmp_path / "runtime" / "standby.ready").exists()


def test_no_running_bot_starts_normally_without_standby(deploy):
    run, _, tmp_path = deploy
    res = run()
    assert res.returncode == 0, res.stdout + res.stderr
    assert [s.split()[1] for s in _screen_starts(tmp_path / "screen.log")] == ["bot"]


def test_old_process_without_engine_lock_never_gets_a_standby(deploy):
    """1º deploy desta versão: o antigo segura o lock por rede, engine.lock está livre; standby operaria junto."""
    run, proc, tmp_path = deploy
    old = proc()
    res = run(FAKE_OLD_PID=str(old.pid), FAKE_LOCK="free")
    out = res.stdout + res.stderr
    assert res.returncode == 0, out
    assert "sem o lock de motor engine.lock" in out
    assert f"-n -E 75 {tmp_path}/runtime/engine.lock true" in _log(tmp_path)
    assert [s.split()[1] for s in _screen_starts(tmp_path / "screen.log")] == ["bot"] and not old.alive()


def test_handoff_disabled_keeps_old_path(deploy):
    run, proc, tmp_path = deploy
    old = proc()
    res = run(FAKE_OLD_PID=str(old.pid), STANDBY_HANDOFF="false")
    assert res.returncode == 0, res.stdout + res.stderr
    assert [s.split()[1] for s in _screen_starts(tmp_path / "screen.log")] == ["bot"]


def test_stale_waiting_standby_from_aborted_deploy_is_cleared_first(deploy):
    run, proc, tmp_path = deploy
    stale = proc()
    _fake_proc(tmp_path, stale.pid, "python -m trading_bot.core.bot")
    (tmp_path / "runtime" / "standby.ready").write_text(f"{stale.pid}\n")
    (tmp_path / "screen.log.sessions").write_text("777.bot-next\n777.bot-nextX\n")
    res = run()
    out = res.stdout + res.stderr
    assert res.returncode == 0, out
    assert "Standby de deploy anterior" in out and not stale.alive()
    assert "-S 777.bot-next -X quit" not in _log(tmp_path)   # sem screen "bot" ao lado: o -next ganha o nome
    assert "-S 777.bot-next -X sessionname bot" in _log(tmp_path)


def test_worker_hands_off_one_account_and_never_touches_worker_enabled(deploy):
    run, proc, tmp_path = deploy
    acc2, acc3 = tmp_path / "runtime" / "accounts" / "2", tmp_path / "runtime" / "accounts" / "3"
    acc2.mkdir(parents=True)
    acc3.mkdir(parents=True)
    (acc2 / "worker.enabled").touch()
    old_w, wrapper_w = proc(), proc()
    res = run(FAKE_OLD_WORKER_PID=str(old_w.pid), FAKE_WORKER_WRAPPER_PID=str(wrapper_w.pid))
    out = res.stdout + res.stderr
    assert res.returncode == 0, out

    starts = _screen_starts(tmp_path / "screen.log")
    assert [s.split()[1] for s in starts] == ["bot", "bot-acc2-next"]   # conta 1 sem processo: sobe normal
    assert "TRADING_BOT_STANDBY=1 PROJECT_DIR=" in starts[1] and "BOT_ARGS='2'" in starts[1]
    assert not old_w.alive() and not wrapper_w.alive()
    log = _log(tmp_path)
    assert re.search(r"^-S \d+\.bot-acc2-next -X sessionname bot-acc2$", log, re.M) and "TAKEOVER bot-acc2-next" in log
    assert (acc2 / "worker.enabled").exists() and not (acc3 / "worker.enabled").exists()
    assert (acc2 / "deploy_resume.lock").exists()


def test_start_worker_standby_uses_next_screen_and_normal_start_respects_it(deploy, tmp_path):
    from tests.test_supervisor_scripts import START_WORKER
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "PROJECT_DIR": str(tmp_path),
           "FAKE_LOG": str(tmp_path / "screen.log"), "FAKE_STANDBY": "never"}
    res = subprocess.run(["bash", str(START_WORKER), "2"], env={**env, "WORKER_STANDBY": "1"},
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    [start] = _screen_starts(tmp_path / "screen.log")
    assert start.startswith("-dmS bot-acc2-next bash -lc TRADING_BOT_STANDBY=1 ")
    # standby vivo em bot-acc2-next: o supervisor (start normal) não sobe um segundo worker
    _write_exec(tmp_path / "bin" / "screen", f'[[ "$1" == "-ls" ]] && printf "\\t9.bot-acc2-next\\t(Detached)\\n"\nprintf "%s\\n" "$*" >> "{tmp_path}/screen.log"\n')
    res = subprocess.run(["bash", str(START_WORKER), "2"], env=env, capture_output=True, text=True)
    assert "já existe" in res.stdout and len(_screen_starts(tmp_path / "screen.log")) == 1


def test_wrapper_restart_does_not_inherit_standby(tmp_path):
    from tests.test_supervisor_scripts import RUN_BOT_LOOP
    seen = tmp_path / "seen.txt"
    python = _write_exec(tmp_path / "python", f'echo "${{TRADING_BOT_STANDBY:-}}" >> "{seen}"\n'
                         f'[[ $(wc -l < "{seen}") -ge 2 ]] && kill $PPID\nexit 1\n')
    env = {**os.environ, "PROJECT_DIR": str(tmp_path), "PYTHON_BIN": str(python), "BACKOFF_BASE": "0",
           "TRADING_BOT_STANDBY": "1", "RESTART_LOG": str(tmp_path / "restart.log"),
           "DIAG_PROCESS_PATTERN": "nunca-casa-com-nada-" + tmp_path.name}
    subprocess.run(["bash", str(RUN_BOT_LOOP)], env=env, capture_output=True, timeout=30)
    assert seen.read_text().splitlines() == ["1", ""]


def test_ready_pid_not_confirmed_as_standby_is_never_signaled(deploy):
    run, proc, tmp_path = deploy
    stranger = proc()                                  # pid reaproveitado por outro processo qualquer
    _fake_proc(tmp_path, stranger.pid, "python -m trading_bot.core.bot", standby=False)
    other = proc()                                     # standby, mas de outro módulo/conta
    _fake_proc(tmp_path, other.pid, "python -m trading_bot.core.worker 2")
    for victim in (stranger, other):
        (tmp_path / "runtime" / "standby.ready").write_text(f"{victim.pid}\n")
        res = run()
        assert res.returncode == 0, res.stdout + res.stderr
        assert "não é um standby desta conta" in res.stdout and victim.alive()
        assert not (tmp_path / "runtime" / "standby.ready").exists()


def test_duplicate_next_screen_next_to_live_screen_is_closed(deploy):
    run, proc, tmp_path = deploy
    dup = proc()
    _fake_proc(tmp_path, dup.pid, "python -m trading_bot.core.bot")
    (tmp_path / "screen.log.sessions").write_text("777.bot\n888.bot-next\n")
    (tmp_path / "screen.log.ppids").write_text(f"{dup.pid} 888\n")
    owner = proc()
    (tmp_path / "runtime" / "engine.lock").write_text(f"pid={owner.pid} started_at=x\n")
    res = run(FAKE_PGREP_EXTRA=str(dup.pid))
    out = res.stdout + res.stderr
    assert "Screen bot-next duplicado" in out and not dup.alive() and owner.alive()
    assert "-S 888.bot-next -X quit" in _log(tmp_path)


def test_next_screen_holding_the_lock_owner_is_left_alone(deploy):
    run, proc, tmp_path = deploy
    owner = proc()
    _fake_proc(tmp_path, owner.pid, "python -m trading_bot.core.bot")   # assumiu como standby e não foi renomeado
    (tmp_path / "screen.log.sessions").write_text("777.bot\n888.bot-next\n")
    (tmp_path / "screen.log.ppids").write_text(f"{owner.pid} 888\n")
    (tmp_path / "runtime" / "engine.lock").write_text(f"pid={owner.pid} started_at=x\n")
    res = run(FAKE_PGREP_EXTRA=str(owner.pid), STANDBY_HANDOFF="false")
    out = res.stdout + res.stderr
    assert "pode conter o dono do lock" in out and owner.alive()
    assert "-S 888.bot-next -X quit" not in _log(tmp_path)


def test_handoff_renews_deploy_lock_and_failed_deploy_keeps_marker_of_signaled_account(deploy):
    run, proc, tmp_path = deploy
    old, wrapper = proc(), proc()
    seen = tmp_path / "deploy_lock_at_standby"
    res = run(FAKE_OLD_PID=str(old.pid), FAKE_WRAPPER_PID=str(wrapper.pid), FAKE_CLOBBER_DEPLOY_LOCK="1",
              FAKE_DEPLOY_LOCK_AT_STANDBY=str(seen), FAKE_HC="fail")
    assert res.returncode == 1                                         # health check falhou depois do handoff
    assert int(seen.read_text()) > 0                                   # renovado antes de subir o standby
    assert (tmp_path / "runtime" / "deploy_resume.lock").exists()     # antigo já levou SIGTERM: marcador fica


def test_old_path_ctrl_c_targets_exact_screen_id(deploy):
    run, proc, tmp_path = deploy
    (tmp_path / "screen.log.sessions").write_text("5.bot\n6.bot-acc2\n")
    res = run(STANDBY_HANDOFF="false")
    assert res.returncode == 0, res.stdout + res.stderr
    log = _log(tmp_path)
    assert "-S 5.bot -X stuff" in log and "-S 5.bot -X quit" in log and "-S 6.bot-acc2" not in log
