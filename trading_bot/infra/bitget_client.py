"""
CONEXÃO COM A BITGET (futuros USDT-M, API v2 "classic")
=======================================================
Adaptador com os MESMOS nomes de método e formatos de retorno da BinanceConnection
(subconjunto do caminho martingale + dashboard + telegram; ver docs/EXCHANGE_PORT.md).

Símbolo interno `ADAUSDT` É o símbolo da Bitget (sem conversão), inclusive no demo:
com o header `paptrading: 1` a Bitget usa `USDT-FUTURES`/`USDT` e os símbolos normais
(verificado ao vivo em 11/11/26: `SUSDT-FUTURES`/`SBTCSUSDT` respondem 40034/40778 e
o header zera os endpoints públicos). Quantidade em MOEDAS (passo `sizeMultiplier`), sem
contratos. `requests` puro + HMAC-SHA256 base64 (sem dependência nova).
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import requests

from ..core import engine_lock
from ..core.config import config
from ..core.control_file import _load, _write_atomic
from . import bitget_usage

logger = logging.getLogger(__name__)

BASE_URL = "https://api.bitget.com"
TIMEOUT_S = 10.0
POOL_MAXSIZE = 32
RECENT_POSITIONS_S = 3.0   # idade máxima da leitura de posições que o painel reaproveita
RECENT_ERROR_S = 1.0       # falha compartilhada pela rajada do painel
OK = "00000"
# Binance → Bitget. `1D` abre em UTC+8; `1Dutc` é o dia UTC como na Binance.
BAR_MAP = {"1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H",
           "6h": "6Hutc", "12h": "12Hutc", "1d": "1Dutc", "1w": "1Wutc"}
INTERVAL_MS = {"1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
               "1h": 3_600_000, "4h": 14_400_000, "6h": 21_600_000, "12h": 43_200_000,
               "1d": 86_400_000, "1w": 604_800_000}
CANDLES_MAX = 1000
PAGE = 100
BILL_WINDOW_MS = 30 * 86_400_000  # /account/bill: startTime..endTime ≤ 30 dias; histórico total 90 dias
CONTRACTS_TTL_S = 21_600.0
DEMO_SYMBOLS_RETRY_S = 300.0   # lista do demo falhou: o dashboard pergunta a cada poll, não martela a API
CONTRACTS_RETRY_S = 300.0      # idem para a lista de contratos: o robô pergunta por moeda a cada tick
# ordem de fechamento já parada no alvo (docs/ORDEM_NO_ALVO.md)
TARGET_OID = "orbe-alvo-"      # clientOid das nossas: o robô só cancela as que começam assim, nunca as do dono
TARGET_DONE = ("filled", "canceled")
TARGET_TRIES, TARGET_WAIT_S = 3, 0.2   # cancelar e conferir: o cancelamento da Bitget é assíncrono
# businessType do /account/bill (extrato)
FUNDING_TYPES = ("contract_settle_fee", "contract_main_settle_fee", "contract_margin_settle_fee")
MARGIN_TYPES = ("append_margin", "auto_append_margin", "adjust_down_lever_append_margin", "reduce_margin")  # margem da posição: não é ganho nem perda
# operação cujo nome não traz open/close: liquidação (burst_long_loss_query), ADL, entrega e o modo one-way (buy, sell, force_buy…)
TRADE_PREFIXES = ("burst_", "force_", "adl_", "delivery_", "buy", "sell")
MISSING_FILE = "missing_symbols.json"   # RUNTIME_DIR, {"demo": [...], "prod": [...]}: sobrevive ao restart
# `authorities` de GET /api/v2/spot/account/info (doc Classic › Get Account Information): coow = ordens de futuros
# leitura+escrita, cpow = posições de futuros leitura+escrita (sem cpow o set-position-mode volta 40014)
FUTURES_WRITE_AUTHORITIES = ("coow", "cpow")
PERMISSION_ERROR_CODE = "40014"   # "Incorrect permissions, need future pos write permissions"
KEY_PERMISSION_MSG = ("Sua chave da Bitget não tem permissão para operar Futuros. Crie uma nova chave com Futuros: "
                      "leitura e escrita (ordens e posições), sem saque, liberada para o IP do servidor, e cadastre de novo.")
# wwow = saque; os demais são os outros códigos da mesma doc. Código fora dela = a Bitget mudou algo que não sabemos ler
WITHDRAW_AUTHORITY = "wwow"
OTHER_AUTHORITIES = frozenset("coor cpor stor smor ttor wtor taxr chor p2pr coow cpow stow smow ttow wtow chow p2p pllw pllr taxw".split())
KEY_WITHDRAW_MSG = ("Esta chave da Bitget permite saque e foi recusada. Crie uma nova chave só com Futuros: "
                    "leitura e escrita (ordens e posições), sem saque, e cadastre de novo.")
# set_hedge_mode guarda aqui a 40014 do setup: o worker lê depois que o bot desiste (core/worker.py)
setup_permission_error: Optional[str] = None


def key_can_withdraw(authorities: List[str]) -> Optional[bool]:
    """A chave permite saque? None = não dá para afirmar (lista vazia ou código fora da doc)."""
    if WITHDRAW_AUTHORITY in authorities:
        return True
    unknown = [a for a in authorities if a not in OTHER_AUTHORITIES]
    if unknown:
        logger.warning(f"⚠️ Permissões de chave fora da doc da Bitget: {unknown}; saque fica como não conferido")
    return False if authorities and not unknown else None


class BitgetApiError(Exception):
    def __init__(self, code: str, msg: str, path: str):
        super().__init__(f"Bitget {path} code={code}: {msg}")
        self.code = code


def floor_qty(qty: float, contract: Dict[str, Any]) -> Decimal:
    """Moedas arredondadas PARA BAIXO no sizeMultiplier. Abaixo do minTradeNum devolve 0."""
    step, min_qty = Decimal(contract["sizeMultiplier"]), Decimal(contract["minTradeNum"])
    # +1e-9: 0.03 / 0.01 dá 2.9999… em binário e cairia um passo
    q = ((Decimal(str(qty)) / step) + Decimal("1e-9")).to_integral_value(ROUND_FLOOR) * step
    return q.quantize(step) if q >= min_qty else Decimal(0)


def _decimals(value: Decimal) -> int:
    return max(0, -value.normalize().as_tuple().exponent)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _is_close(side: str, position_side: str) -> bool:
    return (side, position_side) in (("SELL", "LONG"), ("BUY", "SHORT"))


def _fill_side(fill: Dict[str, Any]) -> Tuple[str, bool, str]:
    """(LONG/SHORT, fechamento?, BUY/SELL executado) de um fill cru. Em hedge o `side` da Bitget é a direção da
    POSIÇÃO (buy=long, sell=short); abrir/fechar vai em tradeSide, que na liquidação/ADL já diz o lado (burst_close_long).
    shortcut: one-way (buy_single…) sai como abertura do lado comprado/vendido; tratar se o robô deixar de usar hedge."""
    trade_side = str(fill.get("tradeSide") or "").lower()
    closing = "close" in trade_side
    if trade_side.endswith(("_long", "_short")):
        is_long = trade_side.endswith("_long")
    else:
        is_long = str(fill.get("side") or "").lower() == "buy"
    return "LONG" if is_long else "SHORT", closing, "BUY" if is_long != closing else "SELL"


class BitgetConnection:
    def __init__(self, credentials: Optional[Dict[str, str]] = None, demo: Optional[bool] = None,
                 runtime_dir: Optional[str] = None):
        """Sem `credentials` é a conexão do bot (chaves do .env, testa a conexão no boot). Com `credentials`
        ({api_key, api_secret, passphrase}) é um cliente só-leitura de outra conta da plataforma: não loga
        o ambiente nem testa no construtor (quem chama trata o erro). `demo` por conta; None = BITGET_DEMO
        do processo. `runtime_dir` (worker de outra conta visto pelo dashboard) lê os símbolos ausentes
        gravados por aquele processo; sem ele, só a conexão do bot persiste em config.RUNTIME_DIR."""
        self.config = config
        creds = credentials or {}
        self.api_key = str(creds.get("api_key") or getattr(config, "BITGET_API_KEY", "") or "")
        self.api_secret = str(creds.get("api_secret") or getattr(config, "BITGET_API_SECRET", "") or "")
        self.passphrase = str(creds.get("passphrase") or getattr(config, "BITGET_PASSPHRASE", "") or "")
        self.demo = bool(getattr(config, "BITGET_DEMO", True)) if demo is None else bool(demo)
        self.product_type = "USDT-FUTURES"
        self.margin_coin = "USDT"
        self._readonly = bool(credentials)   # cliente de outra conta (painel): nunca escreve na exchange
        self.session = requests.Session()
        # monitor + dashboard (Flask threaded, rajadas de /api/live) dividem a sessão: o pool padrão de 10 descartava conexões
        self.session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=POOL_MAXSIZE))
        self.account_read_error: Optional[str] = None
        self.last_order_error: Optional[Exception] = None   # da última place_market_order (None = entrou): o runner separa falta de margem
        self._lock = threading.Lock()
        self._contracts: Dict[str, Dict[str, Any]] = {}
        self._contracts_ts = float("-inf")  # 0.0 parece "fresco" se o host subiu há < TTL
        self._contracts_error = ""
        self._demo_symbols: Optional[set] = None
        self._demo_symbols_ts = float("-inf")
        # símbolos que a conta respondeu 40034 "does not exist": a lista pública de contratos é a do
        # mainnet (o header paptrading zera os endpoints públicos), e o demo não tem todos (AAVE, ARB...)
        self._missing_path = os.path.join(runtime_dir or config.RUNTIME_DIR, MISSING_FILE) if runtime_dir or not credentials else None
        self.missing_symbols: set = set(self._missing_raw().get(self._env_key, []))
        self._realized_close_buffer: Dict[str, List[Dict[str, float]]] = {}
        # última leitura boa de posições, só para o painel (get_recent_positions): (época, início da leitura, posições)
        self._positions_epoch = object()   # trocada a cada ordem: leitura começada antes dela não vale mais
        self._recent_positions: Optional[tuple] = None
        self._recent_error: tuple = (float("-inf"), None)
        self._recent_flight = threading.Lock()   # só threads do painel esperam aqui
        self._target_orders: Dict[str, Dict[str, Any]] = {}   # "SYM_LADO" → ordem parada no alvo
        self._target_used = False   # já houve alguma: só então um fechamento recusado ou incompleto procura ordem nossa esquecida
        self.on_target_fill: Optional[Callable[[Dict[str, Any]], None]] = None   # o robô anota o resultado
        self._daily_pnl_cache: Optional[Dict[str, Any]] = None
        self._cumulative_cache: Optional[Dict[str, Any]] = None
        if credentials:
            return
        logger.warning("🧪 Bitget em DEMO trading (header paptrading)" if self.demo
                       else "💰 ATENÇÃO: Bitget em PRODUÇÃO (dinheiro REAL)!")
        self._test_connection()

    # ---- símbolos ----
    _env_key = property(lambda self: "demo" if self.demo else "prod")

    def _missing_raw(self) -> Dict[str, List[str]]:
        raw = _load(self._missing_path)[0] if self._missing_path else None
        return raw if isinstance(raw, dict) else {}

    def _mark_missing(self, symbol: str) -> None:
        if symbol in self.missing_symbols:
            return
        self.missing_symbols.add(symbol)
        if self._missing_path:
            _write_atomic(self._missing_path, {**self._missing_raw(), self._env_key: sorted(self.missing_symbols)})

    def unmark_missing(self, symbol: str) -> None:
        """Desfaz a marca (o runner chama no boot quando há posição aberta: o símbolo existe)."""
        self.missing_symbols.discard(symbol)
        if self._missing_path:
            _write_atomic(self._missing_path, {**self._missing_raw(), self._env_key: sorted(self.missing_symbols)})

    def to_bitget(self, symbol: str) -> str:
        return str(symbol).upper()

    from_bitget = to_bitget

    # ---- HTTP ----
    def _sign(self, ts: str, method: str, path_query: str, body: str) -> str:
        digest = hmac.new(self.api_secret.encode(), f"{ts}{method}{path_query}{body}".encode(), hashlib.sha256).digest()
        return base64.b64encode(digest).decode()

    def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None,
                 body: Optional[Any] = None, auth: bool = True) -> Any:
        if method != "GET":
            if getattr(self, "_readonly", False):
                raise engine_lock.EngineLockNotHeld(f"Bitget {method} {path} recusado: cliente só-leitura de outra conta")
            engine_lock.require_held(f"Bitget {method} {path}")
        query = f"?{urlencode(params)}" if params else ""
        raw_body = json.dumps(body, separators=(",", ":")) if body is not None else ""
        headers = {"Content-Type": "application/json", "locale": "en-US"}
        if auth:
            ts = str(int(time.time() * 1000))
            headers.update({"ACCESS-KEY": self.api_key, "ACCESS-PASSPHRASE": self.passphrase,
                            "ACCESS-TIMESTAMP": ts, "ACCESS-SIGN": self._sign(ts, method, path + query, raw_body)})
            if self.demo:  # só em chamadas privadas: nos endpoints públicos o header devolve vazio/40034
                headers["paptrading"] = "1"
        attempts = 2 if method == "GET" else 1  # POST não repete: ordem pode ter entrado
        for attempt in range(1, attempts + 1):
            try:
                resp = bitget_usage.send(self.session.request, method, BASE_URL + path + query, data=raw_body or None,
                                         headers=headers, timeout=TIMEOUT_S)
                payload = resp.json()
                break
            except (requests.RequestException, ValueError) as exc:
                if attempt >= attempts:
                    raise
                logger.warning(f"⚠️ Bitget {path} falhou ({exc}); tentando de novo")
                time.sleep(0.5)
        if str(payload.get("code")) != OK:
            sym = (params or {}).get("symbol") or (body.get("symbol") if isinstance(body, dict) else None)
            code, msg = str(payload.get("code")), str(payload.get("msg"))
            # 40034 "Parameter X does not exist" (contrato ausente no demo); 40940 "low-liquidity period,
            # maximum leverage 3x" (par que a exchange não deixa operar na alavancagem do bot): os dois
            # são "este par não serve neste ambiente" e repetiriam a ordem a cada tick
            if auth and sym and ((code == "40034" and sym in msg) or code == "40940"):
                self._mark_missing(self.from_bitget(sym))
            raise BitgetApiError(str(payload.get("code")), str(payload.get("msg")), path)
        return payload.get("data")

    def _test_connection(self) -> bool:
        try:
            wallet = self._fetch_account()["wallet"]
            logger.info(f"✅ Conexão Bitget OK! Saldo da carteira: ${wallet:.2f} {self.margin_coin}")
            return True
        except Exception as e:
            logger.error(f"❌ Erro de conexão: {e}")
            raise ConnectionError(f"Não foi possível conectar à Bitget: {e}")

    # ---- contratos / símbolos ----
    def _contract(self, symbol: str, for_order: bool = False) -> Optional[Dict[str, Any]]:
        """Especificação do contrato; None = a lista foi lida e ele não está nela; sem lista nenhuma, levanta. Renovação que
        falha (ou vem vazia) mantém a lista anterior e só consulta de novo em CONTRACTS_RETRY_S. `for_order` sem lista
        nenhuma ignora essa espera: ordem de saída não pode ficar minutos parada. Com lista antiga a ordem segue: tamanho
        que deixou de valer é recusado pela corretora."""
        with self._lock:
            if time.monotonic() - self._contracts_ts > CONTRACTS_TTL_S or (for_order and not self._contracts):
                try:
                    data = self._request("GET", "/api/v2/mix/market/contracts", {"productType": self.product_type}, auth=False)
                    fresh = {c["symbol"]: c for c in data or [] if c.get("symbolType") == "perpetual"}
                    if not fresh:
                        raise ValueError("lista vazia")
                    self._contracts, self._contracts_ts = fresh, time.monotonic()
                except Exception as exc:
                    self._contracts_error = str(exc)
                    self._contracts_ts = time.monotonic() - CONTRACTS_TTL_S + CONTRACTS_RETRY_S
                    logger.warning(f"⚠️ Lista de contratos da Bitget indisponível ({exc}); "
                                   f"{'mantendo a anterior' if self._contracts else 'ainda sem nenhuma'}, nova tentativa em {CONTRACTS_RETRY_S / 60:.0f} min")
            if not self._contracts:
                raise ConnectionError(f"lista de contratos indisponível: {self._contracts_error}")
            return self._contracts.get(self.to_bitget(symbol))

    def contracts_ready(self, renew: bool) -> bool:
        """get_symbol_info responde agora sem ir à rede? `renew` busca a lista antes, se já for hora."""
        try:
            if renew:
                self._contract("BTCUSDT")
        except Exception:
            return False
        return bool(self._contracts) and time.monotonic() - self._contracts_ts <= CONTRACTS_TTL_S

    def available_symbols(self) -> set:
        """Símbolos perpétuos da lista pública (cache de CONTRACTS_TTL_S; sem chamada se quente). Em demo,
        só os que o demo tem (demo_symbols); se essa lista falhar, a do mainnet (missing_symbols segue valendo)."""
        self._contract("BTCUSDT")
        listed = {self.from_bitget(sym) for sym in self._contracts}
        demo = self.demo_symbols() if self.demo else None
        return listed & demo if demo else listed

    def demo_symbols(self) -> Optional[set]:
        """Contratos do DEMO: a mesma rota de contratos ASSINADA com paptrading devolve só os do simulador (45 de 925
        em 15/12/26; CFG/SKYAI/AAVE fora). Só pra filtrar: specs e isRwa ficam do mainnet (no demo AAPL vem isRwa=NO).
        Cache de CONTRACTS_TTL_S; None se falhar ou vier vazia (tenta de novo em DEMO_SYMBOLS_RETRY_S)."""
        with self._lock:
            now = time.monotonic()
            if now - self._demo_symbols_ts > CONTRACTS_TTL_S:
                try:
                    data = self._request("GET", "/api/v2/mix/market/contracts", {"productType": self.product_type})
                    self._demo_symbols = {self.from_bitget(c["symbol"]) for c in data or [] if c.get("symbolType") == "perpetual"} or None
                except Exception as exc:
                    logger.warning(f"⚠️ Lista de contratos do demo indisponível ({exc}); usando a do mainnet")
                    self._demo_symbols = None
                self._demo_symbols_ts = now if self._demo_symbols else now - CONTRACTS_TTL_S + DEMO_SYMBOLS_RETRY_S
            return self._demo_symbols

    def rwa_symbols(self) -> set:
        """Perpétuos de ativo do mundo real (ações, ETFs, ouro, petróleo: isRwa=YES), do mesmo cache de contratos."""
        self._contract("BTCUSDT")
        return {self.from_bitget(sym) for sym, c in self._contracts.items() if c.get("isRwa") == "YES"}

    def get_symbol_info(self, symbol: str) -> Dict:
        try:
            c = self._contract(symbol)
            if not c:
                return {}
            tick = Decimal(c["priceEndStep"]) * (Decimal(10) ** -int(c["pricePlace"]))
            return {
                "symbol": symbol,
                "pricePrecision": int(c["pricePlace"]),
                "quantityPrecision": int(c.get("volumePlace") or _decimals(Decimal(c["sizeMultiplier"]))),
                "minQty": float(c["minTradeNum"]),
                "minNotional": _f(c.get("minTradeUSDT"), 5.0),
                "stepSize": float(c["sizeMultiplier"]),
                "tickSize": float(tick),
                "maxLeverage": int(_f(c.get("maxLever"), 0)),
            }
        except Exception as e:
            logger.error(f"Erro ao obter info de {symbol}: {e}")
            return {}

    def get_exchange_info(self) -> Dict:
        try:
            self._contract("BTCUSDT")
            symbols = []
            for c in self._contracts.values():
                symbols.append({
                    "symbol": self.from_bitget(c["symbol"]),
                    "status": "TRADING" if c.get("symbolStatus") == "normal" else str(c.get("symbolStatus", "")).upper(),
                    "contractType": "PERPETUAL",
                    "baseAsset": self.from_bitget(c["symbol"])[:-4],
                    "quoteAsset": "USDT",
                    "pricePrecision": int(c["pricePlace"]),
                    "quantityPrecision": int(c.get("volumePlace") or 0),
                    "filters": [
                        {"filterType": "LOT_SIZE", "minQty": c["minTradeNum"], "stepSize": c["sizeMultiplier"]},
                        {"filterType": "MIN_NOTIONAL", "notional": c.get("minTradeUSDT", "5")},
                    ],
                })
            return {"symbols": symbols}
        except Exception as e:
            logger.error(f"Erro ao obter exchange info: {e}")
            return {}

    # ---- mercado ----
    def _mkt(self, symbol: str) -> Dict[str, str]:
        return {"symbol": self.to_bitget(symbol), "productType": self.product_type}

    def get_symbol_ticker(self, symbol: str) -> Dict:
        try:
            data = self._request("GET", "/api/v2/mix/market/ticker", self._mkt(symbol), auth=False)
            return {"price": data[0]["lastPr"], "time": int(data[0]["ts"]),
                    "bid": data[0].get("bidPr"), "ask": data[0].get("askPr")} if data else {}
        except Exception as e:
            logger.error(f"Erro ao obter preço de {symbol}: {e}")
            return {}

    def get_all_tickers_24h(self) -> Dict[str, Dict]:
        """Ticker 24h de todos os contratos numa chamada, no formato do binance_client ({símbolo: {quoteVolume}})."""
        try:
            data = self._request("GET", "/api/v2/mix/market/tickers", {"productType": self.product_type}, auth=False) or []
            return {self.from_bitget(t["symbol"]): {"quoteVolume": _f(t.get("usdtVolume") or t.get("quoteVolume"))}
                    for t in data if t.get("symbol")}
        except Exception as e:
            logger.error(f"Erro ao obter todos os tickers 24h: {e}")
            return {}

    def get_symbol_price(self, symbol: str) -> float:
        return _f(self.get_symbol_ticker(symbol).get("price"))

    get_current_price = get_symbol_price

    def get_klines_raw(self, symbol: str, interval: str, limit: int = 50) -> List[List]:
        """Lista de listas Binance-like, ascendente, última = vela aberta."""
        try:
            step_ms = INTERVAL_MS[interval]
            # shortcut: 1 página de até 1000 velas; para mais, paginar history-candles por endTime
            params = {**self._mkt(symbol), "granularity": BAR_MAP[interval], "limit": min(CANDLES_MAX, limit)}
            rows = self._request("GET", "/api/v2/mix/market/candles", params, auth=False) or []
            rows.sort(key=lambda k: int(k[0]))
            return [[int(k[0]), k[1], k[2], k[3], k[4], k[5], int(k[0]) + step_ms - 1, k[6], 0, "0", "0", "0"]
                    for k in rows]
        except Exception as e:
            if isinstance(e, BitgetApiError) and e.code == "40034":  # símbolo não existe (ex.: 1000PEPEUSDT): sem log
                return []
            logger.error(f"Erro ao obter klines raw de {symbol}: {e}")
            return []

    def get_klines(self, symbol: str, interval: str, limit: int = 50) -> List[Dict]:
        """Só velas fechadas (closeTime no passado), como o caminho REST da Binance."""
        now_ms = int(time.time() * 1000)
        return [
            {"timestamp": k[0], "open": float(k[1]), "high": float(k[2]), "low": float(k[3]),
             "close": float(k[4]), "volume": float(k[5])}
            for k in self.get_klines_raw(symbol, interval, limit + 1) if k[6] < now_ms
        ][-limit:]

    def get_funding_rate(self, symbol: str, force_refresh: bool = False) -> dict:
        try:
            data = self._request("GET", "/api/v2/mix/market/current-fund-rate", self._mkt(symbol), auth=False)
            rate = _f(data[0].get("fundingRate")) if data else 0.0
            nxt = int(data[0].get("nextUpdate") or 0) if data else 0
            return {"rate": rate, "rate_percent": rate * 100, "long_pays": rate > 0, "short_pays": rate < 0,
                    "next_funding_time": datetime.fromtimestamp(nxt / 1000, tz=timezone.utc) if nxt else None,
                    "favorable_side": "SHORT" if rate > 0 else "LONG" if rate < 0 else "NEUTRAL"}
        except Exception as e:
            logger.error(f"Erro ao obter funding rate de {symbol}: {e}")
            return {"rate": 0.0, "rate_percent": 0.0, "long_pays": False, "short_pays": False,
                    "next_funding_time": None, "favorable_side": "NEUTRAL"}

    def get_commission_rates(self, symbol: str = "BTCUSDT") -> Dict:
        try:
            c = self._contract(symbol) or {}
            maker, taker = abs(_f(c.get("makerFeeRate"), 0.0002)), abs(_f(c.get("takerFeeRate"), 0.0006))
            logger.info(f"📊 Taxas da Bitget ({symbol}): maker {maker * 100:.4f}% | taker {taker * 100:.4f}%")
            return {"maker_rate": maker, "taker_rate": taker, "maker_percent": maker * 100, "taker_percent": taker * 100}
        except Exception as e:
            logger.warning(f"⚠️ Erro ao obter taxas da API: {e} — usando Maker 0.02%, Taker 0.06%")
            return {"maker_rate": 0.0002, "taker_rate": 0.0006, "maker_percent": 0.02, "taker_percent": 0.06}

    def get_account_fee_rates(self, symbol: str) -> Dict[str, float]:
        """Taxa EFETIVA desta conta no contrato (já com nível VIP/desconto), via endpoint autenticado
        /api/v2/common/trade-rate. Levanta em falha: quem chama decide o fallback (padrão do contrato)."""
        data = self._request("GET", "/api/v2/common/trade-rate", {"symbol": self.to_bitget(symbol), "businessType": "mix"}) or {}
        return {"maker_rate": abs(_f(data.get("makerFeeRate"))), "taker_rate": abs(_f(data.get("takerFeeRate")))}

    # ---- conta ----
    def _fetch_account(self) -> Dict[str, float]:
        data = self._request("GET", "/api/v2/mix/account/accounts", {"productType": self.product_type}) or []
        acct = next((a for a in data if a.get("marginCoin") == self.margin_coin), {})
        equity, upl = _f(acct.get("accountEquity")), _f(acct.get("unrealizedPL"))
        wallet, available = equity - upl, _f(acct.get("available"))
        cap = _f(getattr(self.config, "SIMULATED_BALANCE_USD", 0.0))
        if cap > 0 and bool(getattr(self.config, "USE_TESTNET", False)):  # nunca capa produção
            wallet, available = cap, max(0.0, cap - max(0.0, wallet - available))
        out = {"wallet": wallet, "available": available, "unrealized": upl, "margin_balance": equity,
               "initial_margin": _f(acct.get("crossedMargin") or acct.get("locked"))}
        # Risco da conta em margem cruzada = margem de manutenção ÷ equity (1 = liquidação). A chave só entra quando a
        # Bitget devolve o campo: o painel mostra a distância até a liquidação da conta inteira a partir dela.
        if acct.get("crossedRiskRate") not in (None, ""):
            out["maintenance_margin"] = _f(acct.get("crossedRiskRate")) * equity
        return out

    def get_account_balance(self, force_refresh: bool = False) -> float:
        try:
            wallet = self._fetch_account()["wallet"]
        except Exception as e:
            logger.error(f"Erro ao obter account da Bitget: {e}")
            self.account_read_error = str(e)   # 0.0 abaixo é falha, não saldo zero (o martingale distingue no log)
            return 0.0
        self.account_read_error = None
        return wallet

    def get_available_balance(self, force_refresh: bool = False) -> float:
        try:
            return self._fetch_account()["available"]
        except Exception as e:
            logger.error(f"Erro ao obter account da Bitget: {e}")
            return 0.0

    def get_account_info(self) -> dict:
        try:
            a = self._fetch_account()
            info = {"wallet_balance": a["wallet"], "available_balance": a["available"],
                    "unrealized_pnl": a["unrealized"], "margin_balance": a["margin_balance"],
                    "total_initial_margin": a["initial_margin"]}
            if "maintenance_margin" in a:
                info["maintenance_margin"] = a["maintenance_margin"]
            return info
        except Exception as e:
            logger.error(f"Erro ao obter info da conta: {e}")
            # `error`: zeros aqui são falha, não saldo $0 — o painel não exibe nem cacheia como sucesso
            return {"wallet_balance": 0, "available_balance": 0, "unrealized_pnl": 0,
                    "margin_balance": 0, "total_initial_margin": 0, "error": str(e)}

    def invalidate_balance_cache(self) -> None:
        pass

    def invalidate_positions_cache(self) -> None:
        self._positions_epoch = object()

    def set_hedge_mode(self) -> bool:
        """Idempotente na Bitget (já em hedge → sucesso); falha com posição aberta, como na Binance."""
        global setup_permission_error
        try:
            self._request("POST", "/api/v2/mix/account/set-position-mode",
                          body={"productType": self.product_type, "posMode": "hedge_mode"})
            logger.info("✅ Hedge Mode ativo")
            return True
        except Exception as e:
            logger.error(f"Erro ao ativar Hedge Mode: {e}")
            if isinstance(e, BitgetApiError) and e.code == PERMISSION_ERROR_CODE:
                setup_permission_error = str(e)
            return False

    def api_key_authorities(self) -> List[str]:
        """Permissões da chave (só leitura, não muda nada na conta): ver FUTURES_WRITE_AUTHORITIES."""
        return list((self._request("GET", "/api/v2/spot/account/info") or {}).get("authorities") or [])

    def set_leverage(self, symbol: str, leverage: int) -> bool:
        base = {"symbol": self.to_bitget(symbol), "productType": self.product_type, "marginCoin": self.margin_coin}
        try:
            # place-order exige marginMode=crossed igual ao da conta do símbolo; só muda sem posição/ordem
            self._request("POST", "/api/v2/mix/account/set-margin-mode", body={**base, "marginMode": "crossed"})
        except Exception as e:
            logger.warning(f"⚠️ {symbol}: não mudou para cross ({e}); seguindo com o modo atual")
        try:
            self._request("POST", "/api/v2/mix/account/set-leverage", body={**base, "leverage": str(int(leverage))})
            logger.info(f"⚙️  Alavancagem {symbol}: {leverage}x")
            return True
        except Exception as e:
            logger.error(f"Erro ao definir alavancagem: {e}")
            return False

    # ---- posições / ordens ----
    def get_open_positions(self, force_refresh: bool = False) -> List[Dict]:
        """Propaga erro de API (como a Binance): [] significa 'sem posição', nunca 'API caiu'.
        SEMPRE consulta a corretora: é o que o robô usa para decidir."""
        epoch, started = self._positions_epoch, time.monotonic()
        out = []
        data = self._request("GET", "/api/v2/mix/position/all-position",
                             {"productType": self.product_type, "marginCoin": self.margin_coin}) or []
        for p in data:
            qty = _f(p.get("total"))
            if qty == 0:
                continue
            out.append({"symbol": self.from_bitget(p["symbol"]), "side": str(p.get("holdSide", "long")).upper(),
                        "quantity": qty, "entry_price": _f(p.get("openPriceAvg")),
                        "mark_price": _f(p.get("markPrice")), "unrealized_pnl": _f(p.get("unrealizedPL")),
                        "leverage": int(_f(p.get("leverage"), self.config.LEVERAGE)),
                        "liquidation_price": _f(p.get("liquidationPrice")) or None,
                        "margin": _f(p.get("marginSize")) or None})
        self._recent_positions = (epoch, started, [dict(p) for p in out])
        return out

    def get_recent_positions(self) -> List[Dict]:
        """Só para EXIBIR no painel: a leitura mais nova desta conta (do robô ou do painel) se tem até RECENT_POSITIONS_S e
        nenhuma ordem saiu depois; senão uma thread consulta e as simultâneas aproveitam, inclusive o erro (que propaga).
        all-position aceita 5 consultas/s por conta e o robô já faz 3 por ciclo: uma consulta por tela aberta derrubava o monitor."""
        with self._recent_flight:
            hit = self._recent_positions
            if hit and hit[0] is self._positions_epoch and time.monotonic() - hit[1] < RECENT_POSITIONS_S:
                return hit[2]
            failed_at, failure = self._recent_error
            if time.monotonic() - failed_at < RECENT_ERROR_S:
                raise failure
            try:
                return self.get_open_positions()
            except Exception as exc:
                self._recent_error = (time.monotonic(), exc)
                raise

    def place_market_order(self, symbol: str, side: str, position_side: str, quantity: float, whole: bool = False) -> Optional[Dict]:
        """side BUY/SELL + position_side LONG/SHORT (hedge). Devolve dict Binance-like
        (orderId, avgPrice, executedQty) ou None se falhou. `whole` = `quantity` é o tamanho que a corretora informou para
        a posição: se o passo da lista de contratos cortaria um pedaço, a lista está antiga e vai o tamanho inteiro."""
        self.last_order_error = None
        try:
            c = self._contract(symbol, for_order=True)
            if not c:
                logger.error(f"❌ Contrato Bitget não encontrado para {symbol}")
                return None
            qty = floor_qty(quantity, c)
            cut = qty if whole and qty != Decimal(str(quantity)) else None
            if cut is not None:
                qty = Decimal(str(quantity))
            elif qty <= 0:
                if _f(quantity) <= 0:
                    return None
                # shortcut: o caller já garantiu notional ≥ minNotional no preço dele; o floor só
                # cai abaixo do minTradeNum por deriva de preço. Sobe ao mínimo em vez de falhar todo tick.
                qty = Decimal(c["minTradeNum"])
                logger.warning(f"⚠️ {symbol}: {quantity} moedas < minTradeNum — ordem no mínimo ({qty})")
            closing = _is_close(side, position_side)
            # hedge na Bitget: `side` é a DIREÇÃO DA POSIÇÃO (buy=long, sell=short); abrir/fechar vai em tradeSide
            body = {"symbol": c["symbol"], "productType": self.product_type, "marginMode": "crossed",
                    "marginCoin": self.margin_coin, "size": f"{qty:f}", "side": "buy" if position_side == "LONG" else "sell",
                    "tradeSide": "close" if closing else "open", "orderType": "market"}
            if closing:
                self.release_target_order(symbol, position_side)   # sem ordem no alvo não faz nada
            try:
                try:
                    data = self._request("POST", "/api/v2/mix/order/place-order", body=body) or {}
                except BitgetApiError as exc:
                    if closing and self._forgotten_target(symbol, position_side):
                        data = self._request("POST", "/api/v2/mix/order/place-order", body=body) or {}
                    elif not cut:
                        raise
                    else:
                        logger.warning(f"⚠️ {symbol}: fechamento de {qty} recusado ({exc}); enviando {cut}, no passo da lista de contratos")
                        data = self._request("POST", "/api/v2/mix/order/place-order", body={**body, "size": str(cut)}) or {}
            finally:   # também sem resposta: a ordem pode ter entrado
                self.invalidate_positions_cache()
            if not data.get("orderId"):
                raise BitgetApiError("?", "sem orderId na resposta", "/api/v2/mix/order/place-order")
            order = self._fetch_fill(c["symbol"], data["orderId"])
            order.update({"symbol": symbol, "side": side, "positionSide": position_side})
            logger.info(f"📈 Ordem executada: {side} {position_side} {order['executedQty']} {symbol}")
            if closing and _f(order.get("executedQty")) > 0:
                with self._lock:
                    self._realized_close_buffer.setdefault(f"{symbol}_{position_side}", []).append({
                        "gross": _f(order.get("pnl")), "price": _f(order.get("avgPrice")),
                        "qty": _f(order.get("executedQty")), "ts_ms": int(time.time() * 1000)})
            return order
        except Exception as e:
            self.last_order_error = e
            logger.error(f"Erro ao enviar ordem: {e}")
            return None

    def _fetch_fill(self, bitget_symbol: str, order_id: str) -> Dict[str, Any]:
        """Consulta a ordem até ter priceAvg (market enche em ms; 3 tentativas). Nunca levanta:
        a ordem JÁ entrou e o caller precisa do orderId."""
        order: Dict[str, Any] = {"orderId": order_id, "avgPrice": "0", "executedQty": "0", "status": "NEW"}
        for attempt in range(3):
            if attempt:
                time.sleep(0.3)
            try:
                o = self._request("GET", "/api/v2/mix/order/detail",
                                  {"symbol": bitget_symbol, "productType": self.product_type, "orderId": order_id})
            except Exception as e:
                logger.warning(f"⚠️ Falha ao consultar fill da ordem {order_id}: {e}")
                continue
            if o and _f(o.get("priceAvg")) > 0:
                return {"orderId": order_id, "avgPrice": o["priceAvg"], "executedQty": str(_f(o.get("baseVolume"))),
                        "status": "FILLED" if o.get("state") == "filled" else str(o.get("state", "")).upper(),
                        "pnl": o.get("totalProfits") or "0", "fee": o.get("fee") or "0"}
        logger.warning(f"⚠️ Ordem {order_id} sem fill confirmado (priceAvg ausente)")
        return order

    def close_position(self, symbol: str, position_side: str) -> Optional[Dict]:
        """Fecha a perna inteira a mercado. Com ordem parada no alvo, ela sai antes e o que já preencheu entra na conta: a
        resposta traz `closedQty` e `closeFee` do fechamento todo (sem ela, a resposta é a da ordem a mercado, como sempre)."""
        try:
            target = self.release_target_order(symbol, position_side)
            if target and target["state"] == "filled":
                logger.info(f"✅ Posição fechada pela ordem no alvo: {position_side} {symbol}")
                return self._target_result(target)
            for pos in self.get_open_positions(force_refresh=True):
                if pos["symbol"] == symbol and pos["side"] == position_side:
                    order = self._close_at_market(symbol, position_side, pos["quantity"], target)
                    if order is None:
                        logger.error(f"❌ Ordem de fechamento falhou: {position_side} {symbol}. Posição segue aberta.")
                        return None
                    logger.info(f"✅ Posição fechada: {position_side} {symbol}")
                    return order
            logger.warning(f"Posição não encontrada: {position_side} {symbol}")
            return None
        except Exception as e:
            logger.error(f"Erro ao fechar posição: {e}")
            return None

    def _close_at_market(self, symbol: str, position_side: str, quantity: float, target: Optional[Dict[str, Any]]) -> Optional[Dict]:
        """A ordem a mercado do close_position, somada ao que a ordem no alvo já tinha preenchido. Com uma ordem nossa
        esquecida cobrindo parte da posição, a Bitget fecha só o resto SEM erro: a execução menor que o pedido a procura."""
        side = "SELL" if position_side == "LONG" else "BUY"
        order = self.place_market_order(symbol=symbol, side=side, position_side=position_side, quantity=quantity, whole=True)
        if order is None and target and target["filled"] > 0:
            order = self._flash_close(symbol, position_side)   # o resto pode ser menor que a ordem mínima
        if order is None:
            return None
        orders, done = [order], _f(order.get("executedQty"))
        if 0 < done < quantity * 0.999 and self._forgotten_target(symbol, position_side):
            rest = self.place_market_order(symbol=symbol, side=side, position_side=position_side, quantity=round(quantity - done, 10))
            if rest is None:
                logger.error(f"❌ {position_side} {symbol}: {quantity - done:g} ainda abertos depois do fechamento; o robô volta a cuidar deles")
            else:
                orders.append(rest)
        return order if len(orders) == 1 and not target else self._merge_closes(target, orders)

    # ---- ordem parada no alvo (docs/ORDEM_NO_ALVO.md) ----
    # Com uma ordem limite de fechamento ocupando a posição, a Bitget recusa o fechamento a mercado ou fecha só a parte livre
    # (doc Place Order, hedge mode). Por isso todo fechamento passa antes por release_target_order.
    def target_order(self, symbol: str, position_side: str) -> Optional[Dict[str, Any]]:
        """A última situação conhecida da ordem no alvo desta perna, sem ir à corretora; None = não há."""
        order = self._target_orders.get(f"{symbol}_{position_side}")
        return dict(order) if order else None

    def target_orders(self) -> Dict[str, Dict[str, Any]]:
        return {k: dict(o) for k, o in list(self._target_orders.items())}

    def load_target_orders(self, orders: Dict[str, Dict[str, Any]]) -> None:
        """As do bot_state, no restart: seguem valendo, e uma que preencheu com o robô parado ainda é reconhecida."""
        self._target_orders = {str(k): dict(o) for k, o in (orders or {}).items()}
        self._target_used = self._target_used or bool(self._target_orders)

    def place_target_order(self, symbol: str, position_side: str, quantity: float, target: float) -> Optional[Dict[str, Any]]:
        """Ordem limite que fecha a perna INTEIRA em `target`, só como maker (post_only: a que executaria na hora é cancelada
        pela corretora). None = não entrou. O preço é arredondado para o lado do lucro."""
        try:
            c = self._contract(symbol, for_order=True)
            qty = floor_qty(quantity, c) if c else Decimal(0)
            if qty <= 0 or qty != Decimal(str(quantity)):   # cobrindo só parte, o fechamento a mercado sairia incompleto
                return None
            tick = Decimal(c["priceEndStep"]) * (Decimal(10) ** -int(c["pricePlace"]))
            away = ROUND_CEILING if position_side == "LONG" else ROUND_FLOOR
            # o arredondamento em 1e-9 tira o ruído do float: 101.0 não pode virar 101.0000000001 e subir um passo
            price = (Decimal(str(target)) / tick).quantize(Decimal("1e-9")).to_integral_value(away) * tick
        except Exception as exc:
            logger.warning(f"⚠️ {symbol}: ordem no alvo não montada ({exc})")
            return None
        key = f"{symbol}_{position_side}"
        order = {"symbol": symbol, "side": position_side, "target": float(target), "price": float(price), "qty": float(qty),
                 "cid": f"{TARGET_OID}{uuid.uuid4().hex[:20]}", "oid": "", "at": time.time(), "state": "sent",
                 "filled": 0.0, "avg": 0.0, "fee": 0.0, "gross": 0.0}
        self._target_used = True
        self._target_orders[key] = order   # antes do envio: sem resposta, ela pode ter entrado
        body = {"symbol": c["symbol"], "productType": self.product_type, "marginMode": "crossed", "marginCoin": self.margin_coin,
                "size": f"{qty:f}", "side": "buy" if position_side == "LONG" else "sell", "tradeSide": "close",
                "orderType": "limit", "force": "post_only", "price": f"{price.quantize(tick):f}", "clientOid": order["cid"]}
        try:
            order["oid"] = str((self._request("POST", "/api/v2/mix/order/place-order", body=body) or {}).get("orderId") or "")
        except BitgetApiError as exc:
            self._target_orders.pop(key, None)
            logger.warning(f"⚠️ {position_side} {symbol}: ordem no alvo recusada ({exc}); o fechamento segue a mercado")
            return None
        except Exception as exc:
            logger.warning(f"⚠️ {position_side} {symbol}: ordem no alvo sem resposta ({exc}); conferindo antes de mais nada")
        return dict(order)

    def refresh_target_order(self, symbol: str, position_side: str) -> Optional[Dict[str, Any]]:
        """Pergunta à corretora como está a ordem. Consulta que falha mantém a última situação; None = não há ordem."""
        order = self._target_orders.get(f"{symbol}_{position_side}")
        if order is None:
            return None
        if order["state"] not in TARGET_DONE:
            self._read_target(order)
        return dict(order)

    def release_target_order(self, symbol: str, position_side: str) -> Optional[Dict[str, Any]]:
        """Cancela a ordem no alvo e a devolve com o que preencheu; None = não havia. Só a esquece quando a corretora confirma
        o fim dela: `state` fora de TARGET_DONE = não confirmou, e ela continua registrada."""
        key = f"{symbol}_{position_side}"
        order = self._target_orders.get(key)
        if order is None:
            return None
        for attempt in range(TARGET_TRIES):
            if order["state"] in TARGET_DONE:
                break
            if attempt:
                time.sleep(TARGET_WAIT_S)
            refused = False
            try:
                self._request("POST", "/api/v2/mix/order/cancel-order",
                              body={"symbol": self.to_bitget(symbol), "productType": self.product_type,
                                    "marginCoin": self.margin_coin, **self._target_ref(order)})
            except BitgetApiError:
                refused = True   # já preencheu, já saiu ou nunca entrou: a consulta diz qual
            except Exception as exc:
                logger.warning(f"⚠️ {position_side} {symbol}: cancelamento da ordem no alvo sem resposta ({exc})")
            found = self._read_target(order)
            if found is None:
                break   # corretora fora do ar: insistir aqui só atrasaria quem está fechando
            if refused and not found and self._is_pending(order) is False:
                order["state"] = "canceled"   # a corretora não conhece a ordem, e ela não está entre as pendentes
        if order["state"] not in TARGET_DONE:
            logger.warning(f"⚠️ {position_side} {symbol}: a corretora não confirmou o cancelamento da ordem no alvo")
            return dict(order)
        return self._settle_target(key, order)

    def take_filled_target(self, symbol: str, position_side: str) -> Optional[Dict[str, Any]]:
        """O fechamento feito pela ordem no alvo, no formato de close_position; None = ela não preencheu inteira."""
        key = f"{symbol}_{position_side}"
        self.refresh_target_order(symbol, position_side)
        order = self._target_orders.get(key)
        taken = self._settle_target(key, order) if order and order["state"] == "filled" else None
        return self._target_result(taken) if taken else None

    def cancel_forgotten_targets(self, symbol: Optional[str] = None, position_side: Optional[str] = None,
                                 registered: bool = False) -> int:
        """Cancela as ordens no alvo que o robô não tem registradas (caiu entre o envio e o save) e devolve quantas eram;
        `registered` inclui as registradas. Levanta em falha de consulta. Sem `symbol`, a conta toda."""
        known = set() if registered else {o["cid"] for o in list(self._target_orders.values())}
        found: Dict[str, List[Dict[str, str]]] = {}
        for o in self._pending_targets(symbol):
            if o["clientOid"] not in known and (not position_side or str(o.get("posSide", "")).upper() == position_side):
                found.setdefault(o["symbol"], []).append({"orderId": o["orderId"]})
        for sym, ids in found.items():
            self._request("POST", "/api/v2/mix/order/batch-cancel-orders",
                          body={"symbol": sym, "productType": self.product_type, "marginCoin": self.margin_coin, "orderIdList": ids})
            logger.warning(f"🧹 {sym}: {len(ids)} ordem(ns) no alvo sem registro cancelada(s)")
        return sum(len(ids) for ids in found.values())

    def _pending_targets(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """As ordens no alvo (nossas) ainda na corretora, da moeda ou da conta toda. Levanta em falha."""
        out: List[Dict[str, Any]] = []
        for status in ("live", "partially_filled"):   # sem `status` a doc promete só as live
            params = {"productType": self.product_type, "status": status, **({"symbol": self.to_bitget(symbol)} if symbol else {})}
            rows = (self._request("GET", "/api/v2/mix/order/orders-pending", params) or {}).get("entrustedList") or []
            out += [o for o in rows if str(o.get("clientOid") or "").startswith(TARGET_OID)]
        return out

    def _is_pending(self, order: Dict[str, Any]) -> Optional[bool]:
        try:
            return any(o["clientOid"] == order["cid"] for o in self._pending_targets(order["symbol"]))
        except Exception as exc:
            logger.warning(f"⚠️ {order['side']} {order['symbol']}: ordens pendentes não lidas ({exc})")
            return None

    def _forgotten_target(self, symbol: str, position_side: str) -> bool:
        """Um fechamento foi recusado ou saiu incompleto: era uma ordem nossa esquecida, ou com o cancelamento ainda sem
        confirmação? True = cancelou, pode repetir."""
        if not self._target_used:
            return False
        try:
            if not self.cancel_forgotten_targets(symbol, position_side, registered=True):
                return False
        except Exception as exc:
            logger.warning(f"⚠️ {symbol}: não deu para conferir ordens no alvo esquecidas ({exc})")
            return False
        time.sleep(TARGET_WAIT_S)
        return True

    @staticmethod
    def _target_ref(order: Dict[str, Any]) -> Dict[str, str]:
        return {"orderId": order["oid"]} if order["oid"] else {"clientOid": order["cid"]}

    def _read_target(self, order: Dict[str, Any]) -> Optional[bool]:
        """Atualiza `order` pela corretora. True = leu; False = ela respondeu que não conhece a ordem; None = sem resposta."""
        try:
            o = self._request("GET", "/api/v2/mix/order/detail", {"symbol": self.to_bitget(order["symbol"]),
                                                                  "productType": self.product_type, **self._target_ref(order)})
        except BitgetApiError as exc:
            logger.warning(f"⚠️ {order['side']} {order['symbol']}: ordem no alvo não encontrada ({exc})")
            return False
        except Exception as exc:
            logger.warning(f"⚠️ {order['side']} {order['symbol']}: ordem no alvo não conferida ({exc})")
            return None
        if not o or not o.get("state"):
            return False
        order.update({"oid": str(o.get("orderId") or order["oid"]), "filled": _f(o.get("baseVolume")), "avg": _f(o.get("priceAvg")),
                      "fee": abs(_f(o.get("fee"))), "gross": _f(o.get("totalProfits")),
                      "state": "canceled" if o["state"] == "cancelled" else str(o["state"])})
        return True

    def _settle_target(self, key: str, order: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Tira do registro a ordem que terminou. None = outra thread (painel e robô) já a tirou: só uma registra o fechamento."""
        with self._lock:
            if self._target_orders.get(key) is not order:
                return None
            del self._target_orders[key]
        if order["filled"] > 0:
            self.invalidate_positions_cache()
            order["avg"] = order["avg"] or order["price"]
            with self._lock:   # o monitor lê daqui o P&L exato quando é ele quem registra
                self._realized_close_buffer.setdefault(key, []).append(
                    {"gross": order["gross"], "price": order["avg"], "qty": order["filled"], "ts_ms": int(time.time() * 1000)})
            if self.on_target_fill:
                try:
                    self.on_target_fill(dict(order))
                except Exception as exc:
                    logger.warning(f"⚠️ {key}: resultado da ordem no alvo não anotado ({exc})")
        return dict(order)

    def _target_result(self, order: Dict[str, Any]) -> Dict[str, Any]:
        return {"orderId": order["oid"], "avgPrice": str(order["avg"]), "executedQty": str(order["filled"]), "status": "FILLED",
                "pnl": str(order["gross"]), "fee": str(order["fee"]), "symbol": order["symbol"], "positionSide": order["side"],
                "side": "SELL" if order["side"] == "LONG" else "BUY", "closedQty": order["filled"], "closeFee": order["fee"]}

    @staticmethod
    def _merge_closes(target: Optional[Dict[str, Any]], orders: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Um fechamento feito em pedaços (ordem no alvo + mercado) como um só: preço médio, tamanho e taxa somados."""
        fills = [(_f(o.get("executedQty")), _f(o.get("avgPrice")), abs(_f(o.get("fee")))) for o in orders]
        if any(q <= 0 or price <= 0 for q, price, _ in fills) or (target and target["state"] not in TARGET_DONE):
            # algum pedaço sem confirmação: vale o preço da 1ª ordem (ou o ticker) para a perna toda, que era o tamanho da ordem
            # no alvo; a conciliação acerta depois pelos fills
            return {**orders[0], "closedQty": target["qty"]} if target else orders[0]
        if target and target["filled"] > 0:
            fills.append((target["filled"], target["avg"], target["fee"]))
        qty = sum(q for q, _, _ in fills)
        return {**orders[0], "avgPrice": str(sum(q * price for q, price, _ in fills) / qty), "executedQty": str(qty), "closedQty": qty,
                "closeFee": sum(fee for _, _, fee in fills) if all(fee > 0 for _, _, fee in fills) else None}

    def _flash_close(self, symbol: str, position_side: str) -> Optional[Dict]:
        """Fecha a perna pelo endpoint de posição inteira, que não recebe tamanho. Só para a sobra de uma ordem no alvo."""
        try:
            data = self._request("POST", "/api/v2/mix/order/close-positions",
                                 body={**self._mkt(symbol), "holdSide": position_side.lower()}) or {}
            self.invalidate_positions_cache()
            done = data.get("successList") or []
            if not done:
                raise BitgetApiError("?", str(data.get("failureList") or "resposta vazia"), "/api/v2/mix/order/close-positions")
            return {**self._fetch_fill(self.to_bitget(symbol), done[0]["orderId"]), "symbol": symbol, "positionSide": position_side,
                    "side": "SELL" if position_side == "LONG" else "BUY"}
        except Exception as exc:
            self.last_order_error = exc
            logger.error(f"❌ {position_side} {symbol}: a sobra da ordem no alvo não fechou ({exc})")
            return None

    def pop_realized_close(self, symbol: str, side: str, since_ms: Optional[int] = None) -> Optional[Dict[str, float]]:
        """Mesma semântica da Binance; alimentado pelo fill da própria ordem de fechamento (sem
        WebSocket). Fechamentos externos caem no income REST (get_income_history)."""
        with self._lock:
            fills = self._realized_close_buffer.pop(f"{symbol}_{side}", None) or []
        if since_ms is not None:
            fills = [f for f in fills if f["ts_ms"] >= since_ms]
        qty = sum(f["qty"] for f in fills)
        if qty <= 0:
            return None
        return {"gross": sum(f["gross"] for f in fills),
                "exit_price": sum(f["price"] * f["qty"] for f in fills) / qty, "qty": qty}

    def cancel_open_orders(self, symbol: str) -> bool:
        try:
            sym = self.to_bitget(symbol)
            data = self._request("GET", "/api/v2/mix/order/orders-pending",
                                 {"symbol": sym, "productType": self.product_type}) or {}
            mine = {o["cid"] for o in list(self._target_orders.values())}   # a do outro lado da moeda segue: quem cuida dela é o robô
            pending = [o for o in data.get("entrustedList") or [] if o.get("clientOid") not in mine]
            if pending:
                self._request("POST", "/api/v2/mix/order/batch-cancel-orders",
                              body={"symbol": sym, "productType": self.product_type, "marginCoin": self.margin_coin,
                                    "orderIdList": [{"orderId": o["orderId"]} for o in pending]})
            return True
        except Exception as e:
            logger.warning(f"⚠️ Falha ao cancelar ordens abertas de {symbol}: {e}")
            return False

    # ---- fills da conta (dashboard: Relatórios › Histórico de fills) ----
    def get_fills(self, symbol: Optional[str] = None, start_ms: Optional[int] = None, end_ms: Optional[int] = None,
                  limit: int = 500) -> List[Dict[str, Any]]:
        """Execuções da conta (/api/v2/mix/order/fills), mais recente primeiro, paginadas por idLessThan.
        Cada fill: time, symbol, side (buy/sell executado), action (open/close), position_side (LONG/SHORT), price, qty,
        notional, fee (negativo = pago), fee_coin, profit (realizado no fill), role (taker/maker), ids."""
        params: Dict[str, Any] = {"productType": self.product_type, "limit": PAGE}
        if symbol:
            params["symbol"] = self.to_bitget(symbol)
        if start_ms:
            params["startTime"] = int(start_ms)
        if end_ms:
            params["endTime"] = int(end_ms)
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            data = self._request("GET", "/api/v2/mix/order/fills", params) or {}
            page = data.get("fillList") or []
            rows.extend(page)
            if len(page) < PAGE or not data.get("endId"):
                break
            params["idLessThan"] = data["endId"]
        out = []
        for r in rows[:limit]:
            position_side, closing, side = _fill_side(r)
            fee = sum(_f(d.get("totalFee")) for d in (r.get("feeDetail") or []))
            fee_coin = next((d.get("feeCoin") for d in (r.get("feeDetail") or []) if d.get("feeCoin")), self.margin_coin)
            qty, price = _f(r.get("baseVolume")), _f(r.get("price"))
            out.append({"time": int(r.get("cTime") or 0), "symbol": self.from_bitget(r.get("symbol") or ""),
                        "side": side.lower(), "action": "close" if closing else "open", "position_side": position_side, "price": price, "qty": qty,
                        "notional": _f(r.get("quoteVolume")) or qty * price, "fee": fee, "fee_coin": fee_coin,
                        "profit": _f(r.get("profit")), "role": str(r.get("tradeScope") or ""),
                        "order_id": str(r.get("orderId") or ""), "trade_id": str(r.get("tradeId") or "")})
        return out

    # ---- income / P&L (bills) ----
    def _bills(self, start_ms: Optional[int], limit: int) -> List[Dict[str, Any]]:
        """Bills de start_ms até agora em janelas de 30 dias (limite da API), paginadas por
        idLessThan=endId, devolvidos em ordem ASCENDENTE de cTime. Com start_ms devolve TODOS os da janela;
        `limit` só vale sem start_ms (os mais novos): um dia de martingale passa de 1000 bills e cortar
        aqui sumia com lançamentos (card Hoje $3,82 vs Análise da conta $22,99, 05/12/26)."""
        now_ms = int(time.time() * 1000)
        cap = limit if start_ms is None else float("inf")
        windows = [(None, None)] if start_ms is None else [
            (s, min(s + BILL_WINDOW_MS, now_ms)) for s in range(int(start_ms), now_ms, BILL_WINDOW_MS)]
        rows: List[Dict[str, Any]] = []
        for w_start, w_end in windows:
            params: Dict[str, Any] = {"productType": self.product_type, "limit": PAGE}
            if w_start:
                params.update({"startTime": w_start, "endTime": w_end})
            while len(rows) < cap:
                data = self._request("GET", "/api/v2/mix/account/bill", params) or {}
                page = data.get("bills") or []
                rows.extend(page)
                if len(page) < PAGE or not data.get("endId"):
                    break
                params["idLessThan"] = data["endId"]
        rows.sort(key=lambda r: int(r.get("cTime") or 0))
        return rows[-limit:] if start_ms is None else rows

    def get_income_history(self, income_type: str = None, limit: int = 100, symbol: str = None,
                           start_time: int = None, raise_errors: bool = False) -> list:
        """Lista Binance-like {incomeType, income, symbol, time, asset}, ascendente.
        Bill de trade vira COMMISSION (fee) e, se não é abertura, REALIZED_PNL (amount), inclusive liquidação
        (burst_*_loss_query); contract_*settle_fee vira FUNDING_FEE (amount); trans_* (depósito/saque entre
        carteiras, ex. trans_from_exchange) vira TRANSFER (amount; sinal pela direção do tipo: trans_to_* sai, trans_from_* entra). Margem da posição é ignorada.
        Qualquer outro tipo com valor (bônus, copy trade, tipo novo) sai com o próprio businessType: ninguém o soma
        como P&L, mas ele não some. `balance` é o saldo que a Bitget informa no bill."""
        try:
            out = []
            for b in self._bills(start_time, limit):
                sym = self.from_bitget(b.get("symbol") or "")
                if symbol and sym != symbol:
                    continue
                base = {"symbol": sym, "time": int(b.get("cTime") or 0), "asset": b.get("coin") or "USDT",
                        "tranId": b.get("billId", ""), "balance": b.get("balance")}
                bt = str(b.get("businessType") or "")
                items = []
                if bt in FUNDING_TYPES:
                    items.append(("FUNDING_FEE", b.get("amount") or "0"))
                elif bt.startswith("trans_"):
                    # a doc não diz o sinal do amount; o nome diz a direção (trans_to_* = saiu dos futuros)
                    value = Decimal(str(b.get("amount") or 0))
                    items.append(("TRANSFER", -abs(value) if bt.startswith("trans_to_") else abs(value) if bt.startswith("trans_from_") else value))
                elif "open" in bt or "close" in bt or bt.startswith(TRADE_PREFIXES):
                    if "open" not in bt and _f(b.get("amount")) != 0:
                        items.append(("REALIZED_PNL", b.get("amount")))
                    if _f(b.get("fee")) != 0:
                        items.append(("COMMISSION", b.get("fee")))
                elif bt not in MARGIN_TYPES:
                    value = Decimal(str(b.get("amount") or 0)) + Decimal(str(b.get("fee") or 0))
                    if value:
                        items.append((bt or "unknown", value))
                out.extend({**base, "incomeType": t, "income": str(v)} for t, v in items
                           if not income_type or t == income_type)
            return out if start_time is not None else out[:limit]
        except Exception as e:
            if raise_errors:
                raise
            logger.error(f"Erro ao obter histórico de income: {e}")
            return []

    def _sum_income(self, start_ms: int, limit: int) -> Dict[str, Any]:
        sums = {"REALIZED_PNL": 0.0, "FUNDING_FEE": 0.0, "COMMISSION": 0.0}
        rows = [r for r in self.get_income_history(limit=limit, start_time=start_ms, raise_errors=True) if r["incomeType"] in sums]  # TRANSFER não é P&L
        for r in rows:
            sums[r["incomeType"]] += _f(r["income"])
        return {"realized_pnl": sums["REALIZED_PNL"], "funding_fee": sums["FUNDING_FEE"],
                "commission": sums["COMMISSION"], "income_count": len(rows),
                "income_types": sorted({r["incomeType"] for r in rows})}

    def get_daily_pnl_from_binance(self, force_refresh: bool = False) -> dict:
        """Nome mantido pelos callers (dashboard/telegram/RiskManager): P&L de HOJE na Bitget."""
        with self._lock:
            c = self._daily_pnl_cache
            if not force_refresh and c and time.monotonic() - c["ts"] < 30.0:
                return c["data"]
        try:
            from ..core.trade_store import daily_pnl_start_ms
            s = self._sum_income(daily_pnl_start_ms(), 1000)
            result = {**s, "total": s["realized_pnl"] + s["funding_fee"] + s["commission"]}
            with self._lock:
                self._daily_pnl_cache = {"data": result, "ts": time.monotonic()}
            return result
        except Exception as e:
            logger.error(f"Erro ao obter P&L diário da Bitget: {e}")
            return {"realized_pnl": 0.0, "funding_fee": 0.0, "commission": 0.0, "total": 0.0,
                    "income_count": 0, "income_types": []}

    def get_cumulative_income_from_binance(self, force_refresh: bool = False, lookback_days: int = 200,
                                          start_ms: int = None) -> dict:
        with self._lock:
            c = self._cumulative_cache
            if not force_refresh and c and time.monotonic() - c["ts"] < 300.0 and c.get("start_ms") == start_ms:
                return c["data"]
        try:
            # shortcut: bills cobrem 90 dias; antes disso o acumulado fica truncado
            start = start_ms if start_ms is not None else int((time.time() - min(lookback_days, 90) * 86400) * 1000)
            result = self._sum_income(start, 5000)
            with self._lock:
                self._cumulative_cache = {"data": result, "ts": time.monotonic(), "start_ms": start_ms}
            return result
        except Exception as e:
            logger.error(f"Erro ao obter income acumulado da Bitget: {e}")
            return {"funding_fee": 0.0, "commission": 0.0, "realized_pnl": 0.0, "income_count": 0}

    def get_account_trades(self, symbol: str, start_time: int, end_time: int, limit: int = 1000) -> list:
        """Fills Binance-like (userTrades) do símbolo na janela, ascendente. Propaga erro."""
        params: Dict[str, Any] = {**self._mkt(symbol), "startTime": int(start_time), "endTime": int(end_time),
                                  "limit": PAGE}
        rows: List[Dict[str, Any]] = []
        while len(rows) < limit:
            data = self._request("GET", "/api/v2/mix/order/fills", params) or {}
            page = data.get("fillList") or []
            rows.extend(page)
            if len(page) < PAGE or not data.get("endId"):
                break
            params["idLessThan"] = data["endId"]
        rows.sort(key=lambda r: int(r.get("cTime") or 0))
        out = []
        for r in rows[:limit]:
            pos_side, _closing, side = _fill_side(r)
            # A taxa vem em feeDetail[{feeCoin, totalFee}], não no topo do fill (fees=0 no DB, 17/11/26)
            fee_det = r.get("feeDetail") or [r]
            out.append({"id": r.get("tradeId"), "orderId": r.get("orderId"), "symbol": symbol,
                        "time": int(r.get("cTime") or 0), "price": r.get("price"), "qty": r.get("baseVolume"),
                        "realizedPnl": r.get("profit") or "0",
                        "commission": str(abs(sum(_f(d.get("totalFee")) for d in fee_det))),
                        "commissionAsset": fee_det[0].get("feeCoin") or "USDT",
                        "side": side, "positionSide": pos_side, "maker": r.get("tradeScope") == "maker"})
        return out

    # ---- stubs do que o caminho martingale chama sem hasattr ----
    def get_symbol_cooldown_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        return None

    def shutdown(self) -> None:
        self.session.close()
