"""Extrato da corretora e PTAX guardados no platform.db (web/income_ledger.py): tabelas, rotina e daemon."""
from datetime import date
from types import SimpleNamespace

import pytest

from trading_bot.core.config import config as global_config
from trading_bot.web import income_ledger
from trading_bot.web.platform import PlatformStore

DAY = income_ledger.DAY_MS
NOW = 1_800_000_000_000


@pytest.fixture
def platform(tmp_path):
    p = PlatformStore(str(tmp_path / "platform.db"), secret="s")
    uid = p.create_user("ana", "senha-forte-123")
    p.create_account(uid, "bitget", "Conta A", "k", "s", "p", environment="prod")
    p.create_account(uid, "bitget", "Conta B", "k", "s", "p", environment="demo")
    return p


def _bill(t, kind="REALIZED_PNL", amount="1.5", tran="b1", symbol="UNIUSDT"):
    return {"time": t, "incomeType": kind, "income": amount, "symbol": symbol, "asset": "USDT", "tranId": tran}


class FakeExchange:
    """Como a Bitget: com start_time devolve tudo da janela, ignorando o limit."""

    def __init__(self, rows, error=None):
        self.rows, self.error, self.calls = rows, error, []

    def get_income_history(self, limit=100, start_time=None, raise_errors=False, **_):
        self.calls.append(start_time)
        if self.error:
            raise self.error
        return [r for r in self.rows if r["time"] >= (start_time or 0)]


class PagedExchange(FakeExchange):
    """Como a Binance: corta em `limit` a partir de start_time."""

    def get_income_history(self, limit=100, start_time=None, raise_errors=False, **_):
        return super().get_income_history(limit, start_time, raise_errors)[:limit]


def _app(platform, exchanges, bots=()):
    return SimpleNamespace(config={"PLATFORM": platform, "BOTS": {i: object() for i in bots},
                                   "ACCOUNT_HANDLE": lambda acc: (SimpleNamespace(exchange=exchanges[acc["id"]])
                                                                  if acc["id"] in exchanges else None)})


def _ptax_get(values, calls=None):
    def get(url, params=None, timeout=None):
        if calls is not None:
            calls.append(params)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"value": values})
    return get


PTAX_VALUES = [{"cotacaoCompra": 5.568, "cotacaoVenda": 5.5686, "dataHoraCotacao": "2026-12-01 13:08:23.32688"},
               {"cotacaoCompra": 5.5906, "cotacaoVenda": 5.5912, "dataHoraCotacao": "2026-12-02 13:03:17.77758"}]


# ---- tabelas ----

def test_income_save_dedups_by_account_tran_and_type(platform):
    rows = [income_ledger._row(_bill(NOW, "REALIZED_PNL", "2.0", "b1")),
            income_ledger._row(_bill(NOW, "COMMISSION", "-0.1", "b1"))]   # mesmo bill da Bitget: pnl e taxa
    assert platform.income_save(1, "prod", rows) == 2
    assert platform.income_save(1, "prod", rows) == 0                     # releitura não duplica
    assert platform.income_save(2, "demo", rows) == 2                     # outra conta é outra chave
    got = platform.income_rows(1)
    assert [(r["income_type"], r["amount"], r["environment"]) for r in got] == [("COMMISSION", -0.1, "prod"), ("REALIZED_PNL", 2.0, "prod")]
    assert platform.income_rows(1, from_ms=NOW + 1) == [] and len(platform.income_rows(1, to_ms=NOW + 1)) == 2


def test_old_database_gains_the_balance_and_rereads_the_window(tmp_path):
    path = str(tmp_path / "old.db")
    p = PlatformStore(path, secret="s")
    p.create_account(p.create_user("ana", "senha-forte-123"), "bitget", "A", "k", "s", "p", environment="prod")
    p._conn.executescript(f"""DROP TABLE income_ledger;
        CREATE TABLE income_ledger (account_id INTEGER NOT NULL, tran_id TEXT NOT NULL, income_type TEXT NOT NULL, symbol TEXT NOT NULL DEFAULT '',
            time_ms INTEGER NOT NULL, amount REAL NOT NULL, asset TEXT NOT NULL DEFAULT 'USDT', environment TEXT NOT NULL, fetched_at TEXT NOT NULL,
            PRIMARY KEY (account_id, tran_id, income_type));
        INSERT INTO income_ledger VALUES (1, '7', 'REALIZED_PNL', 'X', {NOW}, 2.0, 'USDT', 'prod', 'antes');""")
    p.income_covered(1, "prod", "k1", NOW - 5 * DAY, NOW)
    p._conn.close()
    p = PlatformStore(path, secret="s")
    assert p.income_cursor(1, "prod", "k1") is None                       # a versão antiga pulava a liquidação: lê os 89 dias de novo
    rows = [income_ledger._row({**_bill(NOW, amount="2.0", tran="7"), "balance": "102.5"})]
    assert p.income_save(1, "prod", rows, "k1") == 1 and p.income_save(1, "prod", rows, "k2") == 0
    assert [(r["amount"], r["balance"]) for r in p.income_rows(1)] == [(2.0, 102.5)]   # só preenche o saldo que faltava
    p.income_covered(1, "prod", "k1", NOW - DAY, NOW)
    p._conn.close()
    assert PlatformStore(path, secret="s").income_cursor(1, "prod", "k1") == NOW       # nas próximas subidas continua de onde parou


def _ledger(platform, *bills, key="k1", env="prod"):
    """bills: (minuto, tran_id, tipo, valor, saldo)."""
    platform.income_save(1, env, [income_ledger._row({**_bill(NOW + m * 60_000, k, v, t), "balance": b}) for m, t, k, v, b in bills], key)


def _gaps(platform):
    return [round(g, 6) for g in platform.income_balance_gaps(1, "prod", NOW - DAY, NOW + DAY)]


def test_balance_gap_is_zero_only_when_nothing_is_missing(platform):
    assert _gaps(platform) == []
    _ledger(platform, (0, "8", "TRANSFER", "100", "100"))
    assert _gaps(platform) == []                                          # um lançamento só não tem com o que comparar
    _ledger(platform, (1, "9", "REALIZED_PNL", "5", "104.9"), (1, "9", "COMMISSION", "-0.1", "104.9"),   # mesmo bill: um saldo só
            (2, "10", "bonus_issue", "3", "107.9"), (2, "11", "FUNDING_FEE", "-0.4", "107.5"))           # mesmo horário: "10" vem antes de "11"
    assert _gaps(platform) == [0.0]
    _ledger(platform, (3, "13", "REALIZED_PNL", "1", "68.5"))             # o "12" (−40) não chegou
    assert _gaps(platform) == [-40.0]
    _ledger(platform, (3, "12", "REALIZED_PNL", "-40", "67.5"))
    assert _gaps(platform) == [0.0]


def test_balance_gap_ignores_key_change_and_rows_without_balance(platform):
    _ledger(platform, (0, "1", "REALIZED_PNL", "5", "105"), (1, "2", "REALIZED_PNL", "5", "110"))
    _ledger(platform, (2, "3", "REALIZED_PNL", "1", "9001"), (3, "4", "REALIZED_PNL", "1", "9002"), key="k2")   # outra carteira
    _ledger(platform, (4, "5", "REALIZED_PNL", "7", ""), (5, "6", "REALIZED_PNL", "7", "1"), env="demo")
    assert _gaps(platform) == [0.0]


def test_row_without_tran_id_gets_stable_key_and_skips_garbage():
    r = income_ledger._row({"time": NOW, "incomeType": "FUNDING_FEE", "income": "-0.02", "symbol": "ADAUSDT"})
    assert r["tran_id"] == f"{NOW}:ADAUSDT:-0.02" and r["amount"] == -0.02 and r["asset"] == "USDT"
    assert income_ledger._row({"time": 0, "incomeType": "FUNDING_FEE"}) is None
    assert income_ledger._row({"time": NOW, "incomeType": ""}) is None


def test_ptax_save_and_rows(platform):
    assert platform.ptax_last_day() is None
    rows = income_ledger.fetch_ptax(date(2026, 12, 1), date(2026, 12, 2), _ptax_get(PTAX_VALUES))
    assert rows[0] == {"day": "2026-12-01", "buy": 5.568, "sell": 5.5686, "quoted_at": "2026-12-01 13:08:23"}
    assert platform.ptax_save(rows) == 2 and platform.ptax_save(rows) == 0
    assert platform.ptax_last_day() == "2026-12-02"
    assert [r["day"] for r in platform.ptax_rows("2026-12-02", "2026-12-31")] == ["2026-12-02"]


# ---- extrato por conta ----

def test_first_sync_backfills_89_days_then_resumes_with_one_day_overlap(platform):
    ex = FakeExchange([_bill(NOW - 10 * DAY, tran="a"), _bill(NOW - 2 * DAY, "TRANSFER", "100", "t")])
    app = _app(platform, {1: ex})
    acc = platform.all_accounts()[0]
    assert income_ledger.sync_account(app, acc, now_ms=NOW) == 2          # TRANSFER também fica guardado
    assert ex.calls == [NOW - 89 * DAY]
    ex.rows.append(_bill(NOW + DAY, "FUNDING_FEE", "-0.3", "f"))
    assert income_ledger.sync_account(app, acc, now_ms=NOW + 2 * DAY) == 1
    assert ex.calls[-1] == NOW - DAY                                      # até onde já leu − 1 dia
    assert len(platform.income_rows(1)) == 3
    assert platform.income_coverage(1, "prod") == [[NOW - 89 * DAY, NOW + 2 * DAY]] and platform.income_coverage(1, "demo") == []


def test_demo_to_real_and_new_key_reread_the_whole_window(platform):
    ex = FakeExchange([_bill(NOW - 5 * DAY, tran="a")])
    app = _app(platform, {1: ex})
    platform.set_account_environment(1, "demo")
    income_ledger.sync_account(app, platform.all_accounts()[0], now_ms=NOW)
    platform.set_account_environment(1, "prod")                           # ligou a conta real: não continua de onde a demo parou
    ex.rows = [_bill(NOW - 60 * DAY, tran="real")]
    assert income_ledger.sync_account(app, platform.all_accounts()[0], now_ms=NOW + DAY) == 1
    assert ex.calls == [NOW - 89 * DAY, NOW - 88 * DAY]
    assert [(r["tran_id"], r["environment"]) for r in platform.income_rows(1)] == [("real", "prod"), ("a", "demo")]
    platform.set_account_keys(1, "k2", "s2", "p2")                        # chave nova pode ser de outra conta na corretora
    income_ledger.sync_account(app, platform.all_accounts()[0], now_ms=NOW + 2 * DAY)
    assert ex.calls[-1] == NOW - 87 * DAY
    assert platform.income_coverage(1, "prod") == [[NOW - 88 * DAY, NOW + 2 * DAY]]   # períodos das duas chaves, unidos


def test_coverage_shows_the_gap_after_a_long_stop_and_a_failed_read(platform):
    ex = FakeExchange([])
    app, acc = _app(platform, {1: ex}), platform.all_accounts()[0]
    income_ledger.sync_account(app, acc, now_ms=NOW)
    income_ledger.sync_account(app, acc, now_ms=NOW + 120 * DAY)          # 120 dias parado: 31 dias que a corretora não devolve mais
    assert platform.income_coverage(1, "prod") == [[NOW - 89 * DAY, NOW], [NOW + 31 * DAY, NOW + 120 * DAY]]
    ex.error = RuntimeError("429")
    with pytest.raises(RuntimeError):
        income_ledger.sync_account(app, acc, now_ms=NOW + 121 * DAY)
    assert platform.income_coverage(1, "prod")[-1][1] == NOW + 120 * DAY  # leitura que falhou não conta como lida


def test_coverage_stops_at_the_last_row_when_paging_is_cut(platform, monkeypatch):
    monkeypatch.setattr(income_ledger, "PAGE", 2)
    monkeypatch.setattr(income_ledger, "MAX_PAGES", 2)
    ex = PagedExchange([_bill(NOW - DAY + i, tran=f"r{i}") for i in range(9)])
    income_ledger.sync_account(_app(platform, {1: ex}), platform.all_accounts()[0], now_ms=NOW)
    assert platform.income_coverage(1, "prod")[-1][1] == NOW - DAY + 2


def test_resume_never_asks_before_the_90_day_window(platform):
    platform.income_save(1, "prod", [income_ledger._row(_bill(NOW - 200 * DAY))])
    ex = FakeExchange([])
    income_ledger.sync_account(_app(platform, {1: ex}), platform.all_accounts()[0], now_ms=NOW)
    assert ex.calls == [NOW - 89 * DAY]


def test_paged_exchange_is_read_to_the_end(platform, monkeypatch):
    monkeypatch.setattr(income_ledger, "PAGE", 2)
    rows = [_bill(NOW - DAY + i, tran=f"r{i}") for i in range(5)]
    ex = PagedExchange(rows)
    assert income_ledger.sync_account(_app(platform, {1: ex}), platform.all_accounts()[0], now_ms=NOW) == 5
    assert len(ex.calls) > 2


def test_bot_account_environment_follows_the_process(platform, monkeypatch):
    monkeypatch.setattr(global_config, "BITGET_DEMO", True, raising=False)
    app = _app(platform, {1: FakeExchange([_bill(NOW - DAY)])}, bots=(1,))
    income_ledger.sync_account(app, platform.all_accounts()[0], now_ms=NOW)
    assert platform.income_rows(1)[0]["environment"] == "demo"            # coluna diz prod, o processo diz demo


# ---- passagem completa ----

def test_tick_isolates_failures_and_skips_inactive_or_keyless(platform, monkeypatch):
    uid = platform.users()[0]["id"]
    platform.create_account(uid, "bitget", "Sem chave", environment="prod")            # id 3: handle None
    platform.create_account(uid, "bitget", "Inativa", "k", "s", "p", environment="prod")  # id 4
    platform.set_account_active(4, False)
    inactive = FakeExchange([_bill(NOW)])
    app = _app(platform, {1: FakeExchange([], error=RuntimeError("bitget 429")),
                          2: FakeExchange([_bill(NOW, tran="x")]), 4: inactive})
    monkeypatch.setattr(income_ledger, "_now_ms", lambda: NOW + DAY)
    out = income_ledger.tick(app, get=_ptax_get(PTAX_VALUES))
    assert out == {"accounts": 1, "rows": 1, "ptax": 2, "errors": 1}
    assert len(platform.income_rows(2)) == 1 and inactive.calls == []


def test_ptax_first_sync_starts_jan_1_of_previous_year_then_resumes(platform):
    calls = []
    assert income_ledger.sync_ptax(platform, today=date(2026, 12, 14), get=_ptax_get(PTAX_VALUES, calls)) == 2
    assert calls[0]["@dataInicial"] == "'01-01-2025'" and calls[0]["@dataFinalCotacao"] == "'12-14-2026'"
    income_ledger.sync_ptax(platform, today=date(2026, 12, 14), get=_ptax_get([], calls))
    assert calls[1]["@dataInicial"] == "'12-03-2026'"                     # dia seguinte ao último guardado
    assert income_ledger.sync_ptax(platform, today=date(2026, 12, 2), get=_ptax_get([], calls)) == 0
    assert len(calls) == 2                                                # já em dia: nem chama o BCB


def test_ptax_failure_does_not_stop_the_pass(platform):
    def boom(*a, **k):
        raise ConnectionError("bcb fora")
    out = income_ledger.tick(_app(platform, {1: FakeExchange([_bill(NOW)])}), get=boom)
    assert out["rows"] == 1 and out["errors"] == 1 and out["ptax"] == 0


def test_flag_defaults_on():
    assert global_config.INCOME_LEDGER_ENABLED is True
