"""Perfis de estratégia (services/strategy_profiles.py): puros, derivados da linha da planilha."""
from __future__ import annotations

import logging

import pytest

from trading_bot.services.martingale_pair_score import COINTECH2U_SHEET
from trading_bot.services.strategy_profiles import (AUTO_PROFILE_THRESHOLD_USDT, DEFAULT_PROFILE, PROFILES, AccountProfile,
                                                    default_profile_for, profile_row, profile_stop_usdt, profile_tables)


def test_default_profile_for_splits_at_2000_and_skips_unknown_equity():
    assert AUTO_PROFILE_THRESHOLD_USDT == 2000.0
    assert default_profile_for(1999.99) == "moderate" and default_profile_for(2000.0) == "aggressive"
    assert default_profile_for(None) is None and default_profile_for(0.0) is None


@pytest.mark.parametrize("profile, equity, first, stop_usdt, stop_pct", [
    ("conservative", 300.0, 5.0, 0.0, 15.0),      # planilha 6 → ceil(3) → piso $5 (minNotional Bitget)
    ("conservative", 10_000.0, 14.0, 0.0, 15.0),  # 28 / 2
    ("moderate", 300.0, 5.0, 0.0, 25.0),      # $5 abaixo da faixa 3.000
    ("moderate", 10_000.0, 28.0, 0.0, 25.0),
    ("aggressive", 300.0, 6.0, 360.0, None),      # como hoje: stop 60 × 1ª ordem
    ("aggressive", 10_000.0, 28.0, 1680.0, None),
])
def test_profile_row_first_order_and_stop_mode(profile, equity, first, stop_usdt, stop_pct):
    row = profile_row(profile, equity)
    assert (row["first_order"], row["stop_usdt"], row["stop_pct"]) == (first, stop_usdt, stop_pct)
    assert (row["leverage"], row["levels"], row["mult"], row["profile"]) == (20, 9, 2, profile)
    assert row["coins"] == COINTECH2U_SHEET[1 if equity == 300.0 else -1][8]   # faixas/pares são os da planilha


@pytest.mark.parametrize("profile, firsts, stop_pct", [
    ("conservative", [5, 5, 5, 5, 5, 5, 6, 8, 9, 10, 11, 12, 14], 15.0),
    ("moderate", [5, 5, 5, 5, 5, 10, 12, 15, 17, 20, 21, 24, 28], 25.0),   # $5 até 2.000 (dono, 01/01/27)
    ("aggressive", [5, 6, 7, 8, 9, 10, 12, 15, 17, 20, 21, 24, 28], None),
])
def test_first_order_table_per_profile(profile, firsts, stop_pct):
    rows = [profile_row(profile, row[1]) for row in COINTECH2U_SHEET]
    assert [r["first_order"] for r in rows] == firsts
    assert all(r["stop_pct"] == stop_pct for r in rows)
    assert [r["coins"] for r in rows] == [row[8] for row in COINTECH2U_SHEET]
    assert [r["stop_usdt"] for r in rows] == ([0.0] * 13 if stop_pct else [60.0 * f for f in firsts])


def test_moderate_first_order_changes_exactly_at_3000():
    assert (profile_row("moderate", 2999.99)["first_order"], profile_row("moderate", 3000.0)["first_order"]) == (5.0, 10.0)


def test_profile_row_conservative_rounds_half_up_and_keeps_double_first():
    assert profile_row("conservative", 500.0)["first_order"] == 5.0    # 7 / 2 = 3,5 → 4 → piso $5
    assert profile_row("conservative", 2000.0)["first_order"] == 5.0   # 9 / 2 = 4,5 → 5
    assert profile_row("conservative", 4000.0)["first_order"] == 6.0   # 12 / 2
    assert profile_row("conservative", 300.0)["double_first"] is True and profile_row("conservative", 3000.0)["double_first"] is False


def test_aggressive_double_first_on_in_every_band():
    assert all(profile_row("aggressive", row[1])["double_first"] is True for row in COINTECH2U_SHEET)
    aggr = next(t for t in profile_tables() if t["key"] == "aggressive")
    assert all(r["double_first"] is True for r in aggr["rows"])


@pytest.mark.parametrize("profile", ["conservative", "moderate"])
def test_moderate_and_conservative_double_first_follow_the_sheet(profile):
    assert [profile_row(profile, row[1])["double_first"] for row in COINTECH2U_SHEET] == [row[7] for row in COINTECH2U_SHEET]
    assert [row[7] for row in COINTECH2U_SHEET][5:8] == [False, False, False]   # 3.000–5.000: OFF na planilha
    table = next(t for t in profile_tables() if t["key"] == profile)
    assert [r["double_first"] for r in table["rows"]] == [row[7] for row in COINTECH2U_SHEET]


def test_profile_row_below_first_band_and_unknown_key():
    assert profile_row("aggressive", 80.0) is None and profile_row("moderate", None) is None
    with pytest.raises(ValueError):
        profile_row("yolo", 300.0)
    assert DEFAULT_PROFILE == "aggressive" and set(PROFILES) == {"conservative", "moderate", "aggressive"}
    assert all(p["name"] and p["description"] for p in PROFILES.values())


def test_profile_stop_usdt_resolves_pct_profiles_at_that_equity():
    assert profile_stop_usdt("aggressive", 10_000.0) == 1680.0
    assert profile_stop_usdt("conservative", 10_000.0) == 1500.0 and profile_stop_usdt("moderate", 10_000.0) == 2500.0
    assert profile_stop_usdt("conservative", 50.0) == 0.0


def test_profile_tables_aligned_with_sheet_rows():
    tables = profile_tables()
    assert [t["key"] for t in tables] == list(PROFILES)
    for t in tables:
        assert len(t["rows"]) == len(COINTECH2U_SHEET) and t["name"] == PROFILES[t["key"]]["name"]
    aggr = next(t for t in tables if t["key"] == "aggressive")
    assert [r["stop_usdt"] for r in aggr["rows"]] == [row[6] for row in COINTECH2U_SHEET]
    assert next(t for t in tables if t["key"] == "conservative")["rows"][0] == {"first_order": 5.0, "stop_usdt": 0.0, "stop_pct": 15.0,
                                                                                         "double_first": True}


def test_account_profile_caches_and_fails_safe(monkeypatch, caplog):
    import trading_bot.services.strategy_profiles as sp
    clock = [0.0]
    monkeypatch.setattr(sp.time, "monotonic", lambda: clock[0])
    store = {"key": "conservative", "fail": False}

    class _Store:
        def account_profile(self, _id):
            if store["fail"]:
                raise RuntimeError("db locked")
            return store["key"]
    reader = AccountProfile(lambda: _Store(), account_id=7, ttl=30.0)
    assert reader.get() == "conservative"
    store["key"] = "moderate"
    assert reader.get() == "conservative"          # cache de 30 s
    clock[0] = 31.0
    assert reader.get() == "moderate"
    store["fail"] = True
    clock[0] = 62.0
    caplog.set_level(logging.WARNING)
    assert reader.get() == "moderate" and "Perfil da conta 7 ilegível" in caplog.text    # mantém o último conhecido
    caplog.clear()
    clock[0] = 93.0
    assert reader.get() == "moderate" and caplog.text == ""                              # 1 WARNING só
    store.update(fail=False, key="lixo")
    clock[0] = 124.0
    assert reader.get() == "moderate"                                                    # chave fora da lista: ignora
    assert AccountProfile(lambda: 1 / 0, 1).get() == DEFAULT_PROFILE                     # factory quebrada → default
