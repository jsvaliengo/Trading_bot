"""Página Relatório Impostos (web/tax_report.py + /api/tax_report): conversão pela PTAX do dia, meses, planilhas e acesso."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tests.test_dashboard import _dashboard_config, _login, _make_bot  # noqa: F401 — fixture autouse do dashboard
from trading_bot.web import tax_report as tr
from trading_bot.web.platform import PlatformStore

NOW = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)


def ms(text):
    """Horário de Brasília → epoch ms."""
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=tr.TZ).timestamp() * 1000)


def row(when, kind, amount, tran, asset="USDT", symbol="UNIUSDT", balance=None):
    return {"tran_id": tran, "type": kind, "symbol": symbol, "time_ms": ms(when), "amount": amount, "asset": asset, "balance": balance}


@pytest.fixture
def platform(tmp_path):
    p = PlatformStore(str(tmp_path / "tax.db"), secret="s")
    p.create_account(p.create_user("ana", "senha-forte-123"), "bitget", "Real", "k", "s", "p", environment="prod")
    p.ptax_save([{"day": d, "buy": v - 0.01, "sell": v, "quoted_at": d + " 13:00:00"}
                 for d, v in (("2026-10-30", 5.0), ("2026-11-03", 6.0), ("2026-11-30", 5.5), ("2026-12-01", 5.2))])
    return p


def seed(p, *rows, coverage=("2026-10-10 00:00", "2026-12-16 11:00"), env="prod"):
    p.income_save(1, env, list(rows))
    if coverage:
        p.income_covered(1, env, "k", ms(coverage[0]), ms(coverage[1]))


def report(p, year=None, **over):
    return tr.build_report(p, {**p.all_accounts()[0], **over}, year, now=NOW)


def test_each_entry_uses_the_sell_rate_of_its_day_or_the_last_business_day_before(platform):
    seed(platform, row("2026-10-30 10:00", "REALIZED_PNL", 10, "a"),      # sexta: 5,00
         row("2026-10-31 10:00", "REALIZED_PNL", -4, "b"),                # sábado: ainda a de sexta
         row("2026-11-02 10:00", "COMMISSION", -1, "c"),                  # feriado: a de sexta, 30/10
         row("2026-11-03 10:00", "FUNDING_FEE", 2, "d"), row("2026-11-03 18:00", "FUNDING_FEE", -0.5, "e"))
    d = report(platform)
    octo, nov = d["months"][9], d["months"][10]
    assert octo["brl"] == {"gains": 50.0, "losses": -20.0, "fees": 0.0, "funding_paid": 0.0, "funding_received": 0.0, "trading": 30.0, "net": 30.0}
    assert nov["brl"] == {"gains": 0.0, "losses": 0.0, "fees": -5.0, "funding_paid": -3.0, "funding_received": 12.0, "trading": 0.0, "net": 4.0}
    assert d["total"]["brl"]["trading"] == 30.0 and d["total"]["brl"]["net"] == 34.0 and d["total"]["usd"]["net"] == 6.5
    assert d["total"]["entries"] == 5 and d["no_rate"] == 0


def test_month_closes_in_brasilia_not_utc(platform):
    seed(platform, row("2026-11-30 22:30", "REALIZED_PNL", 1, "a"),       # 01/12 01:30 UTC, ainda novembro aqui
         row("2026-12-01 00:10", "REALIZED_PNL", 1, "b"))
    d = report(platform)
    assert d["months"][10]["brl"]["gains"] == 5.5 and d["months"][11]["brl"]["gains"] == 5.2


def test_demo_transfers_and_other_types_stay_out(platform):
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", 100, "demo"), env="demo")
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", 1, "a"), row("2026-11-03 11:00", "TRANSFER", 500, "t"),
         row("2026-11-03 12:00", "TRANSFER", -80, "u"), row("2026-11-03 13:00", "tipo_novo", 7, "w"),
         row("2026-11-03 13:30", "bonus_issue", 3, "y"), row("2026-11-04 13:30", "bonus_issue", -1, "z"),
         row("2026-11-03 14:00", "COMMISSION", -0.01, "x", asset="BNB"))
    d = report(platform)
    assert d["total"]["usd"]["net"] == 1.0 and d["total"]["entries"] == 1
    assert d["transfers"] == {"in": 500.0, "out": -80.0, "entries": 2}
    assert d["other"] == [{"type": "bonus_issue", "label": "Bônus recebido", "known": True, "usd": 2.0, "entries": 2},
                          {"type": "tipo_novo", "label": "tipo_novo", "known": False, "usd": 7.0, "entries": 1}]
    assert d["other_assets"] == 1


def test_month_status_and_year_total_follow_the_coverage(platform):
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", 1, "a"))
    d = report(platform)
    assert [m["status"] for m in d["months"]] == ["none"] * 9 + ["partial", "complete", "open"]
    assert d["total"]["status"] == "partial" and d["year_open"] is True and d["years"] == [2026]
    assert d["coverage"] == {"from": "2026-10-10", "to": "2026-12-16"}
    # leitura parou 100 dias e voltou: novembro tem um buraco e dezembro não vem desde o dia 1
    platform._conn.execute("DELETE FROM income_coverage")
    platform.income_covered(1, "prod", "k", ms("2026-10-01 00:00"), ms("2026-11-20 00:00"))
    platform.income_covered(1, "prod", "k", ms("2026-12-05 00:00"), ms("2026-12-16 11:00"))
    assert [m["status"] for m in report(platform)["months"]][9:] == ["complete", "partial", "partial"]


def test_full_past_year_is_complete_and_unknown_year_is_refused(platform):
    platform.income_covered(1, "prod", "k", ms("2024-12-01 00:00"), ms("2026-12-16 11:00"))
    d = report(platform, 2025)
    assert d["total"]["status"] == "complete" and len(d["months"]) == 12 and d["year_open"] is False and d["years"] == [2026, 2025, 2024]
    for bad in (2023, 2027):
        with pytest.raises(ValueError):
            report(platform, bad)


def test_missing_rate_is_counted_and_never_guessed(platform):
    seed(platform, row("2026-12-14 10:00", "REALIZED_PNL", 10, "late"))   # último boletim: 01/12, 13 dias antes
    d = report(platform)
    assert d["no_rate"] == 1 and d["total"]["brl"]["gains"] == 0.0 and d["total"]["usd"]["gains"] == 10.0


def test_sum_is_checked_against_the_exchange_balance(platform):
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", 1, "a"))
    assert report(platform)["check"] is None                              # corretora que não informa saldo: sem conferência
    seed(platform, row("2026-11-04 10:00", "TRANSFER", 100, "1", balance=100), row("2026-11-05 10:00", "REALIZED_PNL", -30, "2", balance=69.8),
         row("2026-11-05 10:00", "COMMISSION", -0.2, "2", balance=69.8), row("2026-11-06 10:00", "bonus_issue", 5, "3", balance=74.8))
    assert report(platform)["check"] == {"diff": 0.0, "ok": True}         # transferência e bônus contam aqui, mesmo fora do resultado
    seed(platform, row("2026-12-16 10:00", "REALIZED_PNL", 1, "9", balance=500))
    assert report(platform)["check"]["ok"] is True                        # último dia lido ainda pode receber lançamento atrasado
    seed(platform, row("2026-11-07 10:00", "REALIZED_PNL", 1, "5", balance=63.3))   # faltou um de −12,50
    assert report(platform)["check"] == {"diff": 12.5, "ok": False}


@pytest.mark.parametrize("pnl, fee, result", [(100, -10, "gain"), (-100, -10, "loss"), (5, -10, "depends"), (0, -10, "loss")])
def test_outlook_follows_both_results_without_any_exempt_amount(platform, pnl, fee, result):
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", pnl, "a"), row("2026-11-03 10:00", "COMMISSION", fee, "a"))
    assert report(platform)["outlook"] == {"result": result, "final": False}   # o ano ainda corre


def test_outlook_is_final_only_when_nothing_is_missing(platform):
    def year():
        return tr.build_report(platform, platform.all_accounts()[0], 2026, now=datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc))["outlook"]
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", -3, "a"), coverage=("2025-12-30 00:00", "2027-02-01 00:00"))
    assert year() == {"result": "loss", "final": True}
    seed(platform, row("2026-11-04 10:00", "tipo_novo", 7, "b"), coverage=None)   # lançamento que o relatório não entende
    assert year() == {"result": "loss", "final": False}


def test_outlook_is_silent_without_a_result(platform):
    seed(platform, row("2026-11-03 11:00", "TRANSFER", 500, "t"))
    assert report(platform)["outlook"] is None


def test_months_add_up_to_the_year_to_the_cent(platform):
    seed(platform, *[row(f"2026-{m}-{d:02d} 10:00", "REALIZED_PNL", 0.3333 * (1 if d % 3 else -1), f"{m}{d}")
                     for m in (10, 11) for d in range(11, 29)], row("2026-12-01 10:00", "COMMISSION", -0.0377, "z"))
    d = report(platform)
    for cur in ("brl", "usd"):
        for k in tr.PARTS + ("trading", "net"):
            assert d["total"][cur][k] == round(sum(m[cur][k] for m in d["months"]), 2), (cur, k)


def test_empty_demo_account_and_credits(platform):
    d = report(platform, environment="demo")
    assert d["has_data"] is False and d["test"] is True and d["total"]["status"] == "none" and d["coverage"] is None
    platform.add_credit(1, "topup", 20, "pix", amount_brl=100.0, rate=5.0)
    platform.add_credit(1, "topup", 5, "manual")
    platform.add_credit(1, "consume", 3, "c1")
    year = datetime.now(tr.TZ).year
    got = tr.build_report(platform, platform.all_accounts()[0], year)
    assert got["credits"] == {"entries": 2, "brl": 100.0, "usdt": 5.0} and got["total"]["brl"]["net"] == 0.0


def test_demo_account_shows_its_own_rows_marked_as_test_until_it_has_been_real(platform):
    platform.set_account_environment(1, "demo")
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", 100, "demo"), env="demo")
    d = report(platform)
    assert d["test"] is True and d["has_data"] and d["total"]["brl"]["trading"] == 600.0
    assert all(x.startswith("TESTE ") for x in tr.months_csv(d).strip().split("\r\n")[1:])
    acc = platform.all_accounts()[0]
    assert ";TESTE;;#demo" in tr.entries_csv(platform, acc, 2026)
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", 1, "real"))     # passou pela conta real: demo some, mesmo voltando a demo
    for env in ("prod", "demo"):
        platform.set_account_environment(1, env)
        d, acc = report(platform), platform.all_accounts()[0]
        assert d["test"] is False and d["total"]["brl"]["trading"] == 6.0
        assert "#demo" not in tr.entries_csv(platform, acc, 2026) and "TESTE" not in tr.months_csv(d)


def test_csv_files_open_in_brazilian_excel(platform):
    seed(platform, row("2026-10-31 22:30", "REALIZED_PNL", -4.5, "1234567890123456789", balance=95.5), row("2026-11-03 11:00", "TRANSFER", 500, "t"))
    seed(platform, row("2026-11-03 10:00", "REALIZED_PNL", 100, "demo"), env="demo", coverage=None)
    months = tr.months_csv(report(platform)).split("\r\n")
    assert months[0].startswith("\ufeffMês;Situação;Lançamentos;Ganhos (R$);Perdas (R$)")
    assert months[10].startswith("10/2026;Parcial;1;0,00;-22,50;") and months[13].startswith("Total 2026;Parcial;1;0,00;-22,50;")
    lines = tr.entries_csv(platform, platform.all_accounts()[0], 2026).strip().split("\r\n")
    assert lines[1] == "31/10/2026;22:30:00;Resultado da operação;UNIUSDT;-4,50000000;USDT;30/10/2026;5,0000;-22,500000;sim;95,50000000;#1234567890123456789"
    assert lines[2].endswith(";não;;#t") and len(lines) == 3               # transferência aparece, mas não entra; demo nem aparece


# ---- rota e página ----

@pytest.fixture
def site(monkeypatch, tmp_path):
    from trading_bot.core.config import config
    monkeypatch.setattr(config, "PLATFORM_SECRET", "segredo", raising=False)
    from trading_bot.web.app import create_app
    app, _ = create_app(_make_bot())
    store = app.config["PLATFORM"]
    ids = {n: store.create_account(store.create_user(n, "senha-forte"), "bitget", n, "k", "s", "p", environment="prod") for n in ("maria", "joao")}
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    store.income_save(ids["joao"], "prod", [{"tran_id": "j", "type": "REALIZED_PNL", "symbol": "X", "time_ms": now - 1000, "amount": 9, "asset": "USDT"}])
    store.income_covered(ids["joao"], "prod", "k", now - 5 * 86_400_000, now)
    client = app.test_client()
    return SimpleNamespace(app=app, client=client, ids=ids)


def test_route_shows_only_the_accounts_the_user_can_see(site):
    assert site.client.get("/api/tax_report").status_code == 401
    _login(site.client, "maria", "senha-forte")
    mine = site.client.get("/api/tax_report").get_json()
    assert mine["ok"] and mine["has_data"] is False
    for q in ("", "&format=csv", "&format=entries"):
        assert site.client.get(f"/api/tax_report?account={site.ids['joao']}{q}").status_code == 404
    assert site.client.get("/api/tax_report?year=1999").status_code == 400 and site.client.get("/api/tax_report?year=abc").status_code == 400


def test_route_downloads_for_the_owner(site):
    _login(site.client, "joao", "senha-forte")
    d = site.client.get("/api/tax_report").get_json()
    assert d["has_data"] and d["total"]["usd"]["trading"] == 9.0
    r = site.client.get(f"/api/tax_report?year={d['year']}&format=entries")
    assert r.mimetype == "text/csv" and "lancamentos.csv" in r.headers["Content-Disposition"] and "#j" in r.data.decode("utf-8")
    assert "Total" in site.client.get(f"/api/tax_report?year={d['year']}&format=csv").data.decode("utf-8")


@pytest.mark.parametrize("layout", ["mesa", "orbita"])
def test_page_is_in_the_menu_of_both_layouts_with_the_warnings(site, layout):
    store = site.app.config["PLATFORM"]
    store.set_layout(store.user_by_name("maria")["id"], layout)
    _login(site.client, "maria", "senha-forte")
    html = site.client.get("/").data.decode()
    assert f'data-layout="{layout}"' in html and f"css/{layout}.css" in html
    assert 'href="#tax" data-page="tax" title="Relatório Impostos"' in html and "<span>Relatório Impostos</span></a>" in html
    page = html.split('<div class="page" data-page="tax"')[1].split('<div class="page"')[0]
    for text in ("Prévia", "não substitui um contador", "PTAX de venda", "DeCripto", "horário de Brasília", "últimos 90 dias", "Liquidação"):
        assert text in page, text
    js = open("trading_bot/web/static/js/main.js", encoding="utf-8").read()
    assert "taxVisible(name === 'tax');" in js and "Conta demo: estes números são de teste" in js and 'id="tax-tag"' in page
    assert 'id="tax-outlook"' in page and "Declare mesmo assim" in js and "sem valor isento" in js   # o selo nunca dispensa de declarar
    assert "não bate com o saldo informado pela corretora" in js and "A soma confere com o saldo da corretora" in js
