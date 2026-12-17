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
