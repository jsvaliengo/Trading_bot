"""
ExecutionEngine — orquestra fechamento de posições (normal, bulk, emergência).

Mantém referência ao bot por pragmatismo: as rotinas de close tocam em vários
atributos internos (stats, estratégia, known_positions, telegram) e decouplar
completamente exigiria PR muito maior. Aqui separamos o CÓDIGO da god class
mas o ACOPLAMENTO de dados permanece — próxima iteração pode limpar as
dependências via callbacks/interfaces se necessário.

Responsabilidades:
- Abertura de posição direcional com checagens de risco (exposição, concentração,
  idade do sinal, minNotional, double_first)
- Fechar uma posição com cálculo de P&L real + notificação Telegram + stats
- Fechamento em massa ao atingir meta diária
- Checagem e execução de Stop Loss Global (emergência)

Mantém fora de escopo (ainda no bot):
- Análise/geração de sinais (strategy.generate_trade_setup + analyze_and_trade)
- Lógica de risco dinâmico por tick (trailing stop, SL individual, monitor loop)
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from ..core.config import config
from ..observability import metrics

if TYPE_CHECKING:
    from ..core.bot import TradingBot

logger = logging.getLogger(__name__)


def _round_qty_for_min_notional(qty, price, info):
    """Arredonda a qty pra precisão do símbolo garantindo o minNotional.

    `round(qty, precision)` arredonda para o mais próximo e pode jogar a qty
    PARA BAIXO, derrubando o notional (qty*price) abaixo do mínimo da exchange —
    típico em ativo caro com step grosso (ex.: BTC, qty 0.000845 → 0.0008 →
    ~$49.7 < $50), o que a Binance rejeita com -4164. Quando o arredondamento
    cairia abaixo do mínimo, sobe a qty pro próximo step (ceil) que cobre o
    minNotional. Caso normal: comportamento idêntico ao round() anterior.

    Só deve ser usado em ABERTURA de posição — em closes (reduceOnly) bumpar a
    qty pra cima poderia exceder/inverter a posição.
    """
    try:
        qty = float(qty)
        price = float(price)
    except (TypeError, ValueError):
        return qty
    if qty <= 0 or price <= 0:
        return qty
    precision = int(info.get('quantityPrecision', 3) or 0)
    min_notional = float(info.get('minNotional', 0) or 0)
    rounded = round(qty, precision)
    if min_notional > 0 and rounded * price < min_notional:
        step = 10 ** (-precision)
        needed = math.ceil((min_notional / price) / step) * step
        bumped = round(needed, precision)
        logger.info(
            f"🔧 Qty ~${rounded * price:.2f} abaixo do minNotional ${min_notional:.2f} "
            f"após arredondamento — subindo {rounded} → {bumped} (~${bumped * price:.2f})"
        )
        rounded = bumped
    return rounded


def _validate_stop_loss_side(side, entry_price, stop_loss, fallback_pct, price_precision):
    """Garante que o SL esteja do lado correto da entrada.

    Um SL de LONG precisa ficar ABAIXO da entrada; de SHORT, ACIMA. O
    custom_stop_loss é calculado no setup, contra um preço mais antigo; o
    slippage entre setup e fill pode jogá-lo para o lado errado da entrada
    real. Enviar um STOP_MARKET já do lado errado faz a Binance dispará-lo na
    hora (stop instantâneo, sangrando fee). Nesses casos recai no SL
    percentual, que está sempre do lado certo.

    Retorna (stop_loss_corrigido, foi_corrigido).
    """
    if not stop_loss or stop_loss <= 0 or not entry_price or entry_price <= 0:
        return stop_loss, False
    wrong_side = (
        (side == "LONG" and stop_loss >= entry_price)
        or (side == "SHORT" and stop_loss <= entry_price)
    )
    if not wrong_side:
        return stop_loss, False
    if side == "LONG":
        corrected = round(entry_price * (1 - fallback_pct / 100), price_precision)
    else:
        corrected = round(entry_price * (1 + fallback_pct / 100), price_precision)
    return corrected, True


def _fill_price(order, fallback: float, what: str) -> float:
    """avgPrice do fill (place_market_order já consulta a ordem/trades quando a
    resposta vem sem ele). Ticker pré-ordem só como último recurso."""
    try:
        fill = float((order if isinstance(order, dict) else {}).get("avgPrice") or 0)
    except (TypeError, ValueError):
        fill = 0.0
    if fill > 0:
        return fill
    logger.warning(
        f"⚠️ {what} sem avgPrice do fill — usando ticker pré-ordem ${fallback:.4f} (aproximado)"
    )
    return fallback


SKIP_LOG_INTERVAL_SECONDS = 600.0


def _throttled_warning(seen: dict, key: str, message: str) -> None:
    """WARNING na 1ª ocorrência por janela; repetições viram DEBUG (sem flood a cada ciclo)."""
    now = time.monotonic()
    if now - seen.get(key, float("-inf")) >= SKIP_LOG_INTERVAL_SECONDS:
        seen[key] = now
        logger.warning(message)
    else:
        logger.debug(message)


def _reanchor(level, from_price, to_price):
    """Leva um preço de SL/TP de um referencial a outro mantendo a distância %."""
    if not level or level <= 0 or not from_price or from_price <= 0:
        return level
    return level * to_price / from_price


def _below_min_trade_volume(raw_quote_volume, min_volume) -> bool:
    """True só quando o volume 24h é CONHECIDO e abaixo do piso.

    Gate fail-open: piso <= 0 desativa; ticker ilegível/ausente (raw None ou
    não-numérico) NÃO bloqueia — a seleção já vetou o par e um blip de API não
    deve derrubar um trade. Só retorna True com um número válido < piso.
    """
    try:
        floor = float(min_volume)
    except (TypeError, ValueError):
        return False
    if floor <= 0 or raw_quote_volume is None:
        return False
    try:
        return float(raw_quote_volume) < floor
    except (TypeError, ValueError):
        return False


class ExecutionEngine:
    """Orquestrador de fechamento e emergências, opera sobre o TradingBot."""

    def __init__(self, bot: "TradingBot"):
        self._bot = bot
        self._skip_logged: dict = {}

    # ------------------------------------------------------------------
    # Abertura de posição direcional
    # ------------------------------------------------------------------

    def open_signal_trade(
        self,
        setup,
        open_long: bool = False,
        open_short: bool = False,
        strategy_name: str = "primary",
    ) -> bool:
        """
        Executa um trade baseado no sinal (direcional).

        ESTRATÉGIA DIRECIONAL:
        - open_long=True → Abre apenas LONG
        - open_short=True → Abre apenas SHORT
        - Nunca abre ambos ao mesmo tempo (diferente do hedge)

        1. Abre posição na direção do sinal
        2. Configura SL/TP
        3. Registra no histórico
        """
        bot = self._bot
        symbol = setup.symbol
        signal_name = setup.signal.name if hasattr(setup.signal, 'name') else str(setup.signal)
        setup_metadata = dict(getattr(setup, "metadata", {}) or {})
        requested_side = "LONG" if open_long else "SHORT" if open_short else "NONE"

        # Curto-circuito: símbolo em cooldown estrutural não tenta abrir
        # nem chama funding/preço/info. A IA já avaliou e aprovou; o motivo
        # do bloqueio é puramente operacional (limite de leverage/tier).
        cooldown_info = bot.exchange.get_symbol_cooldown_info(symbol)
        if cooldown_info is not None and requested_side in ("LONG", "SHORT"):
            remaining_min = max(1, int(cooldown_info["remaining_seconds"] / 60))
            logger.info(
                f"⏳ {symbol} em cooldown estrutural — entrada {requested_side} cancelada "
                f"(code={cooldown_info['code']}, {remaining_min}min restantes)"
            )
            bot.block_reporter.notify_blocked(
                symbol=symbol,
                side=requested_side,
                strategy_name=strategy_name,
                reason="Cooldown estrutural ativo",
                detail=(
                    f"Exchange rejeitou ordens anteriores (code {cooldown_info['code']}). "
                    f"Reentrada bloqueada por ~{remaining_min}min."
                ),
                setup_metadata=setup_metadata,
            )
            return False

        # Guard estrutural: no máximo UMA posição por símbolo/lado (estratégia
        # direcional). Última linha de defesa usando known_positions (fonte de
        # verdade IMEDIATA do bot, sem o cache de 5s do get_open_positions — a
        # checagem da camada de decisão depende desse cache e pode escapar).
        # PositionTracker.get retorna {} (falsy) quando não há posição — usar
        # truthiness, NÃO `is not None` (dict vazio não é None).
        if requested_side in ("LONG", "SHORT"):
            # (a) MESMO lado já aberto → pirâmide: o position_key (symbol_side)
            #     colide, sobrescreve as ordens de SL/TP na Binance e gera pnl
            #     não-confiável (4 XRP SHORT em 18min, #130).
            if bot.positions.get(f"{symbol}_{requested_side}"):
                logger.info(
                    f"🚫 {symbol}: já existe posição {requested_side} aberta — "
                    f"reentrada cancelada (sem pirâmide no mesmo par/lado)"
                )
                bot.block_reporter.notify_blocked(
                    symbol=symbol,
                    side=requested_side,
                    strategy_name=strategy_name,
                    reason="Posição já aberta no mesmo par/lado",
                    detail=(
                        f"Já existe {symbol} {requested_side} aberta; não empilhar "
                        f"(position_key colide e sobrescreve SL/TP)."
                    ),
                    setup_metadata=setup_metadata,
                )
                return False

            # (b) lado OPOSTO já aberto → hedge no mesmo par (fee dos dois lados,
            #     exposição líquida ~zero, SL/TP conflitantes, #173).
            opposite = "SHORT" if requested_side == "LONG" else "LONG"
            if bot.positions.get(f"{symbol}_{opposite}"):
                logger.info(
                    f"🚫 {symbol}: já existe posição {opposite} aberta — "
                    f"entrada {requested_side} cancelada (sem hedge no mesmo par)"
                )
                bot.block_reporter.notify_blocked(
                    symbol=symbol,
                    side=requested_side,
                    strategy_name=strategy_name,
                    reason="Posição oposta já aberta no mesmo par",
                    detail=(
                        f"Já existe {symbol} {opposite} aberta; não abrir o lado "
                        f"oposto (estratégia direcional, sem hedge)."
                    ),
                    setup_metadata=setup_metadata,
                )
                return False

        def _safe_float(value):
            try:
                return float(value)
            except (TypeError, ValueError):
                return None

        strategy_type = bot._normalize_strategy_type(
            setup_metadata.get("strategy_type", "trend_signal")
        )
        custom_stop_loss = _safe_float(setup_metadata.get("custom_stop_loss", setup.stop_loss))
        custom_take_profit = _safe_float(setup_metadata.get("custom_take_profit", setup.take_profit))
        range_mid_price = _safe_float(setup_metadata.get("range_mid_price"))
        # Trailing dinâmico computado pela strategy a partir do ATR no momento
        # do setup. None aqui significa "usar config global no _check_trailing_stop".
        trailing_activation_pct = _safe_float(setup_metadata.get("trailing_activation_pct"))
        trailing_distance_pct = _safe_float(setup_metadata.get("trailing_distance_pct"))
        exchange_stop_loss_enabled = bool(getattr(config, "USE_INDIVIDUAL_STOP_LOSS", False))
        if not exchange_stop_loss_enabled:
            custom_stop_loss = None

        if not (open_long or open_short):
            logger.info(f"⏸️  Nada a fazer em {symbol}")
            return False

        # Pré-checagens ANTES de anunciar a abertura: par barrado aqui repetia
        # "Abrindo SHORT em BCHUSDT" a cada ciclo (24/10: 129× em 2h).
        # Gate de liquidez no momento da abertura: um par selecionado quando
        # líquido pode ter secado (drift de volume). Operar par ilíquido =
        # slippage brutal no stop (LABUSDT 04/06: -12% real). Só bloqueia com
        # volume confirmado abaixo do piso; falha de leitura NÃO bloqueia.
        # Em testnet, volume REAL da mainnet (o quoteVolume da testnet é sintético).
        min_trade_volume = float(getattr(config, "MIN_TRADE_VOLUME_24H_USD", 0) or 0)
        if min_trade_volume > 0:
            raw_vol = bot._reference_quote_volume_24h(symbol)
            if _below_min_trade_volume(raw_vol, min_trade_volume):
                vol_24h = float(raw_vol)
                _throttled_warning(
                    self._skip_logged, f"{symbol}:volume",
                    f"⚠️ {symbol} abaixo do volume mínimo de trade "
                    f"(${vol_24h:,.0f} < ${min_trade_volume:,.0f}) — abertura cancelada",
                )
                bot.block_reporter.notify_blocked(
                    symbol=symbol,
                    side=requested_side,
                    strategy_name=strategy_name,
                    reason="Volume 24h abaixo do piso de liquidez",
                    detail=f"Volume ${vol_24h:,.0f} < piso ${min_trade_volume:,.0f}.",
                    setup_metadata=setup_metadata,
                )
                return False

        ticker = bot.exchange.get_symbol_ticker(symbol)
        try:
            price = float(ticker.get("price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            logger.error(f"❌ Preço inválido para {symbol}: {price} — abortando abertura")
            bot.block_reporter.notify_blocked(
                symbol=symbol,
                side=requested_side,
                strategy_name=strategy_name,
                reason="Preço inválido",
                detail=f"Preço retornado pela exchange: {price}",
                setup_metadata=setup_metadata,
            )
            return False
        # Ticker congelado (último trade antigo) não serve de referência de SL/TP/qty.
        max_ticker_age = float(getattr(config, "MAX_TICKER_AGE_SECONDS", 60.0) or 0)
        ticker_ms = ticker.get("time")
        if max_ticker_age > 0 and ticker_ms:
            ticker_age = time.time() - float(ticker_ms) / 1000.0
            if ticker_age > max_ticker_age:
                _throttled_warning(
                    self._skip_logged, f"{symbol}:ticker",
                    f"⚠️ {symbol}: ticker de execução parado há {ticker_age:.0f}s "
                    f"(> {max_ticker_age:.0f}s, preço ${price}) — abertura cancelada",
                )
                return False

        # Log do funding rate (apenas informativo)
        if config.CHECK_FUNDING_RATE:
            funding_info = bot.exchange.get_funding_rate(symbol)
            funding_rate = funding_info['rate_percent']
            if funding_rate > 0:
                logger.info(f"📊 Funding {symbol}: {funding_rate:+.4f}% (LONGs pagam)")
            elif funding_rate < 0:
                logger.info(f"📊 Funding {symbol}: {funding_rate:+.4f}% (SHORTs pagam)")
            else:
                logger.info(f"📊 Funding {symbol}: neutro")

        # Log da ação
        logger.info(f"🚀 Sinal {signal_name} → Abrindo {requested_side} em {symbol}")

        try:
            info = bot.exchange.get_symbol_info(symbol)

            # Sinais da mainnet (SIGNALS_FROM_MAINNET): SL/TP saem em preço da
            # mainnet e o testnet pode estar ~2,5% longe (ETH 15/10: 2,46%). Cru,
            # o SL cairia do lado errado e dispararia na hora. Mantém a distância %
            # do sinal e ancora no preço do testnet aqui e no fill logo após a ordem.
            reanchor = config.SIGNALS_FROM_MAINNET
            if reanchor:
                signal_price = float(setup.entry_price)
                custom_stop_loss = _reanchor(custom_stop_loss, signal_price, price)
                custom_take_profit = _reanchor(
                    custom_take_profit or setup.take_profit, signal_price, price
                )

            # Trava de segurança: um SL no lado errado da entrada dispara na
            # hora. O custom_stop_loss vem do setup (preço mais antigo) e o
            # slippage até o fill pode invertê-lo. Corrige aqui, uma vez, para
            # que o valor saneado flua para a submissão, o ledger e o positions.
            if custom_stop_loss and custom_stop_loss > 0:
                _side = "LONG" if open_long else "SHORT"
                _fallback_pct = float(getattr(config, "STOP_LOSS_PERCENT", 3.0))
                _corrected_sl, _was_corrected = _validate_stop_loss_side(
                    _side, price, custom_stop_loss, _fallback_pct,
                    info.get('pricePrecision', 4),
                )
                if _was_corrected:
                    logger.warning(
                        f"⚠️ SL {_side} no lado errado da entrada "
                        f"(SL=${custom_stop_loss:.6f} vs entrada=${price:.6f}). "
                        f"Corrigido para ${_corrected_sl:.6f} ({_fallback_pct:g}%)."
                    )
                    custom_stop_loss = _corrected_sl

            # Tamanho mínimo (minNotional) vindo da Binance
            min_notional = float(info.get('minNotional', 5.0))

            # Alavancagem usada no cálculo de qty (order_size aqui é MARGEM em USDT)
            try:
                leverage = float(config.LEVERAGE)
            except Exception:
                leverage = 1.0

            # Garante que o notional efetivo (margem * alavancagem) respeite o mínimo
            # Buffer de 5% para evitar cair abaixo do mínimo por arredondamento/variação
            min_margin_needed = (min_notional / max(leverage, 1e-9)) * 1.05

            # ============================================
            # DETERMINA O TAMANHO DA ORDEM
            # ============================================
            # Se usando estratégia Binance, usa o order_size da faixa
            if config.USE_BINANCE_STRATEGY and hasattr(bot, 'binance_strategy') and bot.binance_strategy:
                order_size = bot.binance_strategy['order_size']
                logger.info(f"💵 Usando Order Size da Estratégia Binance: ${order_size}")
            else:
                # Usa o tamanho do setup (cálculo antigo)
                order_size = setup.long_size if open_long else setup.short_size

            base_order_size = float(order_size)
            trade_side = "LONG" if open_long else "SHORT"

            # Ajuste automático do order_size (margem) para cumprir minNotional
            if order_size < min_margin_needed:
                logger.info(
                    f"🔧 Ajustando order_size para respeitar minNotional em {symbol}: "
                    f"${order_size:.2f} → ${min_margin_needed:.2f} "
                    f"(minNotional ${min_notional:.2f}, {leverage:g}x)"
                )
                order_size = min_margin_needed

            order_size, double_first_applied, double_first_state_key = bot.double_first_policy.try_double(
                symbol=symbol,
                side=trade_side,
                order_size=order_size,
            )

            # Improvement 7: verifica idade do sinal antes de executar
            _signal_ts = setup_metadata.get("signal_timestamp")
            if _signal_ts is not None:
                try:
                    _signal_age = (datetime.now() - _signal_ts).total_seconds()
                    _max_age = float(getattr(config, "MAX_SIGNAL_AGE_SECONDS", 120.0))
                    if _signal_age > _max_age:
                        logger.info(
                            f"⏱️ Sinal expirado para {symbol}: {_signal_age:.0f}s > {_max_age:.0f}s — pulando"
                        )
                        bot.block_reporter.notify_blocked(
                            symbol=symbol,
                            side=requested_side,
                            strategy_name=strategy_name,
                            reason="Sinal expirado",
                            detail=f"Idade {int(_signal_age)}s acima do máximo de {int(_max_age)}s",
                            setup_metadata=setup_metadata,
                        )
                        return False
                except Exception:
                    pass

            # Improvement 4: verifica exposição total
            _notional_pct = bot._get_total_open_notional_percent()
            _max_notional = float(getattr(config, "MAX_TOTAL_NOTIONAL_PERCENT", 80.0))
            if _notional_pct >= _max_notional:
                logger.warning(
                    f"⚠️ Exposição total {_notional_pct:.1f}% excede limite {_max_notional:.0f}%"
                )
                bot.block_reporter.notify_blocked(
                    symbol=symbol,
                    side=requested_side,
                    strategy_name=strategy_name,
                    reason="Exposição total excedida",
                    detail=f"{_notional_pct:.1f}% acima do limite de {_max_notional:.0f}%",
                    setup_metadata=setup_metadata,
                )
                return False

            # Improvement 10: verifica concentração individual da posição (baseado em margem)
            try:
                _balance_for_conc = bot.exchange.get_account_balance()
                if _balance_for_conc > 0:
                    # Compara margem (order_size) contra saldo, não notional.
                    # Notional = order_size * leverage seria sempre alto e bloquearia trades normais.
                    _conc_pct = (order_size / _balance_for_conc) * 100
                    _max_conc = float(getattr(config, "MAX_POSITION_CONCENTRATION_PERCENT", 15.0))
                    if _conc_pct > _max_conc:
                        logger.warning(
                            f"⚠️ {symbol}: Margem da posição {_conc_pct:.1f}% do saldo "
                            f"excede limite {_max_conc:.0f}%"
                        )
                        bot.block_reporter.notify_blocked(
                            symbol=symbol,
                            side=requested_side,
                            strategy_name=strategy_name,
                            reason="Concentração da posição excedida",
                            detail=f"Margem { _conc_pct:.1f}% do saldo acima do limite de {_max_conc:.0f}%",
                            setup_metadata=setup_metadata,
                        )
                        return False
            except Exception:
                pass

            # ============================================
            # ABRE LONG (quando sinal de entrada direciona para compra)
            # ============================================
            if open_long:
                # Verifica se atende ao mínimo (minNotional é NOTIONAL; order_size é MARGEM)
                effective_notional = order_size * leverage
                if effective_notional < min_notional:
                    logger.warning(f"⚠️  Posição LONG muito pequena para {symbol}")
                    logger.warning(
                        f"   Mínimo: ${min_notional:.2f}, Notional: ${effective_notional:.2f} "
                        f"(Order Size: ${order_size:.2f} x {leverage:g}x)"
                    )
                    bot.block_reporter.notify_blocked(
                        symbol=symbol,
                        side="LONG",
                        strategy_name=strategy_name,
                        reason="Posição abaixo do mínimo da Binance",
                        detail=f"Notional ${effective_notional:.2f} abaixo do mínimo de ${min_notional:.2f}",
                        setup_metadata=setup_metadata,
                    )
                    return False

                long_qty = (order_size * config.LEVERAGE) / price
                long_qty = _round_qty_for_min_notional(long_qty, price, info)

                logger.info(f"📈 Abrindo LONG: {long_qty:.4f} {symbol} @ ${price:.4f}")
                long_order = bot.exchange.place_market_order(
                    symbol=symbol,
                    side='BUY',
                    position_side='LONG',
                    quantity=long_qty
                )
                metrics.record_order(side="LONG", success=bool(long_order))

                if not long_order:
                    logger.error("❌ Falha ao abrir posição LONG")
                    post_cooldown = bot.exchange.get_symbol_cooldown_info(symbol)
                    if post_cooldown is not None:
                        remaining_min = max(1, int(post_cooldown["remaining_seconds"] / 60))
                        block_reason = "Cooldown estrutural ativado"
                        block_detail = (
                            f"Exchange rejeitou a ordem (code {post_cooldown['code']}). "
                            f"Reentrada em {symbol} bloqueada por ~{remaining_min}min."
                        )
                    else:
                        block_reason = "Falha ao abrir posição LONG"
                        block_detail = "A exchange rejeitou ou não retornou a ordem de mercado."
                    bot.block_reporter.notify_blocked(
                        symbol=symbol,
                        side="LONG",
                        strategy_name=strategy_name,
                        reason=block_reason,
                        detail=block_detail,
                        setup_metadata=setup_metadata,
                    )
                    return False

                entry_fill = _fill_price(long_order, price, f"Abertura LONG {symbol}")
                # SL/TP saem só depois do fill: ancora sempre no preço real.
                custom_stop_loss = _reanchor(custom_stop_loss, price, entry_fill)
                custom_take_profit = _reanchor(
                    custom_take_profit or setup.take_profit, price, entry_fill
                )

                if double_first_applied:
                    bot.double_first_policy.mark_used(
                        state_key=double_first_state_key,
                        symbol=symbol,
                        side="LONG",
                        base_order_size=base_order_size,
                        applied_order_size=order_size,
                    )

                # Define SL fixo na Binance somente quando o SL individual está ativo.
                sl_price_long = None
                if exchange_stop_loss_enabled:
                    if custom_stop_loss and custom_stop_loss > 0:
                        sl_price_long = custom_stop_loss
                    else:
                        _sl_pct = float(getattr(config, "STOP_LOSS_PERCENT", 3.0))
                        sl_price_long = round(entry_fill * (1 - _sl_pct / 100), info.get('pricePrecision', 4))
                bot.exchange.set_stop_loss_take_profit(
                    symbol=symbol,
                    position_side='LONG',
                    stop_loss_price=sl_price_long,
                    take_profit_price=custom_take_profit if custom_take_profit else setup.take_profit
                )

                # Notifica no Telegram
                bot.telegram.send_trade_alert(
                    symbol=symbol,
                    action="OPEN_LONG",
                    price=entry_fill,
                    quantity=long_qty,
                    strategy_name=strategy_name
                )

                bot.ledger.record_trade_opened(
                    symbol=symbol,
                    signal=signal_name,
                    side="LONG",
                    quantity=long_qty,
                    order_size=order_size,
                    entry_price=entry_fill,
                    stop_loss=custom_stop_loss,
                    take_profit=custom_take_profit if custom_take_profit else setup.take_profit,
                    strategy_name=strategy_name,
                    strategy_type=strategy_type,
                    double_first=double_first_applied,
                    ai_consultive=setup_metadata.get("ai_consultive"),
                )

                bot.positions.open(
                    symbol=symbol,
                    side="LONG",
                    entry_price=entry_fill,
                    quantity=long_qty,
                    strategy_name=strategy_name,
                    strategy_type=strategy_type,
                    custom_stop_loss=custom_stop_loss,
                    custom_take_profit=custom_take_profit,
                    range_mid_price=range_mid_price,
                    range_entry_side="LONG",
                    trailing_activation_pct=trailing_activation_pct,
                    trailing_distance_pct=trailing_distance_pct,
                )

                logger.info("✅ LONG aberto com sucesso!")
                logger.info(f"   {long_qty:.4f} {symbol} @ ${entry_fill:.4f}")
                if double_first_applied:
                    logger.info(
                        f"   Order Size: ${order_size} (double first aplicado sobre ${base_order_size:.2f}) | "
                        f"TP: ${(custom_take_profit if custom_take_profit else setup.take_profit):.4f}"
                    )
                else:
                    logger.info(
                        f"   Order Size: ${order_size} | "
                        f"TP: ${(custom_take_profit if custom_take_profit else setup.take_profit):.4f}"
                    )

                if getattr(bot, "dashboard_server", None):
                    bot.dashboard_server.emit_position_opened({
                        "symbol": symbol,
                        "side": "LONG",
                        "entry_price": entry_fill,
                        "quantity": long_qty,
                        "strategy_name": str(strategy_name or "primary"),
                        "strategy_type": strategy_type,
                    })

                return True

            # ============================================
            # ABRE SHORT (quando sinal de entrada direciona para venda)
            # ============================================
            if open_short:
                # Verifica se atende ao mínimo (minNotional é NOTIONAL; order_size é MARGEM)
                effective_notional = order_size * leverage
                if effective_notional < min_notional:
                    logger.warning(f"⚠️  Posição SHORT muito pequena para {symbol}")
                    logger.warning(
                        f"   Mínimo: ${min_notional:.2f}, Notional: ${effective_notional:.2f} "
                        f"(Order Size: ${order_size:.2f} x {leverage:g}x)"
                    )
                    bot.block_reporter.notify_blocked(
                        symbol=symbol,
                        side="SHORT",
                        strategy_name=strategy_name,
                        reason="Posição abaixo do mínimo da Binance",
                        detail=f"Notional ${effective_notional:.2f} abaixo do mínimo de ${min_notional:.2f}",
                        setup_metadata=setup_metadata,
                    )
                    return False

                short_qty = (order_size * config.LEVERAGE) / price
                short_qty = _round_qty_for_min_notional(short_qty, price, info)

                logger.info(f"📉 Abrindo SHORT: {short_qty:.4f} {symbol} @ ${price:.4f}")
                short_order = bot.exchange.place_market_order(
                    symbol=symbol,
                    side='SELL',
                    position_side='SHORT',
                    quantity=short_qty
                )
                metrics.record_order(side="SHORT", success=bool(short_order))

                if not short_order:
                    logger.error("❌ Falha ao abrir posição SHORT")
                    post_cooldown = bot.exchange.get_symbol_cooldown_info(symbol)
                    if post_cooldown is not None:
                        remaining_min = max(1, int(post_cooldown["remaining_seconds"] / 60))
                        block_reason = "Cooldown estrutural ativado"
                        block_detail = (
                            f"Exchange rejeitou a ordem (code {post_cooldown['code']}). "
                            f"Reentrada em {symbol} bloqueada por ~{remaining_min}min."
                        )
                    else:
                        block_reason = "Falha ao abrir posição SHORT"
                        block_detail = "A exchange rejeitou ou não retornou a ordem de mercado."
                    bot.block_reporter.notify_blocked(
                        symbol=symbol,
                        side="SHORT",
                        strategy_name=strategy_name,
                        reason=block_reason,
                        detail=block_detail,
                        setup_metadata=setup_metadata,
                    )
                    return False

                entry_fill = _fill_price(short_order, price, f"Abertura SHORT {symbol}")
                # SL/TP saem só depois do fill: ancora sempre no preço real.
                custom_stop_loss = _reanchor(custom_stop_loss, price, entry_fill)
                custom_take_profit = _reanchor(
                    custom_take_profit or setup.take_profit, price, entry_fill
                )

                if double_first_applied:
                    bot.double_first_policy.mark_used(
                        state_key=double_first_state_key,
                        symbol=symbol,
                        side="SHORT",
                        base_order_size=base_order_size,
                        applied_order_size=order_size,
                    )

                # Define TP para o SHORT e SL fixo apenas quando habilitado.
                short_tp = custom_take_profit if custom_take_profit else setup.take_profit
                if short_tp is None or short_tp <= 0:
                    short_tp = entry_fill * (1 - config.TAKE_PROFIT_PERCENT / 100)
                sl_price_short = None
                if exchange_stop_loss_enabled:
                    if custom_stop_loss and custom_stop_loss > 0:
                        sl_price_short = custom_stop_loss
                    else:
                        _sl_pct = float(getattr(config, "STOP_LOSS_PERCENT", 3.0))
                        sl_price_short = round(entry_fill * (1 + _sl_pct / 100), info.get('pricePrecision', 4))
                bot.exchange.set_stop_loss_take_profit(
                    symbol=symbol,
                    position_side='SHORT',
                    stop_loss_price=sl_price_short,
                    take_profit_price=short_tp
                )

                # Notifica no Telegram
                bot.telegram.send_trade_alert(
                    symbol=symbol,
                    action="OPEN_SHORT",
                    price=entry_fill,
                    quantity=short_qty,
                    strategy_name=strategy_name
                )

                bot.ledger.record_trade_opened(
                    symbol=symbol,
                    signal=signal_name,
                    side="SHORT",
                    quantity=short_qty,
                    order_size=order_size,
                    entry_price=entry_fill,
                    stop_loss=custom_stop_loss,
                    take_profit=short_tp,
                    strategy_name=strategy_name,
                    strategy_type=strategy_type,
                    double_first=double_first_applied,
                    ai_consultive=setup_metadata.get("ai_consultive"),
                )

                bot.positions.open(
                    symbol=symbol,
                    side="SHORT",
                    entry_price=entry_fill,
                    quantity=short_qty,
                    strategy_name=strategy_name,
                    strategy_type=strategy_type,
                    custom_stop_loss=custom_stop_loss,
                    custom_take_profit=short_tp,
                    range_mid_price=range_mid_price,
                    range_entry_side="SHORT",
                    trailing_activation_pct=trailing_activation_pct,
                    trailing_distance_pct=trailing_distance_pct,
                )

                logger.info("✅ SHORT aberto com sucesso!")
                logger.info(f"   {short_qty:.4f} {symbol} @ ${entry_fill:.4f}")
                if double_first_applied:
                    logger.info(
                        f"   Order Size: ${order_size} (double first aplicado sobre ${base_order_size:.2f}) | "
                        f"TP: ${short_tp:.4f}"
                    )
                else:
                    logger.info(f"   Order Size: ${order_size} | TP: ${short_tp:.4f}")

                if getattr(bot, "dashboard_server", None):
                    bot.dashboard_server.emit_position_opened({
                        "symbol": symbol,
                        "side": "SHORT",
                        "entry_price": entry_fill,
                        "quantity": short_qty,
                        "strategy_name": str(strategy_name or "primary"),
                        "strategy_type": strategy_type,
                    })

                return True

            return False

        except Exception as e:
            logger.error(f"❌ Erro ao executar trade: {e}")
            bot.block_reporter.notify_blocked(
                symbol=symbol,
                side=requested_side,
                strategy_name=strategy_name,
                reason="Erro ao executar trade",
                detail=str(e),
                setup_metadata=setup_metadata,
            )
            return False

    # ------------------------------------------------------------------
    # Fechamento individual (com cálculo de P&L e notificação)
    # ------------------------------------------------------------------

    def close_position_with_notification(self, pos: dict, reason: str, close_order: Optional[dict] = None) -> bool:
        """Marca a chave como "fechando" enquanto a ordem roda, senão o monitor vê a
        posição sumir da exchange antes do registro e grava um 2º fechamento
        "(Binance)" (30/10: BATUSDT duplicado no SQLite via fechamento manual).
        `close_order` = o fechamento já aconteceu (ordem no alvo): só registra e avisa, igual aos outros."""
        bot = self._bot
        position_key = f"{pos['symbol']}_{pos['side']}"
        bot.closing_keys.add(position_key)
        try:
            return self._close_position_with_notification(pos, reason, close_order)
        finally:
            bot.closing_keys.discard(position_key)

    def _close_position_with_notification(self, pos: dict, reason: str, close_order: Optional[dict] = None) -> bool:
        """
        Fecha uma posição e envia notificação com P&L líquido.
        Também atualiza o contador de trades fechados e o P&L diário.

        IMPORTANTE: P&L calculado com base nos preços REAIS de entrada/saída,
        não no unrealized_pnl que pode estar desatualizado.

        Returns:
            True se o fechamento foi confirmado; False caso contrário.
        """
        bot = self._bot
        symbol = pos['symbol']
        side = pos['side']
        entry_price = pos['entry_price']
        quantity = pos['quantity']
        position_key = f"{symbol}_{side}"
        pos_meta = bot.positions.get(position_key)
        strategy_name = pos_meta.get('strategy_name')
        if not strategy_name:
            profile = bot._resolve_strategy_context(symbol)
            strategy_name = profile.get('name', 'primary')
        logger.info(f"🚨 Fechando posição: {reason}")

        if close_order:
            current_price = entry_price   # a ordem no alvo sempre traz o preço médio
        else:
            # Ticker ANTES de fechar: só fallback se a resposta da ordem não trouxer o fill
            current_price = bot.exchange.get_current_price(symbol)

            # Fecha a posição e só contabiliza se o fechamento for confirmado
            try:
                close_order = bot.exchange.close_position(symbol, side)
            except Exception as e:
                logger.error(f"❌ Exceção ao fechar posição {side} {symbol}: {e}")
                return False

        if not close_order:
            logger.error(
                f"❌ Falha ao fechar posição {side} {symbol}. "
                "Nenhuma estatística/P&L será contabilizada."
            )
            return False

        # Saída = preço médio REAL do fill, não o ticker pré-ordem (ETH #17: 2373.90 vs 2407.64)
        current_price = _fill_price(close_order, current_price, f"Fechamento {side} {symbol}")
        # só o fechamento com ordem no alvo traz estes dois: tamanho total (a leitura pode ser de depois de um preenchimento parcial) e taxa paga
        extra = close_order if isinstance(close_order, dict) else {}
        quantity = extra.get("closedQty") or quantity

        # ============================================
        # CALCULA P&L REAL BASEADO NOS PREÇOS
        # ============================================
        notional_value = entry_price * quantity

        if side == 'LONG':
            price_change_pct = (current_price - entry_price) / entry_price
        else:
            price_change_pct = (entry_price - current_price) / entry_price

        # P&L bruto = variação × valor nocional (quantidade já alavancada)
        pnl_gross = price_change_pct * notional_value

        taker_fee_rate = bot.get_taker_fee_rate()
        fee_open = entry_price * quantity * taker_fee_rate
        fee_close = extra["closeFee"] if extra.get("closeFee") is not None else current_price * quantity * taker_fee_rate
        total_fees = fee_open + fee_close
        pnl_net = pnl_gross - total_fees

        logger.info("📊 Cálculo P&L:")
        logger.info(f"   Entrada: ${entry_price:.4f} | Saída: ${current_price:.4f}")
        logger.info(f"   Quantidade: {quantity:.6f} | Nocional: ${notional_value:.2f}")
        logger.info(f"   Variação: {price_change_pct*100:.2f}% | P&L Bruto: ${pnl_gross:.4f}")

        # Risk manager continua direto — é lógica de risco, não bookkeeping.
        bot.risk_manager.update_pnl(pnl_net)

        # Bookkeeping de stats encapsulado em TradeLedger (counters, dicts
        # por símbolo/estratégia, métrica Prometheus). Retorna resumo pra log.
        ledger_summary = bot.ledger.record_trade_closed(
            symbol=symbol,
            strategy_name=strategy_name,
            pnl_net=pnl_net,
            total_fees=total_fees,
            close_reason=reason,
            side=side,
            entry_price=entry_price,
            exit_price=current_price,
            pnl_gross=pnl_gross,
        )
        # Sai do rastreamento AQUI (antes de soltar closing_keys), sem janela
        # para o monitor reclamar a chave; o positions.close do caller é idempotente.
        bot.positions.remove(position_key)

        logger.info(
            f"💰 P&L Bruto: ${pnl_gross:.4f} | Taxas: ${total_fees:.4f} | "
            f"P&L Líquido: ${pnl_net:.4f}"
        )
        logger.info(
            f"📊 Trade #{ledger_summary['closed_trades_count']} | "
            f"Win Rate: {ledger_summary['win_rate']:.1f}% | "
            f"P&L Diário: ${ledger_summary['daily_pnl']:.2f}"
        )

        telegram_sent = bot.telegram.send_position_closed(
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            exit_price=current_price,
            quantity=quantity,
            pnl_gross=pnl_gross,
            fees=total_fees,
            pnl_net=pnl_net,
            reason=reason,
            strategy_name=strategy_name,
        )

        if telegram_sent:
            logger.info(
                f"✅ Notificação Telegram enviada para trade #{bot.closed_trades_count}"
            )
        elif getattr(bot.telegram, "enabled", True):  # desligado retorna False sem tentar
            logger.error(
                f"❌ FALHA ao enviar notificação Telegram para trade #{bot.closed_trades_count}"
            )

        if getattr(bot, "dashboard_server", None):
            bot.dashboard_server.emit_position_closed({
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "exit_price": current_price,
                "quantity": quantity,
                "pnl_gross": pnl_gross,
                "pnl_net": pnl_net,
                "fees": total_fees,
                "reason": reason,
                "strategy_name": strategy_name,
            })

        return True

    # ------------------------------------------------------------------
    # Fechamento em massa — meta diária
    # ------------------------------------------------------------------

    def close_all_for_daily_target(self, reason: str) -> str:
        """
        Fecha TODAS as posições abertas quando a meta diária é atingida.
        Não atualiza stats aqui — é fechamento "bruto" pra realizar P&L.
        Devolve o que não fechou, em texto ("" = tudo fechado).
        """
        bot = self._bot
        try:
            # force_refresh: fechamento em massa não pode agir em snapshot stale
            positions = bot.exchange.get_open_positions(force_refresh=True)
        except Exception as exc:
            logger.error(
                f"❌ API indisponível ao tentar fechar posições para meta diária: {exc}. "
                f"Tarefa abortada — será retentada no próximo tick."
            )
            return f"nenhuma posição foi fechada: a corretora não respondeu ({exc})"

        unread = bot.unread_positions(positions)
        if not positions and not unread:
            logger.info("📭 Nenhuma posição aberta para fechar")
            return ""

        logger.info(f"🔒 Fechando {len(positions) + len(unread)} posições - Motivo: {reason}")
        left = []

        for pos in positions:
            symbol = pos['symbol']
            side = pos['side']

            try:
                logger.info(f"   Fechando {side} {symbol}...")
                if bot.exchange.close_position(symbol, side):
                    bot.positions.close(f"{symbol}_{side}")
                else:   # recusada ou não encontrada: segue rastreada
                    left.append(f"{symbol} {side}")
            except Exception as e:
                left.append(f"{symbol} {side}")
                logger.error(f"   ❌ Erro ao fechar {side} {symbol}: {e}")
        left += [f"{p['symbol']} {p['side']}" for p in unread if not bot._close_unread(p, reason)]
        waiting = [f"{p['symbol']} {p['side']}" for p in unread
                   if bot.awaiting_close(p) and f"{p['symbol']} {p['side']}" not in left]

        if left or waiting:
            text = "; ".join(([f"não fecharam: {', '.join(left)}"] if left else [])
                             + ([f"aguardando a corretora confirmar o fechamento: {', '.join(waiting)}"] if waiting else []))
            logger.error(f"❌ Fechar tudo ({reason}): {text}")
            return f"{text}. Confira no app da corretora"
        logger.info(f"✅ Posições fechadas - {reason}")
        return ""

    # ------------------------------------------------------------------
    # Stop Loss Global
    # ------------------------------------------------------------------

    def check_global_stop_loss(self) -> bool:
        """
        Verifica se o Stop Loss Global foi atingido.
        Usa dados REAIS da Binance para calcular o P&L total.
        """
        bot = self._bot
        account_info = bot.exchange.get_account_info()
        total_unrealized = account_info['unrealized_pnl']

        # P&L total = realizado ACUMULADO (SQLite, fonte de verdade) + não-realizado.
        # Antes usava o income diário BRUTO da Binance (get_daily_pnl_from_binance),
        # não-ajustado por baseline e na escala do wallet real — dividido pelo
        # capital simulado dava FALSO GATILHO (disparou com a conta no AZUL em
        # 15/06: P&L do dia +$1,25, mas o circuit breaker de -15% acionou e matou
        # o bot). Agora mede drawdown de equity vs capital inicial, consistente
        # com os cards do dashboard. Fallback no contador em memória.
        store = getattr(bot, "trade_store", None)
        try:
            cumulative_realized = (
                float(store.cumulative_realized_pnl()) if store is not None
                else float(getattr(bot, "total_pnl", 0.0) or 0.0)
            )
        except Exception:
            cumulative_realized = float(getattr(bot, "total_pnl", 0.0) or 0.0)
        total_pnl = cumulative_realized + total_unrealized

        try:
            initial_capital = float(bot.initial_capital or 0.0)
        except (TypeError, ValueError):
            initial_capital = 0.0

        if initial_capital <= 0:
            logger.warning(
                "⚠️ Stop Loss Global desativado neste ciclo: "
                f"initial_capital inválido ({bot.initial_capital})."
            )
            return False

        loss_percent = abs(total_pnl / initial_capital * 100) if total_pnl < 0 else 0

        if loss_percent >= config.GLOBAL_STOP_LOSS_PERCENT:
            logger.warning(f"🚨 STOP LOSS GLOBAL ATINGIDO! Perda: {loss_percent:.1f}%")
            return True

        return False

    def execute_global_stop_loss(self) -> None:
        """
        Executa o Stop Loss Global: fecha todas as posições, notifica e para o bot.
        """
        bot = self._bot
        logger.warning("=" * 60)
        logger.warning("🚨🚨🚨 EXECUTANDO STOP LOSS GLOBAL 🚨🚨🚨")
        logger.warning("=" * 60)

        try:
            # force_refresh: SL global é evento de emergência; snapshot precisa ser fresco
            positions = bot.exchange.get_open_positions(force_refresh=True)
            account_info = bot.exchange.get_account_info()
        except Exception as exc:
            # API falhou na emergência — NÃO paramos o bot por conta de falha
            # transitória. Loga, retorna; próximo tick tenta de novo.
            logger.error(
                f"❌ API indisponível durante Global Stop Loss: {exc}. "
                "Mantendo posições abertas — será retentado no próximo ciclo."
            )
            return

        current_balance = account_info['wallet_balance']
        total_unrealized = account_info['unrealized_pnl']

        daily_pnl = bot.exchange.get_daily_pnl_from_binance()
        total_pnl = daily_pnl['total'] + total_unrealized

        try:
            initial_capital = float(bot.initial_capital or 0.0)
        except (TypeError, ValueError):
            initial_capital = 0.0

        if initial_capital <= 0:
            logger.warning(
                "⚠️ initial_capital inválido durante Stop Loss Global. "
                "Usando saldo atual como base de referência para cálculo de perda."
            )
            initial_capital = max(1.0, float(current_balance))

        loss_percent = abs(total_pnl / initial_capital * 100) if total_pnl < 0 else 0

        for pos in positions:
            logger.warning(f"Fechando {pos['side']} {pos['symbol']}...")
            closed = self.close_position_with_notification(pos, "Stop Loss Global")
            if not closed:
                logger.error(
                    f"❌ Não foi possível confirmar fechamento de {pos['side']} {pos['symbol']} "
                    "durante Stop Loss Global."
                )

        bot.telegram.send_global_stop_loss_alert(
            initial_capital=initial_capital,
            current_balance=current_balance,
            total_pnl=total_pnl,
            loss_percent=loss_percent,
        )

        logger.info("💾 Salvando estado...")
        bot.save_state()

        logger.warning("🛑 Bot encerrado pelo Stop Loss Global")
        bot.running = False
