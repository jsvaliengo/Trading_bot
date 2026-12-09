"""Agente do operador (PR C): ferramentas de arquivo sobre RUNTIME_DIR fabricado (conta 1 + conta com worker), redação,
corte pela cauda, scope=operator na rota (403 sem admin, Haiku provider fake, conversa com account_id 0)."""
import json
from datetime import datetime, timedelta

import pytest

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
    tools = op.OperatorTools(app.config["PLATFORM"])
    out = tools.tool_erros(1, horas=24)
    assert out["conta"] == 1 and out["horas"] == 24
    by_msg = {g["mensagem"]: g["n"] for g in out["grupos"]}
    assert by_msg["Timeout na exchange: read timed out (ADAUSDT)"] == 1 and by_msg["Timeout na exchange: read timed out (BNBUSDT)"] == 1
    assert by_msg["Saldo stale há 120s"] == 1 and by_msg["Traceback (most recent call last):"] == 1
    assert not any("Falha antiga" in m for m in by_msg) and out["total"] == 5
    assert out["grupos"][0]["n"] >= out["grupos"][-1]["n"]
    assert op.OperatorTools(app.config["PLATFORM"]).tool_erros(1, horas=999)["horas"] == op.HOURS_CAP   # clamp → entra a antiga
    assert any("Falha antiga" in g["mensagem"] for g in tools.tool_erros(1, horas=48)["grupos"])
    assert tools.tool_erros(aid)["grupos"] == [{"mensagem": "Worker falhou: HTTP 418", "n": 1, "ultimo": tools.tool_erros(aid)["grupos"][0]["ultimo"]}]


def test_log_bot_filter_tail_paths_and_unknown_account(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    tools = op.OperatorTools(app.config["PLATFORM"])
    out = tools.tool_log_bot(aid, linhas=3)
    assert out["conta"] == aid and out["total_linhas"] == 301 and out["linhas"].count("\n") == 2 and "HTTP 418" in out["linhas"]
    filt = tools.tool_log_bot(aid, linhas=500, filtro="LINHA 29")      # case-insensitive, antes da cauda, teto 200
    assert filt["total_linhas"] == 11 and filt["filtro"] == "linha 29" and filt["linhas"].count("\n") == 10
    assert "Ciclo ADAUSDT" in tools.tool_log_bot(1, linhas=200)["linhas"]
    assert tools.tool_log_bot(999) == {"erro": "conta desconhecida"} and tools.tool_log_bot("x") == {"erro": "conta desconhecida"}
    assert "rt" not in json.dumps(tools.tool_log_bot(999))
    assert tools.tool_log_bot(plain)["erro"] == "sem log do bot"
    assert "KeyError" in tools.tool_log_worker_out(aid)["linhas"] and tools.tool_log_worker_out(1)["arquivo"] == "restart.log"
    r = tools.tool_reinicios(1)
    assert r["total"] == 2 and r["inicios"] == 1 and "Bot saiu" in r["entradas"][0]["linha"]
    hb = tools.tool_heartbeat()
    assert hb["state"]["accounts"][str(aid)]["healthy"] is False and hb["log"].count("\n") == 19
    c = tools.tool_controle(aid)
    assert c["control"]["paused"] is True and c["control"]["commands"][0]["cmd"] == "close_all" and c["acks"][0]["id"] == "c0"
    assert "erro" in tools.tool_controle(1)
    assert tools.tool_deploy()["deploy_info"]["deploy_sha"] == "abc1234"
    contas = {c["id"]: c for c in tools.tool_contas()["contas"]}
    assert contas[1]["running"] is True and contas[1]["worker_dir"] is False and contas[1]["credits_balance"] is None
    assert contas[aid]["paused"] is True and contas[aid]["worker_dir"] is True and contas[aid]["user"] == "maria" and "credits_balance" in contas[aid]
    assert contas[plain]["running"] is False and contas[plain]["paused"] is None
    with pytest.raises(LookupError):
        tools.run("reiniciar", {})


def test_run_redacts_and_clips_tail(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    tools = op.OperatorTools(app.config["PLATFORM"])
    out = tools.run("erros", {"account_id": 1, "horas": 48})
    assert "sk-live-SEGREDO123" not in out and "api_key=<redacted>" in out and "987654:" not in out and "token=<redacted>" in out
    out = tools.run("log_bot", {"account_id": aid, "linhas": 200})
    assert len(out) <= op.RESULT_CAP + 1 and "HTTP 418" in out            # cauda: a última linha sobrevive


def test_route_operator_scope_admin_only_and_stored_as_account_0(monkeypatch, tmp_path, on):
    provider = ai.FakeProvider([_tool_use("heartbeat"), _text("Conta 2 está DOWN no heartbeat.")])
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
    r = _post(admin, "/api/assistant", {"message": "como estão os workers?", "scope": "operator"})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["reply"] == "Conta 2 está DOWN no heartbeat." and body["tool_calls"] == ["heartbeat"]
    first, second = provider.calls
    assert first["system"] == op.SYSTEM_PROMPT and "assistente do operador" in first["system"]
    assert [t["name"] for t in first["tools"]] == ["contas", "log_bot", "log_worker_out", "reinicios", "heartbeat", "controle", "deploy", "erros"]
    result = second["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and '"healthy": false' in result["content"]
    store = app.config["PLATFORM"]
    assert store._select("SELECT account_id FROM assistant_conversations")[0]["account_id"] == 0
    h = admin.get(f"/api/assistant/history?scope=operator&conversation_id={body['conversation_id']}").get_json()
    assert [(m["role"], m["tool_calls"]) for m in h["messages"]] == [("user", []), ("assistant", ["heartbeat"])]
    # a conversa do operador não aparece no escopo conta, e a conta continua pelo provider Sonnet
    assert admin.get(f"/api/assistant/history?conversation_id={body['conversation_id']}").status_code == 404
    assert app.config["ASSISTANT_PROVIDER"].calls == []


def test_flag_off_operator_scope_404(monkeypatch, tmp_path):
    app, client, aid, plain, d = _runtime(monkeypatch, tmp_path)
    admin = app.test_client()
    _login(admin)
    assert _post(admin, "/api/assistant", {"message": "oi", "scope": "operator"}).status_code == 404
    assert admin.get("/api/assistant/history?scope=operator").status_code == 404
