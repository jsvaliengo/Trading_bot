#!/usr/bin/env python3
"""
Pré-visualização do painel com dados FICTÍCIOS: sem exchange, sem chaves, sem rede, sem o bot.

    python scripts/dev_dashboard.py              # http://127.0.0.1:5050
    python scripts/dev_dashboard.py --port 5051

Serve para mexer no visual (templates/dashboard.html, static/css, static/js) e recarregar a página: o
bot em si não roda no Windows (usa fcntl), mas o Flask do dashboard roda em qualquer sistema.

Logins (senha = usuário):
    cliente  conta DEMO com worker e 21 posições em hedge (escada lida do bot_state do worker): a tela que um cliente vê
    real     conta REAL só leitura com o extrato e a PTAX de ~200 dias guardados: a página Relatório Impostos preenchida
    demo     admin; conta 1 = martingale deste processo (anel, pernas, controle rápido) + a conta do cliente como observador

Tudo fica numa pasta temporária apagada na saída; nada toca runtime/ nem a rede. O preço oscila sozinho para o
painel "andar". Salvar um .css/.js exige só F5 (o ?v= do estático é fixado no boot: use Ctrl+F5 se o navegador
insistir no cache); mexer no .html exige reiniciar o script.
"""
from __future__ import annotations

import argparse
import atexit
import itertools
import json
import math
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Windows não tem fcntl, e o painel importa core/engine_lock. Módulo vazio de propósito: basta para importar, e quem
# tentar pegar o lock de motor aqui recebe erro em vez de achar que travou.
try:
    import fcntl  # noqa: F401
except ModuleNotFoundError:
    sys.modules["fcntl"] = ModuleType("fcntl")

# (par, preço, casas) — 11 pares, LONG e SHORT em quase todos = 21 pernas
COINS = [("BTCUSDT", 68889.7, 1), ("ETHUSDT", 3542.1, 2), ("BNBUSDT", 612.4, 2), ("SOLUSDT", 171.3, 2), ("XRPUSDT", 0.5912, 4),
         ("ADAUSDT", 0.4471, 4), ("LINKUSDT", 14.82, 3), ("BCHUSDT", 455.7, 2), ("LTCUSDT", 82.07, 2), ("DOGEUSDT", 0.1583, 5),
         ("AVAXUSDT", 35.61, 3)]
PRICE = {s: p for s, p, _ in COINS}
LEVERAGE = 20
T0 = time.time()


def price_now(sym: str) -> float:
    """Preço fictício que oscila ±0,4% em torno da base (período de ~2 min, fase por par)."""
    phase = sum(map(ord, sym)) % 628 / 100.0
    return PRICE[sym] * (1 + 0.004 * math.sin((time.time() - T0) / 20.0 + phase))


def make_legs(rng: random.Random, pairs, levels_max: int = 9):
    """Pernas abertas: {key: {symbol, side, entry, qty, level, opened}}; a perna perdedora está funda na escada."""
    legs = {}
    for i, sym in enumerate(pairs):
        for side in ("LONG", "SHORT"):
            if sym == "AVAXUSDT" and side == "SHORT":
                continue   # 21 pernas, não 22
            deep = (i + (side == "SHORT")) % 4 == 0
            level = rng.randint(5, levels_max) if deep else rng.randint(1, 3)
            drift = (rng.uniform(0.02, 0.06) if deep else rng.uniform(-0.004, 0.006)) * (1 if side == "LONG" else -1)
            entry = PRICE[sym] * (1 + drift)
            notional = 22.0 * (1.35 ** level) * rng.uniform(0.9, 1.1)
            legs[f"{sym}_{side}"] = {"symbol": sym, "side": side, "entry": entry, "qty": notional / entry, "level": level,
                                     "opened": datetime.now(timezone.utc) - timedelta(hours=rng.uniform(0.3, 90))}
    return legs


class FakeExchange:
    """O que collect_* / pnl_report / fills / fees / klines chamam num cliente de exchange, com dados sintéticos."""

    def __init__(self, legs, wallet: float, seed: int):
        self.legs, self.wallet, self.rng = legs, wallet, random.Random(seed)
        day0 = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        self.income = []
        for d in range(34, -1, -1):   # extrato de 35 dias: ~8 fechamentos por dia, comissão em cada um, funding 3×/dia
            for _ in range(self.rng.randint(4, 12)):
                t = int((day0 - timedelta(days=d) + timedelta(minutes=self.rng.randint(0, 1439))).timestamp() * 1000)
                if t > time.time() * 1000:
                    continue
                sym = self.rng.choice(COINS)[0]
                pnl = self.rng.uniform(1.5, 14.0) if self.rng.random() < 0.9 else -self.rng.uniform(20.0, 70.0)
                self.income += [self._inc(t, "REALIZED_PNL", pnl, sym), self._inc(t, "COMMISSION", -abs(pnl) * 0.04 - 0.08, sym)]
            for h in (0, 8, 16):
                t = int((day0 - timedelta(days=d) + timedelta(hours=h)).timestamp() * 1000)
                if t <= time.time() * 1000:
                    self.income.append(self._inc(t, "FUNDING_FEE", self.rng.uniform(-0.9, 0.4), self.rng.choice(COINS)[0]))
        # rajada de fechamentos há 9 dias (stop de portfólio: 8 pernas em ~3 min): a queda brusca que o gráfico marca
        burst = random.Random(seed + 99)
        for k in range(8):
            t = int((day0 - timedelta(days=9) + timedelta(hours=14, minutes=30, seconds=20 * k)).timestamp() * 1000)
            pnl, sym = -burst.uniform(25.0, 60.0), COINS[k % len(COINS)][0]
            self.income += [self._inc(t, "REALIZED_PNL", pnl, sym), self._inc(t, "COMMISSION", -abs(pnl) * 0.04 - 0.08, sym)]
        self.income.sort(key=lambda i: i["time"])

    @staticmethod
    def _inc(t, kind, value, sym):
        return {"time": t, "incomeType": kind, "income": round(value, 4), "symbol": sym, "asset": "USDT"}

    def _positions(self):
        out = []
        for leg in self.legs.values():
            mark = price_now(leg["symbol"])
            upnl = (mark - leg["entry"]) * leg["qty"] * (1 if leg["side"] == "LONG" else -1)
            # cross + hedge: a corretora devolve liquidação sem sentido por perna (negativa, ou a centenas de % do preço)
            liq = -70.48 if leg["symbol"] == "LINKUSDT" and leg["side"] == "LONG" else mark * (149.42 if leg["side"] == "LONG" else 0.01)
            out.append({"symbol": leg["symbol"], "side": leg["side"], "quantity": leg["qty"], "entry_price": leg["entry"], "mark_price": mark,
                        "unrealized_pnl": upnl, "leverage": LEVERAGE, "liquidation_price": liq, "margin": leg["qty"] * mark / LEVERAGE})
        return out

    def get_open_positions(self, force_refresh=False):
        return self._positions()

    place_target_order = None   # existir basta: o cartão "Ordem pronta no alvo" aparece como numa conta Bitget, e nada é enviado

    def target_orders(self):
        return {}

    def get_account_info(self):
        pos = self._positions()
        upnl, margin = sum(p["unrealized_pnl"] for p in pos), sum(p["margin"] for p in pos)
        # margem cruzada: disponível = carteira − margem em uso; manutenção ≈ 1% do valor das posições (a distância até
        # a liquidação da conta sai daí: equity − manutenção)
        return {"wallet_balance": self.wallet, "unrealized_pnl": upnl, "margin_balance": self.wallet + upnl,
                "available_balance": self.wallet - margin, "total_initial_margin": margin,
                "maintenance_margin": margin * LEVERAGE * 0.01}

    def get_symbol_info(self, symbol):   # Trocar confere o mínimo da corretora
        return {"minNotional": 5.0, "quantityPrecision": 3, "pricePrecision": 4}

    def get_account_balance(self):
        return self.wallet

    def _since(self, start_ms):
        s = {"REALIZED_PNL": 0.0, "FUNDING_FEE": 0.0, "COMMISSION": 0.0}
        for i in self.income:
            if i["time"] >= start_ms:
                s[i["incomeType"]] += i["income"]
        return s

    def get_daily_pnl_from_binance(self):
        day = int(datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        s = self._since(day)
        return {"total": sum(s.values()), "realized_pnl": s["REALIZED_PNL"], "funding_fee": s["FUNDING_FEE"], "commission": s["COMMISSION"]}

    def get_cumulative_income_from_binance(self, start_ms=0):
        s = self._since(start_ms)
        return {"funding_fee": s["FUNDING_FEE"], "commission": s["COMMISSION"], "realized_pnl": s["REALIZED_PNL"]}

    def get_income_history(self, limit=1000, start_time=0, **kw):
        return [i for i in self.income if i["time"] >= (start_time or 0)][:limit]

    def get_fills(self, symbol=None, start_ms=None, end_ms=None, limit=500):
        out = []
        for n, i in enumerate(x for x in self.income if x["incomeType"] == "REALIZED_PNL"):
            if (start_ms and i["time"] < start_ms) or (end_ms and i["time"] > end_ms) or (symbol and i["symbol"] != symbol):
                continue
            px, long = PRICE[i["symbol"]], n % 2 == 0
            out.append({"time": i["time"], "symbol": i["symbol"], "side": "sell" if long else "buy", "action": "close",
                        "position_side": "LONG" if long else "SHORT", "price": px, "qty": 60.0 / px, "notional": 60.0, "fee": -0.036,
                        "fee_coin": "USDT", "profit": i["income"], "role": "taker", "order_id": f"o{n}", "trade_id": f"t{n}"})
        return out[-limit:]

    def get_klines_raw(self, symbol, interval="1m", limit=300):
        return [[c["t"] * 1000, c["o"], c["h"], c["l"], c["c"], c["v"], c["t"] * 1000 + 59999] for c in candles(symbol, interval, limit)]

    def get_symbol_ticker(self, symbol):
        return {"symbol": symbol, "price": price_now(symbol) if symbol in PRICE else 0.0}

    def get_all_tickers_24h(self):
        """Universo fictício (strategy_universe): as verdes da planilha + perpétuos com volume da Bitget (dez/26)."""
        from trading_bot.services.martingale_pair_score import COINTECH2U_GREEN
        return {c + "USDT": {"quoteVolume": 5e7} for c in list(COINTECH2U_GREEN) + FAKE_UNIVERSE_EXTRA}

    def get_commission_rates(self, symbol=None):
        return {"maker_rate": 0.0002, "taker_rate": 0.0006}

    def get_funding_rate(self, symbol):
        return {"rate_percent": 0.01, "next_funding_time": datetime.now(timezone.utc) + timedelta(hours=3)}


FAKE_UNIVERSE_EXTRA = "ALGO BTC ENA HYPE MEME ONDO PEPE PUMP STRK TAO TRUMP WLD ZEC".split()   # só cripto (sem RWA)


STEP_S = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


def candles(symbol: str, interval: str, n: int = 200):
    """Passeio aleatório determinístico por (par, vela) que termina no preço fictício de agora."""
    step, base = STEP_S.get(interval, 60), PRICE.get(symbol, 100.0)
    last = int(time.time() // step) * step
    out, px = [], price_now(symbol) if symbol in PRICE else base
    for k in range(n):   # de trás pra frente a partir do preço atual
        t = last - k * step
        r = random.Random(f"{symbol}{interval}{t}")
        o = px * (1 + r.gauss(0, 0.0016) * math.sqrt(step / 60.0) / 3)
        hi, lo = max(o, px) * (1 + abs(r.gauss(0, 0.0008))), min(o, px) * (1 - abs(r.gauss(0, 0.0008)))
        out.append({"t": t, "o": o, "h": hi, "l": lo, "c": px, "v": r.uniform(50, 900)})
        px = o
    return out[::-1]


def fake_market(symbol: str, interval: str = "1h"):
    cs, last = candles(symbol, interval), price_now(symbol) if symbol in PRICE else 100.0
    day = candles(symbol, "1h", 25)
    now = datetime.now(timezone.utc)
    return {"symbol": symbol, "interval": interval, "candles": cs,
            "ticker": {"last": last, "mark": last * 1.0001, "index": last, "basis_pct": 0.01, "change_24h_pct": (last / day[0]["o"] - 1) * 100,
                       "high_24h": max(c["h"] for c in day), "low_24h": min(c["l"] for c in day), "volume_usdt_24h": 3.2e8,
                       "volume_btc_24h": 4700.0, "open_interest_btc": 81000.0, "open_interest_usdt": 81000.0 * last},
            "funding": {"rate_pct": 0.01, "next_at": (now + timedelta(hours=3)).isoformat(), "interval_hours": 8,
                        "history": [{"t": (now - timedelta(hours=8 * k)).isoformat(), "rate_pct": 0.01 * math.sin(k / 3.0)} for k in range(60, 0, -1)]},
            "long_short": {"accounts_long_pct": 58.0, "accounts_ratio": 1.38, "positions_long_pct": 52.0, "positions_ratio": 1.08,
                           "history": [{"t": (now - timedelta(hours=k)).isoformat(), "accounts_long_pct": 55 + 5 * math.sin(k / 4.0)} for k in range(30, 0, -1)]},
            "fetched_at": now.isoformat()}


def fake_mini(symbols):
    out = {}
    for sym in [s for s in symbols if s in PRICE][:12]:
        closes = [c["c"] for c in candles(sym, "4h", 42)]
        out[sym] = {"last": closes[-1], "change_24h_pct": (closes[-1] / closes[-7] - 1) * 100, "spark": closes}
    return out


def fake_btc_trend():
    from trading_bot.web.market import classify_trend
    closes = [c["c"] for c in candles("BTCUSDT", "5m", 289)]
    ch1, ch24 = (closes[-1] / closes[-13] - 1) * 100, (closes[-1] / closes[0] - 1) * 100
    return {"trend": classify_trend(ch1, ch24), "change_1h_pct": ch1, "change_24h_pct": ch24}


def fake_market_read(trend):
    at = (datetime.now(timezone.utc) - timedelta(minutes=7)).isoformat()
    return {"bias": "neutro", "resumo": "ETFs seguem com entradas, mas a cautela antes da decisão de juros nos EUA segura o BTC perto da estabilidade.",
            "at": at, "model": "preview"}


def fill_store(path: str, ex: FakeExchange, capital: float, days: float = 34.0):
    """trades.db com um trade fechado por REALIZED_PNL do extrato e um snapshot de equity a cada 2 h (10 min se < 2 dias)."""
    from trading_bot.core.trade_store import TradeStore
    ts = TradeStore(path)
    realized = [i for i in ex.income if i["incomeType"] == "REALIZED_PNL"]
    for n, i in enumerate(realized):
        at = datetime.fromtimestamp(i["time"] / 1000, tz=timezone.utc)
        sym, side, px = i["symbol"], "LONG" if n % 2 == 0 else "SHORT", PRICE[i["symbol"]]
        qty, fee = 60.0 / px, abs(i["income"]) * 0.04 + 0.08
        ts.record_open({"timestamp": (at - timedelta(minutes=40 + n % 300)).isoformat(), "symbol": sym, "side": side, "qty": qty, "value": 60.0,
                        "entry_price": px, "strategy_name": "martingale_hedge", "strategy_type": "martingale_hedge"})
        ts.record_close(symbol=sym, side=side, entry_price=px, exit_price=px * (1.004 if side == "LONG" else 0.996), exit_at=at.isoformat(),
                        pnl_gross=i["income"], pnl_net=i["income"] - fee, fees=fee,
                        close_reason="Take Profit" if i["income"] > 0 else "Stop de portfólio", strategy_name="martingale_hedge")
    # wallet de cada snapshot = wallet de hoje − o que o extrato lançou depois dele; não realizado oscila em torno de um valor negativo
    step_h = 2.0 if days >= 2 else 1 / 6
    start = datetime.now(timezone.utc) - timedelta(days=days)
    for k in range(int(days * 24 / step_h) + 1):
        at = start + timedelta(hours=step_h * k)
        later = sum(i["income"] for i in ex.income if i["time"] > at.timestamp() * 1000)
        ts.record_equity({"timestamp": at.isoformat(), "balance": ex.wallet - later, "pnl_realized": 0.0,
                          "pnl_unrealized": -90.0 + 70.0 * math.sin(k / 9.0), "pnl_total": 0.0, "closed_trades": 0})
    ts.close()
    return capital


def seed_tax(store, account_id: int, env: str = "prod", days: int = 200):
    """Extrato guardado há `days` dias e a PTAX de cada dia útil: os meses do Relatório Impostos (o 1º fica parcial)."""
    rng, now = random.Random(17), datetime.now(timezone.utc)
    first = now - timedelta(days=days)
    rows, ptax = [], []
    for d in range(-5, days):
        day = first + timedelta(days=d)
        for n in range(rng.randint(2, 7) if d >= 0 else 0):
            t, sym = int((day + timedelta(minutes=rng.randint(0, 1200))).timestamp() * 1000), rng.choice(COINS)[0]
            pnl = rng.uniform(1.5, 14.0) if rng.random() < 0.88 else -rng.uniform(15.0, 60.0)
            rows += [{"tran_id": f"{d}-{n}", "type": k, "symbol": sym, "time_ms": t, "amount": round(v, 4), "asset": "USDT"}
                     for k, v in (("REALIZED_PNL", pnl), ("COMMISSION", -abs(pnl) * 0.04 - 0.08), ("FUNDING_FEE", rng.uniform(-0.9, 0.4)))]
        if day.weekday() < 5:
            rate = round(5.4 + 0.15 * math.sin(d / 25.0), 4)
            ptax.append({"day": f"{day:%Y-%m-%d}", "buy": rate - 0.0006, "sell": rate, "quoted_at": f"{day:%Y-%m-%d} 13:05:00"})
    rows += [{"tran_id": f"t{i}", "type": "TRANSFER", "symbol": "", "time_ms": int((first + timedelta(days=d)).timestamp() * 1000),
              "amount": v, "asset": "USDT"} for i, (d, v) in enumerate(((1, 2500.0), (90, -300.0)))]
    rows += [{"tran_id": f"b{i}", "type": k, "symbol": "", "time_ms": int((first + timedelta(days=d)).timestamp() * 1000), "amount": v,
              "asset": "USDT"} for i, (d, k, v) in enumerate(((40, "bonus_issue", 10.0), (70, "bonus_expired", -4.2)))]
    rows = sorted((r for r in rows if r["time_ms"] <= now.timestamp() * 1000), key=lambda r: (r["time_ms"], r["tran_id"]))
    seq, last, balance = 0, None, 1000.0   # como na Bitget: id crescente e o saldo depois do lançamento
    for tran, group in itertools.groupby(rows, key=lambda r: r["tran_id"]):
        group, seq = list(group), seq + 1
        balance += sum(r["amount"] for r in group)
        for r in group:
            r.update(tran_id=str(10 ** 18 + seq), balance=round(balance, 8))
    store.income_save(account_id, env, rows, "preview")
    store.income_covered(account_id, env, "preview", int(first.timestamp() * 1000), int(now.timestamp() * 1000))
    store.ptax_save(ptax)
    if env == "prod":
        store.add_credit(account_id, "topup", 27.9, "pix", "PIX", amount_brl=150.0, rate=5.38)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):   # console do Windows (cp1252) não imprime os acentos/emoji dos logs
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    ap.add_argument("--port", type=int, default=5050)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--history-days", type=float, default=34.0, help="tamanho do histórico de equity (ex.: 0.55 = 13 h, 200)")
    ap.add_argument("--nova", action="store_true", help="conta 1 como conta nova: pausada, sem par, aviso da moeda inicial")
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="orbe-preview-")
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)

    from trading_bot.core.config import config
    for key, value in {"DASHBOARD_ENABLED": True, "DASHBOARD_USERNAME": "demo", "DASHBOARD_PASSWORD": "demo",
                       "DASHBOARD_SECRET_KEY": "preview-only-not-a-secret", "DASHBOARD_2FA_REQUIRE_ADMIN": False, "DASHBOARD_HTTPS": False,
                       "PLATFORM_DB_PATH": os.path.join(tmp, "platform.db"), "PLATFORM_SECRET": "", "RUNTIME_DIR": tmp,
                       "EXCHANGE": "bitget", "BITGET_DEMO": True, "BITGET_API_KEY": "", "BITGET_API_SECRET": "", "BITGET_PASSPHRASE": "",
                       "STRATEGY": "martingale_hedge", "MARTINGALE_MAX_LEVELS": 9, "PNL_SINCE_UTC": "", "ASSISTANT_ENABLED": True,
                       "ANTHROPIC_API_KEY": "", "WEBPUSH_ENABLED": False}.items():
        setattr(config, key, value)

    # sem rede: câmbio fixo e mercado sintético
    from trading_bot.web import accounts as acc_mod
    from trading_bot.web import data as data_mod
    from trading_bot.web import fx as fx_mod
    from trading_bot.web import market as market_mod

    def fx():
        return {"usd_brl": 5.4321, "source": "preview", "pair": "USDT/BRL", "fetched_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}
    fx_mod.usd_brl = data_mod.usd_brl = fx
    market_mod.fetch_market, market_mod.fetch_mini, market_mod.fetch_btc_trend = fake_market, fake_mini, fake_btc_trend
    from trading_bot.ai import market_read as read_mod
    read_mod.current = fake_market_read   # sem RSS nem Anthropic no preview

    # ── conta 1 (admin "demo"): bot deste processo com runner do martingale ──
    from trading_bot.core.martingale import Leg, MartingaleRunner, PairPlan
    from trading_bot.core.trade_store import TradeStore
    pairs1 = [] if args.nova else ["BTCUSDT", "ETHUSDT", "SOLUSDT", "ADAUSDT"]
    legs1 = make_legs(random.Random(7), pairs1)
    ex1 = FakeExchange(legs1, wallet=10480.0, seed=11)
    fill_store(os.path.join(tmp, "trades.proc.db"), ex1, 10000.0, args.history_days)
    bot = SimpleNamespace(
        exchange=ex1, trade_store=TradeStore(os.path.join(tmp, "trades.proc.db")), initial_capital=10000.0, last_known_balance=10480.0,
        total_pnl=480.0, daily_realized_pnl=0.0, closed_trades_count=0, paused=args.nova, running=True, trade_history=[], portfolio_history=[],
        _positions_lock=None, peak_equity=10610.0, start_time=datetime.now(timezone.utc) - timedelta(hours=37),
        commission_rates={"taker_rate": 0.0006}, breaker={"active": False, "manual": False, "reason": "", "drop_15m": -0.2, "drop_1h": -0.6},
        known_positions={k: {"symbol": v["symbol"], "side": v["side"], "entry_price": v["entry"], "quantity": v["qty"], "entry_time": v["opened"],
                             "strategy_name": "martingale_hedge", "strategy_type": "martingale_hedge"} for k, v in legs1.items()},
        save_state=lambda: True, telegram=SimpleNamespace(send_message=lambda msg, **kw: print(f"[preview] telegram: {msg}")),   # Trocar e Drenar
        _close_all_positions_daily_target=lambda reason: print(f"[preview] fechar tudo: {reason}"),
        close_position_manual=lambda symbol, reason="", side=None: print(f"[preview] fechar {symbol} {side}") or True)
    runner = MartingaleRunner(bot)
    runner.enabled, runner.base, runner.capital, runner.peak = True, 22.0, 10000.0, 10610.0
    runner.first_order, runner.stop_usdt, runner._profile = 22.0, 0.0, "aggressive"
    for sym in pairs1:
        plan = PairPlan(symbol=sym, info={})
        for side in ("LONG", "SHORT"):
            leg = legs1.get(f"{sym}_{side}")
            plan.legs[side] = Leg(sym, side, level=leg["level"], last_fill=leg["entry"], avg=leg["entry"], qty=leg["qty"]) if leg else Leg(sym, side)
        runner.pairs[sym] = plan
    runner.awaiting_start = args.nova
    bot.martingale = runner
    # score fictício das moedas da planilha (sem rede): avaliação e preferência na página Moedas e na Estratégia
    from trading_bot.services.martingale_pair_score import COINTECH2U_GREEN, COINTECH2U_RED
    srng, shape = random.Random(21), {"green": (2.6, 16.0, 7.0, []), "yellow": (5.4, 27.0, 13.0, ["vol 5,4% (>5,0%)"]),
                                      "red": (8.7, 39.0, 24.0, ["adx 39 (>35)", "movimento 30d 24,0% (>20,0%)"])}
    fake_scores = {}
    for coin in sorted(set(COINTECH2U_GREEN) | set(FAKE_UNIVERSE_EXTRA)) + COINTECH2U_RED:
        color = "red" if coin in COINTECH2U_RED else srng.choice(["green"] * 3 + ["yellow"] * 2 + ["red"])
        vol, adx, move, reasons = shape[color]
        fake_scores[coin + "USDT"] = {"color": color, "vol_pct": vol + srng.uniform(-0.6, 0.6), "adx": adx + srng.uniform(-3, 3),
                                      "max_move_pct": move + srng.uniform(-2, 2), "volume_usd": srng.uniform(4e7, 9e8), "reasons": reasons}
    scored_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    runner.score_cache = SimpleNamespace(get=lambda: {"scores": dict(fake_scores), "updated_at": scored_at})

    from trading_bot.web.app import create_app
    app, socketio = create_app(bot)
    store = app.config["PLATFORM"]

    # ── conta 2 (usuário "cliente"): worker em conta DEMO, 21 pernas, escada no bot_state ──
    legs2 = make_legs(random.Random(3), [s for s, _, _ in COINS])
    ex2 = FakeExchange(legs2, wallet=9980.0, seed=5)
    acc_mod.exchange_client = lambda exchange, creds, environment="demo", runtime_dir=None: ex2
    uid = store.create_user("cliente", "cliente", display_name="Cliente Demo")
    aid = store.create_account(uid, "bitget", "Bitget demo", environment="demo", api_key="bg_preview_key_0000",
                               api_secret="preview", passphrase="preview")
    # conta "criada" há 34 dias: o tile "Desde o início" soma o extrato a partir da criação da conta
    import sqlite3
    with sqlite3.connect(os.path.join(tmp, "platform.db")) as db:
        db.execute("UPDATE accounts SET created_at = ? WHERE id = ?", ((datetime.now(timezone.utc) - timedelta(days=34)).isoformat(), aid))
    wdir = os.path.join(tmp, "accounts", str(aid))
    os.makedirs(wdir)
    fill_store(os.path.join(wdir, "trades.demo.db"), ex2, 9500.0, args.history_days)
    with open(os.path.join(wdir, "bot_state.demo.json"), "w", encoding="utf-8") as fh:
        json.dump({"paused": False, "initial_capital": 9500.0, "total_pnl": 480.0, "closed_trades_count": 0, "martingale_peak_equity": 10970.45,
                   "start_time": (datetime.now(timezone.utc) - timedelta(days=9)).isoformat(),
                   # como o worker grava: params em uso (os do runner acima) + nível/último fill por perna
                   "martingale_view": {**{k: v for k, v in runner.snapshot().items() if k != "pairs"}, "draining": [], "peak_equity": 10970.45},
                   "martingale_pairs": [s for s, _, _ in COINS],   # sem isto o painel abre o aviso da moeda inicial
                   "martingale_legs": {s: {sd: {"level": legs2[f"{s}_{sd}"]["level"], "qty": legs2[f"{s}_{sd}"]["qty"],
                                                "last_fill": legs2[f"{s}_{sd}"]["entry"], "avg": legs2[f"{s}_{sd}"]["entry"]}
                                           for sd in ("LONG", "SHORT") if f"{s}_{sd}" in legs2} for s, _, _ in COINS},
                   "known_positions": {k: {"symbol": v["symbol"], "side": v["side"], "entry_price": v["entry"], "quantity": v["qty"],
                                           "entry_time": v["opened"].isoformat(), "strategy_name": "martingale_hedge",
                                           "strategy_type": "martingale_hedge"} for k, v in legs2.items()}}, fh)
    seed_tax(store, aid, "demo")   # conta demo: o Relatório Impostos aparece marcado como Teste
    rid = store.create_user("real", "real", display_name="Cliente Real")
    seed_tax(store, store.create_account(rid, "bitget", "Bitget real", environment="prod", api_key="bg_preview_key_0001",
                                         api_secret="preview", passphrase="preview"))
    # 25 reinícios ontem: o "Resumo de ontem" mostra o selo de alerta crítico (Robô reiniciado 25 vezes)
    from trading_bot.ai import daily_report
    # ... e reinícios soltos em dias anteriores (hora local, como o run_bot_loop.sh grava): os triângulos do gráfico
    older = [(datetime.now() - timedelta(days=d)).strftime("%Y-%m-%d") + f" {hm}:00" for d, hm in ((21, "03:12"), (9, "14:36"), (9, "14:41"), (4, "22:05"))]
    for folder, stamps in ((wdir, older + [f"{daily_report.yesterday()} {i % 24:02d}:{(i * 7) % 60:02d}:00" for i in range(25)]), (tmp, older)):
        with open(os.path.join(folder, "restart.log"), "w", encoding="utf-8") as fh:
            fh.writelines(f"[{s}] Iniciando bot (backoff=5s)\n" for s in stamps)
    log = os.path.join(wdir, "trading_bot.demo.log")

    def heartbeat():   # log "fresco" = worker rodando (WorkerAccount.running)
        while True:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write("tick\n")
            time.sleep(60)
    threading.Thread(target=heartbeat, daemon=True).start()

    def apply_choice():   # --nova: imita o tick do runner aplicando a moeda escolhida no aviso (o bot não roda no preview)
        while True:
            chosen = store.account_start_coins(1)
            if chosen and runner.awaiting_start:
                for coin in chosen:
                    runner.pairs[coin + "USDT"] = PairPlan(coin + "USDT", {}, {sd: Leg(coin + "USDT", sd) for sd in ("LONG", "SHORT")})
                runner.awaiting_start = False
            time.sleep(1)
    if args.nova:
        threading.Thread(target=apply_choice, daemon=True).start()

    print(f"\n  Painel de pré-visualização em http://{args.host}:{args.port}/\n"
          "    cliente / cliente   conta DEMO com 21 posições em hedge (visão do cliente)\n"
          "    real / real         conta real só leitura, com o Relatório Impostos preenchido\n"
          "    demo / demo         admin: martingale deste processo + conta do cliente como observador\n"
          "  Dados fictícios; Ctrl+C encerra.\n")
    socketio.run(app, host=args.host, port=args.port, debug=False, use_reloader=False, allow_unsafe_werkzeug=True)


if __name__ == "__main__":
    main()
