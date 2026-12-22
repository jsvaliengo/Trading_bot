"""Moedas bloqueadas pelo dono da conta (services/pair_blocklist.py): validação pura e leitor com cache."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from trading_bot.services.martingale_pair_score import COINTECH2U_GREEN, COINTECH2U_RED
from trading_bot.services.pair_blocklist import AccountBlocklist, normalize

UNIVERSE = sorted(COINTECH2U_GREEN) + ["BTC", "PEPE"]   # universo dinâmico: qualquer perpétuo com volume


def test_normalize_accepts_bases_and_symbols_dedupes_and_sorts():
    assert normalize([]) == []
    assert normalize(["trx", "ADAUSDT", " ada "]) == ["ADA", "TRX"]          # alfabética, sem repetir
    assert normalize(["btc", "pepeusdt"], UNIVERSE) == ["BTC", "PEPE"]       # fora da planilha, mas no universo
    assert normalize(["BTC"]) == ["BTC"]                                     # sem universo (robô relendo): só o formato


@pytest.mark.parametrize("bad", [["DOGE"], ["XYZ"], [""], [None], ["ADA", "XYZ"], ["AD-A"], "ADA", None, 5])
def test_normalize_rejects_coins_outside_the_strategy_and_non_lists(bad):
    # DOGE é vermelha fixa da planilha (o robô já não opera) e XYZ não está no universo: nada disso é bloqueável
    with pytest.raises(ValueError):
        normalize(bad, UNIVERSE)


def test_normalize_accepts_non_ascii_base_listed_by_the_exchange():
    # Bitget lista perpétuo cripto com nome chinês ("龙虾USDT", 22/12/26): o painel o mostra, então tem que salvar
    assert normalize(["龙虾"], UNIVERSE + ["龙虾"]) == ["龙虾"]
    assert normalize(["龙虾USDT"]) == ["龙虾"]                                 # robô relendo o banco: mesmo formato
    for bad in (["螃蟹"], ["龙,虾"], ["龙 虾"]):                                   # fora do universo / separador da coluna
        with pytest.raises(ValueError):
            normalize(bad, UNIVERSE + ["龙虾"])


def test_account_blocklist_enforces_non_ascii_base():
    bl = AccountBlocklist(lambda: SimpleNamespace(account_blocked=lambda _id: ["龙虾"], account_blocked_all=lambda _id: False), 1)
    assert bl.get() == {"龙虾USDT"}                                              # o símbolo que o runner opera


def test_normalize_has_no_cap_the_owner_can_block_every_coin():
    assert normalize(UNIVERSE, UNIVERSE) == sorted(UNIVERSE)                  # todas: sem teto (era 10)
    assert not set(COINTECH2U_GREEN) & set(COINTECH2U_RED)


def test_account_blocklist_reads_with_ttl_and_keeps_last_list_on_failure(caplog):
    db = {"coins": ["ADA"], "fail": False, "reads": 0}

    def account_blocked(_id):
        db["reads"] += 1
        if db["fail"]:
            raise RuntimeError("database is locked")
        return list(db["coins"])

    bl = AccountBlocklist(lambda: SimpleNamespace(account_blocked=account_blocked, account_blocked_all=lambda _id: False), 7, ttl=30.0)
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
    assert bl.symbols == frozenset() and bl.all is False
    bl.seed([], True)                                          # marca salva no bot_state também segura o restart
    bl.get()
    assert bl.all is True


def test_account_blocklist_reads_the_all_coins_mark():
    db = {"all": True}
    bl = AccountBlocklist(lambda: SimpleNamespace(account_blocked=lambda _id: ["ADA"], account_blocked_all=lambda _id: db["all"]), 1)
    assert bl.get() == {"ADAUSDT"} and bl.all is True
    db["all"] = False                                          # liberou uma moeda: a marca desliga
    bl._read_at = -1e9
    bl.get()
    assert bl.all is False
