"""Rajada do painel + tick do robô contra uma Bitget falsa com o limite real de all-position (5 consultas/s por conta)."""
import threading
import time
from types import SimpleNamespace

import pytest

from test_bitget_client import FakeHttp, _Resp
from test_dashboard import _dashboard_config, _login, _make_bot  # noqa: F401  (fixture autouse + helpers)
from trading_bot.infra import bitget_client as bg
from trading_bot.infra.bitget_client import BitgetConnection
from trading_bot.web import accounts, data

PATH = "/api/v2/mix/position/all-position"
ORDER = "/api/v2/mix/order/place-order"
LIMIT = 5


class LimitedBitget(FakeHttp):
    """`books` = posições por ACCESS-KEY; mais de LIMIT all-position em 1 s da mesma chave responde 429."""

    def __init__(self, latency=0.03):
        super().__init__()
        self.books, self.hits, self.refused, self.latency, self.down = {}, [], [], latency, False
        self.guard = threading.Lock()
        self.on_read = lambda: None

    def __call__(self, method, url, data=None, headers=None, timeout=None):
        if PATH not in url:
            return super().__call__(method, url, data=data, headers=headers, timeout=timeout)
        key, now = headers["ACCESS-KEY"], time.monotonic()
        with self.guard:
            busy = sum(1 for k, t in self.hits if k == key and now - t < 1.0) >= LIMIT
            self.hits.append((key, now))
            book = [dict(p) for p in self.books.get(key, [])]
        self.on_read()
        time.sleep(self.latency)
        if busy or self.down:
            self.refused.append(key)
            resp = _Resp({"code": "429", "msg": "Too Many Requests"})
            resp.status_code = 429
            return resp
        return _Resp({"code": "00000", "data": book})


def _row(symbol="ADAUSDT", side="long"):
    return {"symbol": symbol, "holdSide": side, "total": "30", "openPriceAvg": "0.49", "markPrice": "0.5", "unrealizedPL": "0.3", "leverage": "20"}


@pytest.fixture
def http(monkeypatch):
    fake = LimitedBitget()
    monkeypatch.setattr(bg.requests.Session, "request", lambda self, *a, **k: fake(*a, **k))
    fake.books["k1"] = [_row()]
    return fake


def _client(key="k1"):
    return BitgetConnection(credentials={"api_key": key, "api_secret": "s", "passphrase": "p"}, demo=False)


def _bot_client(monkeypatch):
    """Cliente do robô (chaves do .env): o único que envia ordem."""
    for name, value in (("KEY", "k1"), ("SECRET", "s"), ("PASSPHRASE", "p")):
        monkeypatch.setattr(bg.config, "BITGET_API_" + name if name != "PASSPHRASE" else "BITGET_PASSPHRASE", value, raising=False)
    return BitgetConnection(demo=False)


def _together(n, fn):
    gate, out = threading.Barrier(n), [None] * n

    def run(i):
        gate.wait()
        try:
            out[i] = fn()
        except Exception as exc:
            out[i] = exc
    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out


def test_panel_burst_does_not_refuse_the_robot(http):
    """28/12/26 17:34:51: 7 leituras do painel no mesmo segundo e o monitor do robô levou 429."""
    from trading_bot.web.app import create_app
    bot = _make_bot()
    bot.exchange = _client()
    app, _ = create_app(bot)
    clients = [app.test_client() for _ in range(7)]
    [_login(c) for c in clients]
    pool = iter(clients)
    pages = _together(7, lambda: next(pool).get("/api/live").status_code)
    for _ in range(3):                       # um tick: monitor, martingale, métricas
        bot.exchange.get_open_positions()    # levantaria BitgetApiError no 429
    assert pages == [200] * 7 and http.refused == [] and len(http.hits) == 4


def test_robot_always_reads_the_exchange(http):
    c = _client()
    c.get_recent_positions()
    for kw in ({}, {"force_refresh": True}):
        before = len(http.hits)
        c.get_open_positions(**kw)
        assert len(http.hits) == before + 1
    http.books["k1"] = []
    assert c.get_open_positions() == []


def test_panel_reuses_the_robot_read_and_expires(http, monkeypatch):
    c = _client()
    robot = c.get_open_positions()
    robot[0]["symbol"] = "ALTERADO"                                     # quem recebeu a lista não estraga a do painel
    assert [p["symbol"] for p in c.get_recent_positions()] == ["ADAUSDT"] and len(http.hits) == 1
    monkeypatch.setattr(bg, "RECENT_POSITIONS_S", 0.0)
    c.get_recent_positions()
    assert len(http.hits) == 2


def test_slow_panel_read_does_not_hold_the_robot(http):
    c, started, release = _client(), threading.Event(), threading.Event()
    http.on_read = lambda: (started.set(), release.wait(5))
    panel = threading.Thread(target=c.get_recent_positions)
    panel.start()
    assert started.wait(5)
    http.on_read = lambda: None
    assert c.get_open_positions()            # o painel segue preso na rede
    assert panel.is_alive()
    release.set()
    panel.join()


def test_order_invalidates_even_a_read_in_flight(http, monkeypatch):
    c, started, release = _bot_client(monkeypatch), threading.Event(), threading.Event()
    http.routes[("POST", ORDER)] = lambda q, b: http.books.update(k1=[]) or {"code": "00000", "data": {"orderId": "1"}}
    http.routes[("GET", "/api/v2/mix/order/detail")] = {"code": "00000", "data": {"priceAvg": "0.5", "baseVolume": "30", "state": "filled"}}
    assert c.get_recent_positions()
    http.on_read = lambda: (started.set(), release.wait(5))
    old = threading.Thread(target=c.get_open_positions)                  # leu antes do fechamento, responde depois
    old.start()
    assert started.wait(5)
    http.on_read = lambda: None
    assert c.place_market_order("ADAUSDT", "SELL", "LONG", 30)
    release.set()
    old.join()
    assert c.get_recent_positions() == []


def test_order_without_answer_also_invalidates(http, monkeypatch):
    c = _bot_client(monkeypatch)

    def lost(q, b):
        http.books["k1"] = []
        raise bg.requests.Timeout("a ordem entrou, a resposta não voltou")
    http.routes[("POST", ORDER)] = lost
    assert c.get_recent_positions()
    assert c.place_market_order("ADAUSDT", "SELL", "LONG", 30) is None
    assert c.get_recent_positions() == []
    assert sum(call["path"] == ORDER for call in http.calls) == 1        # ordem nunca é repetida


def test_error_is_not_an_empty_list_and_is_shared_by_the_burst(http, monkeypatch):
    c = _client()
    http.down = True
    out = _together(7, c.get_recent_positions)
    assert all(isinstance(e, bg.BitgetApiError) and e.code == "429" for e in out) and len(http.hits) == 1
    with pytest.raises(bg.BitgetApiError):
        c.get_open_positions()                                           # o robô não herda nada: tenta e vê o erro dele
    assert len(http.hits) == 2
    http.down = False
    c.get_open_positions()
    assert c.get_recent_positions()                                      # leitura boa do robô encerra a falha do painel


def test_accounts_never_share_positions(http):
    http.books["k2"] = [_row("BNBUSDT", "short")]
    one, two = _client("k1"), _client("k2")
    calls = iter([one, two] * 5)
    out = _together(10, lambda: [p["symbol"] for p in next(calls).get_recent_positions()])
    assert sorted(map(tuple, out)) == [("ADAUSDT",)] * 5 + [("BNBUSDT",)] * 5
    assert sorted(k for k, _ in http.hits) == ["k1", "k2"]


def test_worker_ack_invalidates_the_panel_client(http, monkeypatch, tmp_path):
    """Quem fecha é o worker (outro processo): o ack zera a leitura do cliente do painel."""
    w = accounts.WorkerAccount(_client(), str(tmp_path), 2)
    assert w.exchange_positions() and len(data._panel_positions(w.exchange)) == 1
    assert len(http.hits) == 1                                           # um poll = uma leitura, não duas
    http.books["k1"] = []
    monkeypatch.setattr(accounts.control_file, "append_command", lambda *a, **k: "c1")
    monkeypatch.setattr(accounts.control_file, "find_ack", lambda *a: {"ok": True})
    assert w.close_position_manual("ADAUSDT", side="LONG") is True
    assert w.exchange_positions() == {} and data._panel_positions(w.exchange) == []


def test_worker_ack_note_reaches_who_asked_for_the_close(monkeypatch, tmp_path):
    w = accounts.WorkerAccount(SimpleNamespace(invalidate_positions_cache=lambda: None), str(tmp_path), 2)
    monkeypatch.setattr(accounts.control_file, "append_command", lambda *a, **k: "c1")
    monkeypatch.setattr(accounts.control_file, "find_ack", lambda *a: {"ok": True, "note": "pode restar uma parte"})
    assert w.close_position_manual("ADAUSDT", side="LONG") == "pode restar uma parte"


def test_close_ack_waits_for_a_read_in_flight(monkeypatch, tmp_path):
    """Leitura começada antes do fechamento não pode regravar o cache depois do ack: a posição fechada reapareceria com o botão Fechar."""
    book, reading, go = [{"symbol": "ADAUSDT", "side": "LONG"}], threading.Event(), threading.Event()

    def get_open_positions():
        out = list(book)
        reading.set()
        go.wait(5)
        return out
    w = accounts.WorkerAccount(SimpleNamespace(get_open_positions=get_open_positions, invalidate_positions_cache=lambda: None), str(tmp_path), 2)
    monkeypatch.setattr(accounts.control_file, "append_command", lambda *a, **k: "c1")
    monkeypatch.setattr(accounts.control_file, "find_ack", lambda *a: {"ok": True})
    poll = threading.Thread(target=w.exchange_positions)
    poll.start()
    assert reading.wait(5)
    book.clear()                                                         # o worker fechou
    close = threading.Thread(target=w.close_position_manual, args=("ADAUSDT",), kwargs={"side": "LONG"})
    close.start()
    close.join(0.2)
    go.set()
    [t.join(5) for t in (poll, close)]
    assert w.exchange_positions() == {}
