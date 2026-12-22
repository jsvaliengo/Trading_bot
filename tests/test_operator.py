"""Agente do operador (PR C): ferramentas de arquivo sobre RUNTIME_DIR fabricado (conta 1 + conta com worker), redação,
corte pela cauda, scope=operator na rota (403 sem admin, Haiku provider fake, conversa com account_id 0)."""
import json
from datetime import datetime, timedelta

import pytest
from werkzeug.exceptions import NotFound

from trading_bot.ai import assistant as ai
from trading_bot.ai import operator as op
from trading_bot.core.config import config as global_config
from trading_bot.web import assistant_routes
from tests.test_assistant import _text, _tool_use
from tests.test_dashboard import _dashboard_config, _login, _post, _worker_account  # noqa: F401  (autouse: platform.db no tmp)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(global_config, "ASSISTANT_ENABLED", True, raising=False)
    monkeypatch.setattr(assistant_routes, "_busy", set())


def _line(dt, level, msg):
    return f"{dt.strftime('%Y-%m-%d %H:%M:%S')},123 - {level} - {msg}"


def _runtime(monkeypatch, tmp_path):
    """App + maria (worker em runtime/accounts/N) + logs fabricados para a conta 1 e para a conta com worker."""
    app, client, aid, plain, d, _ = _worker_account(monkeypatch, tmp_path)
    rt = tmp_path / "rt"
    now = datetime.now()
    (rt / "trading_bot.prod.mainnet.log").write_text("\n".join([
        _line(now - timedelta(hours=30), "ERROR", "Falha antiga api_key=sk-live-SEGREDO123 fora da janela"),
        _line(now - timedelta(hours=2), "INFO", "Ciclo ADAUSDT ok"),
        _line(now - timedelta(hours=2), "ERROR", "Timeout na exchange: read timed out (ADAUSDT)"),
        _line(now - timedelta(hours=1), "ERROR", "Timeout na exchange: read timed out (BNBUSDT)"),
        _line(now - timedelta(minutes=30), "WARNING", "Saldo stale há 120s"),
        _line(now - timedelta(minutes=10), "ERROR", "Erro inesperado token=987654:" + "x" * 40),
        "Traceback (most recent call last):",
        '  File "bot.py", line 1, in <module>',
        "ValueError: boom",
    ]) + "\n", encoding="utf-8")
    (rt / "restart.log").write_text(
        f"[{(now - timedelta(hours=60)).strftime('%Y-%m-%d %H:%M:%S')}] Iniciando bot (backoff=5s)\n"
        f"[{(now - timedelta(hours=3)).strftime('%Y-%m-%d %H:%M:%S')}] Bot saiu code=1 após 10s. Reinício em 5s.\n"
        f"[{(now - timedelta(hours=3)).strftime('%Y-%m-%d %H:%M:%S')}] Iniciando bot (backoff=10s)\n", encoding="utf-8")
    (rt / "heartbeat_state.json").write_text(json.dumps({"healthy": True, "accounts": {str(aid): {"healthy": False}}}), encoding="utf-8")
    (rt / "heartbeat.log").write_text("\n".join(f"heartbeat: OK {i}" for i in range(30)) + "\n", encoding="utf-8")
    (rt / "deploy_info.json").write_text(json.dumps({"deploy_sha": "abc1234", "deploy_actor": "josias"}), encoding="utf-8")
    (d / "trading_bot.prod.mainnet.log").write_text("\n".join(
        [_line(now - timedelta(minutes=i), "INFO", f"worker linha {i}") for i in range(300, 0, -1)]
        + [_line(now, "ERROR", "Worker falhou: HTTP 418")]) + "\n", encoding="utf-8")
    (d / "worker.out.log").write_text("Traceback (most recent call last):\nKeyError: 'x'\n", encoding="utf-8")
    (d / "control.json").write_text(json.dumps({"paused": True, "new_cycles": False,
                                                 "commands": [{"id": "c1", "cmd": "close_all", "reason": "painel"}]}), encoding="utf-8")
    (d / "control_ack.json").write_text(json.dumps([{"id": "c0", "ok": True, "error": None, "at": "t"}]), encoding="utf-8")
    return app, client, aid, plain, d


def test_erros_groups_within_window_and_ignores_old_lines(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    tools = op.OperatorTools(app.config["PLATFORM"], 1)
    out = tools.tool_erros(horas=24)
    assert out["conta"] == 1 and out["horas"] == 24
    by_msg = {g["mensagem"]: g["n"] for g in out["grupos"]}
    assert by_msg["Timeout na exchange: read timed out (ADAUSDT)"] == 1 and by_msg["Timeout na exchange: read timed out (BNBUSDT)"] == 1
    assert by_msg["Saldo stale há 120s"] == 1 and by_msg["Traceback (most recent call last):"] == 1
    assert not any("Falha antiga" in m for m in by_msg) and out["total"] == 5
    assert out["grupos"][0]["n"] >= out["grupos"][-1]["n"]
    assert tools.tool_erros(horas=999)["horas"] == op.HOURS_CAP   # clamp → entra a antiga
    assert any("Falha antiga" in g["mensagem"] for g in tools.tool_erros(horas=48)["grupos"])
    w = op.OperatorTools(app.config["PLATFORM"], aid).tool_erros()
    assert w["conta"] == aid and [g["mensagem"] for g in w["grupos"]] == ["Worker falhou: HTTP 418"]


def test_log_bot_filter_tail_paths_and_unknown_account(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    one, worker = op.OperatorTools(store, 1), op.OperatorTools(store, aid)
    out = worker.tool_log_bot(linhas=3)
    assert out["conta"] == aid and out["total_linhas"] == 301 and out["linhas"].count("\n") == 2 and "HTTP 418" in out["linhas"]
    filt = worker.tool_log_bot(linhas=500, filtro="LINHA 29")      # case-insensitive, antes da cauda, teto 200
    assert filt["total_linhas"] == 11 and filt["filtro"] == "linha 29" and filt["linhas"].count("\n") == 10
    assert "Ciclo ADAUSDT" in one.tool_log_bot(linhas=200)["linhas"]
    assert op.OperatorTools(store, 999).tool_log_bot() == {"erro": "conta desconhecida"}
    assert "rt" not in json.dumps(op.OperatorTools(store, 999).tool_log_bot())
    assert op.OperatorTools(store, plain).tool_log_bot()["erro"] == "sem log do bot"
    assert "KeyError" in worker.tool_log_worker_out()["linhas"] and one.tool_log_worker_out()["arquivo"] == "restart.log"
    r = one.tool_reinicios()
    assert r["total"] == 2 and r["inicios"] == 1 and "Bot saiu" in r["entradas"][0]["linha"]
    hb = worker.tool_heartbeat()
    assert hb["state"] == {"healthy": False} and hb["log"] == ""
    c = worker.tool_controle()
    assert c["control"]["paused"] is True and c["control"]["commands"][0]["cmd"] == "close_all" and c["acks"][0]["id"] == "c0"
    assert "erro" in one.tool_controle()
    assert one.tool_deploy()["deploy_info"]["deploy_sha"] == "abc1234"
    c1 = one.tool_conta()
    assert c1["id"] == 1 and c1["running"] is True and c1["worker_dir"] is False and c1["credits_balance"] is None
    cw = worker.tool_conta()
    assert cw["paused"] is True and cw["worker_dir"] is True and cw["user"] == "maria" and "credits_balance" in cw
    cp = op.OperatorTools(store, plain).tool_conta()
    assert cp["running"] is False and cp["paused"] is None
    with pytest.raises(LookupError):
        one.run("reiniciar", {})


def test_tools_of_one_account_never_return_another(monkeypatch, tmp_path):
    """Conta 1 (admin) e conta da maria: nenhuma ferramenta amarrada a uma devolve dado da outra, nem se o modelo mandar account_id."""
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    (tmp_path / "rt" / "heartbeat.log").write_text(f"heartbeat: OK | proc=True log_age=0.1min net=x\nheartbeat: conta {aid} DOWN | proc=False\n", encoding="utf-8")
    store = app.config["PLATFORM"]
    one, worker = op.OperatorTools(store, 1), op.OperatorTools(store, aid)
    for name in [t["name"] for t in op.TOOL_SCHEMAS]:
        assert "account_id" not in json.dumps(next(t for t in op.TOOL_SCHEMAS if t["name"] == name)["input_schema"])
        a, b = one.run(name, {}), worker.run(name, {})
        assert "maria" not in a and "HTTP 418" not in a and "KeyError" not in a and f"conta {aid}" not in a, name
        assert "admin" not in b and "ADAUSDT" not in b and "Iniciando bot" not in b, name
    hb = json.loads(one.run("heartbeat", {}))
    assert "accounts" not in hb["state"] and hb["log"].startswith("heartbeat: OK")
    assert json.loads(worker.run("heartbeat", {}))["log"] == f"heartbeat: conta {aid} DOWN | proc=False"
    with pytest.raises(TypeError):                       # modelo não escolhe conta: argumento extra quebra a chamada
        one.run("log_bot", {"account_id": aid})


def test_operator_target_checks_ownership(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    store = app.config["PLATFORM"]
    maria = {"id": store.account(aid)["user_id"], "role": "user"}
    admin = {"id": store.account(1)["user_id"], "role": "admin"}
    with app.test_request_context(f"/api/assistant?account={aid}"):
        assert assistant_routes._operator_target(store, maria) == aid and assistant_routes._operator_target(store, admin) == aid
    for qs, who in (("?account=1", maria), ("?account=999", admin)):
        with app.test_request_context("/api/assistant" + qs), pytest.raises(NotFound):
            assistant_routes._operator_target(store, who)
    with app.test_request_context("/api/assistant"):
        assert assistant_routes._operator_target(store, maria) == aid      # sem ?account: 1ª conta ativa do usuário


def test_run_redacts_and_clips_tail(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    out = op.OperatorTools(app.config["PLATFORM"], 1).run("erros", {"horas": 48})
    assert "sk-live-SEGREDO123" not in out and "api_key=<redacted>" in out and "987654:" not in out and "token=<redacted>" in out
    out = op.OperatorTools(app.config["PLATFORM"], aid).run("log_bot", {"linhas": 200})
    assert len(out) <= op.RESULT_CAP + 1 and "HTTP 418" in out            # cauda: a última linha sobrevive


def test_route_operator_scope_admin_only_and_stored_as_account_0(monkeypatch, tmp_path, on):
    provider = ai.FakeProvider([_tool_use("heartbeat"), _text("Conta 2 está DOWN no heartbeat.")])
    other = ai.FakeProvider([_tool_use("conta"), _text("ok")])
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    app.config["OPERATOR_PROVIDER"] = provider
    app.config["ASSISTANT_PROVIDER"] = ai.FakeProvider([_text("não devia chegar aqui")])
    # maria (user) não vê o chip Operador e leva 403 no escopo operador, sem tocar no provider
    assert 'data-scope="operator"' not in client.get("/").get_data(as_text=True)
    assert _post(client, f"/api/assistant?account={aid}", {"message": "oi", "scope": "operator"}).status_code == 403
    assert client.get("/api/assistant/history?scope=operator&conversation_id=1").status_code == 403
    assert provider.calls == []
    admin = app.test_client()
    _login(admin)
    assert 'data-scope="operator"' in admin.get("/").get_data(as_text=True)
    r = _post(admin, f"/api/assistant?account={aid}", {"message": "como estão os workers?", "scope": "operator"})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["reply"] == "Conta 2 está DOWN no heartbeat." and body["tool_calls"] == ["heartbeat"]
    first, second = provider.calls
    assert first["system"] == op.SYSTEM_PROMPT.format(account_id=aid) and f"SÓ a conta {aid}" in first["system"]
    assert [t["name"] for t in first["tools"]] == ["conta", "log_bot", "log_worker_out", "reinicios", "heartbeat", "controle", "deploy", "erros"]
    result = second["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and '"healthy": false' in result["content"]
    store = app.config["PLATFORM"]
    assert store._select("SELECT account_id FROM assistant_conversations")[0]["account_id"] == 0
    h = admin.get(f"/api/assistant/history?scope=operator&conversation_id={body['conversation_id']}").get_json()
    assert [(m["role"], m["tool_calls"]) for m in h["messages"]] == [("user", []), ("assistant", ["heartbeat"])]
    # a conversa do operador não aparece no escopo conta, e a conta continua pelo provider Sonnet
    assert admin.get(f"/api/assistant/history?conversation_id={body['conversation_id']}").status_code == 404
    assert app.config["ASSISTANT_PROVIDER"].calls == []
    # sem ?account: a conta do próprio admin (1), e só ela
    app.config["OPERATOR_PROVIDER"] = other
    assert _post(admin, "/api/assistant", {"message": "e a minha?", "scope": "operator"}).status_code == 200
    seen = other.calls[1]["messages"][-1]["content"][0]["content"]
    assert '"id": 1' in seen and "maria" not in seen
    assert _post(admin, "/api/assistant?account=999", {"message": "oi", "scope": "operator"}).status_code == 404


def test_flag_off_operator_scope_404(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    admin = app.test_client()
    _login(admin)
    assert _post(admin, "/api/assistant", {"message": "oi", "scope": "operator"}).status_code == 404
    assert admin.get("/api/assistant/history?scope=operator").status_code == 404
