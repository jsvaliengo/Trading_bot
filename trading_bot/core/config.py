"""
CONFIGURAÇÃO DO BOT DE TRADING
==============================
Ajuste os parâmetros abaixo de acordo com seu perfil de risco.
IMPORTANTE: Nunca compartilhe suas API keys!
"""

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List

try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - fallback se dotenv não estiver instalado
    load_dotenv = None


logger = logging.getLogger(__name__)


def _load_environment():
    """
    Carrega variáveis de ambiente a partir de arquivo .env quando disponível.
    Prioridade:
    1) arquivo informado em TRADING_BOT_ENV_FILE
    2) .env na raiz do projeto
    3) .env.local na raiz do projeto
    """
    if load_dotenv is None:
        return

    project_root = Path(__file__).resolve().parents[2]
    explicit_env = os.getenv("TRADING_BOT_ENV_FILE", "").strip()

    if explicit_env:
        env_path = Path(explicit_env).expanduser()
        if not env_path.is_absolute():
            env_path = project_root / env_path
        load_dotenv(dotenv_path=env_path, override=False)
        return

    for candidate in (project_root / ".env", project_root / ".env.local"):
        if candidate.exists():
            load_dotenv(dotenv_path=candidate, override=False)


_load_environment()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_optional_int(name: str) -> int | None:
    raw = os.getenv(name)
    if raw is None:
        return None

    value = raw.strip()
    if not value or value == "0":
        return None

    try:
        return int(value)
    except ValueError:
        return None


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _env_str(name: str, default: str) -> str:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip()


@dataclass
class TradingConfig:
    """
    Classe de configuração principal do bot.
    Todos os parâmetros importantes ficam centralizados aqui.
    """
    
    # ============================================
    # CREDENCIAIS DA BINANCE (usar variáveis de ambiente é mais seguro)
    # ============================================
    # Par de credenciais por rede — a rede ativa é controlada por ENVIRONMENT.
    MAINNET_API_KEY: str = os.getenv("BINANCE_MAINNET_API_KEY", "")
    MAINNET_API_SECRET: str = os.getenv("BINANCE_MAINNET_API_SECRET", "")
    TESTNET_API_KEY: str = os.getenv("BINANCE_TESTNET_API_KEY", "")
    TESTNET_API_SECRET: str = os.getenv("BINANCE_TESTNET_API_SECRET", "")

    # Exchange de execução: "binance" (default), "okx" ou "bitget" (docs/EXCHANGE_PORT.md).
    # *_DEMO=true (default) usa o demo trading da exchange (OKX: header x-simulated-trading;
    # Bitget: header paptrading) e exige chaves criadas em Demo trading;
    # produção = *_DEMO=false.
    EXCHANGE: str = _env_str("TRADING_BOT_EXCHANGE", "binance").lower()
    OKX_API_KEY: str = os.getenv("OKX_API_KEY", "").strip()
    OKX_API_SECRET: str = os.getenv("OKX_API_SECRET", "").strip()
    OKX_PASSPHRASE: str = os.getenv("OKX_PASSPHRASE", "").strip()
    OKX_DEMO: bool = _env_bool("OKX_DEMO", True)
    BITGET_API_KEY: str = os.getenv("BITGET_API_KEY", "").strip()
    BITGET_API_SECRET: str = os.getenv("BITGET_API_SECRET", "").strip()
    BITGET_PASSPHRASE: str = os.getenv("BITGET_PASSPHRASE", "").strip()
    BITGET_DEMO: bool = _env_bool("BITGET_DEMO", True)

    # Rede ativa: "testnet" ou "mainnet". Resolvida em __post_init__ com prioridade:
    # 1) env var TRADING_BOT_ENVIRONMENT
    # 2) runtime/active_environment.txt (persistência do comando /env no Telegram)
    # 3) default "testnet"
    ENVIRONMENT: str = ""

    # ============================================
    # AMBIENTE / RUNTIME / LOGGING
    # ============================================
    # Ambiente lógico de execução (dev, staging, prod)
    APP_ENV: str = os.getenv("TRADING_BOT_ENV", os.getenv("APP_ENV", "prod"))

    # Diretório para arquivos de runtime (state/lock/log)
    # Relativo ao root do projeto por padrão.
    RUNTIME_DIR: str = os.getenv("TRADING_BOT_RUNTIME_DIR", "runtime")

    # Nível de log (vazio = padrão do ambiente)
    LOG_LEVEL: str = os.getenv("TRADING_BOT_LOG_LEVEL", "")
    LOG_TO_STDOUT: bool = _env_bool("TRADING_BOT_LOG_TO_STDOUT", True)

    # Rotação do arquivo de log (RotatingFileHandler). Evita crescimento
    # ilimitado — crítico na VM OCI Micro (disco pequeno). Default: 5 arquivos
    # de 20 MB (~100 MB no total). 0 desliga a rotação (volta a FileHandler).
    LOG_MAX_BYTES: int = _env_int("TRADING_BOT_LOG_MAX_BYTES", 20 * 1024 * 1024)
    LOG_BACKUP_COUNT: int = _env_int("TRADING_BOT_LOG_BACKUP_COUNT", 5)

    # Nomes de arquivos em runtime (vazio = padrão por ambiente)
    STATE_FILE_NAME: str = os.getenv("TRADING_BOT_STATE_FILE_NAME", "")
    LOCK_FILE_NAME: str = os.getenv("TRADING_BOT_LOCK_FILE_NAME", "")
    LOG_FILE_NAME: str = os.getenv("TRADING_BOT_LOG_FILE_NAME", "")
    TRADE_DB_NAME: str = os.getenv("TRADING_BOT_TRADE_DB_NAME", "")

    # Caminhos resolvidos no __post_init__
    PROJECT_ROOT: str = ""
    STATE_FILE_PATH: str = ""
    LOCK_FILE_PATH: str = ""
    LOG_FILE_PATH: str = ""
    TRADE_DB_PATH: str = ""
    ACTIVE_ENV_FILE_PATH: str = ""
    
    # ============================================
    # NOTIFICAÇÕES TELEGRAM
    # ============================================
    # Para configurar:
    # 1. Abra o Telegram e procure @BotFather
    # 2. Envie /newbot e siga as instruções
    # 3. Copie o TOKEN que ele te dar
    # 4. Envie uma mensagem para o seu bot
    # 5. Acesse: https://api.telegram.org/bot<TOKEN>/getUpdates
    # 6. Procure pelo "chat":{"id": XXXXXXXX} - esse é seu CHAT_ID
    
    TELEGRAM_ENABLED: bool = _env_bool("TRADING_BOT_TELEGRAM_ENABLED", True)  # false = sem notificações nem comandos
    TELEGRAM_TOKEN: str = os.getenv("TELEGRAM_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")
    
    # ID do usuário autorizado a enviar comandos (None = qualquer um)
    # Para descobrir seu ID, envie /start para @userinfobot no Telegram
    TELEGRAM_USER_ID: int | None = _env_optional_int("TELEGRAM_USER_ID")
    
    # ============================================
    # GESTÃO DE CAPITAL
    # ============================================
    # SISTEMA INTELIGENTE: Usa o MAIOR entre X% do capital OU mínimo da moeda
    # 
    # Como funciona:
    # 1. Calcula X% do seu capital disponível
    # 2. Compara com o mínimo exigido pela Binance (+ 25% margem de segurança)
    # 3. Usa o MAIOR dos dois valores
    # 
    # Exemplo com $77 disponível, 5%, e ETH (mínimo $20):
    # - 5% de $77 = $3.85
    # - Mínimo ETH + 25% = $20 × 1.25 = $25
    # - Usa $25 (o maior) → Trade será de $25
    #
    # Exemplo com $500 disponível, 5%, e ETH (mínimo $20):
    # - 5% de $500 = $25
    # - Mínimo ETH + 25% = $25
    # - Usa $25 → Trade será de $25
    #
    # Exemplo com $1000 disponível, 5%, e ETH (mínimo $20):
    # - 5% de $1000 = $50
    # - Mínimo ETH + 25% = $25
    # - Usa $50 (o maior) → Trade escala com seu capital!
    #
    # Vantagens:
    # - Sempre respeita o mínimo da Binance
    # - Escala automaticamente quando você tem mais capital
    # - Funciona com qualquer número de pares
    # - Se não tiver capital suficiente, pula o trade (proteção)
    
    TOTAL_CAPITAL: float = 100.0  # Referência apenas (não usado no cálculo)
    
    # Percentual DESEJADO do capital por trade (sistema usa este OU o mínimo da moeda)
    # 5% = 0.05 | 10% = 0.10 | 15% = 0.15
    # Com pouco capital, o mínimo da moeda prevalece
    # Com muito capital, este percentual prevalece
    MAX_POSITION_PERCENT: float = 0.08  # 8% por trade (aumentado para maior ticket médio)
    
    # Alavancagem (1x a 20x) - MAIOR ALAVANCAGEM = MAIOR RISCO
    # Default 20 conforme a Estratégia Padrão do PDF. ATENÇÃO: a 20x a liquidação
    # fica a ~5% adverso — se um STOP_MARKET escorregar além disso (caso STG 12/06
    # preencheu a -7.32%), a posição LIQUIDA antes do stop. Dialar via env.
    LEVERAGE: int = _env_int("TRADING_BOT_LEVERAGE", 20)

    # ============================================
    # SIMULATED BALANCE (APENAS TESTNET)
    # ============================================
    # Override do saldo reportado por get_account_balance/get_available_balance.
    # Quando > 0 em testnet, o bot se comporta como se só tivesse este valor
    # na carteira — útil pra simular começar com capital pequeno sem precisar
    # fazer transfer na testnet. Margem de posições abertas é subtraída.
    # Em mainnet é ignorado por segurança.
    SIMULATED_BALANCE_USD: float = _env_float("TRADING_BOT_SIMULATED_BALANCE_USD", 0.0)
    
    # ============================================
    # MOEDAS PARA OPERAR (Hedge em múltiplas moedas)
    # ============================================
    # Pares FIXOS (sempre ativos) + DINÂMICOS (selecionados por IA)
    TRADING_PAIRS: List[str] = None  # Será preenchido dinamicamente
    
    # Pares que SEMPRE serão operados (não são removidos pela seleção)
    FIXED_PAIRS: List[str] = None  # Será definido no __post_init__

    # Override de PARES FIXOS do perfil primário. Quando preenchido (env
    # TRADING_BOT_FIXED_PRIMARY_PAIRS="SOLUSDT,DOGEUSDT,..."), o perfil primário
    # trend_signal usa EXATAMENTE esses pares e NÃO entra em seleção dinâmica,
    # mesmo com USE_BINANCE_STRATEGY=True (que por padrão força rotação por score).
    # Mantém o framework de sizing por tier; só fecha o universo. Vazio = dinâmico.
    FIXED_PRIMARY_PAIRS: List[str] = None  # Será definido no __post_init__

    # WHITELIST do universo de seleção dinâmica. Quando preenchido (env
    # TRADING_BOT_BINANCE_UNIVERSE_WHITELIST="ADAUSDT,SOLUSDT,..."), o scoring de
    # pares só considera moedas desta lista (∩ pares tradáveis da exchange), em
    # vez da exchange inteira. A rotação CONTINUA (pega as melhores num_coins por
    # score), mas dentro de um universo curado (ex.: moedas do PDF). Vazio = todo
    # o mercado. Diferente de FIXED_PRIMARY_PAIRS (que congela o conjunto exato).
    BINANCE_UNIVERSE_WHITELIST: List[str] = None  # Será definido no __post_init__

    # Pares desabilitados manualmente (não entram na seleção de moedas)
    DISABLED_PAIRS: List[str] = None  # Será definido no __post_init__
    # Blacklist da plataforma (todas as contas/workers): o par nunca é escolhido por score, auto-pairs, vaga
    # livre nem planilha; perna aberta termina no TP, sem adição nem ciclo novo. /undrain recusa.
    # Default vazio (BCH saiu em 15/12/26; entrou em 07/12/26). Env TRADING_BOT_PAIR_BLACKLIST, lista separada por vírgula.
    PAIR_BLACKLIST: List[str] = None  # Será definido no __post_init__
    
    # Número total de pares a operar (fixos + dinâmicos)
    MAX_TRADING_PAIRS: int = 20
    
    # ============================================
    # SELEÇÃO INTELIGENTE DE PARES (IA)
    # ============================================
    # O bot analisa todos os pares disponíveis e seleciona os melhores
    # baseado em: Volatilidade, Volume, Tendência, Funding Rate, Spread
    # NOTA: Se USE_BINANCE_STRATEGY = True, esta opção é ignorada
    
    # Ativar seleção automática de pares
    AUTO_SELECT_PAIRS: bool = False  # Desativado pois USE_BINANCE_STRATEGY = True
    
    # Intervalo de atualização da lista de pares (em minutos).
    # Default 360 (6h). Baixar exige limitar o scoring via
    # PAIR_SCORING_MAX_CANDIDATES senão fica caro na Micro OCI.
    PAIR_UPDATE_INTERVAL_MINUTES: int = _env_int("TRADING_BOT_PAIR_UPDATE_INTERVAL_MINUTES", 360)

    # Limite do universo que entra no cálculo de score completo após o
    # pré-filtro de volume. 0 = sem limite (scorear tudo que passou). Ordenado
    # por volume 24h desc; os top-N vão pro scoring. Útil quando se encurta
    # PAIR_UPDATE_INTERVAL_MINUTES — reduz custo de CPU/API por ciclo.
    PAIR_SCORING_MAX_CANDIDATES: int = _env_int("TRADING_BOT_PAIR_SCORING_MAX_CANDIDATES", 0)
    
    # Critérios de seleção (em ordem de prioridade - maior peso = mais importante)
    PAIR_SELECTION_WEIGHTS: dict = None  # Será definido no __post_init__
    
    # Filtros mínimos para um par ser considerado
    MIN_VOLUME_24H_USD: float = _env_float("TRADING_BOT_MIN_VOLUME_24H_USD", 150_000_000)  # Volume mínimo (seleção)

    # Piso de liquidez verificado NO MOMENTO DA ABERTURA (última linha de
    # defesa). O filtro acima roda na SELEÇÃO de pares; um par escolhido quando
    # líquido pode secar antes do trade (drift de volume). Operar par ilíquido =
    # slippage brutal no stop (caso LABUSDT em 04/06: stop preencheu ~12% contra
    # a posição). 0 desativa o gate.
    MIN_TRADE_VOLUME_24H_USD: float = _env_float(
        "TRADING_BOT_MIN_TRADE_VOLUME_24H_USD", 150_000_000
    )
    MAX_SPREAD_PERCENT: float = 0.07          # Spread máximo 0.07%

    # Em TESTNET, volume/spread reportados pela própria exchange são sintéticos
    # e deixam pares ilíquidos passarem pelos filtros de liquidez (volume fake
    # > piso) → slippage brutal no stop (caso LABUSDT/XRP/BCH). Quando ligado,
    # os gates de liquidez (seleção e abertura) usam volume/spread REAIS da
    # mainnet pública como referência. Ignorado em mainnet (lá os dados já são
    # reais). REFERENCE_LIQUIDITY_TTL_S controla o cache do fetch bulk.
    USE_REAL_LIQUIDITY_ON_TESTNET: bool = _env_bool(
        "TRADING_BOT_USE_REAL_LIQUIDITY_ON_TESTNET", True
    )
    REFERENCE_LIQUIDITY_TTL_S: float = _env_float(
        "TRADING_BOT_REFERENCE_LIQUIDITY_TTL_S", 300.0
    )
    # Fonte dos dados de SINAL (klines WS/REST, ticker 24h, book, funding) em
    # testnet: "exchange" = a própria testnet; "mainnet" = mainnet pública (sem
    # chaves). Ordens, conta, posições e preço de execução seguem na testnet.
    # Klines de testnet divergem da mainnet (replay 37/40 vs 9/40, 16/10/26).
    # No-op em mainnet. Ver SIGNALS_FROM_MAINNET.
    SIGNAL_DATA_SOURCE: str = _env_str("TRADING_BOT_SIGNAL_DATA_SOURCE", "exchange").lower()

    # Estratégia de entrada: "pullback" (padrão, 3m/5m + IA + trailing) ou
    # "donchian_4h" (forward test pré-registrado em docs/FORWARD_TEST_DONCHIAN_4H.md).
    STRATEGY: str = _env_str("TRADING_BOT_STRATEGY", "pullback").lower()
    # Donchian 4h: configuração FIXA do pré-registro. NÃO alterar durante o forward
    # test (mudar invalida o teste). Só o limite de drawdown e o tamanho do universo
    # leem env (universo: 0 = sem teto, todos os pares elegíveis; alteração registrada
    # em docs/FORWARD_TEST_DONCHIAN_4H.md).
    DONCHIAN_ENTRY_BARS: int = 40
    DONCHIAN_EXIT_BARS: int = 20
    DONCHIAN_ATR_BARS: int = 20
    DONCHIAN_STOP_ATR_MULT: float = 2.0
    DONCHIAN_RISK_PERCENT: float = 0.25
    DONCHIAN_MAX_POSITIONS: int = 10
    DONCHIAN_MAX_GROSS_MULT: float = 3.0
    DONCHIAN_MAX_POSITION_MULT: float = 1.0
    DONCHIAN_UNIVERSE_TOP_N: int = _env_int("TRADING_BOT_DONCHIAN_UNIVERSE_TOP_N", 30)
    # Núcleo fixo do universo Donchian: entram primeiro (se negociáveis no testnet),
    # ignorando ranking e DISABLED_PAIRS; o resto completa TOP_N por volume.
    DONCHIAN_UNIVERSE_CORE: List[str] = None  # Será definido no __post_init__
    DONCHIAN_UNIVERSE_MIN_DAYS: int = 60
    DONCHIAN_UNIVERSE_VOLUME_DAYS: int = 30
    DONCHIAN_MAX_DRAWDOWN_PERCENT: float = _env_float("TRADING_BOT_DONCHIAN_MAX_DRAWDOWN_PERCENT", 20.0)
    # Trailing por múltiplo de risco (R = P&L não realizado / risco inicial em $), a cada
    # tick do monitor: a partir de ARM R arma um piso = maior múltiplo de STEP R abaixo do
    # pico de R; o piso nunca desce; R abaixo do piso fecha a mercado. O stop 2×ATR na
    # exchange segue valendo. Desvio do pré-registro: docs/FORWARD_TEST_DONCHIAN_4H.md.
    # Desligado em 2026-11-07: cortava vencedores em ~0,55R contra stops de ~1R.
    DONCHIAN_TRAIL_R_ENABLED: bool = _env_bool("TRADING_BOT_DONCHIAN_TRAIL_R_ENABLED", False)
    DONCHIAN_TRAIL_R_ARM: float = _env_float("TRADING_BOT_DONCHIAN_TRAIL_R_ARM", 0.60)
    DONCHIAN_TRAIL_R_STEP: float = _env_float("TRADING_BOT_DONCHIAN_TRAIL_R_STEP", 0.05)
    # Reinício do forward test (ISO 8601 UTC, ex. "2026-10-31T12:00:00+00:00"): trades
    # fechados antes ficam como histórico e não contam no critério. Vazio = sem reinício.
    FORWARD_TEST_RESTART_AT: str = _env_str("TRADING_BOT_FORWARD_TEST_RESTART_AT", "")
    # Piso do P&L do dia (ISO 8601 UTC): income da exchange anterior a este instante é
    # ignorado — reset de banca no meio do dia deixava o "Realizado hoje" com a fase antiga.
    PNL_SINCE_UTC: str = _env_str("TRADING_BOT_PNL_SINCE_UTC", "")
    # Martingale/DCA com hedge estilo CoinTech2u (TRADING_BOT_STRATEGY=martingale_hedge).
    # Pesquisa: FAIL em 0/360 células (scripts/backtest_v2/MARTINGALE_RELATORIO.md). Só
    # testnet; ver docs/MARTINGALE_HEDGE.md. O stop de portfólio é obrigatório: a env
    # é limitada a [5%, 25%] no __post_init__.
    # Só os scripts de smoke e o card de taxas leem: o par do robô é a moeda inicial escolhida no painel (por conta)
    MARTINGALE_PAIRS: List[str] = None  # env TRADING_BOT_MARTINGALE_PAIRS, default ADAUSDT
    MARTINGALE_MAX_PAIRS: int = 3
    MARTINGALE_STEP_PERCENT: float = _env_float("TRADING_BOT_MARTINGALE_STEP_PERCENT", 1.5)
    MARTINGALE_MULTIPLIER: float = _env_float("TRADING_BOT_MARTINGALE_MULTIPLIER", 2.0)
    MARTINGALE_TP_PERCENT: float = _env_float("TRADING_BOT_MARTINGALE_TP_PERCENT", 1.0)
    MARTINGALE_MAX_LEVELS: int = _env_int("TRADING_BOT_MARTINGALE_MAX_LEVELS", 7)
    MARTINGALE_PORTFOLIO_STOP_PERCENT: float = _env_float("TRADING_BOT_MARTINGALE_PORTFOLIO_STOP_PERCENT", 20.0)
    MARTINGALE_LEVERAGE: int = _env_int("TRADING_BOT_MARTINGALE_LEVERAGE", 10)
    # Ordem pronta no alvo (docs/ORDEM_NO_ALVO.md; chave por conta no painel): a que distância do alvo, em %, ela entra na
    # corretora. Sai ao dobro disso, sempre antes de um degrau. Limitada a [0,05; 0,8] no __post_init__.
    MARTINGALE_TARGET_ORDER_NEAR_PERCENT: float = _env_float("TRADING_BOT_MARTINGALE_TARGET_ORDER_NEAR_PERCENT", 0.6)
    # O alvo bateu e ela ainda não preencheu: segundos de espera antes do fechamento a mercado. 8 = até a 3ª olhada seguinte
    # (ciclo de ~3 s). 0 = a mercado na hora. Limitada a [0; 30].
    MARTINGALE_TARGET_ORDER_WAIT_SECONDS: float = _env_float("TRADING_BOT_MARTINGALE_TARGET_ORDER_WAIT_SECONDS", 8.0)
    # Freio independente contra cascata de adições (08/11/26: nível 3→9 em 18 s na mesma perna).
    MARTINGALE_MIN_ADD_INTERVAL_SECONDS: int = _env_int("TRADING_BOT_MARTINGALE_MIN_ADD_INTERVAL_SECONDS", 60)
    # Perfil planilha CoinTech2u (docs/MARTINGALE_HEDGE.md, "Perfil planilha"). FIRST_ORDER_USDT > 0
    # troca a fórmula por capital por sizing fixo: 1ª ordem = margem × LEVERAGE (ou o próprio valor
    # como notional se FIRST_ORDER_IS_NOTIONAL). DOUBLE_FIRST dobra só a 1ª ordem (2B, 2B, 4B, …).
    # STOP_LOSS_USDT > 0 prevalece sobre o %: perda em $ desde o pico de equity, SEM clamp
    # (start() avisa quando passa de 25% da banca).
    MARTINGALE_FIRST_ORDER_USDT: float = _env_float("TRADING_BOT_MARTINGALE_FIRST_ORDER_USDT", 0.0)
    MARTINGALE_FIRST_ORDER_IS_NOTIONAL: bool = _env_bool("TRADING_BOT_MARTINGALE_FIRST_ORDER_IS_NOTIONAL", False)
    MARTINGALE_DOUBLE_FIRST: bool = _env_bool("TRADING_BOT_MARTINGALE_DOUBLE_FIRST", False)
    MARTINGALE_STOP_LOSS_USDT: float = _env_float("TRADING_BOT_MARTINGALE_STOP_LOSS_USDT", 0.0)
    # FOLLOW_SHEET: com sizing fixo, 1ª ordem/stop/double first vêm da linha da COINTECH2U_SHEET pela equity
    # (reavaliada a cada tick, como as vagas); abaixo de $90 valem os envs acima. Base nova só em ciclo novo.
    MARTINGALE_FOLLOW_SHEET: bool = _env_bool("TRADING_BOT_MARTINGALE_FOLLOW_SHEET", False)
    # Score por regras das moedas da planilha CoinTech2u (dashboard, só leitura; não troca par).
    # Verde abaixo do *_GREEN, vermelho acima do *_RED, amarelo no meio; ver docs/MARTINGALE_HEDGE.md.
    # MOVE_GREEN=0 usa o alcance da escada (STEP_PERCENT × MAX_LEVELS).
    MARTINGALE_SCORE_VOL_GREEN: float = _env_float("TRADING_BOT_MARTINGALE_SCORE_VOL_GREEN", 5.0)
    MARTINGALE_SCORE_VOL_RED: float = _env_float("TRADING_BOT_MARTINGALE_SCORE_VOL_RED", 8.0)
    MARTINGALE_SCORE_ADX_GREEN: float = _env_float("TRADING_BOT_MARTINGALE_SCORE_ADX_GREEN", 25.0)
    MARTINGALE_SCORE_ADX_RED: float = _env_float("TRADING_BOT_MARTINGALE_SCORE_ADX_RED", 35.0)
    MARTINGALE_SCORE_MOVE_GREEN: float = _env_float("TRADING_BOT_MARTINGALE_SCORE_MOVE_GREEN", 0.0)
    MARTINGALE_SCORE_MOVE_RED: float = _env_float("TRADING_BOT_MARTINGALE_SCORE_MOVE_RED", 20.0)
    # 5M calibrado no volume dos candles da Bitget (8-30× menor que o quoteVolume da Binance, onde o 40M antigo foi medido).
    MARTINGALE_SCORE_MIN_VOLUME_USD: float = _env_float("TRADING_BOT_MARTINGALE_SCORE_MIN_VOLUME_USD", 5_000_000)
    MARTINGALE_SCORE_REFRESH_MINUTES: int = _env_int("TRADING_BOT_MARTINGALE_SCORE_REFRESH_MINUTES", 720)
    # Seleção automática de pares pelo ranking do score (docs/MARTINGALE_HEDGE.md, "Seleção automática").
    # Só troca par com AMBAS as pernas zeradas; AUTO_PAIRS=false prende a moeda inicial escolhida no painel.
    MARTINGALE_AUTO_PAIRS: bool = _env_bool("TRADING_BOT_MARTINGALE_AUTO_PAIRS", True)
    MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES: int = _env_int("TRADING_BOT_MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES", 360)
    # Drenagem: par listado não abre base; perna aberta continua a escada (até MAX_LEVELS) e sai no TP (ou zero-a-zero)
    # sem reabrir. Segura a vaga da planilha até zerar: o substituto só entra depois. Permanente (a do painel ou
    # /drain sai sozinha depois que a moeda fecha e passa PAIR_SWAP_COOLDOWN_MINUTES).
    MARTINGALE_DRAIN_PAIRS: List[str] = None  # env TRADING_BOT_MARTINGALE_DRAIN_PAIRS, default vazio
    # Saída no zero-a-zero: par vermelho (cooldown vencido, candidato verde/amarelo disponível) com a soma do
    # P&L não realizado das pernas abertas ≥ RED_EXIT_MIN_PNL_USDT fecha as duas a mercado e cede a vaga no
    # mesmo tick. O unRealizedProfit da Binance é BRUTO (mark − média × qty): não desconta as taxas de abertura
    # nem a de fechamento; o 0.0 é zero-a-zero bruto, suba o piso pra cobrir fees.
    MARTINGALE_RED_EXIT_AT_BREAKEVEN: bool = _env_bool("TRADING_BOT_MARTINGALE_RED_EXIT_AT_BREAKEVEN", True)
    MARTINGALE_RED_EXIT_MIN_PNL_USDT: float = _env_float("TRADING_BOT_MARTINGALE_RED_EXIT_MIN_PNL_USDT", 0.0)
    # Freio de mercado (docs/MARTINGALE_HEDGE.md, "Freio de mercado"): BTC caindo ≥ DROP_15M em 15 min ou ≥ DROP_1H em
    # 1 h → sem ciclo novo/par novo por HOLD_MINUTES; escadas abertas seguem. Incidente 04/12: alts −10% em 5 min.
    MARKET_BREAKER_ENABLED: bool = _env_bool("TRADING_BOT_MARKET_BREAKER_ENABLED", True)
    MARKET_BREAKER_DROP_15M_PCT: float = _env_float("TRADING_BOT_MARKET_BREAKER_DROP_15M_PCT", 4.0)
    MARKET_BREAKER_DROP_1H_PCT: float = _env_float("TRADING_BOT_MARKET_BREAKER_DROP_1H_PCT", 8.0)
    MARKET_BREAKER_HOLD_MINUTES: float = _env_float("TRADING_BOT_MARKET_BREAKER_HOLD_MINUTES", 120.0)
    MIN_VOLATILITY_PERCENT: float = 1.5       # Volatilidade mínima 1.5%
    MAX_MIN_NOTIONAL: float = 10.0            # Mínimo notional máximo $10 (exclui BTC $100, ETH $20)
    # RVOL = volume da última hora fechada ÷ média horária recente. Piso baixo
    # só para descartar par sem fluxo na hora; o score premia RVOL alto de forma suave.
    RVOL_MIN_THRESHOLD: float = _env_float("TRADING_BOT_RVOL_MIN_THRESHOLD", 0.8)

    # Open Interest (futures-aware): OI subindo = dinheiro novo entrando no par.
    # Entra como CONFIRMADOR aditivo no score (nunca penaliza), só nos finalistas
    # do ranking (1 chamada por par). A série de OI vem da MAINNET pública mesmo
    # em testnet — OI de testnet é ruído; o endpoint /futures/data é só mainnet.
    # OPEN_INTEREST_WEIGHT é peso AVULSO (não entra em PAIR_SELECTION_WEIGHTS, pra
    # não diluir o score base que divide por sum(weights)).
    OI_ENABLED: bool = _env_bool("TRADING_BOT_OI_ENABLED", True)
    OPEN_INTEREST_WEIGHT: float = _env_float("TRADING_BOT_OPEN_INTEREST_WEIGHT", 8.0)
    OI_PERIOD: str = os.getenv("TRADING_BOT_OI_PERIOD", "5m").strip() or "5m"
    OI_LOOKBACK_SAMPLES: int = _env_int("TRADING_BOT_OI_LOOKBACK_SAMPLES", 6)  # 6×5m = 30m
    OI_CONFIRM_MIN_SCORE: float = _env_float("TRADING_BOT_OI_CONFIRM_MIN_SCORE", 60.0)
    OI_MAX_FINALISTS: int = _env_int("TRADING_BOT_OI_MAX_FINALISTS", 20)

    # Gate de OI na ENTRADA (soft): bloqueia abrir quando o OI está caindo
    # forte (ΔOI ≤ OI_ENTRY_CONTRADICT_PCT). Queda forte de OI = movimento sem
    # dinheiro novo entrando (short-covering / liquidação), conviction fraca.
    # OI estável ou subindo passa. Dado de OI indisponível NÃO bloqueia.
    OI_ENTRY_GATE_ENABLED: bool = _env_bool("TRADING_BOT_OI_ENTRY_GATE_ENABLED", True)
    OI_ENTRY_CONTRADICT_PCT: float = _env_float("TRADING_BOT_OI_ENTRY_CONTRADICT_PCT", -5.0)

    # Usar sempre o valor MÍNIMO aceitável de cada par
    USE_MIN_NOTIONAL_ONLY: bool = True

    # Sizing baseado em risco (opt-in). Quando ativado, sobrescreve
    # USE_MIN_NOTIONAL_ONLY e MAX_POSITION_PERCENT: o notional da posição
    # é dimensionado pra que um stop-loss completo perca exatamente
    # RISK_PER_TRADE_PCT % da banca. Fórmula:
    #     notional = (capital * RISK_PER_TRADE_PCT/100) / (sl_pct/100)
    # Requer SL/TP já calculados no momento do sizing (passado via sl_pct).
    # Sem sl_pct disponível, faz fallback pro comportamento padrão.
    USE_RISK_BASED_SIZING: bool = _env_bool("TRADING_BOT_USE_RISK_BASED_SIZING", True)
    RISK_PER_TRADE_PCT: float = _env_float("TRADING_BOT_RISK_PER_TRADE_PCT", 1.0)
    # Buffer de slippage no sizing baseado em risco. O STOP_MARKET preenche a
    # mercado: numa vela violenta o fill escorrega ALÉM do gatilho e a perda
    # real supera RISK_PER_TRADE_PCT (caso STGUSDT 12/06: stop a -3.25%,
    # preencheu a -7.32% → ~1.8x o risco orçado). Inflar o sl_pct usado no
    # divisor encolhe o notional, de forma que mesmo um stop escorregado fique
    # perto do alvo de risco. 1.0 = sem buffer (comportamento antigo).
    SLIPPAGE_BUFFER_MULT: float = _env_float("TRADING_BOT_SLIPPAGE_BUFFER_MULT", 1.5)
    
    # ============================================
    # ESTRATÉGIA DE TRADING
    # ============================================
    # ESTRATÉGIA DIRECIONAL BASEADA EM SINAIS:
    # - BUY / STRONG_BUY → Abre LONG
    # - SELL / STRONG_SELL → Abre SHORT
    # - NEUTRAL → Não faz nada
    #
    # Pode ter LONG e SHORT ao mesmo tempo se o sinal mudar.
    # Posições abertas seguem trailing stop, TP, SL normalmente.
    
    # Usar estratégia direcional (True) ou hedge (False)
    USE_SIGNAL_STRATEGY: bool = True

    # Inicia o bot PAUSADO (monitora posições abertas, não abre novas): toda (re)inicialização
    # espera o play do dono no painel (17/12/26). Env false desliga (só operador).
    START_PAUSED: bool = _env_bool("TRADING_BOT_START_PAUSED", True)

    # Canal de controle por arquivo (RUNTIME_DIR/control.json: pausa, crédito new_cycles e
    # fechamentos escritos pelo dashboard pro worker da conta). worker.py liga; conta 1 fica False.
    CONTROL_FILE_ENABLED: bool = _env_bool("TRADING_BOT_CONTROL_FILE_ENABLED", False)

    # Supervisor em runtime (thread do dashboard): liga/desliga o screen bot-accN conforme
    # runtime/accounts/N/worker.enabled, até MAX_WORKERS por servidor (worker ≈ 90 MB RSS).
    WORKER_SUPERVISOR_ENABLED: bool = _env_bool("TRADING_BOT_WORKER_SUPERVISOR", True)
    # Thread do dashboard que guarda o extrato da corretora (90 dias na Bitget) e a PTAX do BCB no platform.db
    # a cada 6 h: base do relatório mensal em R$ para o IR (web/income_ledger.py).
    INCOME_LEDGER_ENABLED: bool = _env_bool("TRADING_BOT_INCOME_LEDGER", True)
    # Cobra crédito também em conta demo (medir o uso real da cobrança). Só ciclos fechados depois de ligar (web/credits.py).
    CREDITS_CHARGE_DEMO: bool = _env_bool("TRADING_BOT_CREDITS_CHARGE_DEMO", False)
    MAX_WORKERS: int = int(os.getenv("TRADING_BOT_MAX_WORKERS", "15"))

    # Percentual da posição para hedge (usado apenas se USE_SIGNAL_STRATEGY = False)
    HEDGE_RATIO: float = 0.5

    # Perfis de estratégia (v1 multi-estratégia em uma instância).
    # Cada item pode conter:
    # - name: identificador da estratégia
    # - enabled: ativa/desativa o perfil
    # - strategy_type: "trend_signal" (padrão) ou "range_scalping"
    # - entry_mode: "strong_only" (padrão) ou "standard"
    # - pairs: lista de pares atribuídos ao perfil
    # - risk_profile (opcional para trend_signal): limites de SL/TP e alvo de risk/reward
    STRATEGY_PROFILES: list = None  # Será definido no __post_init__

    # ============================================
    # TREND STRONG (pullback multi-timeframe)
    # ============================================
    # Execução rápida (entrada) em 1m ou 3m + confirmação de tendência em 5m.
    TREND_STRONG_EXECUTION_TIMEFRAME: str = "3m"
    TREND_STRONG_CONFIRM_TIMEFRAME: str = "5m"
    TREND_STRONG_CANDLES_LOOKBACK: int = 260
    TREND_STRONG_PULLBACK_TOLERANCE_PERCENT: float = 0.25
    TREND_STRONG_LONG_RSI_MIN: float = 25.0   # Pullback LONG: permite oversold (melhor entrada)
    TREND_STRONG_LONG_RSI_MAX: float = 60.0   # Evita entrar já overbought
    TREND_STRONG_SHORT_RSI_MIN: float = 40.0  # Pullback SHORT: permite bounce (melhor entrada)
    TREND_STRONG_SHORT_RSI_MAX: float = 75.0  # Evita entrar já oversold
    TREND_STRONG_MIN_VOLUME_RATIO: float = 0.80

    # Viés de timeframe maior (#168): a direção LONG/SHORT é escolhida em TFs
    # curtos (1m/3m/5m), mas em mercado de baixa/choppy o LONG dispara num
    # repique curto DENTRO de uma queda maior → reverte na hora (MFE~0) → stop.
    # Este filtro exige que a tendência de um TF maior CONCORDE com a direção do
    # sinal: só LONG se o macro está de alta, só SHORT se de baixa. Bloqueia
    # entradas contra a maré (só reduz trades, nunca cria). Fail-open se faltar
    # candle do HTF (gap de dados não barra; só barra divergência real de regime).
    TREND_STRONG_HTF_BIAS_ENABLED: bool = True
    TREND_STRONG_HTF_TIMEFRAME: str = "1h"
    TREND_STRONG_HTF_EMA_PERIOD: int = 200
    TREND_STRONG_HTF_SLOPE_LOOKBACK: int = 5   # barras p/ medir inclinação da EMA

    # ============================================
    # RANGE SCALPING (segunda estratégia)
    # ============================================
    RANGE_SCALP_MIN_RANGE_PERCENT: float = 0.8
    RANGE_SCALP_MIN_RANGE_MINUTES: int = 45
    RANGE_SCALP_MIN_TOUCHES_PER_SIDE: int = 2
    RANGE_SCALP_TOUCH_TOLERANCE_RATIO: float = 0.12
    RANGE_SCALP_REJECTION_MIN_RATIO: float = 0.08
    RANGE_SCALP_EDGE_ZONE_RATIO: float = 0.30
    RANGE_SCALP_MIN_EDGE_PARTICIPATION: float = 0.30
    RANGE_SCALP_MAX_VOLUME_RATIO: float = 0.95
    RANGE_SCALP_INVALIDATE_VOLUME_STREAK: int = 3
    RANGE_SCALP_INVALIDATE_MOMENTUM_CANDLES: int = 3
    RANGE_SCALP_STOP_BUFFER_RATIO: float = 0.25
    RANGE_SCALP_STOP_BUFFER_MIN_PERCENT: float = 0.15
    RANGE_SCALP_TAKE_PROFIT_RATIO: float = 0.70
    RANGE_SCALP_MIN_POSITION_MULTIPLIER: float = 0.70
    RANGE_SCALP_MAX_POSITION_MULTIPLIER: float = 1.30
    RANGE_SCALP_MIN_RISK_REWARD: float = 1.20
    RANGE_SCALP_EARLY_EXIT_ENABLED: bool = False
    RANGE_SCALP_EARLY_EXIT_TIMEFRAME: str = "3m"

    # ============================================
    # DCA (Dollar Cost Averaging) - Média de Preço
    # ============================================
    # Ativar DCA automático
    DCA_ENABLED: bool = True
    
    # Número máximo de ordens DCA por posição
    DCA_MAX_ORDERS: int = 3
    
    # Queda percentual para cada ordem DCA
    # Se o preço cair 2%, adiciona mais à posição
    DCA_STEP_PERCENT: float = 2.0
    
    # Multiplicador do tamanho da ordem DCA (1.5 = 50% maior que a anterior)
    DCA_MULTIPLIER: float = 1.5
    
    # ============================================
    # GESTÃO DE RISCO
    # ============================================
    
    # Stop Loss Individual (por posição)
    # Se False, as posições não têm SL individual - só fecham por TP ou Trailing Stop
    USE_INDIVIDUAL_STOP_LOSS: bool = True
    # SL default 5% — afrouxado vs 1.2% após análise de produção (Q2/26):
    # 1.2% era prematuro demais em pares voláteis, fechava no ruído antes do
    # trade desenvolver. 5% dá espaço pro setup, com trailing stop como
    # mecanismo de saída final quando o lucro materializa.
    # Default 0.1% — perfil de "muitas perdinhas pequenas, alguns ganhos grandes".
    # Combina com risk_profile do trend_strong (SL min/max 0.10 abaixo) pra dar
    # RR ~10:1 com TP 1.0%. Override por env: TRADING_BOT_STOP_LOSS_PERCENT=...
    STOP_LOSS_PERCENT: float = _env_float("TRADING_BOT_STOP_LOSS_PERCENT", 0.1)

    # Stop estrutural (trend_signal): ancora o SL abaixo do último fundo (LONG)
    # ou acima do último topo (SHORT) das últimas STRUCTURAL_STOP_LOOKBACK velas,
    # com um buffer. A distância vira o risco e o sizing (risk-based) encolhe a
    # posição pra manter RISK_PER_TRADE_PCT. STRUCTURAL_STOP_MAX_PERCENT é o teto:
    # se o fundo estiver mais longe, o stop é limitado nesse teto (sempre opera).
    # Floor = stop_loss_min do risk_profile (não cola no ruído de fees).
    STRUCTURAL_STOP_ENABLED: bool = _env_bool("TRADING_BOT_STRUCTURAL_STOP_ENABLED", True)
    STRUCTURAL_STOP_LOOKBACK: int = _env_int("TRADING_BOT_STRUCTURAL_STOP_LOOKBACK", 10)
    STRUCTURAL_STOP_BUFFER_PERCENT: float = _env_float("TRADING_BOT_STRUCTURAL_STOP_BUFFER_PERCENT", 0.10)
    STRUCTURAL_STOP_MAX_PERCENT: float = _env_float("TRADING_BOT_STRUCTURAL_STOP_MAX_PERCENT", 2.5)

    # Tipo de preço que dispara o STOP_MARKET/TAKE_PROFIT_MARKET na Binance.
    # MARK_PRICE evita disparo por pavio do last price (CONTRACT_PRICE), que
    # pode acionar o stop num spike efêmero e fechar a posição no ruído.
    # Valores aceitos pela Binance: MARK_PRICE | CONTRACT_PRICE.
    SL_TP_WORKING_TYPE: str = (
        os.getenv("TRADING_BOT_SL_TP_WORKING_TYPE", "MARK_PRICE").strip().upper()
        or "MARK_PRICE"
    )

    # Stop Loss Global (baseado no capital total)
    # Se o prejuízo total atingir esse % do capital inicial, fecha TUDO e para o bot
    # Exemplo: 90% com capital de $50 = para quando perder $45 (restar $5)
    GLOBAL_STOP_LOSS_PERCENT: float = 15.0  # Circuit breaker agressivo pra conta inteira

    # Drawdown máximo a partir do pico de equity (Improvement 1)
    # Se o saldo cair X% desde o pico histórico, bloqueia novas entradas
    MAX_DRAWDOWN_FROM_PEAK_PERCENT: float = float(os.getenv("TRADING_BOT_MAX_DRAWDOWN_PERCENT", "30.0"))

    # Kill switches de risco operacional — alertas + pausa automática em regressão.
    # Os 3 gatilhos ficam todos desligáveis individualmente zerando o threshold.
    KILL_SWITCH_ENABLED: bool = _env_bool("TRADING_BOT_KILL_SWITCH_ENABLED", True)
    # Pausa o bot quando há N dias consecutivos no vermelho.
    KILL_SWITCH_LOSS_STREAK_DAYS: int = _env_int("TRADING_BOT_KILL_SWITCH_LOSS_STREAK_DAYS", 3)
    # Pausa + alerta quando drawdown do pico atinge X% (MENOR que MAX_DRAWDOWN_FROM_PEAK_PERCENT).
    KILL_SWITCH_DRAWDOWN_ALERT_PERCENT: float = _env_float("TRADING_BOT_KILL_SWITCH_DRAWDOWN_ALERT_PERCENT", 5.0)
    # Alerta quando win rate cai abaixo de Y% com amostra ≥ Z trades (sem pausar).
    KILL_SWITCH_WR_FLOOR_PERCENT: float = _env_float("TRADING_BOT_KILL_SWITCH_WR_FLOOR_PERCENT", 40.0)
    KILL_SWITCH_WR_MIN_TRADES: int = _env_int("TRADING_BOT_KILL_SWITCH_WR_MIN_TRADES", 20)

    # Panic guard: exige confirmação reforçada no /closeall quando o drawdown
    # intraday ultrapassa o threshold. Existe pra evitar fechar tudo no fundo
    # de uma vol passageira — incidente recorrente no histórico.
    PANIC_GUARD_ENABLED: bool = _env_bool("TRADING_BOT_PANIC_GUARD_ENABLED", True)
    PANIC_GUARD_DRAWDOWN_PERCENT: float = _env_float("TRADING_BOT_PANIC_GUARD_DRAWDOWN_PERCENT", 5.0)
    PANIC_GUARD_CONFIRMATION_PHRASE: str = (
        os.getenv("TRADING_BOT_PANIC_GUARD_PHRASE", "eu_sei_o_risco").strip().lower() or "eu_sei_o_risco"
    )

    # Alerta proativo de drawdown intraday: dispara no Telegram quando o
    # unrealized total cruza um novo bucket de % do capital. Reseta ao virar do dia.
    DRAWDOWN_ALERT_ENABLED: bool = _env_bool("TRADING_BOT_DRAWDOWN_ALERT_ENABLED", True)
    DRAWDOWN_ALERT_BUCKETS_PERCENT: list = None  # default no __post_init__
    
    # ============================================
    # ESTRATÉGIA BINANCE PADRÃO (por faixa de capital)
    # ============================================
    # Ativa a estratégia automática baseada no capital
    USE_BINANCE_STRATEGY: bool = True

    # Double First: dobra a primeira entrada por direção.
    # Escopo:
    # - global: primeira LONG e primeira SHORT do bot inteiro
    # - symbol: primeira LONG e primeira SHORT por símbolo
    DOUBLE_FIRST_LONG_ENABLED: bool = _env_bool("TRADING_BOT_DOUBLE_FIRST_LONG_ENABLED", False)
    DOUBLE_FIRST_SHORT_ENABLED: bool = _env_bool("TRADING_BOT_DOUBLE_FIRST_SHORT_ENABLED", False)
    DOUBLE_FIRST_MULTIPLIER: float = _env_float("TRADING_BOT_DOUBLE_FIRST_MULTIPLIER", 2.0)
    DOUBLE_FIRST_MAX_MARGIN_USDT: float = _env_float("TRADING_BOT_DOUBLE_FIRST_MAX_MARGIN_USDT", 0.0)
    DOUBLE_FIRST_SCOPE: str = os.getenv("TRADING_BOT_DOUBLE_FIRST_SCOPE", "global").strip().lower() or "global"
    
    # Faixas de capital e configurações
    # Formato: (capital_min, capital_max, order_size, stop_loss, num_coins)
    BINANCE_STRATEGY_TIERS: list = None  # Será definido no __post_init__

    # Piso de moedas operadas: num_coins do tier nunca cai abaixo disto. Bancas
    # pequenas (ex: ~$117) caem no tier de 1 moeda; com o piso em 3, o bot
    # mantém ao menos 3 pares na rotação independentemente do saldo.
    BINANCE_MIN_NUM_COINS: int = _env_int("TRADING_BOT_BINANCE_MIN_NUM_COINS", 3)
    
    # Universo de moedas Binance (preenchido dinamicamente em runtime)
    # O bot usa as primeiras N moedas ordenadas por score conforme a faixa de capital
    BINANCE_COIN_LIST: list = None  # Será definido no __post_init__
    
    # ============================================
    # METAS DIÁRIAS (Para de operar quando atingir)
    # ============================================
    # Ativa o controle de metas diárias
    USE_DAILY_TARGETS: bool = True  # Circuit breaker diário: para quando atinge target

    # Meta de LUCRO diário em USD - Para de abrir novas posições quando atingir
    # ~3% do saldo testnet (~$4.8k)
    DAILY_PROFIT_TARGET: float = 150.0

    # Fuso do "dia de trading": ÚNICO limite de dia do bot (P&L de hoje, card,
    # histórico diário, kill switch, metas diárias; ver trade_store.trading_day).
    # O app da Binance mostra o realizado do dia no fuso da conta (ex: Brasília
    # UTC-3). Offset em horas (-3 = Brasília). 0 = UTC.
    DAILY_PNL_TZ_OFFSET_HOURS: float = _env_float("TRADING_BOT_DAILY_PNL_TZ_OFFSET_HOURS", 0.0)

    # Auto-reconciliação do P&L: periodicamente compara cada trade fechado recente
    # com o income REAL da Binance (REALIZED_PNL+COMMISSION) e corrige o DB quando
    # diverge. Cura a fabricação que escapa quando o user-stream perde o fill do
    # fechamento (cai no fallback por preço atual, bug #181/#67). DB vira
    # self-healing — dashboard/win-rate/P&L-por-moeda param de divergir do extrato.
    PNL_RECONCILE_ENABLED: bool = _env_bool("TRADING_BOT_PNL_RECONCILE_ENABLED", True)
    PNL_RECONCILE_INTERVAL_MINUTES: float = _env_float("TRADING_BOT_PNL_RECONCILE_INTERVAL_MINUTES", 3.0)
    PNL_RECONCILE_LOOKBACK_HOURS: float = _env_float("TRADING_BOT_PNL_RECONCILE_LOOKBACK_HOURS", 48.0)

    # Retry pra capturar o REALIZED_PNL real no FECHAMENTO (antes de fabricar pelo
    # preço atual). O income REST tem latência de alguns segundos; ~4s (3x2s) não
    # bastava e o trade saía com P&L estimado/lixo (#196: ETH 1842 vs real 1757).
    # 6x2.5s ≈ 15s captura o income real na hora na maioria dos casos.
    REALIZED_PNL_RETRY_ATTEMPTS: int = _env_int("TRADING_BOT_REALIZED_PNL_RETRY_ATTEMPTS", 6)
    REALIZED_PNL_RETRY_DELAY: float = _env_float("TRADING_BOT_REALIZED_PNL_RETRY_DELAY", 2.5)

    # Meta de PERDA diária em USD - Para de abrir novas posições quando atingir
    # ~2% do saldo testnet (~$4.8k)
    DAILY_LOSS_LIMIT: float = 100.0
    
    # Take Profit em percentual (continua ativo por posição)
    # Com trades de $6.25, 50% = $3.12 de lucro por trade
    TAKE_PROFIT_PERCENT: float = _env_float("TRADING_BOT_TAKE_PROFIT_PERCENT", 1.5)
    
    # ============================================
    # TRAILING STOP (Stop Móvel)
    # ============================================
    # O Trailing Stop protege seus lucros movendo o stop junto com o preço
    # 
    # ESTRATÉGIA CONSERVADORA:
    # - Ativa o trailing assim que cobrir as taxas (breakeven)
    # - Se o preço continuar subindo, o trailing acompanha
    # - Se reverter, sai com lucro mínimo garantido
    # - Se chegar no TP, fecha com lucro máximo
    #
    # Taxas Binance: 0.08% por ciclo (0.04% abertura + 0.04% fechamento)
    # 
    # Com a configuração abaixo:
    # - Ativa trailing quando lucro >= 0.2%
    # - Stop fica 0.12% abaixo do pico
    # - Se trailing for acionado, lucro mínimo = 0.08% (breakeven) ou mais
    # - Lucro líquido garantido = ~0% a 3.92% (dependendo de onde sair)
    #
    # Exemplo com LONG:
    # - Entrada: $100, Ativa em 0.25%, Distância 0.15%
    # - Preço sobe para $100.25 (0.25% lucro) → Trailing ativado, stop em $100.10 (breakeven)
    # - Preço sobe para $104 (4% lucro) → Stop em $103.85, mas fecha por TP
    # - Se preço reverter em $101.50 → Stop em $101.35, sai com ~1.25% lucro líquido
    # NOTA: Breakeven = 0.10% (taxa taker 0.05% × 2 ordens)
    
    USE_TRAILING_STOP: bool = True
    # Invariante: ACTIVATION >= DISTANCE + ~0.15% (fee_floor do breakeven lock).
    # Se violada, o breakeven floor pina o stop em ~+0.15% da entrada até o pico
    # subir além de DISTANCE+fee_floor, esmagando o trailing. Ver validate_params().
    TRAILING_ACTIVATION_PERCENT: float = _env_float("TRADING_BOT_TRAILING_ACTIVATION_PERCENT", 0.70)
    TRAILING_DISTANCE_PERCENT: float = _env_float("TRADING_BOT_TRAILING_DISTANCE_PERCENT", 0.40)
    # Cushion de slippage no piso de breakeven do trailing. O piso garante saída
    # com lucro ≥ fees, mas assume que o STOP preenche no gatilho — o STOP_MARKET
    # escorrega (gatilho +0.13% → fill +0.02% → líquido negativo, caso SOL 13/06).
    # Soma esta folga (%) ao piso pra que, mesmo com slippage, a saída fique ≥
    # breakeven líquido. Override por env. 0 = sem cushion (comportamento antigo).
    TRAILING_BREAKEVEN_SLIPPAGE_PERCENT: float = _env_float(
        "TRADING_BOT_TRAILING_BREAKEVEN_SLIPPAGE_PERCENT", 0.10
    )
    # TRAILING_MIN_PROFIT_USD removido — gate em USD bloqueava fechamento em posições pequenas
    # (order=$3 × 10x = $30 notional → profit_usd < $0.20 na ativação)

    # --- ATR-based Dynamic Risk ---
    # DCA distance ao invés de DCA_STEP_PERCENT fixo: cada nível i fica a
    # multiplier_i × ATR do preço de entrada, com multiplier_i = BASE + (i-1)*STEP.
    # Defaults: 1.5×, 2.5×, 3.5× ATR. Sempre clampado a [MIN_STEP, MAX_STEP] em
    # % do preço pra não disparar com ruído (MIN) nem ficar longe demais e nunca
    # encher o DCA (MAX).
    USE_ATR_DCA: bool = _env_bool("TRADING_BOT_USE_ATR_DCA", True)
    DCA_ATR_MULTIPLIER_BASE: float = _env_float("TRADING_BOT_DCA_ATR_MULTIPLIER_BASE", 1.5)
    DCA_ATR_STEP_INCREMENT: float = _env_float("TRADING_BOT_DCA_ATR_STEP_INCREMENT", 1.0)
    DCA_ATR_MIN_STEP_PERCENT: float = _env_float("TRADING_BOT_DCA_ATR_MIN_STEP_PERCENT", 0.5)
    DCA_ATR_MAX_STEP_PERCENT: float = _env_float("TRADING_BOT_DCA_ATR_MAX_STEP_PERCENT", 8.0)
    # Trailing dinâmico computado uma vez no open e armazenado por posição.
    # ACTIVATION = mult × ATR%, DISTANCE = mult × ATR%, ambos clampados nos
    # bounds abaixo. Invariante: ACTIVATION ≥ DISTANCE + fee_floor (0.15%) é
    # enforced em compute_atr_based_trailing pra preservar o breakeven floor.
    USE_ATR_TRAILING: bool = _env_bool("TRADING_BOT_USE_ATR_TRAILING", True)
    TRAILING_ACTIVATION_ATR_MULT: float = _env_float("TRADING_BOT_TRAILING_ACTIVATION_ATR_MULT", 2.0)
    # 1.0→0.5 em 2026-06-19: com mult 1.0 a distância seguia o ATR cheio (~0.5-0.8%)
    # e devolvia o pico de 0.84% até o breakeven. Com 0.5 a distância vira ~0.4%
    # (atr%×0.5, piso 0.40) e trava o ganho perto do pico real. Activation segue 2.0×.
    TRAILING_DISTANCE_ATR_MULT: float = _env_float("TRADING_BOT_TRAILING_DISTANCE_ATR_MULT", 0.5)
    # Pisos ajustados em 2026-05-22 após análise do testnet: dist=0.20 estava
    # cortando 84% dos trades a 0.20-0.47% do pico (avg win $0.13), enquanto
    # os SLs caminhavam até 4-5%. RR realizado=0.12. Distance mínima de 0.50
    # deixa o trade respirar até o TP (1.0-1.8% do risk_profile).
    # 2026-05-29 ("corda longa"): RR realizado ficava ~0.5:1 porque o trailing
    # ativava em +0.8% e perseguia a 0.5%, fechando vencedores antes do TP.
    # Subimos activation 0.80→1.50 e distance 0.50→1.20 — mas aí surgiu a
    # assimetria: o trade precisava de +1.5% pra proteger qualquer coisa, então
    # um "quase-vencedor" (+1.4%) devolvia tudo.
    # 2026-06-18 ("breakeven cedo"): baixamos a ACTIVATION (1.50→1.00→0.50),
    # mantendo a DISTANCE em 1.20. Como removemos a regra que empurrava a
    # activation pra cima (strategy.compute_atr_based_trailing), o trailing ARMA
    # cedo e o piso de breakeven trava a saída em entrada+fees na hora — protege
    # o quase-vencedor — enquanto a distância larga (1.20%) deixa os vencedores
    # correrem até o pico passar de ~1.35% e o trail largar normal.
    # 0.50 (18/06 fim do dia): usuário observou que a maioria dos trades pica em
    # +0.4-0.5% e recua, abaixo do gatilho de 1.0%. Baixado pra 0.50.
    # 2026-06-19 (MFE medido, n=10): os picos reais ficam em 0.56-1.33% (média
    # 0.84%), NÃO em 0.4-0.5%. Todos passam do gatilho 0.50 e o breakeven floor
    # segura (0 perdas pós-ativação). O problema virou a DISTANCE: com 1.20 o
    # stop do trailing fica abaixo da entrada num pico de 0.84% → o piso de
    # breakeven prende em +0.23% e o trade DEVOLVE ~0.6% (vencedores fechando em
    # ~breakeven, avg +$0.18 vs perda média -$0.40, RR realizado ~0.44:1). A
    # premissa "corda longa" (deixar correr até TP 3%) não vale neste regime — o
    # MFE morre em ~1.3%. Baixamos DISTANCE_MIN 1.20→0.40: a distância passa a
    # seguir o ATR (dist=atr%×1.0, piso 0.40) e trava o ganho perto do pico
    # (pico 0.84% → stop ~+0.44% em vez de +0.23%).
    TRAILING_ACTIVATION_MIN_PERCENT: float = _env_float("TRADING_BOT_TRAILING_ACTIVATION_MIN_PERCENT", 0.50)
    TRAILING_ACTIVATION_MAX_PERCENT: float = _env_float("TRADING_BOT_TRAILING_ACTIVATION_MAX_PERCENT", 3.50)
    TRAILING_DISTANCE_MIN_PERCENT: float = _env_float("TRADING_BOT_TRAILING_DISTANCE_MIN_PERCENT", 0.40)
    TRAILING_DISTANCE_MAX_PERCENT: float = _env_float("TRADING_BOT_TRAILING_DISTANCE_MAX_PERCENT", 2.50)

    # --- Regime Classifier (ADX + Bollinger Band Width) ---
    # Quando habilitado, a cada tick o bot classifica o regime de cada par
    # via ADX(14) e BBW(20,2) e dinamicamente escolhe entre trend_signal
    # (HedgeStrategy) e range_scalping (RangeScalpingStrategy). Decisão exige
    # `HYSTERESIS_TICKS` ticks consecutivos do mesmo regime pra trocar a
    # estratégia em vigor, evitando flip-flop em zona neutra.
    #   ADX > TREND_THRESHOLD → "trend" (forte tendência)
    #   ADX < RANGE_THRESHOLD → "range" (mercado lateral)
    #   Entre os dois → "neutral" (mantém regime anterior, não conta pra hysteresis)
    # BBW abaixo de SQUEEZE_PERCENT bloqueia novas entradas de range mesmo
    # quando ADX está baixo, porque squeeze prevê rompimento violento.
    REGIME_CLASSIFIER_ENABLED: bool = _env_bool("TRADING_BOT_REGIME_CLASSIFIER_ENABLED", True)
    REGIME_ADX_PERIOD: int = _env_int("TRADING_BOT_REGIME_ADX_PERIOD", 14)
    REGIME_ADX_TREND_THRESHOLD: float = _env_float("TRADING_BOT_REGIME_ADX_TREND_THRESHOLD", 25.0)
    REGIME_ADX_RANGE_THRESHOLD: float = _env_float("TRADING_BOT_REGIME_ADX_RANGE_THRESHOLD", 20.0)
    REGIME_BBW_SQUEEZE_PERCENT: float = _env_float("TRADING_BOT_REGIME_BBW_SQUEEZE_PERCENT", 4.0)
    REGIME_HYSTERESIS_TICKS: int = _env_int("TRADING_BOT_REGIME_HYSTERESIS_TICKS", 3)

    # Troca de par por regime: quando um par do perfil primário commita um regime
    # NÃO-trend (squeeze/range/neutral) e está OCIOSO (sem posição aberta), o slot
    # é trocado pelo melhor candidato do universo por score — sem esperar o
    # rescore horário. Mantém os pares em trend; só rotaciona os ociosos non-trend.
    # Cooldown por símbolo evita carrossel (troca→squeeze→troca). 0 desativa.
    REGIME_SWAP_ENABLED: bool = _env_bool("TRADING_BOT_REGIME_SWAP_ENABLED", True)
    REGIME_SWAP_COOLDOWN_MINUTES: float = _env_float("TRADING_BOT_REGIME_SWAP_COOLDOWN_MINUTES", 30.0)
    # Notificar a rotação por regime no Telegram. Default OFF — polui o chat
    # (acontece de hora em hora). A troca continua acontecendo de qualquer forma.
    REGIME_SWAP_NOTIFY: bool = _env_bool("TRADING_BOT_REGIME_SWAP_NOTIFY", False)

    # Gate de promoção testnet → mainnet: bloqueia switch_environment("mainnet")
    # até a expectativa por trade no testnet superar MAINNET_PROMOTION_MIN_EXPECTANCY
    # com pelo menos MAINNET_PROMOTION_MIN_TRADES trades fechados. Evita subir
    # estratégia perdedora pra mainnet — bug recorrente (2026-04: estratégia
    # com WR 80% mas expectativa quase-zero por causa de RR invertido).
    MAINNET_PROMOTION_GATE_ENABLED: bool = _env_bool("TRADING_BOT_MAINNET_PROMOTION_GATE_ENABLED", True)
    MAINNET_PROMOTION_MIN_TRADES: int = _env_int("TRADING_BOT_MAINNET_PROMOTION_MIN_TRADES", 100)
    MAINNET_PROMOTION_MIN_EXPECTANCY: float = _env_float("TRADING_BOT_MAINNET_PROMOTION_MIN_EXPECTANCY", 0.10)

    # SHORT só entra quando regime_committed == "trend" (ADX ≥ TREND_THRESHOLD).
    # Em regime "range"/"squeeze"/"neutral" os SHORTs viraram whipsaw — análise
    # do testnet (2026-05-22) mostrou que 100% dos stops cheios foram SHORTs
    # contra retomada de alta. LONG não é gateado: 100% WR no mesmo período.
    BLOCK_COUNTERTREND_SHORT_ENABLED: bool = _env_bool("TRADING_BOT_BLOCK_COUNTERTREND_SHORT_ENABLED", True)

    # --- Dashboard Web (Flask thread no processo do bot) ---
    # Por segurança o dashboard é OPT-IN (default False) — para ligar, defina
    # DASHBOARD_ENABLED=True E configure DASHBOARD_USERNAME + DASHBOARD_PASSWORD
    # (sem usuário/senha o app recusa subir). Por default escuta SÓ em 127.0.0.1
    # — para acessar de fora da OCI use túnel SSH ('ssh -L 5050:localhost:5050 oci-bot').
    DASHBOARD_ENABLED: bool = _env_bool("TRADING_BOT_DASHBOARD_ENABLED", False)
    DASHBOARD_HOST: str = _env_str("TRADING_BOT_DASHBOARD_HOST", "127.0.0.1")
    DASHBOARD_PORT: int = _env_int("TRADING_BOT_DASHBOARD_PORT", 5050)
    DASHBOARD_USERNAME: str = _env_str("TRADING_BOT_DASHBOARD_USERNAME", "")
    DASHBOARD_PASSWORD: str = _env_str("TRADING_BOT_DASHBOARD_PASSWORD", "")
    # Chave secreta para sessões/SocketIO. Auto-gerada na inicialização se vazia
    # (cada restart invalida sessões — para sessões persistentes, defina via env).
    DASHBOARD_SECRET_KEY: str = _env_str("TRADING_BOT_DASHBOARD_SECRET_KEY", "")
    # Plataforma (users/accounts): banco separado do TradeStore e segredo da cifra das chaves de
    # exchange. Vazio = runtime/platform.db e o segredo cai em DASHBOARD_SECRET_KEY.
    PLATFORM_DB_PATH: str = _env_str("TRADING_BOT_PLATFORM_DB_PATH", "")
    PLATFORM_SECRET: str = _env_str("TRADING_BOT_PLATFORM_SECRET", "")
    # Login por sessão (cookie assinado). HTTPS=true marca o cookie Secure (só atrás
    # de TLS, ex.: Caddy); TRUST_PROXY=true usa X-Forwarded-For no rate limit do login.
    DASHBOARD_HTTPS: bool = _env_bool("TRADING_BOT_DASHBOARD_HTTPS", False)
    DASHBOARD_TRUST_PROXY: bool = _env_bool("TRADING_BOT_DASHBOARD_TRUST_PROXY", False)
    DASHBOARD_SESSION_DAYS: int = _env_int("TRADING_BOT_DASHBOARD_SESSION_DAYS", 30)
    # Admin sem 2FA (app autenticador) só consegue ativar o 2FA e sair; false = 2FA opcional pra todos (emergência/testes).
    DASHBOARD_2FA_REQUIRE_ADMIN: bool = _env_bool("TRADING_BOT_DASHBOARD_2FA_REQUIRE_ADMIN", True)
    # Intervalo (segundos) do polling fallback no client quando WebSocket cai.
    DASHBOARD_POLL_INTERVAL_SECONDS: int = _env_int("TRADING_BOT_DASHBOARD_POLL_INTERVAL_SECONDS", 5)

    # ============================================
    # FUNDING RATE (Taxa de financiamento)
    # ============================================
    # O funding rate é cobrado/pago a cada 8h (00:00, 08:00, 16:00 UTC)
    # - Rate POSITIVO: LONGs pagam, SHORTs recebem
    # - Rate NEGATIVO: SHORTs pagam, LONGs recebem
    #
    # Se o funding rate estiver CONTRA a posição (vai pagar funding),
    # aumentamos o lucro mínimo do trailing para compensar.
    #
    # Exemplo: 
    # - Funding +0.05% e posição LONG → vai pagar → aumenta mínimo
    # - Funding +0.05% e posição SHORT → vai receber → mantém mínimo normal
    
    CHECK_FUNDING_RATE: bool = True
    
    # Perda máxima diária permitida (em % do capital inicial). Ao atingir, o
    # risk manager para de ABRIR posições novas até o reset diário (00:00 UTC).
    # Configurável por ambiente: default conservador de 10% protege a mainnet;
    # testnet pode afrouxar via TRADING_BOT_MAX_DAILY_LOSS_PERCENT para observar
    # a estratégia sem o gate cortar o dia cedo.
    MAX_DAILY_LOSS_PERCENT: float = _env_float("TRADING_BOT_MAX_DAILY_LOSS_PERCENT", 10.0)
    
    # Número máximo de posições abertas simultaneamente
    # Com estratégia direcional, cada par pode ter LONG ou SHORT (ou ambos se sinal mudar)
    # 12 posições = permite até 12 trades direcionais ativos
    MAX_OPEN_POSITIONS: int = 12

    # Exposição total máxima em % do saldo (Improvement 4)
    # Como o bot usa alavancagem 20x e tickets pequenos por posição, um teto muito baixo
    # bloqueia novas entradas cedo demais. 700% acomoda até 12 posições de $6 de margem
    # com saldo na faixa de ~$200 sem remover os demais freios de risco
    # (concentração por posição, limite diário, etc.).
    MAX_TOTAL_NOTIONAL_PERCENT: float = float(os.getenv("TRADING_BOT_MAX_TOTAL_NOTIONAL_PERCENT", "700.0"))

    # Concentração máxima de margem por posição em % do saldo (Improvement 10)
    # Baseado em margem (order_size / saldo), não em notional.
    # Ex: 30% = order_size de uma posição não pode superar 30% do saldo.
    MAX_POSITION_CONCENTRATION_PERCENT: float = float(os.getenv("TRADING_BOT_MAX_CONCENTRATION_PERCENT", "30.0"))
    
    # ============================================
    # INTERVALOS E TIMING
    # ============================================
    # Intervalo entre ciclos completos de análise de ENTRADA (em segundos)
    # Ex: 10s = inicia um novo ciclo de análise a cada 10 segundos
    CHECK_INTERVAL: int = 10

    # Intervalo do loop de monitoramento de posições (trailing/TP/SL) em segundos
    # Menor = reação mais rápida, porém mais chamadas à API
    POSITION_MONITOR_INTERVAL: int = 3

    # Pausa entre análise de um símbolo e outro no mesmo ciclo (em segundos)
    # Ajuda a reduzir burst de chamadas na API
    ANALYSIS_SYMBOL_DELAY: float = 1.0

    # Idade máxima de um sinal antes de ser descartado (Improvement 7)
    # Se o sinal foi gerado há mais de X segundos, pula a entrada
    MAX_SIGNAL_AGE_SECONDS: float = float(os.getenv("TRADING_BOT_MAX_SIGNAL_AGE_SECONDS", "120.0"))

    # Ticker de execução cujo último trade é mais velho que isto não abre trade
    # (NEAR 20/10: ticker parado em 4.772 por ~2h, fill real 4.71). 0 desativa.
    MAX_TICKER_AGE_SECONDS: float = _env_float("TRADING_BOT_MAX_TICKER_AGE_SECONDS", 60.0)
    
    # Timeframe para análise (1m, 5m, 15m, 1h, 4h)
    TIMEFRAME: str = "5m"
    
    # Número de candles para análise
    CANDLES_LOOKBACK: int = 50

    # ============================================
    # FILTRO DE SENTIMENTO / VIÉS DE MERCADO
    # ============================================
    # Quando ativo, só permite entrada na direção do viés detectado:
    # - BULLISH => somente LONG
    # - BEARISH => somente SHORT
    # - NEUTRAL => mantém operação normal (LONG/SHORT conforme sinal)
    USE_MARKET_SENTIMENT_FILTER: bool = _env_bool("TRADING_BOT_SENTIMENT_FILTER_ENABLED", False)
    SENTIMENT_TIMEFRAME: str = os.getenv("TRADING_BOT_SENTIMENT_TIMEFRAME", "1h").strip() or "1h"
    SENTIMENT_CANDLES_LOOKBACK: int = _env_int("TRADING_BOT_SENTIMENT_LOOKBACK_CANDLES", 120)
    SENTIMENT_MIN_SCORE: int = _env_int("TRADING_BOT_SENTIMENT_MIN_SCORE", 2)
    SENTIMENT_MIN_MOMENTUM_PERCENT: float = _env_float("TRADING_BOT_SENTIMENT_MIN_MOMENTUM_PERCENT", 0.10)
    SENTIMENT_CACHE_SECONDS: int = _env_int("TRADING_BOT_SENTIMENT_CACHE_SECONDS", 300)

    # ============================================
    # IA CONSULTIVA DE ENTRADA
    # ============================================
    # Modos:
    # - off: IA desligada
    # - consultive: analisa setups válidos e não bloqueia execução
    # - gated: só permite entrada com aprovação positiva da IA
    AI_CONSULTIVE_MODE: str = os.getenv("TRADING_BOT_AI_MODE", "off").strip().lower() or "off"
    AI_CONSULTIVE_MODEL: str = os.getenv(
        "TRADING_BOT_AI_MODEL",
        os.getenv("TRADING_BOT_AI_PRIMARY_MODEL", "gpt-5-mini"),
    ).strip() or "gpt-5-mini"
    AI_CONSULTIVE_TIMEOUT_SECONDS: int = _env_int("TRADING_BOT_AI_TIMEOUT_SECONDS", 8)
    # gpt-5-mini em reasoning mode conta reasoning tokens dentro do max_output.
    # 700 e 1500 se mostraram insuficientes na prática (response truncada com
    # incomplete_details=max_output_tokens) — schema com arrays de texto em
    # português tokeniza pior que inglês. 2000 dá folga sem custar muito.
    AI_CONSULTIVE_MAX_OUTPUT_TOKENS: int = _env_int("TRADING_BOT_AI_MAX_OUTPUT_TOKENS", 2000)
    AI_CONSULTIVE_REASONING_EFFORT: str = os.getenv("TRADING_BOT_AI_REASONING_EFFORT", "low").strip().lower() or "low"
    AI_CONSULTIVE_CACHE_SECONDS: int = _env_int("TRADING_BOT_AI_CACHE_SECONDS", 180)
    AI_CONSULTIVE_MIN_CONFIDENCE: int = _env_int("TRADING_BOT_AI_MIN_CONFIDENCE", 80)
    AI_CONSULTIVE_NOTIFY_REJECTED: bool = _env_bool("TRADING_BOT_AI_NOTIFY_REJECTED", False)
    AI_CONSULTIVE_TELEGRAM_ENABLED: bool = _env_bool("TRADING_BOT_AI_TELEGRAM_ENABLED", True)

    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "").strip()

    # Assistente da conta (chat só-leitura no dashboard, docs/PLATAFORMA.md §6). Modelo pinado em ai/assistant.py.
    ASSISTANT_ENABLED: bool = _env_bool("TRADING_BOT_ASSISTANT_ENABLED", False)
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "").strip()
    # Leitura do mercado por IA no selo do BTC (ai/market_read.py): só informativo, custo da plataforma; default ligado se há chave
    MARKET_READ_ENABLED: bool = _env_bool("TRADING_BOT_MARKET_READ_ENABLED", bool(ANTHROPIC_API_KEY))
    MARKET_READ_TTL_SECONDS: int = _env_int("TRADING_BOT_MARKET_READ_TTL_SECONDS", 3600)

    # Web Push a cada trade fechado (docs/PLATAFORMA.md §7). Sem flag ou sem as 2 chaves VAPID: botão some e nada roda.
    WEBPUSH_ENABLED: bool = _env_bool("TRADING_BOT_WEBPUSH_ENABLED", False)
    WEBPUSH_VAPID_PUBLIC: str = os.getenv("TRADING_BOT_WEBPUSH_VAPID_PUBLIC", "").strip()
    WEBPUSH_VAPID_PRIVATE: str = os.getenv("TRADING_BOT_WEBPUSH_VAPID_PRIVATE", "").strip()
    WEBPUSH_CONTACT: str = os.getenv("TRADING_BOT_WEBPUSH_CONTACT", "").strip()   # mailto: exigido pelos push services

    # Recebedor do PIX de compra de créditos (docs/PLATAFORMA.md §4). Chave vazia = o painel não mostra como pagar.
    PIX_KEY: str = os.getenv("TRADING_BOT_PIX_KEY", "").strip()
    PIX_NAME: str = os.getenv("TRADING_BOT_PIX_NAME", "").strip()   # nome do recebedor, ASCII, ≤ 25 chars
    PIX_CITY: str = os.getenv("TRADING_BOT_PIX_CITY", "").strip()   # ≤ 15 chars

    # PIX automático via Asaas (docs/PLATAFORMA.md §4b). Chave vazia = recurso desligado (fica o PIX estático acima).
    ASAAS_API_KEY: str = os.getenv("TRADING_BOT_ASAAS_API_KEY", "").strip()
    ASAAS_SANDBOX: bool = _env_bool("TRADING_BOT_ASAAS_SANDBOX", False)
    ASAAS_WEBHOOK_TOKEN: str = os.getenv("TRADING_BOT_ASAAS_WEBHOOK_TOKEN", "").strip()   # authToken do webhook; vazio = webhook recusa

    # ============================================
    # RESILIÊNCIA DE API (retry/backoff)
    # ============================================
    # Número máximo de tentativas em chamadas elegíveis para retry
    API_RETRY_ATTEMPTS: int = 4

    # Backoff exponencial inicial (segundos)
    API_RETRY_BASE_DELAY: float = 0.5

    # Teto do backoff exponencial (segundos)
    API_RETRY_MAX_DELAY: float = 5.0

    # Jitter aleatório adicionado ao backoff (segundos)
    API_RETRY_JITTER: float = 0.25

    # Intervalo (em segundos) para log agregado de retries/falhas da API
    API_RETRY_STATS_INTERVAL_SECONDS: int = 60

    # Intervalo (em segundos) para envio do resumo de saúde da API no Telegram
    API_HEALTH_TELEGRAM_INTERVAL_SECONDS: int = 1800  # 30 min

    # Se True, só envia no Telegram quando houver retries/falhas na janela
    API_HEALTH_TELEGRAM_ONLY_ON_ISSUES: bool = True

    # Cooldown entre alertas críticos imediatos
    API_HEALTH_CRITICAL_COOLDOWN_SECONDS: int = 300

    # Cooldown por símbolo após rejeição estrutural da exchange (ex.: -2027
    # "Exceeded the maximum allowable position at current leverage"). Esses
    # erros não resolvem em segundos — dependem de mudança de tier, alavancagem
    # ou cap da exchange — então reentrar imediatamente só gera flood de
    # ordens rejeitadas e alertas no Telegram.
    SYMBOL_STRUCTURAL_COOLDOWN_SECONDS: int = _env_int(
        "TRADING_BOT_SYMBOL_STRUCTURAL_COOLDOWN_SECONDS", 1800
    )

    # Cooldown curto para falhas transitórias da Binance (timeout / status
    # de envio desconhecido — código -1007). Ordem PODE ter executado, então
    # retentar imediatamente arrisca duplicar posição. 60s dá tempo do user
    # stream / get_open_positions refletirem o estado real.
    SYMBOL_TRANSIENT_COOLDOWN_SECONDS: int = _env_int(
        "TRADING_BOT_SYMBOL_TRANSIENT_COOLDOWN_SECONDS", 60
    )

    # Cooldown por símbolo após um fechamento NEGATIVO (loss/breakeven). Sem
    # ele, um stop-out libera o símbolo no ciclo seguinte e o mesmo sinal
    # reabre na hora — em mercado lateral isso vira churn (visto em 04/06:
    # 20 trades de BCHUSDT em ~16h, quase todos stop-out sangrando fee). Pausa
    # o símbolo por alguns minutos após perder; um win NÃO ativa o cooldown
    # (deixa a tendência continuar). 0 desativa.
    SYMBOL_REENTRY_COOLDOWN_SECONDS: int = _env_int(
        "TRADING_BOT_SYMBOL_REENTRY_COOLDOWN_SECONDS", 300
    )

    # Relatório diário consolidado para decisão de risco/SL (Telegram)
    DAILY_PERFORMANCE_REPORT_ENABLED: bool = _env_bool("TRADING_BOT_DAILY_REPORT_ENABLED", True)
    DAILY_PERFORMANCE_REPORT_HOUR_BRT: int = _env_int("TRADING_BOT_DAILY_REPORT_HOUR_BRT", 23)
    DAILY_PERFORMANCE_REPORT_MINUTE_BRT: int = _env_int("TRADING_BOT_DAILY_REPORT_MINUTE_BRT", 55)
    DAILY_PERFORMANCE_REPORT_LOOKBACK_HOURS: int = _env_int("TRADING_BOT_DAILY_REPORT_LOOKBACK_HOURS", 24)

    # ============================================
    # WEBSOCKET KLINE STREAMS (substitui polling REST de klines)
    # ============================================
    # Stream em tempo real de velas Futures via python-binance ThreadedWebsocketManager.
    # Reduz drasticamente latência de análise e volume de REST calls.
    # Kill switch: desligue em runtime via TRADING_BOT_WEBSOCKET_ENABLED=false.
    WEBSOCKET_ENABLED: bool = _env_bool("TRADING_BOT_WEBSOCKET_ENABLED", True)
    # Acima dessa idade (segundos sem msg), is_fresh() retorna False e get_klines
    # cai em fallback REST automaticamente.
    WEBSOCKET_STALENESS_SECONDS: float = _env_float("TRADING_BOT_WEBSOCKET_STALENESS_SECONDS", 30.0)

    # ============================================
    # MÉTRICAS PROMETHEUS (exporter HTTP embutido)
    # ============================================
    # Sobe um servidor HTTP separado expondo /metrics no formato Prometheus.
    # Grafana/Prometheus fazem scrape nessa URL.
    METRICS_ENABLED: bool = _env_bool("TRADING_BOT_METRICS_ENABLED", True)
    METRICS_HOST: str = os.getenv("TRADING_BOT_METRICS_HOST", "127.0.0.1").strip() or "127.0.0.1"
    METRICS_PORT: int = _env_int("TRADING_BOT_METRICS_PORT", 9090)

    # ============================================
    # AJUSTE AUTOMÁTICO DE CAPITAL (DEPÓSITO/SAQUE)
    # ============================================
    # Quando detectar TRANSFER na conta Futures, ajusta o capital base
    # usado no cálculo de risco global.
    CAPITAL_TRANSFER_DETECTION_ENABLED: bool = True

    # Intervalo de checagem de movimentações de capital (depósito/saque).
    # Mantido separado do loop principal para reagir mais rápido a aportes.
    CAPITAL_TRANSFER_CHECK_INTERVAL_SECONDS: int = _env_int(
        "TRADING_BOT_CAPITAL_TRANSFER_CHECK_INTERVAL_SECONDS",
        60,
    )

    # Ignora transferências muito pequenas (ruído)
    CAPITAL_TRANSFER_MIN_ABS_USDT: float = 1.0

    # Quantidade máxima de IDs de transferências mantidos para deduplicação
    CAPITAL_TRANSFER_TRACKED_IDS_LIMIT: int = 500

    # Fator para marcar "overrun" de loop (ex: 1.5 = 150% do alvo do loop)
    LOOP_OVERRUN_FACTOR: float = 1.5
    
    def __post_init__(self):
        """Inicializa valores padrão que dependem de listas"""
        # Normaliza ambiente
        env = str(self.APP_ENV or "prod").strip().lower()
        env_aliases = {
            "production": "prod",
            "prd": "prod",
            "dev": "dev",
            "development": "dev",
            "stage": "staging",
        }
        self.APP_ENV = env_aliases.get(env, env)

        # Define nível de log padrão por ambiente (se não vier do env var)
        if not self.LOG_LEVEL:
            default_levels = {
                "dev": "DEBUG",
                "staging": "INFO",
                "prod": "INFO",
                "test": "WARNING",
            }
            self.LOG_LEVEL = default_levels.get(self.APP_ENV, "INFO")
        self.LOG_LEVEL = str(self.LOG_LEVEL).upper()

        # Resolve diretório runtime e nomes de arquivos por ambiente
        project_root = Path(__file__).resolve().parents[2]
        runtime_dir = Path(self.RUNTIME_DIR).expanduser()
        if not runtime_dir.is_absolute():
            runtime_dir = project_root / runtime_dir
        runtime_dir.mkdir(parents=True, exist_ok=True)

        # Resolve rede ativa: env var > arquivo persistido > default testnet
        active_env_file = runtime_dir / "active_environment.txt"
        env_override = os.getenv("TRADING_BOT_ENVIRONMENT", "").strip().lower()
        persisted_env = ""
        if active_env_file.exists():
            try:
                persisted_env = active_env_file.read_text(encoding="utf-8").strip().lower()
            except OSError:
                persisted_env = ""

        if env_override in {"mainnet", "testnet"}:
            self.ENVIRONMENT = env_override
        elif persisted_env in {"mainnet", "testnet"}:
            self.ENVIRONMENT = persisted_env
        else:
            self.ENVIRONMENT = "testnet"

        env_suffix = f"{self.APP_ENV or 'prod'}.{self.ENVIRONMENT}"
        if not self.STATE_FILE_NAME:
            self.STATE_FILE_NAME = f"bot_state.{env_suffix}.json"
        if not self.LOCK_FILE_NAME:
            # Lock de motor da CONTA (um por RUNTIME_DIR), não por rede/APP_ENV: o standby do deploy espera
            # neste arquivo, e um nome que mudasse entre versões deixaria duas cópias operando a mesma conta.
            self.LOCK_FILE_NAME = "engine.lock"
        if not self.LOG_FILE_NAME:
            self.LOG_FILE_NAME = f"trading_bot.{env_suffix}.log"
        if not self.TRADE_DB_NAME:
            self.TRADE_DB_NAME = f"trades.{env_suffix}.db"

        self.PROJECT_ROOT = str(project_root)
        self.RUNTIME_DIR = str(runtime_dir)
        self.STATE_FILE_PATH = str(runtime_dir / self.STATE_FILE_NAME)
        self.LOCK_FILE_PATH = str(runtime_dir / self.LOCK_FILE_NAME)
        self.LOG_FILE_PATH = str(runtime_dir / self.LOG_FILE_NAME)
        self.TRADE_DB_PATH = str(runtime_dir / self.TRADE_DB_NAME)
        self.ACTIVE_ENV_FILE_PATH = str(active_env_file)

        # Pares FIXOS - VAZIO = todos serão dinâmicos
        if self.FIXED_PAIRS is None:
            self.FIXED_PAIRS = []  # Nenhum par fixo, todos dinâmicos

        # Override de pares fixos do primário (env, separados por vírgula).
        # Pina o universo do perfil trend_signal mesmo em modo Binance.
        if self.FIXED_PRIMARY_PAIRS is None:
            _raw_fixed = os.getenv("TRADING_BOT_FIXED_PRIMARY_PAIRS", "").strip()
            self.FIXED_PRIMARY_PAIRS = self.normalize_pair_list(
                [p.strip() for p in _raw_fixed.split(",") if p.strip()]
            ) if _raw_fixed else []

        # Whitelist do universo de seleção dinâmica (env, separados por vírgula).
        if self.BINANCE_UNIVERSE_WHITELIST is None:
            _raw_uni = os.getenv("TRADING_BOT_BINANCE_UNIVERSE_WHITELIST", "").strip()
            self.BINANCE_UNIVERSE_WHITELIST = self.normalize_pair_list(
                [p.strip() for p in _raw_uni.split(",") if p.strip()]
            ) if _raw_uni else []

        if self.DONCHIAN_UNIVERSE_CORE is None:
            _raw_core = os.getenv("TRADING_BOT_DONCHIAN_UNIVERSE_CORE", "BTCUSDT,ETHUSDT,BNBUSDT").strip()
            self.DONCHIAN_UNIVERSE_CORE = self.normalize_pair_list(
                [p.strip() for p in _raw_core.split(",") if p.strip()]
            ) if _raw_core else []

        if self.MARTINGALE_PAIRS is None:
            _raw_mg = os.getenv("TRADING_BOT_MARTINGALE_PAIRS", "ADAUSDT").strip()
            self.MARTINGALE_PAIRS = self.normalize_pair_list(
                [p.strip() for p in _raw_mg.split(",") if p.strip()]
            )[: self.MARTINGALE_MAX_PAIRS] if _raw_mg else []
        if self.MARTINGALE_DRAIN_PAIRS is None:
            _raw_dr = os.getenv("TRADING_BOT_MARTINGALE_DRAIN_PAIRS", "").strip()
            self.MARTINGALE_DRAIN_PAIRS = self.normalize_pair_list([p.strip() for p in _raw_dr.split(",")]) if _raw_dr else []
        self.MARTINGALE_PORTFOLIO_STOP_PERCENT = min(25.0, max(5.0, float(self.MARTINGALE_PORTFOLIO_STOP_PERCENT)))
        self.MARTINGALE_TARGET_ORDER_NEAR_PERCENT = min(0.8, max(0.05, float(self.MARTINGALE_TARGET_ORDER_NEAR_PERCENT)))
        self.MARTINGALE_TARGET_ORDER_WAIT_SECONDS = min(30.0, max(0.0, float(self.MARTINGALE_TARGET_ORDER_WAIT_SECONDS)))

        # Pares desabilitados por padrão (safety). Ver bot.py: disabled_pairs é
        # UNIÃO config ∪ state, então este default não é desfeito por state antigo.
        if self.DISABLED_PAIRS is None:
            # BTCUSDT religado em 23/06 (user): par mais líquido, bom p/ trend-pullback.
            # O erro -4164 (min-notional, conta pequena) é tratado pelo
            # _round_qty_for_min_notional (#133) — BTC sai no mínimo (~$100).
            # BNBUSDT esteve off de 2026-06-18 (4× LONG stop-out c/ slippage no
            # pullback mainnet) até 2026-10-31, religado pelo user p/ o Donchian.
            # RIVER/SIGN delistados.
            self.DISABLED_PAIRS = ["RIVERUSDT", "SIGNUSDT"]
        if self.PAIR_BLACKLIST is None:
            _raw_bl = os.getenv("TRADING_BOT_PAIR_BLACKLIST", "").strip()
            self.PAIR_BLACKLIST = self.normalize_pair_list([p.strip() for p in _raw_bl.split(",")]) if _raw_bl else []
        # blacklist também vale pras estratégias antigas (pullback/Donchian), que filtram por DISABLED_PAIRS
        self.DISABLED_PAIRS = self.normalize_pair_list(list(self.DISABLED_PAIRS) + list(self.PAIR_BLACKLIST))

        # Buckets do alerta de drawdown intraday — % do capital, ordem crescente.
        if self.DRAWDOWN_ALERT_BUCKETS_PERCENT is None:
            self.DRAWDOWN_ALERT_BUCKETS_PERCENT = [3.0, 5.0, 8.0, 12.0]
        else:
            try:
                self.DRAWDOWN_ALERT_BUCKETS_PERCENT = sorted(
                    {float(x) for x in self.DRAWDOWN_ALERT_BUCKETS_PERCENT if float(x) > 0}
                )
            except (TypeError, ValueError):
                self.DRAWDOWN_ALERT_BUCKETS_PERCENT = [3.0, 5.0, 8.0, 12.0]
        
        # ============================================
        # ESTRATÉGIA BINANCE PADRÃO
        # ============================================
        # Faixas: (capital_min, capital_max, order_size, stop_loss_value, num_coins)
        if self.BINANCE_STRATEGY_TIERS is None:
            self.BINANCE_STRATEGY_TIERS = [
                # (capital_min, capital_max, order_size, stop_loss_value, num_coins)
                # order_size escala com capital para que ganhos cresçam proporcionalmente.
                # notional = order_size × leverage(20). stop_loss = order_size × 60.
                # margem total ≈ 15–21% do capital (conservador).
                # num_coins segue a escala do PDF (Estratégia Padrão): 1 par em
                # bancas pequenas, subindo até 12. order_size/stop_loss são moot
                # com USE_RISK_BASED_SIZING (o sizing por risco sobrescreve).
                (90,    200,    3,    180,   1),   # PDF 90-150 → 1 moeda
                (200,   350,    6,    360,   3),   # 6→3 (21/06): pares extras sangravam (AVAX/BCH/AAVE/SUI/SAND net -7)
                (350,   500,    9,    540,   3),   # revertido p/ 3 junto (mantém monotonicidade)
                (500,   750,    15,   900,   3),   # revertido p/ 3 junto
                (750,   1000,   20,   1200,  3),   # revertido p/ 3 junto
                (1000,  1500,   30,   1800,  6),   # PDF 1000   → 6
                (1500,  2500,   45,   2700,  9),   # PDF 2000   → 9
                (2500,  4000,   60,   3600,  9),   # PDF 3000   → 9
                (4000,  6000,   80,   4800,  10),  # PDF 4000   → 10
                (6000,  9000,   100,  6000,  11),  # PDF 6000-7000 → 11
                (9000,  15000,  120,  7200,  12),  # PDF 9000-10000 → 12
                (15000, 999999, 150,  9000,  12),  # PDF teto → 12
            ]
        
        # Universo de moedas PERMITIDAS pela estratégia Binance.
        # Agora é atualizado dinamicamente a partir dos pares tradáveis na Binance Futures.
        # Mantemos vazio aqui para ser populado após conexão com a exchange.
        if self.BINANCE_COIN_LIST is None:
            self.BINANCE_COIN_LIST = []
        self.BINANCE_COIN_LIST = self.normalize_pair_list(self.BINANCE_COIN_LIST)

        # Pares de trading - usa BINANCE_COIN_LIST se estratégia Binance ativa
        # Será sobrescrito no setup_exchange() com a quantidade correta baseada no capital
        if self.TRADING_PAIRS is None:
            if self.USE_BINANCE_STRATEGY:
                # Antes da conexão, pode estar vazio. setup_exchange() buscará os pares na Binance.
                self.TRADING_PAIRS = self.get_enabled_binance_coin_list()[:3]
            else:
                # Lista padrão para seleção automática
                self.TRADING_PAIRS = [
                    "BNBUSDT",
                    "SOLUSDT",
                    "XRPUSDT",
                    "DOGEUSDT",
                    "ADAUSDT",
                ]
        self.FIXED_PAIRS = self.filter_disabled_pairs(self.FIXED_PAIRS)
        self.TRADING_PAIRS = self.filter_disabled_pairs(self.TRADING_PAIRS)

        # Perfis de estratégia (mantém compatibilidade com TRADING_PAIRS legado)
        if self.STRATEGY_PROFILES is None:
            self.STRATEGY_PROFILES = [
                {
                    "name": "trend_strong",
                    "enabled": True,
                    "strategy_type": "trend_signal",
                    "entry_mode": "strong_only",
                    # pairs vazio = seleção automática pela Binance (top N por score)
                    "pairs": [],
                    "max_pairs": 10,
                    # SL/TP dinâmicos ancorados em ATR (multiplier 1.5x em
                    # strategy.calculate_stop_loss_take_profit). Janela do cap
                    # permite o ATR respirar entre par calmo (BTC) e altcoin
                    # volátil. RR target 3.0 ("corda longa", 2026-05-29): casa
                    # com o trailing largo pra deixar os vencedores correrem
                    # (TP fixo senta mais longe).
                    # Piso 1.0% (antes 0.15): a banda 0.15-0.80 grampeava stops
                    # de ruído (mainnet 06-17: 11/11 perdas foram stop-out, várias
                    # a 0.23-0.51%); os únicos ganhos vieram com stop ≥1.4% (rota
                    # estrutural). Sizing é risk-based (RISK_PER_TRADE_PCT), então
                    # stop mais largo encolhe a posição e mantém o risco em $ por
                    # trade constante — só corta o whipsaw. TP escala junto; cap
                    # 4.50% acompanha SL_max 1.50 × 3 = 4.50 (a rota estrutural
                    # não tem teto de TP). Ajustado 2026-06-18.
                    "risk_profile": {
                        "stop_loss_min_percent": 1.0,
                        "stop_loss_max_percent": 1.5,
                        "take_profit_min_percent": 0.30,
                        "take_profit_max_percent": 4.50,
                        "risk_reward_target": 3.0,
                    },
                },
                {
                    "name": "range_scalp_v1",
                    "enabled": False,
                    "strategy_type": "range_scalping",
                    "entry_mode": "strong_only",
                    "pairs": ["DOGEUSDT", "XRPUSDT", "POLUSDT", "LTCUSDT", "LINKUSDT", "DOTUSDT", "BNBUSDT"],
                },
            ]
        self.STRATEGY_PROFILES = self._normalize_strategy_profiles(self.STRATEGY_PROFILES)
        strategy_pairs = []
        for profile in self.get_enabled_strategy_profiles():
            strategy_pairs.extend(profile.get("pairs", []))
        if strategy_pairs:
            self.TRADING_PAIRS = self.filter_disabled_pairs(strategy_pairs)
        
        # Pesos para seleção de pares (ordem de prioridade)
        if self.PAIR_SELECTION_WEIGHTS is None:
            self.PAIR_SELECTION_WEIGHTS = {
                'spread': 35,        # Spread baixo (custo de execução)
                'volume': 30,        # Volume 24h (liquidez)
                'volatility': 10,    # Volatilidade (evita excesso de ruído)
                'trend': 20,         # Força da tendência via ADX (prioriza continuidade)
                'funding': 5,        # Funding (quase irrelevante no scalp)
                'rvol': 10,          # Volume relativo (fluxo entrando agora)
            }
    
    # ============================================
    # Credenciais ativas (derivadas de ENVIRONMENT)
    # ============================================
    @property
    def API_KEY(self) -> str:
        """Retorna a API key da rede ativa (mainnet ou testnet)."""
        if self.ENVIRONMENT == "mainnet":
            return self.MAINNET_API_KEY
        return self.TESTNET_API_KEY

    @property
    def API_SECRET(self) -> str:
        """Retorna o secret da rede ativa (mainnet ou testnet)."""
        if self.ENVIRONMENT == "mainnet":
            return self.MAINNET_API_SECRET
        return self.TESTNET_API_SECRET

    @property
    def USE_TESTNET(self) -> bool:
        """True se a rede ativa for testnet (derivado de ENVIRONMENT)."""
        return self.ENVIRONMENT != "mainnet"

    @property
    def SIGNALS_FROM_MAINNET(self) -> bool:
        """True quando o bot roda em testnet e os sinais usam dados da mainnet."""
        return self.USE_TESTNET and self.SIGNAL_DATA_SOURCE == "mainnet"

    def has_credentials_for(self, environment: str) -> bool:
        """Verifica se há credenciais configuradas para a rede dada."""
        env = str(environment or "").strip().lower()
        if env == "mainnet":
            return bool(self.MAINNET_API_KEY and self.MAINNET_API_SECRET)
        if env == "testnet":
            return bool(self.TESTNET_API_KEY and self.TESTNET_API_SECRET)
        return False

    def persist_active_environment(self) -> None:
        """Grava a rede ativa em disco para sobreviver a restart."""
        if not self.ACTIVE_ENV_FILE_PATH:
            return
        try:
            Path(self.ACTIVE_ENV_FILE_PATH).write_text(
                self.ENVIRONMENT, encoding="utf-8"
            )
        except OSError as exc:
            logger.warning(
                f"⚠️ Falha ao persistir ambiente ativo em {self.ACTIVE_ENV_FILE_PATH}: {exc}"
            )

    def get_binance_strategy_for_capital(self, capital: float) -> dict:
        """
        Retorna a configuração da estratégia Binance para o capital atual.
        
        Args:
            capital: Saldo atual em USDT
            
        Returns:
            dict com: order_size, stop_loss, num_coins, coins
        """
        # Piso: bancas pequenas caem em tier de 1 moeda; o piso garante o mínimo.
        floor = max(0, int(getattr(self, "BINANCE_MIN_NUM_COINS", 0) or 0))

        # Encontra a faixa correta
        for tier in self.BINANCE_STRATEGY_TIERS:
            min_cap, max_cap, order_size, stop_loss, num_coins = tier
            if min_cap <= capital < max_cap:
                num_coins = max(num_coins, floor)
                # Seleciona as primeiras N moedas da lista
                coins = self.get_enabled_binance_coin_list()[:num_coins]
                return {
                    'capital_range': f"${min_cap}-${max_cap}",
                    'order_size': order_size,
                    'stop_loss': stop_loss,
                    'num_coins': num_coins,
                    'coins': coins
                }

        # Se não encontrar faixa (capital muito baixo), usa a primeira
        tier = self.BINANCE_STRATEGY_TIERS[0]
        min_cap, max_cap, order_size, stop_loss, num_coins = tier
        num_coins = max(num_coins, floor)
        coins = self.get_enabled_binance_coin_list()[:num_coins]
        return {
            'capital_range': f"${min_cap}-${max_cap}",
            'order_size': order_size,
            'stop_loss': stop_loss,
            'num_coins': num_coins,
            'coins': coins
        }

    @staticmethod
    def normalize_pair_symbol(symbol: str) -> str:
        """Normaliza símbolo para o padrão XXXUSDT."""
        token = str(symbol or "").strip().upper().strip(",;")
        token = token.replace("/", "").replace("-", "").replace("_", "")
        if not token:
            return ""
        if token.endswith("USDT"):
            return token
        return f"{token}USDT"

    def normalize_pair_list(self, pairs: List[str]) -> List[str]:
        """Normaliza e deduplica lista de símbolos preservando ordem."""
        normalized = []
        seen = set()
        for raw_symbol in pairs or []:
            symbol = self.normalize_pair_symbol(raw_symbol)
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            normalized.append(symbol)
        return normalized

    def get_disabled_pairs_set(self) -> set:
        """Retorna pares desabilitados em um set para lookup rápido."""
        return set(self.normalize_pair_list(getattr(self, "DISABLED_PAIRS", []) or []))

    def is_pair_disabled(self, symbol: str) -> bool:
        """Retorna True se o par estiver desabilitado."""
        normalized = self.normalize_pair_symbol(symbol)
        return bool(normalized) and normalized in self.get_disabled_pairs_set()

    def filter_disabled_pairs(self, pairs: List[str]) -> List[str]:
        """Remove pares desabilitados de uma lista, preservando ordem."""
        disabled = self.get_disabled_pairs_set()
        filtered = []
        seen = set()
        for raw_symbol in pairs or []:
            symbol = self.normalize_pair_symbol(raw_symbol)
            if not symbol or symbol in disabled or symbol in seen:
                continue
            seen.add(symbol)
            filtered.append(symbol)
        return filtered

    def get_enabled_binance_coin_list(self) -> List[str]:
        """Retorna lista Binance com pares habilitados."""
        return self.filter_disabled_pairs(self.BINANCE_COIN_LIST or [])

    @staticmethod
    def _normalize_entry_mode(mode: str) -> str:
        """Normaliza modo de entrada por estratégia."""
        token = str(mode or "").strip().lower()
        if token in {"standard", "normal", "full"}:
            return "standard"
        return "strong_only"

    @staticmethod
    def _normalize_strategy_type(strategy_type: str) -> str:
        """Normaliza tipo de estratégia por perfil."""
        token = str(strategy_type or "").strip().lower()
        if token in {"range_scalping", "range", "scalping", "range_scalp"}:
            return "range_scalping"
        return "trend_signal"

    @staticmethod
    def _normalize_trend_risk_profile(risk_profile: dict | None) -> dict:
        """Normaliza limites de risco/retorno para perfis trend_signal."""
        source = risk_profile if isinstance(risk_profile, dict) else {}

        def _to_float(*keys: str, default: float) -> float:
            for key in keys:
                if key in source:
                    try:
                        return float(source.get(key))
                    except (TypeError, ValueError):
                        break
            return float(default)

        stop_loss_min = _to_float("stop_loss_min_percent", "stop_loss_percent_min", default=0.15)
        stop_loss_max = _to_float("stop_loss_max_percent", "stop_loss_percent_max", default=0.80)
        take_profit_min = _to_float("take_profit_min_percent", "take_profit_percent_min", default=0.30)
        take_profit_max = _to_float("take_profit_max_percent", "take_profit_percent_max", default=2.50)
        rr_target = _to_float("risk_reward_target", "risk_reward_ratio", default=2.0)

        stop_loss_min = max(0.05, stop_loss_min)
        stop_loss_max = max(stop_loss_min, stop_loss_max)
        take_profit_min = max(0.05, take_profit_min)
        take_profit_max = max(take_profit_min, take_profit_max)
        rr_target = max(1.0, rr_target)

        return {
            "stop_loss_min_percent": round(stop_loss_min, 4),
            "stop_loss_max_percent": round(stop_loss_max, 4),
            "take_profit_min_percent": round(take_profit_min, 4),
            "take_profit_max_percent": round(take_profit_max, 4),
            "risk_reward_target": round(rr_target, 4),
        }

    def _normalize_strategy_profiles(self, profiles: list | None) -> List[dict]:
        """Normaliza perfis de estratégia preservando ordem e sem sobreposição de pares."""
        source = profiles if isinstance(profiles, list) and profiles else [
            {
                "name": "primary",
                "enabled": True,
                "strategy_type": "trend_signal",
                "entry_mode": "strong_only",
                "pairs": list(self.TRADING_PAIRS),
            }
        ]

        normalized_profiles: List[dict] = []
        used_pairs = set()

        for index, raw_profile in enumerate(source, start=1):
            if not isinstance(raw_profile, dict):
                continue

            name = str(raw_profile.get("name") or f"strategy_{index}").strip() or f"strategy_{index}"
            enabled = bool(raw_profile.get("enabled", True))
            strategy_type = self._normalize_strategy_type(raw_profile.get("strategy_type", "trend_signal"))
            entry_mode = self._normalize_entry_mode(raw_profile.get("entry_mode", "strong_only"))
            pairs = self.filter_disabled_pairs(raw_profile.get("pairs", []))
            risk_profile = {}
            if strategy_type == "trend_signal" and raw_profile.get("risk_profile") is not None:
                risk_profile = self._normalize_trend_risk_profile(raw_profile.get("risk_profile"))

            unique_pairs = []
            for symbol in pairs:
                if enabled and symbol in used_pairs:
                    logger.warning(
                        "⚠️ Par %s duplicado em STRATEGY_PROFILES. Mantendo apenas a primeira ocorrência.",
                        symbol,
                    )
                    continue
                if enabled:
                    used_pairs.add(symbol)
                unique_pairs.append(symbol)

            normalized_profile = {
                "name": name,
                "enabled": enabled,
                "strategy_type": strategy_type,
                "entry_mode": entry_mode,
                "pairs": unique_pairs,
            }
            if risk_profile:
                normalized_profile["risk_profile"] = risk_profile
            normalized_profiles.append(normalized_profile)

        enabled_profiles = [profile for profile in normalized_profiles if profile.get("enabled", True)]
        if not enabled_profiles:
            fallback_pairs = self.filter_disabled_pairs(self.TRADING_PAIRS)
            normalized_profiles = [
                {
                    "name": "primary",
                    "enabled": True,
                    "strategy_type": "trend_signal",
                    "entry_mode": "strong_only",
                    "pairs": fallback_pairs,
                }
            ]

        return normalized_profiles

    def get_enabled_strategy_profiles(self) -> List[dict]:
        """Retorna apenas perfis de estratégia habilitados.

        Quando FIXED_PRIMARY_PAIRS está configurado, pina o universo do perfil
        primário (1º habilitado) nesses pares e remove max_pairs — de forma
        idempotente e em TODO consumidor (loop de análise, refresh, sync),
        vencendo inclusive os pares persistidos no state.
        """
        profiles = list(getattr(self, "STRATEGY_PROFILES", []) or [])
        enabled = [profile for profile in profiles if bool(profile.get("enabled", True))]
        fixed_primary = list(getattr(self, "FIXED_PRIMARY_PAIRS", []) or [])
        if fixed_primary and enabled:
            enabled[0]["pairs"] = list(fixed_primary)
            enabled[0].pop("max_pairs", None)
        return enabled
    
    def validate(self) -> bool:
        """
        Valida se as configurações fazem sentido.
        Retorna True se tudo estiver ok.
        """
        errors = []
        
        if self.LEVERAGE > 20:
            errors.append("⚠️  ALERTA: Alavancagem acima de 20x é muito arriscada!")
        
        if self.MAX_POSITION_PERCENT > 0.10:
            errors.append("⚠️  ALERTA: Posição maior que 10% do capital é arriscada!")
        
        if self.STOP_LOSS_PERCENT > 50:
            errors.append("⚠️  ALERTA: Stop Loss muito alto, considere reduzir!")
        
        if len(self.TRADING_PAIRS) > self.MAX_TRADING_PAIRS:
            errors.append(f"⚠️  ALERTA: Mais de {self.MAX_TRADING_PAIRS} pares configurados!")

        strategy_profiles = self.get_enabled_strategy_profiles()
        if not strategy_profiles:
            errors.append("⚠️  ALERTA: Nenhum perfil habilitado em STRATEGY_PROFILES.")
        else:
            pair_owner = {}
            for profile in strategy_profiles:
                profile_name = str(profile.get("name") or "strategy").strip()
                strategy_type = self._normalize_strategy_type(profile.get("strategy_type", "trend_signal"))
                if strategy_type not in {"trend_signal", "range_scalping"}:
                    errors.append(f"⚠️  ALERTA: strategy_type inválido em {profile_name}: {strategy_type}")
                entry_mode = self._normalize_entry_mode(profile.get("entry_mode", "strong_only"))
                if entry_mode not in {"strong_only", "standard"}:
                    errors.append(f"⚠️  ALERTA: entry_mode inválido em {profile_name}: {entry_mode}")
                if profile.get("risk_profile") is not None:
                    if strategy_type != "trend_signal":
                        errors.append(
                            f"⚠️  ALERTA: risk_profile só é suportado para trend_signal ({profile_name})."
                        )
                    else:
                        self._normalize_trend_risk_profile(profile.get("risk_profile"))
                profile_pairs = self.normalize_pair_list(profile.get("pairs", []))
                dynamic_profile_allowed_empty = (
                    strategy_type == "trend_signal" and
                    bool(self.USE_BINANCE_STRATEGY)
                )
                if not profile_pairs and not dynamic_profile_allowed_empty:
                    errors.append(f"⚠️  ALERTA: Perfil {profile_name} está sem pares atribuídos.")
                for symbol in profile_pairs:
                    previous_owner = pair_owner.get(symbol)
                    if previous_owner and previous_owner != profile_name:
                        errors.append(
                            f"⚠️  ALERTA: Par {symbol} está duplicado em perfis ({previous_owner} e {profile_name})."
                        )
                    pair_owner[symbol] = profile_name

        valid_log_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if self.LOG_LEVEL not in valid_log_levels:
            errors.append(
                f"⚠️  ALERTA: LOG_LEVEL inválido ({self.LOG_LEVEL}). Use: {sorted(valid_log_levels)}"
            )

        if not self.RUNTIME_DIR:
            errors.append("⚠️  ALERTA: RUNTIME_DIR não pode ser vazio!")

        if self.ENVIRONMENT not in {"mainnet", "testnet"}:
            errors.append(
                f"⚠️  ALERTA: ENVIRONMENT inválido ({self.ENVIRONMENT!r}). Use 'mainnet' ou 'testnet'."
            )

        if self.SIGNAL_DATA_SOURCE not in {"exchange", "mainnet"}:
            errors.append(
                f"⚠️  ALERTA: SIGNAL_DATA_SOURCE inválido ({self.SIGNAL_DATA_SOURCE!r}). "
                "Use 'exchange' ou 'mainnet'."
            )

        if self.STRATEGY not in {"pullback", "donchian_4h", "martingale_hedge"}:
            errors.append(
                f"⚠️  ALERTA: STRATEGY inválida ({self.STRATEGY!r}). "
                "Use 'pullback', 'donchian_4h' ou 'martingale_hedge'."
            )

        if self.EXCHANGE not in {"binance", "okx", "bitget"}:
            errors.append(f"⚠️  ALERTA: EXCHANGE inválida ({self.EXCHANGE!r}). Use 'binance', 'okx' ou 'bitget'.")
        elif self.EXCHANGE == "bitget":
            if not (self.BITGET_API_KEY and self.BITGET_API_SECRET and self.BITGET_PASSPHRASE):
                errors.append(
                    "⚠️  ALERTA: Credenciais da Bitget não configuradas. "
                    "Defina BITGET_API_KEY, BITGET_API_SECRET e BITGET_PASSPHRASE no .env."
                )
        elif self.EXCHANGE == "okx":
            if not (self.OKX_API_KEY and self.OKX_API_SECRET and self.OKX_PASSPHRASE):
                errors.append(
                    "⚠️  ALERTA: Credenciais da OKX não configuradas. "
                    "Defina OKX_API_KEY, OKX_API_SECRET e OKX_PASSPHRASE no .env."
                )
        elif not self.API_KEY or not self.API_SECRET:
            prefix = (self.ENVIRONMENT or "testnet").upper()
            errors.append(
                f"⚠️  ALERTA: Credenciais da Binance não configuradas para {prefix}. "
                f"Defina BINANCE_{prefix}_API_KEY e BINANCE_{prefix}_API_SECRET no .env."
            )

        if self.TELEGRAM_ENABLED and (not self.TELEGRAM_TOKEN or not self.TELEGRAM_CHAT_ID):
            errors.append(
                "⚠️  ALERTA: Telegram ativo, mas TELEGRAM_TOKEN/TELEGRAM_CHAT_ID não configurados."
            )

        if self.CHECK_INTERVAL < 1:
            errors.append("⚠️  ALERTA: CHECK_INTERVAL deve ser >= 1 segundo!")

        if self.POSITION_MONITOR_INTERVAL < 1:
            errors.append("⚠️  ALERTA: POSITION_MONITOR_INTERVAL deve ser >= 1 segundo!")

        if self.ANALYSIS_SYMBOL_DELAY <= 0:
            errors.append("⚠️  ALERTA: ANALYSIS_SYMBOL_DELAY deve ser > 0 segundo!")

        if self.API_RETRY_ATTEMPTS < 1:
            errors.append("⚠️  ALERTA: API_RETRY_ATTEMPTS deve ser >= 1!")

        if self.API_RETRY_BASE_DELAY <= 0:
            errors.append("⚠️  ALERTA: API_RETRY_BASE_DELAY deve ser > 0!")

        if self.API_RETRY_MAX_DELAY < self.API_RETRY_BASE_DELAY:
            errors.append("⚠️  ALERTA: API_RETRY_MAX_DELAY deve ser >= API_RETRY_BASE_DELAY!")

        if self.API_RETRY_JITTER < 0:
            errors.append("⚠️  ALERTA: API_RETRY_JITTER deve ser >= 0!")

        if self.API_RETRY_STATS_INTERVAL_SECONDS <= 0:
            errors.append("⚠️  ALERTA: API_RETRY_STATS_INTERVAL_SECONDS deve ser > 0!")

        if self.API_HEALTH_TELEGRAM_INTERVAL_SECONDS <= 0:
            errors.append("⚠️  ALERTA: API_HEALTH_TELEGRAM_INTERVAL_SECONDS deve ser > 0!")

        if self.API_HEALTH_CRITICAL_COOLDOWN_SECONDS <= 0:
            errors.append("⚠️  ALERTA: API_HEALTH_CRITICAL_COOLDOWN_SECONDS deve ser > 0!")

        if self.DAILY_PERFORMANCE_REPORT_HOUR_BRT < 0 or self.DAILY_PERFORMANCE_REPORT_HOUR_BRT > 23:
            errors.append("⚠️  ALERTA: DAILY_PERFORMANCE_REPORT_HOUR_BRT deve estar entre 0 e 23!")

        if self.DAILY_PERFORMANCE_REPORT_MINUTE_BRT < 0 or self.DAILY_PERFORMANCE_REPORT_MINUTE_BRT > 59:
            errors.append("⚠️  ALERTA: DAILY_PERFORMANCE_REPORT_MINUTE_BRT deve estar entre 0 e 59!")

        if self.DAILY_PERFORMANCE_REPORT_LOOKBACK_HOURS < 1 or self.DAILY_PERFORMANCE_REPORT_LOOKBACK_HOURS > 168:
            errors.append("⚠️  ALERTA: DAILY_PERFORMANCE_REPORT_LOOKBACK_HOURS deve estar entre 1 e 168!")

        if self.SENTIMENT_TIMEFRAME not in {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"}:
            errors.append("⚠️  ALERTA: SENTIMENT_TIMEFRAME inválido!")

        if self.RANGE_SCALP_EARLY_EXIT_TIMEFRAME not in {"1m", "3m", "5m", "15m", "30m", "1h"}:
            errors.append("⚠️  ALERTA: RANGE_SCALP_EARLY_EXIT_TIMEFRAME inválido!")

        if self.TREND_STRONG_EXECUTION_TIMEFRAME not in {"1m", "3m"}:
            errors.append("⚠️  ALERTA: TREND_STRONG_EXECUTION_TIMEFRAME deve ser '1m' ou '3m'!")

        if self.TREND_STRONG_CONFIRM_TIMEFRAME != "5m":
            errors.append("⚠️  ALERTA: TREND_STRONG_CONFIRM_TIMEFRAME deve ser '5m'!")

        if self.TREND_STRONG_CANDLES_LOOKBACK < 220 or self.TREND_STRONG_CANDLES_LOOKBACK > 1000:
            errors.append("⚠️  ALERTA: TREND_STRONG_CANDLES_LOOKBACK deve estar entre 220 e 1000!")

        if self.TREND_STRONG_PULLBACK_TOLERANCE_PERCENT < 0 or self.TREND_STRONG_PULLBACK_TOLERANCE_PERCENT > 2:
            errors.append("⚠️  ALERTA: TREND_STRONG_PULLBACK_TOLERANCE_PERCENT deve estar entre 0 e 2!")

        if not (0 <= self.TREND_STRONG_LONG_RSI_MIN < self.TREND_STRONG_LONG_RSI_MAX <= 100):
            errors.append("⚠️  ALERTA: Faixa RSI LONG do trend_strong é inválida!")

        if not (0 <= self.TREND_STRONG_SHORT_RSI_MIN < self.TREND_STRONG_SHORT_RSI_MAX <= 100):
            errors.append("⚠️  ALERTA: Faixa RSI SHORT do trend_strong é inválida!")

        if self.TREND_STRONG_MIN_VOLUME_RATIO <= 0 or self.TREND_STRONG_MIN_VOLUME_RATIO > 3:
            errors.append("⚠️  ALERTA: TREND_STRONG_MIN_VOLUME_RATIO deve estar entre 0 e 3!")

        if self.SENTIMENT_CANDLES_LOOKBACK < 30 or self.SENTIMENT_CANDLES_LOOKBACK > 1000:
            errors.append("⚠️  ALERTA: SENTIMENT_CANDLES_LOOKBACK deve estar entre 30 e 1000!")

        if self.SENTIMENT_MIN_SCORE < 1 or self.SENTIMENT_MIN_SCORE > 5:
            errors.append("⚠️  ALERTA: SENTIMENT_MIN_SCORE deve estar entre 1 e 5!")

        if self.SENTIMENT_MIN_MOMENTUM_PERCENT < 0 or self.SENTIMENT_MIN_MOMENTUM_PERCENT > 10:
            errors.append("⚠️  ALERTA: SENTIMENT_MIN_MOMENTUM_PERCENT deve estar entre 0 e 10!")

        if self.SENTIMENT_CACHE_SECONDS < 5 or self.SENTIMENT_CACHE_SECONDS > 3600:
            errors.append("⚠️  ALERTA: SENTIMENT_CACHE_SECONDS deve estar entre 5 e 3600!")

        if self.AI_CONSULTIVE_MODE not in {"off", "consultive", "gated"}:
            errors.append("⚠️  ALERTA: TRADING_BOT_AI_MODE deve ser 'off', 'consultive' ou 'gated'!")

        if self.AI_CONSULTIVE_TIMEOUT_SECONDS < 1 or self.AI_CONSULTIVE_TIMEOUT_SECONDS > 60:
            errors.append("⚠️  ALERTA: TRADING_BOT_AI_TIMEOUT_SECONDS deve estar entre 1 e 60!")

        if self.AI_CONSULTIVE_MAX_OUTPUT_TOKENS < 50 or self.AI_CONSULTIVE_MAX_OUTPUT_TOKENS > 4000:
            errors.append("⚠️  ALERTA: TRADING_BOT_AI_MAX_OUTPUT_TOKENS deve estar entre 50 e 4000!")

        if self.AI_CONSULTIVE_REASONING_EFFORT not in {"minimal", "low", "medium", "high"}:
            errors.append("⚠️  ALERTA: TRADING_BOT_AI_REASONING_EFFORT deve ser minimal, low, medium ou high!")

        if self.AI_CONSULTIVE_CACHE_SECONDS < 0 or self.AI_CONSULTIVE_CACHE_SECONDS > 3600:
            errors.append("⚠️  ALERTA: TRADING_BOT_AI_CACHE_SECONDS deve estar entre 0 e 3600!")

        if self.AI_CONSULTIVE_MIN_CONFIDENCE < 0 or self.AI_CONSULTIVE_MIN_CONFIDENCE > 100:
            errors.append("⚠️  ALERTA: TRADING_BOT_AI_MIN_CONFIDENCE deve estar entre 0 e 100!")

        if self.AI_CONSULTIVE_MODE in {"consultive", "gated"}:
            if not self.OPENAI_API_KEY:
                errors.append("⚠️  ALERTA: IA consultiva ativa, mas OPENAI_API_KEY não está configurada!")

        if self.DOUBLE_FIRST_SCOPE not in {"global", "symbol"}:
            errors.append("⚠️  ALERTA: DOUBLE_FIRST_SCOPE deve ser 'global' ou 'symbol'!")

        if self.DOUBLE_FIRST_MULTIPLIER < 1.0 or self.DOUBLE_FIRST_MULTIPLIER > 10.0:
            errors.append("⚠️  ALERTA: DOUBLE_FIRST_MULTIPLIER deve estar entre 1.0 e 10.0!")

        if self.DOUBLE_FIRST_MAX_MARGIN_USDT < 0:
            errors.append("⚠️  ALERTA: DOUBLE_FIRST_MAX_MARGIN_USDT deve ser >= 0!")

        if self.RANGE_SCALP_MIN_RANGE_PERCENT <= 0:
            errors.append("⚠️  ALERTA: RANGE_SCALP_MIN_RANGE_PERCENT deve ser > 0!")

        if self.RANGE_SCALP_MIN_RANGE_MINUTES < 15:
            errors.append("⚠️  ALERTA: RANGE_SCALP_MIN_RANGE_MINUTES deve ser >= 15!")

        if self.RANGE_SCALP_MIN_TOUCHES_PER_SIDE < 1:
            errors.append("⚠️  ALERTA: RANGE_SCALP_MIN_TOUCHES_PER_SIDE deve ser >= 1!")

        if self.RANGE_SCALP_EDGE_ZONE_RATIO <= 0 or self.RANGE_SCALP_EDGE_ZONE_RATIO >= 0.5:
            errors.append("⚠️  ALERTA: RANGE_SCALP_EDGE_ZONE_RATIO deve estar entre 0 e 0.5!")

        if self.RANGE_SCALP_MIN_POSITION_MULTIPLIER <= 0:
            errors.append("⚠️  ALERTA: RANGE_SCALP_MIN_POSITION_MULTIPLIER deve ser > 0!")

        if self.RANGE_SCALP_MAX_POSITION_MULTIPLIER < self.RANGE_SCALP_MIN_POSITION_MULTIPLIER:
            errors.append(
                "⚠️  ALERTA: RANGE_SCALP_MAX_POSITION_MULTIPLIER deve ser >= RANGE_SCALP_MIN_POSITION_MULTIPLIER!"
            )

        if self.METRICS_ENABLED and (self.METRICS_PORT < 1 or self.METRICS_PORT > 65535):
            errors.append("⚠️  ALERTA: METRICS_PORT deve estar entre 1 e 65535!")

        if self.CAPITAL_TRANSFER_MIN_ABS_USDT < 0:
            errors.append("⚠️  ALERTA: CAPITAL_TRANSFER_MIN_ABS_USDT deve ser >= 0!")

        if self.CAPITAL_TRANSFER_CHECK_INTERVAL_SECONDS < 5:
            errors.append("⚠️  ALERTA: CAPITAL_TRANSFER_CHECK_INTERVAL_SECONDS deve ser >= 5 segundos!")

        if self.CAPITAL_TRANSFER_TRACKED_IDS_LIMIT < 100:
            errors.append("⚠️  ALERTA: CAPITAL_TRANSFER_TRACKED_IDS_LIMIT deve ser >= 100!")

        if self.LOOP_OVERRUN_FACTOR < 1.0:
            errors.append("⚠️  ALERTA: LOOP_OVERRUN_FACTOR deve ser >= 1.0!")

        # Breakeven lock no trailing pina o stop em ~+0.15% (taker 0.05% × 2 + 0.05%
        # de margem) até o pico subir DISTANCE acima disso. Se ACTIVATION < DISTANCE
        # + 0.15%, o trailing ativa mas o stop já nasce achatado contra o breakeven,
        # fechando a posição em micro-retração sem trailing efetivo.
        if self.USE_TRAILING_STOP:
            fee_floor_pct = 0.15
            min_activation = self.TRAILING_DISTANCE_PERCENT + fee_floor_pct
            if self.TRAILING_ACTIVATION_PERCENT < min_activation:
                errors.append(
                    f"⚠️  ALERTA: TRAILING_ACTIVATION_PERCENT ({self.TRAILING_ACTIVATION_PERCENT:.2f}%) "
                    f"é menor que TRAILING_DISTANCE_PERCENT + ~0.15% fee_floor ({min_activation:.2f}%). "
                    "O breakeven lock vai pinar o stop em ~+0.15% da entrada e o trailing "
                    "nunca vai respirar. Aumente ACTIVATION ou diminua DISTANCE."
                )

        for error in errors:
            logger.warning(error)

        return len(errors) == 0


_EXCHANGE_NAMES = {"okx": "OKX"}


def exchange_label(cfg, with_network: bool = False) -> str:
    """Nome da exchange para textos de UI ("Bitget"); with_network acrescenta a rede
    ("Bitget demo", "Binance testnet"). Aceita qualquer objeto com EXCHANGE (ex.: mocks)."""
    ex = getattr(cfg, "EXCHANGE", "binance")
    ex = ex.lower() if isinstance(ex, str) and ex else "binance"
    name = _EXCHANGE_NAMES.get(ex, ex.capitalize())
    if not with_network:
        return name
    if ex == "binance":
        return f"{name} {getattr(cfg, 'ENVIRONMENT', '') or 'testnet'}"
    return f"{name} demo" if getattr(cfg, f"{ex.upper()}_DEMO", False) is True else name


def exchange_badge(cfg) -> str:
    """Prefixo das mensagens do Telegram: 🧪 em testnet/demo, 🌐 com dinheiro real."""
    label = exchange_label(cfg, with_network=True)
    if label.startswith("Binance"):
        real = str(getattr(cfg, "ENVIRONMENT", "")).lower() == "mainnet"
    else:
        real = not label.endswith(" demo")
    return f"{'🌐' if real else '🧪'} <b>[{label}]</b>"


# Instância global de configuração
config = TradingConfig()
