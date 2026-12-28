"""Aceite dos termos: gravado no servidor (usuário, versão, hora) e exigido só quando o cliente conecta uma conta nova."""
import sqlite3
from datetime import datetime, timedelta, timezone

from tests.test_dashboard import _FAKE_NEW, _accept_terms, _app_with_secret, _dashboard_config, _login, _post  # noqa: F401  (fixture autouse)


def _setup(monkeypatch):
    app, _ = _app_with_secret(monkeypatch)
    store = app.config["PLATFORM"]
    ids = {u: store.create_user(u, "senha-forte") for u in ("maria", "joao")}
    clients = {u: app.test_client() for u in ("admin", "maria", "joao")}
    _login(clients["admin"])
    for u in ids:
        _login(clients[u], user=u, pw="senha-forte")
    return store, ids, clients


def _new(client, **extra):
    return _post(client, "/api/accounts", {"label": "minha", **extra, **_FAKE_NEW})


def test_client_must_accept_current_version_before_connecting(monkeypatch):
    from trading_bot.web import terms
    store, ids, c = _setup(monkeypatch)
    version = terms.current()["version"]
    r = _new(c["maria"])
    assert r.status_code == 409 and "termos" in r.get_json()["error"] and store.accounts_for(ids["maria"]) == []   # nada foi salvo
    assert c["maria"].get("/api/me").get_json()["terms"] == {**terms.current(), "accepted_at": None}
    # sem CSRF, sem versão ou com versão velha não vale
    assert c["maria"].post("/api/me/terms", json={"version": version}).status_code == 400
    assert _post(c["maria"], "/api/me/terms", {}).status_code == 409
    assert _post(c["maria"], "/api/me/terms", {"version": "0.9"}).status_code == 409
    assert store.terms_accepted_at(ids["maria"], version) is None
    # versão e hora são do servidor; user_id no corpo não aceita por outro
    r = _post(c["maria"], "/api/me/terms", {"version": version, "user_id": ids["joao"], "accepted_at": "2020-01-01"})
    at = r.get_json()["terms"]["accepted_at"]
    assert r.status_code == 200 and abs(datetime.now(timezone.utc) - datetime.fromisoformat(at)) < timedelta(minutes=1)
    assert store.terms_accepted_at(ids["joao"], version) is None and _new(c["joao"]).status_code == 409
    _accept_terms(c["maria"])
    assert store.terms_accepted_at(ids["maria"], version) == at   # repetir mantém o primeiro aceite
    assert _new(c["maria"]).status_code == 201


def test_login_is_required_to_accept(monkeypatch):
    app, _ = _app_with_secret(monkeypatch)
    client = app.test_client()
    client.get("/login")   # cria o CSRF: a recusa tem que ser pela falta de login
    assert _post(client, "/api/me/terms", {"version": "1.3"}).status_code == 401


def test_existing_accounts_and_operator_are_not_blocked(monkeypatch):
    """Conta criada pelo operador (ou de antes do aceite) segue inteira: chaves, teste e dados. O cadastro do operador
    não pede nem grava aceite em nome do cliente. A conta de outro cliente continua negada."""
    from trading_bot.web import terms
    store, ids, c = _setup(monkeypatch)
    r = _new(c["admin"], user_id=ids["maria"])
    assert r.status_code == 201 and store.terms_accepted_at(ids["maria"], terms.current()["version"]) is None
    aid = r.get_json()["account"]["id"]
    keys = {k: _FAKE_NEW[k] for k in ("api_key", "api_secret", "passphrase")}
    for path, body in ((f"/api/accounts/{aid}/keys", keys), (f"/api/accounts/{aid}/test", {}), (f"/api/accounts/{aid}/label", {"label": "x"})):
        assert _post(c["maria"], path, body).status_code == 200, path
        assert _post(c["joao"], path, body).status_code == 404, path
    assert c["maria"].get("/api/live").status_code == 200
    assert store.account(aid)["active"] is True


def test_new_version_asks_again_only_for_new_accounts(monkeypatch):
    from trading_bot.web import terms
    store, ids, c = _setup(monkeypatch)
    _accept_terms(c["maria"])
    assert _new(c["maria"]).status_code == 201
    monkeypatch.setattr(terms, "current", lambda: {"version": "9.9", "date": "01/01/2027"})
    assert c["maria"].get("/api/live").status_code == 200 and _new(c["maria"]).status_code == 409
    monkeypatch.setattr(terms, "current", lambda: None)   # arquivo sumiu: não cria conta sem aceite, e o painel segue
    assert _new(c["maria"]).status_code == 503 and c["maria"].get("/api/me").get_json()["terms"] is None


def test_migration_is_additive_and_idempotent(tmp_path):
    """Banco de hoje, sem a tabela, abre duas vezes seguidas: ganha a tabela, e usuários e contas ficam iguais."""
    from trading_bot.web.platform import PlatformStore
    db = str(tmp_path / "p.db")
    store = PlatformStore(db, secret="s")
    uid = store.create_user("maria", "senha-forte")
    store.create_account(uid, "bitget", "conta", api_key="k_AB12", api_secret="s", passphrase="p")
    PlatformStore(db, secret="s")   # o boot já normaliza a conta 1 (credit_pct 0); daqui em diante nada muda
    with sqlite3.connect(db) as con:
        con.execute("DROP TABLE terms_acceptances")
        before = [con.execute(f"SELECT * FROM {t}").fetchall() for t in ("users", "accounts")]
    PlatformStore(db, secret="s").accept_terms(uid, "1.3")
    again = PlatformStore(db, secret="s")
    assert again.terms_accepted_at(uid, "1.3") and again.terms_accepted_at(uid, "1.2") is None
    with sqlite3.connect(db) as con:
        assert [con.execute(f"SELECT * FROM {t}").fetchall() for t in ("users", "accounts")] == before
