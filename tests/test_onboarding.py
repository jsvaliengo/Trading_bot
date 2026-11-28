"""Agente de onboarding (PR G): scope=onboarding para qualquer usuário logado (sem conta/bot), só a ferramenta docs
(TERMOS.md com prioridade), conversa com account_id -1 isolada do escopo conta, cota 20/dia → 429 (nunca 402, nunca
ledger), chips do painel por papel, página /termos e /api/docs/termos."""
import pytest

from trading_bot.ai import assistant as ai
from trading_bot.ai import onboarding as ob
from trading_bot.core.config import config as global_config
from trading_bot.web import assistant_routes
from tests.test_assistant import _text, _tool_use
from tests.test_dashboard import _app_with_secret, _dashboard_config, _login, _post, _worker_account  # noqa: F401  (autouse: platform.db no tmp)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(global_config, "ASSISTANT_ENABLED", True, raising=False)
    monkeypatch.setattr(assistant_routes, "_busy", set())
    monkeypatch.setattr(assistant_routes.ai_billing, "_hits", {})


def _user_without_bot(monkeypatch, provider):
    """App + usuário 'novo' sem nenhuma conta, logado."""
    app, _ = _app_with_secret(monkeypatch)
    app.config["ONBOARDING_PROVIDER"] = provider
    app.config["ASSISTANT_PROVIDER"] = ai.FakeProvider([_text("não devia chegar aqui")])
    uid = app.config["PLATFORM"].create_user("novo", "senha-forte")
    client = app.test_client()
    _login(client, user="novo", pw="senha-forte")
    return app, client, uid


def test_onboarding_scope_for_user_without_bot_docs_tool_and_isolation(monkeypatch, on):
    provider = ai.FakeProvider([_tool_use("docs", {"topico": "créditos"}), _text("Você paga 20% do lucro líquido (Termos, seção 4).")])
    app, client, uid = _user_without_bot(monkeypatch, provider)
    html = client.get("/").get_data(as_text=True)
    assert 'id="assistant-btn"' in html and 'data-scope="onboarding"' in html and 'data-scope="account"' not in html
    r = _post(client, "/api/assistant", {"message": "como funcionam os créditos?", "scope": "onboarding"})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["reply"].startswith("Você paga 20%") and body["tool_calls"] == ["docs"] and body["remaining_today"] == 19
    assert body["billing"] == {"free_remaining": 19, "charged_usdt": 0.0, "balance": None}
    first, second = provider.calls
    assert first["system"] == ob.SYSTEM_PROMPT and "boas-vindas" in first["system"] and "Sem jargão" in first["system"]
    assert [t["name"] for t in first["tools"]] == ["docs"]
    result = second["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and "20%" in result["content"] and "não são devolvidos" in result["content"]
    assert '"doc": "TERMOS.md"' in result["content"]
    store = app.config["PLATFORM"]
    assert store._select("SELECT account_id FROM assistant_conversations")[0]["account_id"] == ob.ACCOUNT_ID == -1
    h = client.get(f"/api/assistant/history?scope=onboarding&conversation_id={body['conversation_id']}").get_json()
    assert [(m["role"], m["tool_calls"]) for m in h["messages"]] == [("user", []), ("assistant", ["docs"])]
    assert app.config["ASSISTANT_PROVIDER"].calls == []


def test_onboarding_conversation_not_reachable_from_account_scope(monkeypatch, tmp_path, on):
    provider = ai.FakeProvider([_text("ok")])
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    app.config["ONBOARDING_PROVIDER"] = provider
    cid = _post(client, "/api/assistant", {"message": "oi", "scope": "onboarding"}).get_json()["conversation_id"]
    assert client.get(f"/api/assistant/history?account={aid}&conversation_id={cid}").status_code == 404
    assert _post(client, f"/api/assistant?account={aid}", {"message": "oi", "conversation_id": cid}).status_code == 404
    assert client.get(f"/api/assistant/history?scope=onboarding&conversation_id={cid}").status_code == 200
    # maria tem bot: chip "Minha conta" + "Primeiros passos", sem "Operador"
    html = client.get("/").get_data(as_text=True)
    assert "Minha conta" in html and "Primeiros passos" in html and 'data-scope="operator"' not in html
    admin = app.test_client()
    _login(admin)
    html = admin.get("/").get_data(as_text=True)
    assert ">Conta<" in html and 'data-scope="operator"' in html and "Primeiros passos" in html


def test_onboarding_quota_21st_is_429_never_402_and_no_ledger(monkeypatch, on):
    provider = ai.FakeProvider([_text("ok")] * 2)
    app, client, uid = _user_without_bot(monkeypatch, provider)
    store = app.config["PLATFORM"]
    cid = store.create_conversation(uid, ob.ACCOUNT_ID)
    for _ in range(19):
        store.add_message(cid, "user", "x")
    r = _post(client, "/api/assistant", {"message": "20ª", "scope": "onboarding"})
    assert r.status_code == 200 and r.get_json()["remaining_today"] == 0
    r = _post(client, "/api/assistant", {"message": "21ª", "scope": "onboarding"})
    assert r.status_code == 429 and "mensagens por dia" in r.get_json()["error"] and len(provider.calls) == 1
    assert store._select("SELECT COUNT(*) AS n FROM credit_ledger")[0]["n"] == 0


def test_onboarding_tools_only_docs_and_plataforma_filtered():
    tools = ob.OnboardingTools()
    out = tools.run("docs", {"topico": "créditos pré-pagos encerramento"})
    assert '"doc": "TERMOS.md"' in out and len(out) <= ai.RESULT_CAP + 1
    keep = lambda n, c: bool(ob._PLATAFORMA_CLIENT.match(c))   # noqa: E731
    plat = ob.search_docs("Agente de onboarding cota", ("PLATAFORMA.md",), keep=keep)["trechos"]
    assert plat and all(t["trecho"].startswith(("## 6.", "### Cobrança", "### Agente de onboarding")) for t in plat)
    # seções internas da plataforma (worker, control.json, arquitetura) ficam fora
    assert all(t["trecho"].startswith(("## 6.", "### Cobrança", "### Agente de onboarding"))
               for t in ob.search_docs("worker control.json arquitetura", ("PLATAFORMA.md",), keep=keep)["trechos"])
    assert ob.search_docs("worker control.json arquitetura", ("PLATAFORMA.md",))["trechos"][0]["trecho"].startswith("## 4.")
    with pytest.raises(LookupError):
        tools.run("estado", {})


def test_termos_page_and_api(monkeypatch):
    app, _ = _app_with_secret(monkeypatch)
    anon = app.test_client()
    assert anon.get("/api/docs/termos").status_code == 401
    assert anon.get("/termos").status_code == 302
    client = app.test_client()
    _login(client)
    html = client.get("/termos").get_data(as_text=True)
    assert "Termos de uso" in html and "assistant-md.js" in html and "/api/docs/termos" in html
    r = client.get("/api/docs/termos")
    assert r.status_code == 200 and "Versão 1.1" in r.get_data(as_text=True) and "20% do lucro líquido" in r.get_data(as_text=True)
    assert 'href="/termos"' in client.get("/").get_data(as_text=True)
