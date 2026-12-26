"""Lock de motor (etapa C do deploy): sem lock, sem ordem; dois processos nunca seguram o lock ao mesmo tempo."""

import fcntl
import os
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from trading_bot.core import engine_lock
from trading_bot.infra.bitget_client import BitgetConnection
from trading_bot.infra.binance_client import BinanceConnection

from tests.test_bitget_client import ADA, _make

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def no_lock():
    engine_lock.release()   # o conftest repõe no próximo teste
    yield


def _order_routes(conn):
    conn.http.routes[("POST", "/api/v2/mix/order/place-order")] = {"code": "00000", "data": {"orderId": "1"}}
    conn.http.routes[("GET", "/api/v2/mix/market/contracts")] = {"code": "00000", "data": [ADA]}


def _posts(conn):
    return [c for c in conn.http.calls if c["method"] != "GET"]


def test_bitget_without_lock_sends_no_order(monkeypatch, tmp_path, no_lock):
    conn = _make(monkeypatch, runtime_dir=tmp_path)
    _order_routes(conn)
    with pytest.raises(engine_lock.EngineLockNotHeld):
        conn._request("POST", "/api/v2/mix/order/place-order", body={"symbol": "ADAUSDT"})
    assert conn.place_market_order("ADAUSDT", "BUY", "LONG", 10) is None   # o caminho real engole o erro e loga
    assert conn.set_leverage("ADAUSDT", 5) is False and conn.set_hedge_mode() is False
    assert _posts(conn) == []
    conn._request("GET", "/api/v2/mix/market/contracts", auth=False)        # leitura segue livre

    engine_lock.acquire(str(tmp_path / "engine.lock"))
    conn._request("POST", "/api/v2/mix/order/place-order", body={"symbol": "ADAUSDT"})
    assert len(_posts(conn)) == 1


def test_bitget_readonly_client_of_other_account_never_writes(monkeypatch, tmp_path):
    assert engine_lock.held()
    _make(monkeypatch, runtime_dir=tmp_path)   # só p/ o mock de HTTP
    ro = BitgetConnection(credentials={"api_key": "k2", "api_secret": "s2", "passphrase": "p2"}, demo=True)
    with pytest.raises(engine_lock.EngineLockNotHeld, match="só-leitura"):
        ro._request("POST", "/api/v2/mix/order/place-order", body={"symbol": "ADAUSDT"})


def test_binance_write_calls_need_the_lock(no_lock):
    conn = BinanceConnection.__new__(BinanceConnection)
    calls = []

    def futures_create_order(**kw):
        calls.append(kw)

    with pytest.raises(engine_lock.EngineLockNotHeld):
        BinanceConnection._api_call(conn, "futures_create_order_market", futures_create_order, retry=False)
    assert calls == []


def test_lock_file_deleted_under_holder_revokes_writes(tmp_path, no_lock):
    path = str(tmp_path / "engine.lock")
    engine_lock.acquire(path)
    assert engine_lock.held()
    os.unlink(path)   # outro processo agora conseguiria um lock num arquivo novo: este para de escrever
    assert not engine_lock.held()
    with pytest.raises(engine_lock.EngineLockNotHeld):
        engine_lock.require_held("ordem")


def test_wait_stops_on_request_and_try_once_fails_while_other_process_holds(tmp_path, no_lock):
    path = str(tmp_path / "engine.lock")
    holder = _spawn_holder(path, tmp_path)
    try:
        assert engine_lock.acquire(path) is None
        started = time.monotonic()
        stops = iter([False, False, True])
        assert engine_lock.acquire(path, wait=True, should_stop=lambda: next(stops), poll_s=0.01) is None
        assert time.monotonic() - started < 2
        assert not engine_lock.held()
    finally:
        holder.terminate()
        holder.wait(10)
    assert engine_lock.acquire(path, wait=True, should_stop=lambda: True) is None   # parada pedida: nem tenta
    assert engine_lock.acquire(path, wait=True, poll_s=0.01) is not None   # dono morreu: o kernel soltou o lock


def _spawn_holder(path, tmp_path):
    ready = tmp_path / "holder.ready"
    code = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(PROJECT_ROOT)!r})
        from trading_bot.core import engine_lock
        assert engine_lock.acquire({path!r}) is not None
        open({str(ready)!r}, "w").close()
        time.sleep(60)
    """)
    proc = subprocess.Popen([sys.executable, "-c", code])
    deadline = time.monotonic() + 20
    while not ready.exists():
        assert proc.poll() is None and time.monotonic() < deadline, "holder não subiu"
        time.sleep(0.02)
    return proc


def test_processes_never_hold_the_lock_at_the_same_time(tmp_path):
    """3 processos disputam o lock com flock real (espera + release que apaga o arquivo): nunca 2 dentro."""
    path = str(tmp_path / "engine.lock")
    log = tmp_path / "log.txt"
    code = textwrap.dedent(f"""
        import os, sys, time
        sys.path.insert(0, {str(PROJECT_ROOT)!r})
        from trading_bot.core import engine_lock
        fd = os.open({str(log)!r}, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        for _ in range(15):
            engine_lock.acquire({path!r}, wait=True, poll_s=0.001)
            os.write(fd, f"IN {{os.getpid()}}\\n".encode())
            time.sleep(0.003)
            os.write(fd, f"OUT {{os.getpid()}}\\n".encode())
            engine_lock.release()
    """)
    procs = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(3)]
    for p in procs:
        assert p.wait(60) == 0
    lines = log.read_text().split("\n")[:-1]
    assert len(lines) == 3 * 15 * 2
    for enter, leave in zip(lines[::2], lines[1::2]):
        assert enter.startswith("IN ") and leave == "OUT " + enter[3:]


def test_lock_is_per_account_runtime_dir_not_per_network():
    from trading_bot.core.config import config
    if os.getenv("TRADING_BOT_LOCK_FILE_NAME"):
        pytest.skip("nome do lock sobrescrito no ambiente")
    assert config.LOCK_FILE_NAME == "engine.lock"
    assert config.LOCK_FILE_PATH == os.path.join(config.RUNTIME_DIR, "engine.lock")


@pytest.mark.skipif(not shutil.which("flock"), reason="flock(1) do util-linux (VM/CI Linux)")
def test_update_server_probe_sees_the_python_lock(tmp_path, no_lock):
    """update_server.sh usa `flock -n -E 75` para saber se o antigo segura o lock: mesmo flock(2) do bot."""
    path = tmp_path / "engine.lock"
    probe = ["flock", "-n", "-E", "75", str(path), "true"]
    assert subprocess.run(probe).returncode == 0
    engine_lock.acquire(str(path))
    assert subprocess.run(probe).returncode == 75


def test_legacy_lock_is_retaken_when_the_old_engine_deletes_the_file(tmp_path, no_lock):
    """O código antigo solta o flock e apaga o arquivo ao sair: um lock no arquivo apagado não exclui ninguém."""
    path = tmp_path / "trading_bot.prod.mainnet.lock"
    old = open(path, "a+")
    fcntl.flock(old.fileno(), fcntl.LOCK_EX)
    engine_lock.acquire(str(tmp_path / "engine.lock"))

    def old_engine_leaves():
        path.unlink()
        old.close()

    t = threading.Timer(0.3, old_engine_leaves)
    t.start()
    assert engine_lock.acquire_legacy([str(path)], timeout_s=5) is True
    t.join()
    with open(path) as other, pytest.raises(BlockingIOError):
        fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    engine_lock.release()


def test_legacy_name_as_the_engine_lock_does_not_block_itself(tmp_path, no_lock):
    path = str(tmp_path / "trading_bot.prod.mainnet.lock")   # TRADING_BOT_LOCK_FILE_NAME
    engine_lock.acquire(path)
    assert engine_lock.acquire_legacy([path], timeout_s=0.2) is True
