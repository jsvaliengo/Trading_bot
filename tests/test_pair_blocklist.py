"""Moedas bloqueadas pelo dono da conta (services/pair_blocklist.py): validação pura e leitor com cache."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from trading_bot.services.martingale_pair_score import COINTECH2U_RED, COINTECH2U_SHEET
from trading_bot.services.pair_blocklist import MAX_BLOCKED, UNIVERSE, AccountBlocklist, normalize


def test_normalize_accepts_bases_and_symbols_dedupes_and_keeps_sheet_order():
    assert normalize([]) == []
    assert normalize(["trx", "ADAUSDT", " ada "]) == ["ADA", "TRX"]          # ordem da planilha, sem repetir
    assert normalize(UNIVERSE[:MAX_BLOCKED]) == list(UNIVERSE[:MAX_BLOCKED])


@pytest.mark.parametrize("bad", [["DOGE"], ["BTC"], [""], [None], ["ADA", "XYZ"], "ADA", None, 5])
def test_normalize_rejects_coins_outside_the_strategy_and_non_lists(bad):
    # DOGE é vermelha fixa da planilha (o robô já não opera) e BTC nem está nela: nada disso é bloqueável
    with pytest.raises(ValueError):
        normalize(bad)


def test_normalize_caps_the_list_so_every_sheet_row_still_has_coins():
    with pytest.raises(ValueError, match=f"no máximo {MAX_BLOCKED}"):
        normalize(UNIVERSE[:MAX_BLOCKED + 1])
    assert len(UNIVERSE) - MAX_BLOCKED > max(row[8] for row in COINTECH2U_SHEET)   # sobra moeda pra maior faixa
    assert not set(UNIVERSE) & set(COINTECH2U_RED)


def test_account_blocklist_reads_with_ttl_and_keeps_last_list_on_failure(caplog):
    db = {"coins": ["ADA"], "fail": False, "reads": 0}

    def account_blocked(_id):
        db["reads"] += 1
        if db["fail"]:
            raise RuntimeError("database is locked")
        return list(db["coins"])

    bl = AccountBlocklist(lambda: SimpleNamespace(account_blocked=account_blocked), 7, ttl=30.0)
    assert bl.get() == {"ADAUSDT"} and bl.get() == {"ADAUSDT"} and db["reads"] == 1   # cache: uma leitura
    db["coins"] = ["ADA", "BNB"]
    assert bl.get() == {"ADAUSDT"}                                                    # ainda dentro do TTL
    bl._read_at = -1e9
    assert bl.get() == {"ADAUSDT", "BNBUSDT"}
    db["fail"] = True
    bl._read_at = -1e9
    assert bl.get() == {"ADAUSDT", "BNBUSDT"} and "ilegíveis" in caplog.text          # falha mantém a última lista
    caplog.clear()
    bl._read_at = -1e9
    assert bl.get() == {"ADAUSDT", "BNBUSDT"} and "ilegíveis" not in caplog.text      # avisa uma vez só
    db.update(fail=False, coins=["DOGE"])                                             # lixo no banco: não aplica, mantém
    bl._read_at = -1e9
    assert bl.get() == {"ADAUSDT", "BNBUSDT"}
    db["coins"] = []
    bl._read_at = -1e9
    assert bl.get() == frozenset()


def test_account_blocklist_seed_holds_until_first_successful_read():
    def broken():
        raise RuntimeError("sem banco")
    bl = AccountBlocklist(broken, 3)
    bl.seed(["TRXUSDT"])
    assert bl.get() == {"TRXUSDT"}
    bl.seed(None)
    assert bl.symbols == frozenset()
