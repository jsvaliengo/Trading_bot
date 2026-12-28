"""Chave da Bitget com permissão de saque: recusada ao conectar ou trocar; quem já opera só recebe o aviso.

Respostas da corretora simuladas (códigos da doc Classic › Get Account Information); nada aqui fala com a Bitget."""
import pytest

from trading_bot.infra import bitget_client as bg
from trading_bot.web import accounts as acc_mod
from trading_bot.web import income_ledger, worker_supervisor

from tests.test_dashboard import (_FAKE_KEYS, _FAKE_NEW, _accept_terms, _app_with_secret, _dashboard_config, _login,  # noqa: F401  (autouse: platform.db no tmp)
                                  _post)

TRADE = ["coow", "cpow"]
WITHDRAW = [*TRADE, "wwow"]


@pytest.mark.parametrize("authorities, expected", [
    (WITHDRAW, True),
    (["wwow", "codigo_novo"], True),
    ([*TRADE, "coor", "wtow"], False),       # transferência entre carteiras da própria conta não é saque
    ([], None), ([*TRADE, "codigo_novo"], None),   # campo vazio ou código fora da doc: não dá para afirmar
])
def test_key_can_withdraw_never_calls_the_unknown_safe(authorities, expected):
    assert bg.key_can_withdraw(authorities) is expected


@pytest.fixture
def web(monkeypatch):
    """Painel com a maria (dona) logada e uma corretora fake cujas permissões cada teste escolhe em `perms`."""
    app, made = _app_with_secret(monkeypatch)
    perms = {"now": TRADE}
    fake = acc_mod.exchange_client

    def client(exchange, creds, environment="demo", runtime_dir=None):
        c = fake(exchange, creds, environment, runtime_dir)

        def authorities():
            if isinstance(perms["now"], Exception):
                raise perms["now"]
            return perms["now"]
        c.api_key_authorities = authorities
        return c
    monkeypatch.setattr(acc_mod, "exchange_client", client)
    store = app.config["PLATFORM"]
    uid = store.create_user("maria", "senha-forte")
    maria = app.test_client()
    _login(maria, user="maria", pw="senha-forte")
    _accept_terms(maria)
    return app, store, uid, maria, perms


@pytest.mark.parametrize("environment", ["prod", "demo"])
def test_connecting_a_key_that_can_withdraw_is_refused_and_not_saved(web, environment):
    app, store, uid, maria, perms = web
    perms["now"] = WITHDRAW
    r = _post(maria, "/api/accounts", {**_FAKE_NEW, "environment": environment})
    assert r.status_code == 400 and r.get_json()["error"] == bg.KEY_WITHDRAW_MSG and "bg_fake" not in r.data.decode()
    assert store.accounts_for(uid) == []


def test_replacing_with_a_key_that_can_withdraw_keeps_the_old_one(web):
    app, store, uid, maria, perms = web
    aid = _post(maria, "/api/accounts", _FAKE_NEW).get_json()["account"]["id"]
    perms["now"] = WITHDRAW
    new = {"api_key": "outra_key_CD34", "api_secret": "s2", "passphrase": "p2"}
    r = _post(maria, f"/api/accounts/{aid}/keys", new)
    assert r.status_code == 400 and r.get_json()["error"] == bg.KEY_WITHDRAW_MSG
    assert store.account_credentials(aid) == _FAKE_KEYS and store.account(aid)["last_check_ok"] is True
    perms["now"] = TRADE
    r = _post(maria, f"/api/accounts/{aid}/keys", new)
    assert r.get_json()["account"]["key_last4"] == "CD34" and r.get_json()["account"]["key_withdraw"] is False


@pytest.mark.parametrize("answer", [ConnectionError("fora do ar"), [], [*TRADE, "codigo_novo"]])
def test_unreadable_permissions_connect_as_unchecked(web, answer):
    app, store, uid, maria, perms = web
    perms["now"] = answer
    r = _post(maria, "/api/accounts", _FAKE_NEW)
    assert r.status_code == 201 and r.get_json()["account"]["key_withdraw"] is None


def test_saved_key_that_never_connected_is_refused_on_test(web):
    """Chave guardada com a checagem falhando (ex.: ambiente errado) não entra pela porta do "Testar conexão"."""
    app, store, uid, maria, perms = web
    aid = store.create_account(uid, "bitget", "nova", **_FAKE_KEYS)
    perms["now"] = WITHDRAW
    r = _post(maria, f"/api/accounts/{aid}/test", {}).get_json()
    assert r["ok"] is False and r["error"] == bg.KEY_WITHDRAW_MSG == r["account"]["last_check_msg"]
    assert not worker_supervisor.os.path.exists(worker_supervisor.marker_path(aid))


def test_connected_account_keeps_running_and_gets_the_warning(web):
    app, store, uid, maria, perms = web
    aid = _post(maria, "/api/accounts", _FAKE_NEW).get_json()["account"]["id"]
    marker = worker_supervisor.marker_path(aid)
    admin, other = app.test_client(), app.test_client()
    store.create_user("joao", "senha-forte")
    _login(admin)
    _login(other, user="joao", pw="senha-forte")

    def flag(client):
        return client.get(f"/api/live?account={aid}").get_json()["key_withdraw"]
    assert flag(maria) is False
    perms["now"] = WITHDRAW   # a permissão mudou na Bitget; a passagem de 6 h descobre sozinha
    income_ledger.tick(app, get=lambda *a, **k: (_ for _ in ()).throw(ConnectionError("sem rede")))
    assert flag(maria) is True and flag(admin) is True
    assert other.get(f"/api/live?account={aid}").status_code == 404 and other.get("/api/accounts").get_json()["accounts"] == []
    # testar de novo também não derruba: checagem ok e marcador do worker no lugar
    r = _post(maria, f"/api/accounts/{aid}/test", {}).get_json()
    assert r["ok"] is True and r["withdraw"] is True and store.account(aid)["last_check_ok"] is True
    assert worker_supervisor.os.path.exists(marker)
    # Bitget fora do ar não apaga o aviso; só uma resposta sem saque apaga
    perms["now"] = ConnectionError("fora do ar")
    _post(maria, f"/api/accounts/{aid}/test", {})
    assert flag(maria) is True
    perms["now"] = TRADE
    _post(maria, f"/api/accounts/{aid}/test", {})
    assert flag(maria) is False
