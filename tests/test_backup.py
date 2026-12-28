"""scripts/backup.py e scripts/pull_backup.sh com dados fictícios: cópia de banco em uso, conteúdo do
pacote, restauração em pasta nova, retenção e falhas visíveis. O ssh é falso; nada sai da máquina."""
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
spec = importlib.util.spec_from_file_location("orbe_backup", SCRIPTS / "backup.py")
bk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bk)


def _db(path, rows, wal):
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.executemany("INSERT INTO t (v) VALUES (?)", [(f"linha {i}",) for i in range(rows)])
    conn.commit()
    return conn


@pytest.fixture
def runtime(tmp_path):
    """runtime/ fictício com os bancos ABERTOS (WAL ainda não descarregado, como na VM)."""
    rt = tmp_path / "runtime"
    acc = rt / "accounts" / "3"
    acc.mkdir(parents=True)
    conns = [_db(rt / "platform.db", 50, wal=False), _db(rt / "trades.prod.mainnet.db", 200, wal=True),
             _db(acc / "trades.prod.mainnet.db", 100, wal=True)]
    (rt / "bot_state.prod.mainnet.json").write_text('{"legs": {"A": 1}}')
    (acc / "bot_state.prod.mainnet.json").write_text('{"legs": {"B": 2}}')
    (acc / "control.json").write_text(json.dumps(
        {"new_cycles": False, "credits_since": "2026-01-01", "paused": False, "commands": [{"id": "x", "cmd": "close_all"}]}))
    (acc / "worker.enabled").touch()
    for fora in (rt / "platform.db.bak_x", rt / "trading_bot.prod.mainnet.log", rt / "deploy_resume.lock",
                 rt / ".env", acc / "deploy_resume.lock"):
        fora.write_text("fora")
    yield rt
    for conn in conns:
        conn.close()


def _rows(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT * FROM t").fetchall()
    finally:
        conn.close()


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "backup.py"), *map(str, args)], capture_output=True, text=True)


def test_backup_and_restore_round_trip(runtime, tmp_path):
    dest, new = tmp_path / "copias", tmp_path / "restaurado"
    done = _run("--runtime", runtime, "--dest", dest)
    assert done.returncode == 0 and "OK" in done.stdout, done.stderr
    [archive] = dest.iterdir()   # nenhum temporário sobra
    assert archive.stat().st_mode & 0o777 == 0o600 and dest.stat().st_mode & 0o777 == 0o700

    assert _run("--restore", archive, new).returncode == 0
    dbs = ["platform.db", "trades.prod.mainnet.db", "accounts/3/trades.prod.mainnet.db"]
    states = ["bot_state.prod.mainnet.json", "accounts/3/bot_state.prod.mainnet.json"]
    files = {str(p.relative_to(new)) for p in new.rglob("*") if p.is_file()}
    assert files == {*dbs, *states, "accounts/3/control.json", "accounts/3/worker.enabled"}
    for name in dbs:
        assert _rows(new / name) == _rows(runtime / name)
    for name in states:
        assert (new / name).read_bytes() == (runtime / name).read_bytes()
    # ordem pendente e "retomar" não são reexecutados
    assert json.loads((new / "accounts/3/control.json").read_text()) == {"new_cycles": False, "credits_since": "2026-01-01"}


def test_restore_refuses_folder_with_content(runtime, tmp_path):
    archive = bk.backup(runtime, tmp_path / "copias")
    before = (runtime / "platform.db").read_bytes()
    refused = _run("--restore", archive, runtime)
    assert refused.returncode == 1 and "FALHOU" in refused.stderr
    assert (runtime / "platform.db").read_bytes() == before


def test_locked_db_fails_instead_of_hanging(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(bk, "LOCK_TIMEOUT_S", 0.3)
    lock = sqlite3.connect(runtime / "platform.db", isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(TimeoutError):
            bk.backup(runtime, tmp_path / "copias")
    finally:
        lock.close()
    assert list((tmp_path / "copias").iterdir()) == []


@pytest.mark.parametrize("broken", ["accounts/3/trades.prod.mainnet.db", "bot_state.prod.mainnet.json", None])
def test_failure_is_visible_and_keeps_old_packages(runtime, tmp_path, broken):
    dest = tmp_path / "copias"
    dest.mkdir()
    old = dest / "orbe-backup-20200101-034000.tar.gz"
    old.write_text("antigo")
    if broken:
        for path in runtime.glob(f"{broken}*"):   # leva junto -wal e -shm: com eles o SQLite ainda recupera tudo
            path.unlink()
        (runtime / broken).write_text("isto não é um banco nem um JSON" * 100)
    else:
        (runtime / "platform.db").unlink()
    failed = _run("--runtime", runtime, "--dest", dest)
    assert failed.returncode == 1 and "FALHOU" in failed.stderr
    assert list(dest.iterdir()) == [old]


def test_prune_keeps_7_days_and_4_weeks_and_never_touches_other_files(tmp_path):
    last = datetime(2026, 12, 27, 3, 40)   # domingo
    for n in range(60):
        (tmp_path / f"orbe-backup-{last - timedelta(days=n):%Y%m%d-%H%M%S}.tar.gz").touch()
    others = [tmp_path / n for n in ("platform.db", "orbe-backup-manual.tar.gz", "x-orbe-backup-20200101-034000.tar.gz")]
    for path in others:
        path.touch()
    bk.prune(tmp_path)
    kept = sorted(p.name[12:20] for p in tmp_path.iterdir() if p not in others)
    assert kept == ["20261206", "20261213", "20261220", *(f"202612{d}" for d in range(21, 28))]
    assert all(p.exists() for p in others)
    assert bk.prune(tmp_path) == []


@pytest.mark.skipif(shutil.which("gpg") is None, reason="sem gpg")
def test_pull_encrypts_and_restores(runtime, tmp_path):
    vm, mac, fake_bin = tmp_path / "vm", tmp_path / "mac", tmp_path / "bin"
    archive = bk.backup(runtime, vm / "orbe_backups")
    fake_bin.mkdir()
    for name, body in (("ssh", 'cd "$FAKE_VM" && eval "${!#}"'), ("osascript", "exit 0")):
        (fake_bin / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (fake_bin / name).chmod(0o755)
    # caminho curto: o socket do gpg-agent não aceita os caminhos longos do tmp_path
    home = Path(subprocess.check_output(["mktemp", "-d", "/tmp/orbe-gpg.XXXXXX"], text=True).strip())
    env = {**os.environ, "GNUPGHOME": str(home), "FAKE_VM": str(vm), "PATH": f"{fake_bin}:{os.environ['PATH']}"}

    def pull():
        return subprocess.run(["bash", str(SCRIPTS / "pull_backup.sh"), "vm", "teste-orbe", str(mac)], env=env,
                              capture_output=True, text=True)
    try:
        assert pull().returncode == 1   # chave não existe: falha e não deixa cópia
        assert not list(mac.glob("orbe-backup-*"))
        subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-generate-key", "teste-orbe", "default", "default", "never"],
                       env=env, check=True, capture_output=True)
        done = pull()
        assert done.returncode == 0, done.stderr
        [copy] = mac.glob("orbe-backup-*")
        assert copy.name == f"{archive.name}.gpg" and copy.stat().st_mode & 0o777 == 0o600
        assert not tarfile.is_tarfile(copy)
        plain = subprocess.run(["gpg", "--batch", "--quiet", "--decrypt", str(copy)], env=env, check=True, capture_output=True).stdout
        assert plain == archive.read_bytes()
        assert pull().stdout == ""   # já trouxe: não repete
        os.utime(archive, (0, 0))
        stale = pull()
        assert stale.returncode == 1 and "2 dias" in stale.stderr
        assert copy.exists()
    finally:
        subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=env, capture_output=True)
        shutil.rmtree(home, ignore_errors=True)
