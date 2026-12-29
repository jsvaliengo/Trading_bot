"""Avisos de segurança aos admins (web/security_alerts.py): ataque ao login e administrador novo, pelas rotas reais."""
import json
import logging
import threading
import time

import pyotp
import pytest

from trading_bot.core.config import config as global_config
from trading_bot.web import security_alerts
from tests.test_dashboard import _csrf, _dashboard_config, _login, _make_bot, _post  # noqa: F401  (fixture autouse)

KEYS = {"p256dh": "P", "auth": "A"}


@pytest.fixture
def panel(monkeypatch):
    """App com push ligado: admin (1) e chefe, admins; maria, cliente; saiu, admin desativado; todos com push assinado."""
    import pywebpush
    from trading_bot.web.app import create_app
    for key, value in (("ENABLED", True), ("VAPID_PUBLIC", "BPUB"), ("VAPID_PRIVATE", "priv"), ("CONTACT", "mailto:t@x")):
        monkeypatch.setattr(global_config, f"WEBPUSH_{key}", value, raising=False)
    monkeypatch.setattr(global_config, "DASHBOARD_TRUST_PROXY", True, raising=False)
    app, _ = create_app(_make_bot())
    store, app.sent = app.config["PLATFORM"], []
    app.ids = {"admin": 1, "maria": store.create_user("maria", "senha-forte"), "chefe": store.create_user("chefe", "senha-forte", role="admin"),
               "saiu": store.create_user("saiu", "senha-forte", role="admin")}
    store.set_active(app.ids["saiu"], False)
    for name, uid in app.ids.items():
        store.push_subscribe(uid, f"https://push.example/{name}", "P", "A")
    monkeypatch.setattr(pywebpush, "webpush", lambda sub, data, **kw: app.sent.append((sub["endpoint"].rsplit("/", 1)[1], json.loads(data))))
    return app


def _alerts(app):
    """[(quem recebeu, texto)] depois de esperar as threads de aviso; o mesmo texto vai para cada admin."""
    for t in threading.enumerate():
        if t.name == "security-alert":
            t.join(5)
    return [(who, d["body"]) for who, d in app.sent]


def _fail(app, times=1, user="maria", ip="10.0.0.1"):
    for _ in range(times):
        r = _login(app.test_client(), user=user, pw="errada", headers={"X-Forwarded-For": ip})
    return r


def _pending(app, user="maria"):
    """Cliente com a senha certa, à espera do código do autenticador."""
    store, client = app.config["PLATFORM"], app.test_client()
    store.enable_totp(app.ids[user], pyotp.random_base32(), [])
    assert _login(client, user=user, pw="senha-forte").headers["Location"].endswith("/login")
    client.get("/login")
    return client


def _code(client, code="000000", ip="10.0.0.1"):
    return client.post("/login/2fa", data={"code": code, "csrf": _csrf(client)}, headers={"X-Forwarded-For": ip})


def test_few_wrong_passwords_do_not_alert(panel):
    _fail(panel, 4)
    assert _login(panel.test_client(), user="maria", pw="senha-forte").status_code == 302
    assert _alerts(panel) == []


def test_lockout_alerts_only_active_admins_once_per_hour(panel, monkeypatch):
    _fail(panel, 5)
    alerts = _alerts(panel)
    assert [who for who, _ in alerts] == ["admin", "chefe"]          # nem a cliente, nem o admin desativado
    assert "no usuário maria" in alerts[0][1] and "10.0.0.1" not in alerts[0][1]
    assert _fail(panel, 3).status_code == 429
    _fail(panel, 5, user="outra", ip="10.0.0.2")                     # outro bloqueio na mesma hora: não repete
    assert len(_alerts(panel)) == 2
    now = time.monotonic()
    monkeypatch.setattr(security_alerts, "_clock", lambda: now + security_alerts.GAP_S + 1)
    _fail(panel, 5, user="terceira", ip="10.0.0.3")
    assert len(_alerts(panel)) == 4


def test_typed_user_is_never_sent_logged_or_kept_by_the_alert(panel, caplog):
    with caplog.at_level(logging.WARNING, logger=security_alerts.logger.name):
        known = _fail(panel, 5, user="MinhaSenha#123", ip="10.0.0.9")
        assert "usuário que não existe" in _alerts(panel)[0][1]
    assert "MinhaSenha" not in json.dumps(panel.sent) and "MinhaSenha" not in "".join(
        r.getMessage() for r in caplog.records if r.name == security_alerts.logger.name)
    assert "MinhaSenha" not in repr(vars(panel.config["LOGIN_WATCH"]))
    # quem está de fora vê a mesma resposta para usuário que existe e que não existe
    same = _fail(panel, 5, user="maria", ip="10.0.0.8")
    assert known.status_code == same.status_code == 200 and "Usuário ou senha inválidos." in same.get_data(as_text=True)


@pytest.mark.parametrize("target", [lambda i: ("maria", f"10.0.1.{i}"), lambda i: (f"u{i}", "10.0.0.1")])
def test_spread_attack_alerts_at_fifteen(panel, target):
    """Muitos endereços contra um usuário, ou muitos usuários: o contador soma sem depender do bloqueio de cada um."""
    watch = panel.config["LOGIN_WATCH"]
    for i in range(14):
        user, ip = target(i)
        watch.password_failed(ip, user, False)
    assert _alerts(panel) == []
    watch.password_failed(*reversed(target(14)), False)
    alerts = _alerts(panel)
    assert [who for who, _ in alerts] == ["admin", "chefe"] and alerts[0][1].startswith("Possível ataque ao login: 15 senhas erradas")


def test_spread_attack_through_the_login_route(panel):
    for i in range(15):   # 4 erros por endereço e por usuário: nenhum chega a bloquear
        _fail(panel, user=f"u{i // 4}", ip=f"10.0.2.{i // 4}")
    assert len(_alerts(panel)) == 2 and "endereços de internet: 4, usuários tentados: 4" in _alerts(panel)[0][1]


def test_fifteen_failures_of_one_person_or_over_a_long_time_are_not_spread(panel, monkeypatch):
    watch = panel.config["LOGIN_WATCH"]
    for _ in range(20):
        watch.password_failed("10.0.0.1", "maria", False)
    start = time.monotonic()
    for i in range(30):
        monkeypatch.setattr(security_alerts, "_clock", lambda: start + 1000 + i * 70)
        watch.password_failed(f"10.0.0.{i}", f"u{i}", False)
    assert _alerts(panel) == []


def test_wrong_codes_after_right_password_alert(panel):
    client = _pending(panel)
    for _ in range(4):
        assert _code(client).status_code == 401
    assert _alerts(panel) == []
    _code(client)
    alerts = _alerts(panel)
    assert [who for who, _ in alerts] == ["admin", "chefe"] and "acertou a senha do usuário maria" in alerts[0][1]
    assert _code(client).status_code == 429 and len(_alerts(panel)) == 2
    other = _pending(panel, "chefe")   # o aviso de uma conta não esconde o de outra
    for _ in range(5):
        _code(other, ip="10.0.0.7")
    assert len(_alerts(panel)) == 4


def test_memory_stays_bounded(panel):
    watch = panel.config["LOGIN_WATCH"]
    for i in range(500):
        watch.password_failed(f"10.1.{i // 250}.{i % 250}", f"nome{i}", True)
        watch.code_failed(1)
    assert len(watch._failures) == 15 and len(watch._codes[1]) == 5 and set(watch._sent) == {"spread", "lock", "2fa-1"}


@pytest.mark.parametrize("broken", ["push", "thread"])
def test_broken_alert_never_breaks_login(panel, monkeypatch, broken):
    def boom(*a, **k):
        raise RuntimeError("falhou")
    if broken == "push":
        monkeypatch.setattr(security_alerts.webpush, "notify_admins", boom)
    else:
        monkeypatch.setattr(security_alerts.threading, "Thread", boom)
    assert "Usuário ou senha inválidos." in _fail(panel, 5).get_data(as_text=True)
    assert _login(panel.test_client(), headers={"X-Forwarded-For": "10.0.0.5"}).status_code == 302


def test_slow_push_does_not_hold_the_login(panel, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(security_alerts.webpush, "notify_admins", lambda *a: gate.wait(10))
    _fail(panel, 5)
    assert any(t.name == "security-alert" for t in threading.enumerate())   # o login respondeu com o envio ainda preso
    gate.set()
    assert _alerts(panel) == []


def test_promoting_alerts_every_active_admin(panel):
    admin = panel.test_client()
    _login(admin)
    assert _post(admin, f"/api/users/{panel.ids['maria']}/role", {"role": "admin"}).status_code == 200
    alerts = _alerts(panel)
    assert [who for who, _ in alerts] == ["admin", "maria", "chefe"]   # maria já é admin
    assert alerts[0][1].startswith("O usuário maria agora é administrador") and "Quem fez: admin, em " in alerts[0][1]
    _post(admin, f"/api/users/{panel.ids['maria']}/role", {"role": "admin"})   # já era: nada mudou
    _post(admin, f"/api/users/{panel.ids['maria']}/role", {"role": "user"})
    assert len(_alerts(panel)) == 3


def test_creating_an_admin_alerts_and_a_client_does_not(panel):
    admin = panel.test_client()
    _login(admin)
    assert _post(admin, "/api/users", {"username": "joana"}).status_code == 201
    assert _alerts(panel) == []
    for name in ("novo", "12345678901"):   # sem intervalo mínimo: cada admin novo avisa
        assert _post(admin, "/api/users", {"username": name, "role": "admin"}).status_code == 201
    bodies = [body for who, body in _alerts(panel) if who == "admin"]
    assert len(bodies) == 2 and any("O usuário novo agora" in b for b in bodies)
    assert not any("12345678901" in b for b in bodies)   # nome que parece CPF não vai para a tela bloqueada


def test_client_cannot_promote_or_trigger_or_read_alerts(panel):
    maria = panel.test_client()
    _login(maria, user="maria", pw="senha-forte")
    assert _post(maria, f"/api/users/{panel.ids['maria']}/role", {"role": "admin"}).status_code == 403
    assert _post(maria, "/api/users", {"username": "x-y-z", "role": "admin"}).status_code == 403
    assert _alerts(panel) == []
    _fail(panel, 5, user="chefe")
    assert "maria" not in [who for who, _ in _alerts(panel)]
    for path in ("/", "/api/me", "/api/live", "/api/accounts"):
        assert "senhas erradas" not in maria.get(path).get_data(as_text=True)


def test_email_username_is_cut():
    assert security_alerts._name({"id": 7, "username": "ana.silva@exemplo.com"}) == "ana.silva"
