"""Consumo da Bitget por minuto: contagem por processo (infra/bitget_usage.py), soma, níveis, aviso e acesso (web/api_usage.py)."""
import json
import logging
import threading
import time
from collections import deque
from types import SimpleNamespace

import pytest
import requests

from tests.test_dashboard import _dashboard_config, _login, _worker_account  # noqa: F401  (fixture autouse)
from trading_bot.core.config import config
from trading_bot.infra import bitget_usage
from trading_bot.infra.bitget_client import BitgetConnection
from trading_bot.web import api_usage, webpush


@pytest.fixture(autouse=True)
def clock(monkeypatch, tmp_path):
    t = {"now": 1000.0}
    monkeypatch.setattr(bitget_usage, "_clock", lambda: t["now"])
    monkeypatch.setattr(bitget_usage, "_calls", deque())
    monkeypatch.setattr(bitget_usage, "_refused", deque())
    monkeypatch.setattr(bitget_usage, "_state", {"refused_at": None, "failed": False})
    monkeypatch.setattr(bitget_usage, "_logged", {})
    monkeypatch.setattr(api_usage, "_announced", {"rank": 0})
    monkeypatch.setattr(config, "RUNTIME_DIR", str(tmp_path), raising=False)
    return t


def _resp(status=200, headers=None):
    return SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: {"code": "00000", "data": {}})


def _worker_file(tmp_path, account, rpm, refused=0, age=0.0, refused_at=None):
    d = tmp_path / "accounts" / str(account)
    d.mkdir(parents=True, exist_ok=True)
    (d / bitget_usage.FILE).write_text(json.dumps({"at": time.time() - age, "rpm": rpm, "refused": refused, "refused_at": refused_at}))


def test_window_is_sixty_seconds(clock):
    for _ in range(3):
        bitget_usage.send(_resp)
    clock["now"] += 59
    bitget_usage.send(_resp)
    assert bitget_usage.snapshot()["rpm"] == 4
    clock["now"] += 1
    assert bitget_usage.snapshot()["rpm"] == 1   # sem pedido novo a janela também anda
    clock["now"] += 60
    assert bitget_usage.snapshot()["rpm"] == 0


def test_counts_failed_attempt_and_reraises():
    def boom():
        raise ConnectionError("sem rede")
    with pytest.raises(ConnectionError):
        bitget_usage.send(boom)
    assert bitget_usage.snapshot()["rpm"] == 1


def test_client_counts_retry_and_works_without_header(monkeypatch):
    """GET que falha e repete = 2 consultas; resposta sem x-mbx-used-remain-limit não muda nada."""
    client = BitgetConnection(credentials={"api_key": "k", "api_secret": "s", "passphrase": "p"}, demo=False)
    answers = [requests.ConnectionError("caiu"), _resp()]

    def request(*a, **k):
        out = answers.pop(0)
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(client.session, "request", request)
    monkeypatch.setattr("trading_bot.infra.bitget_client.time.sleep", lambda s: None)
    assert client._request("GET", "/x") == {}
    assert bitget_usage.snapshot()["rpm"] == 2


def test_429_is_counted_and_logged_once_per_minute(clock, caplog):
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            bitget_usage.send(_resp, 429)
    snap = bitget_usage.snapshot()
    assert (snap["rpm"], snap["refused"]) == (3, 3) and snap["refused_at"] == pytest.approx(time.time(), abs=5)
    assert caplog.text.count("429") == 1
    clock["now"] += 61
    assert bitget_usage.snapshot()["refused"] == 0 and bitget_usage.snapshot()["refused_at"]


def test_429_names_each_refused_route_without_query(caplog):
    base = "https://api.bitget.com/api/v2/mix"
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            bitget_usage.send(lambda *a, **k: _resp(429), "GET", f"{base}/position/all-position?marginCoin=SEGREDO", headers={"ACCESS-SIGN": "SEGREDO"})
            bitget_usage.send(lambda *a, **k: _resp(429), f"{base}/market/account-long-short", params={"symbol": "SEGREDO"})
    assert [r.getMessage().split(" em ")[1].split(";")[0] for r in caplog.records] == [
        "/api/v2/mix/position/all-position", "/api/v2/mix/market/account-long-short"]
    assert "SEGREDO" not in caplog.text


def test_broken_meter_never_breaks_the_request(monkeypatch, caplog):
    monkeypatch.setattr(bitget_usage, "_calls", None)
    monkeypatch.setattr(bitget_usage, "_refused", None)
    with caplog.at_level(logging.WARNING):
        assert [bitget_usage.send(_resp, 429).status_code for _ in range(3)] == [429] * 3
    assert caplog.text.count("Medição") == 1


def test_thread_safe():
    ts = [threading.Thread(target=lambda: [bitget_usage.send(_resp) for _ in range(500)]) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert bitget_usage.snapshot()["rpm"] == 4000


def test_overview_sums_panel_and_fresh_workers(tmp_path):
    bitget_usage.send(_resp)
    bitget_usage.write(str(_mkdir(tmp_path / "accounts" / "2")))   # o que o worker publica é o que o painel lê
    _worker_file(tmp_path, 3, 190, refused=2, refused_at=123.0)
    _worker_file(tmp_path, 4, 5000, age=120)                       # robô parado: não soma
    _mkdir(tmp_path / "accounts" / "5").joinpath(bitget_usage.FILE).write_text("{quebrado")
    u = api_usage.overview(running={2, 3, 5})
    assert (u["rpm"], u["accounts"], u["missing"], u["refused"], u["refused_at"]) == (192, 3, 1, 2, 123.0)
    assert (u["level"], u["pct"], u["blocked"]) == ("ok", 3.2, False)


def _mkdir(path):
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize("rpm,refused,level", [(3599, 0, "ok"), (3600, 0, "warn"), (4799, 0, "warn"), (4800, 0, "bad"),
                                               (700, 4, "ok"), (100, 50, "bad"), (4, 4, "ok")])
def test_levels(tmp_path, rpm, refused, level):
    _worker_file(tmp_path, 2, rpm, refused)
    assert api_usage.overview()["level"] == level


def test_alert_only_when_level_rises_and_rearms_below_fifty(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(webpush, "notify_admins", lambda platform, body, tag, url: sent.append((body, url)))

    def at(rpm):
        _worker_file(tmp_path, 2, rpm)
        return api_usage.check(None)
    assert [at(r) for r in (700, 3700, 3700, 3500, 3700, 4900, 3700, 4900)] == [False, True, False, False, False, True, False, False]
    assert at(2900) is False and at(3700) is True
    assert len(sent) == 3 and "3700 de 6000 consultas por minuto (62%)" in sent[0][0] and sent[0][1] == "/#clients"


def test_only_admin_receives_usage(monkeypatch, tmp_path):
    app, maria, *_ = _worker_account(monkeypatch, tmp_path)
    r = maria.get("/api/admin/clients")
    assert r.status_code == 403 and "rpm" not in r.get_data(as_text=True)
    for path in ("/api/live", "/api/snapshot", "/api/me", "/api/accounts"):
        assert "rpm" not in maria.get(path).get_data(as_text=True)
    assert 'id="api-usage"' not in maria.get("/").get_data(as_text=True)
    assert app.test_client().get("/api/admin/clients").status_code in (302, 401)
    admin = app.test_client()
    _login(admin)
    assert {"rpm", "limit", "pct", "accounts", "level", "message"} <= set(admin.get("/api/admin/clients").get_json()["bitget"])
    assert 'id="api-usage"' in admin.get("/").get_data(as_text=True)
