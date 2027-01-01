"""Web Push a cada trade fechado (web/webpush.py): flag, rotas, tabela e thread de disparo com pywebpush falso."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from trading_bot.core.config import config as global_config
from trading_bot.core.trade_store import TradeStore
from trading_bot.web import accounts, webpush
from tests.test_dashboard import _dashboard_config, _login, _post, _worker_account  # noqa: F401  (fixture autouse)

SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "P", "auth": "A"}}


@pytest.fixture(autouse=True)
def _push_on(monkeypatch):
    monkeypatch.setattr(global_config, "WEBPUSH_ENABLED", True, raising=False)
    monkeypatch.setattr(global_config, "WEBPUSH_VAPID_PUBLIC", "BPUB", raising=False)
    monkeypatch.setattr(global_config, "WEBPUSH_VAPID_PRIVATE", "priv", raising=False)
    monkeypatch.setattr(global_config, "WEBPUSH_CONTACT", "mailto:t@x", raising=False)
    monkeypatch.setattr(webpush, "_cursor", {})
    monkeypatch.setattr(webpush, "_warned", set())


def _close(ts, pnl, symbol="UNIUSDT", minutes_ago=0.0):
    now = datetime.now(timezone.utc)
    ts.record_open({"timestamp": (now - timedelta(hours=1)).isoformat(), "symbol": symbol, "side": "LONG", "entry_price": 1.0,
                    "qty": 10.0, "strategy_name": "martingale_hedge", "strategy_type": "martingale_hedge"})
    ts.record_close(symbol=symbol, side="LONG", entry_price=1.0, exit_price=1.1, exit_at=(now - timedelta(minutes=minutes_ago)).isoformat(),
                    pnl_gross=pnl, pnl_net=pnl, fees=0.0, close_reason="Martingale TP", strategy_name="martingale_hedge")


def test_disabled_without_flag_or_keys_hides_everything(monkeypatch, tmp_path):
    from trading_bot.web.app import create_app
    from tests.test_dashboard import _make_bot
    monkeypatch.setattr(global_config, "WEBPUSH_VAPID_PRIVATE", "", raising=False)
    assert webpush.enabled() is False
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").get_data(as_text=True)
    assert 'id="push-btn"' not in html and 'data-push-key=""' in html
    assert client.get("/sw.js").status_code == 404
    assert _post(client, "/api/push/subscribe", SUB).status_code == 404


def test_enabled_renders_button_key_and_service_worker(monkeypatch, tmp_path):
    from trading_bot.web.app import create_app
    from tests.test_dashboard import _make_bot
    app, _ = create_app(_make_bot())
    client = app.test_client()
    _login(client)
    html = client.get("/").get_data(as_text=True)
    assert 'id="push-btn"' in html and 'id="push-state"' in html and 'data-push-key="BPUB"' in html
    assert html.index('id="user-menu"') < html.index('id="push-btn"') < html.index("</header>")   # botão vive no menu do avatar
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "showNotification" in sw.get_data(as_text=True)


def test_subscribe_routes_need_login_csrf_and_bind_to_owner(monkeypatch, tmp_path):
    from tests.test_dashboard import _csrf
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)   # client = maria
    store = app.config["PLATFORM"]
    maria_id = store.account(aid)["user_id"]
    anon = app.test_client()
    assert anon.post("/api/push/subscribe", json=SUB).status_code in (302, 401)
    client.get("/")
    assert client.post("/api/push/subscribe", json=SUB).status_code == 400          # sem X-CSRF-Token
    assert _post(client, "/api/push/subscribe", {"endpoint": "http://x"}).status_code == 400
    assert _post(client, "/api/push/subscribe", {"endpoint": SUB["endpoint"]}).status_code == 400   # sem keys
    assert _post(client, "/api/push/subscribe", SUB).status_code == 200
    assert _post(client, "/api/push/subscribe", SUB).status_code == 200              # upsert: continua 1 linha
    rows = store.push_subscriptions_for(maria_id)
    assert len(rows) == 1 and rows[0]["endpoint"] == SUB["endpoint"] and rows[0]["fail_count"] == 0
    cols = {r[1] for r in store._conn.execute("PRAGMA table_info(push_subscriptions)")}
    assert cols == {"id", "user_id", "endpoint", "p256dh", "auth", "created_at", "last_ok_at", "fail_count", "currency"}
    # outro usuário (admin) não apaga a assinatura alheia; a dona apaga
    admin = app.test_client()
    _login(admin)
    admin.get("/")
    r = admin.delete("/api/push/subscribe", json={"endpoint": SUB["endpoint"]}, headers={"X-CSRF-Token": _csrf(admin)})
    assert r.status_code == 200 and len(store.push_subscriptions_for(maria_id)) == 1
    r = client.delete("/api/push/subscribe", json={"endpoint": SUB["endpoint"]}, headers={"X-CSRF-Token": _csrf(client)})
    assert r.status_code == 200 and store.push_subscriptions_for(maria_id) == []


def test_tick_sends_once_per_new_trade_to_owner_only_and_persists_cursor(monkeypatch, tmp_path):
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    store = app.config["PLATFORM"]
    maria_id = store.account(aid)["user_id"]
    store.push_subscribe(maria_id, "https://push.example/maria", "P", "A")
    store.push_subscribe(1, "https://push.example/admin", "P", "A")   # admin: não recebe dos clientes
    sent = []
    fake = lambda sub, data, **kw: sent.append((sub["endpoint"], data, kw))   # noqa: E731
    ts = TradeStore(str(d / "trades.prod.mainnet.db"))
    _close(ts, 5.0, minutes_ago=30)                                  # fechado ANTES do 1º tick: histórico, não notifica
    assert webpush.tick(app, send=fake) == 0 and sent == []
    _close(ts, 2.01)
    _close(ts, -1.5, symbol="ADAUSDT")
    assert webpush.tick(app, send=fake) == 2
    bodies = sorted(__import__("json").loads(s[1])["body"] for s in sent)
    assert bodies == ["Fechou ADA LONG −$1,50 · conta com worker", "Fechou UNI LONG +$2,01 · conta com worker"]
    assert {s[0] for s in sent} == {"https://push.example/maria"}
    assert sent[0][2]["vapid_private_key"] == "priv" and sent[0][2]["vapid_claims"] == {"sub": "mailto:t@x"}
    assert webpush.tick(app, send=fake) == 0 and len(sent) == 2       # re-execução: nada novo
    assert store.push_subscriptions_for(maria_id)[0]["last_ok_at"]
    # restart do processo: cursor volta do arquivo, não re-envia
    monkeypatch.setattr(webpush, "_cursor", {})
    assert (tmp_path / "rt" / "push_cursor.json").exists()
    assert webpush.tick(app, send=fake) == 0 and len(sent) == 2
    ts.close()


def _sub(endpoint, **extra):
    return {"endpoint": endpoint, "keys": SUB["keys"], **extra}


def _patch(client, body):
    from tests.test_dashboard import _csrf
    return client.patch("/api/push/subscribe", json=body, headers={"X-CSRF-Token": _csrf(client)})


@pytest.mark.parametrize("rate,brl_body", [(5.5, "Fechou HYPE LONG +R$\u00a06.787,00 · conta com worker"),
                                           (None, "Fechou HYPE LONG +$1234,00 · conta com worker")])
def test_trade_push_follows_the_currency_of_each_device(monkeypatch, tmp_path, rate, brl_body):
    """Cada aparelho recebe na moeda que está no painel dele; sem cotação cai para dólar e o push sai do mesmo jeito."""
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    monkeypatch.setattr("trading_bot.web.fx.usd_brl", lambda: {"usd_brl": rate})
    client.get("/")
    assert _post(client, "/api/push/subscribe", _sub("https://push.example/real", currency="BRL")).status_code == 200
    assert _post(client, "/api/push/subscribe", _sub("https://push.example/dolar", currency="USD")).status_code == 200
    assert _post(client, "/api/push/subscribe", _sub("https://push.example/antigo")).status_code == 200   # página de antes: sem moeda
    sent = {}
    fake = lambda sub, data, **kw: sent.update({sub["endpoint"].rsplit("/", 1)[1]: json.loads(data)["body"]})   # noqa: E731
    ts = TradeStore(str(d / "trades.prod.mainnet.db"))
    webpush.tick(app, send=fake)
    _close(ts, 1234.0, symbol="HYPEUSDT")
    assert webpush.tick(app, send=fake) == 3
    usd = "Fechou HYPE LONG +$1234,00 · conta com worker"
    assert sent == {"real": brl_body, "dolar": usd, "antigo": usd}
    ts.close()


def test_changing_the_panel_currency_updates_only_the_own_subscription(monkeypatch, tmp_path):
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    store = app.config["PLATFORM"]
    maria_id = store.account(aid)["user_id"]
    client.get("/")
    _post(client, "/api/push/subscribe", SUB)
    store.push_mark(store.push_subscriptions_for(maria_id)[0]["id"], False)
    admin = app.test_client()
    _login(admin)
    admin.get("/")
    _patch(admin, {"endpoint": SUB["endpoint"], "currency": "BRL"})   # outro login no mesmo navegador: não toma nem altera a assinatura
    assert [s["currency"] for s in store.push_subscriptions_for(maria_id)] == ["USD"]
    assert _patch(client, {"endpoint": SUB["endpoint"], "currency": "BRL"}).status_code == 200
    row = store.push_subscriptions_for(maria_id)[0]
    assert row["currency"] == "BRL" and row["fail_count"] == 1          # só a moeda muda
    _patch(client, {"endpoint": SUB["endpoint"], "currency": "xyz"})
    assert store.push_subscriptions_for(maria_id)[0]["currency"] == "USD"
    assert _patch(client, {"endpoint": "https://push.example/nova", "currency": "BRL"}).status_code == 200
    assert len(store.push_subscriptions_for(maria_id)) == 1             # assinatura desconhecida não é criada


def test_old_database_gains_currency_and_keeps_subscriptions(tmp_path):
    import sqlite3

    from trading_bot.web.platform import PlatformStore
    path = str(tmp_path / "platform.db")
    PlatformStore(path)._conn.close()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE push_subscriptions DROP COLUMN currency")
        db.execute("INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth, created_at) VALUES (1, 'https://push.example/a', 'P', 'A', '')")
    for _ in range(2):   # reabrir de novo não falha nem apaga
        store = PlatformStore(path)
        assert [(s["endpoint"], s["currency"]) for s in store.push_subscriptions_for(1)] == [("https://push.example/a", "USD")]
        store._conn.close()


@pytest.mark.parametrize("usd,signed,text", [(-1.5, True, "−R$\u00a08,25"), (0.0004, True, "R$\u00a00,00"), (2.0, False, "R$\u00a011,00")])
def test_brl_matches_the_panel_format(usd, signed, text):
    assert webpush.brl(usd, 5.5, signed) == text


def test_tick_drops_gone_subscription_and_counts_failures(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from pywebpush import WebPushException
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    store = app.config["PLATFORM"]
    maria_id = store.account(aid)["user_id"]
    store.push_subscribe(maria_id, "https://push.example/gone", "P", "A")
    store.push_subscribe(maria_id, "https://push.example/flaky", "P", "A")

    def fake(sub, data, **kw):
        if sub["endpoint"].endswith("gone"):
            raise WebPushException("gone", response=SimpleNamespace(status_code=410))
        raise WebPushException("boom", response=SimpleNamespace(status_code=500))

    ts = TradeStore(str(d / "trades.prod.mainnet.db"))
    webpush.tick(app, send=fake)
    _close(ts, 1.0)
    webpush.tick(app, send=fake)
    subs = store.push_subscriptions_for(maria_id)
    assert [s["endpoint"].rsplit("/", 1)[1] for s in subs] == ["flaky"] and subs[0]["fail_count"] == 1
    for _ in range(4):
        _close(ts, 1.0)
        webpush.tick(app, send=fake)
    assert store.push_subscriptions_for(maria_id) == []   # 5 falhas seguidas → apagada
    ts.close()


def test_tick_pushes_breaker_trip_and_release_once_to_owner(monkeypatch, tmp_path):
    import json
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path, trades=False)
    store = app.config["PLATFORM"]
    store.push_subscribe(store.account(aid)["user_id"], "https://push.example/maria", "P", "A")
    sent = []
    fake = lambda sub, data, **kw: sent.append(json.loads(data))   # noqa: E731
    path = d / "bot_state.prod.mainnet.json"
    state = json.loads(path.read_text())

    def events(*evs):
        state["breaker"] = {"active": True, "manual": False, "last_events": list(evs)}
        path.write_text(json.dumps(state))
        monkeypatch.setattr(accounts, "STATE_TTL_S", -1)   # WorkerAccount relê o state a cada acesso

    old = {"ts": "2026-12-04T22:49:00+00:00", "kind": "trip", "reason": "BTC caiu 4.3% em 15 min"}
    events(old)
    TradeStore(str(d / "trades.prod.mainnet.db")).close()
    assert webpush.tick(app, send=fake) == 0                       # 1ª passagem: histórico não notifica
    now = datetime.now(timezone.utc)
    trip = {"ts": (now + timedelta(seconds=1)).isoformat(), "kind": "trip", "reason": "BTC caiu 4.3% em 15 min"}
    events(old, trip)
    assert webpush.tick(app, send=fake) == 1
    assert sent[0]["body"] == "Freio de mercado: BTC caiu 4.3% em 15 min. Sem rodadas novas por 2 h · conta com worker"
    assert sent[0]["tag"].startswith(f"breaker-{aid}-")
    rel = {"ts": (now + timedelta(seconds=2)).isoformat(), "kind": "release", "reason": "hold de 120 min encerrado (BTC caiu 4.3% em 15 min)"}
    events(old, trip, rel, {"ts": (now + timedelta(seconds=3)).isoformat(), "kind": "manual_on", "reason": "x"})
    assert webpush.tick(app, send=fake) == 1 and sent[1]["body"].startswith("Freio de mercado liberado: hold de 120 min")
    assert webpush.tick(app, send=fake) == 0 and len(sent) == 2   # manual_on não notifica; nada novo
