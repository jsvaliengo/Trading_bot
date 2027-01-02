"""
Plataforma (fase 1): tabelas `users` e `accounts` em runtime/platform.db.

Hoje só existe o usuário 1 / conta 1, populados a partir do .env (seed idempotente no
boot do dashboard). O login lê a senha com hash daqui; as chaves da exchange ficam
cifradas (Fernet, chave derivada de TRADING_BOT_PLATFORM_SECRET ou, na falta, de
DASHBOARD_SECRET_KEY). Nenhuma tela de cadastro ainda — ver docs/PLATAFORMA.md.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from cryptography.fernet import Fernet, InvalidToken
from werkzeug.security import check_password_hash, generate_password_hash

logger = logging.getLogger(__name__)

ENVIRONMENTS = ("demo", "prod")
LAYOUTS = ("mesa", "orbita")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    active INTEGER NOT NULL DEFAULT 1,
    totp_secret_enc TEXT,
    totp_enabled INTEGER NOT NULL DEFAULT 0,
    totp_recovery_enc TEXT,
    layout TEXT NOT NULL DEFAULT 'orbita'
);
CREATE TABLE IF NOT EXISTS terms_acceptances (
    user_id INTEGER NOT NULL REFERENCES users(id),
    version TEXT NOT NULL,
    accepted_at TEXT NOT NULL,
    PRIMARY KEY (user_id, version)
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    exchange TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    api_key_enc TEXT NOT NULL DEFAULT '',
    api_secret_enc TEXT NOT NULL DEFAULT '',
    passphrase_enc TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    last_check_at TEXT,
    last_check_ok INTEGER,
    last_check_msg TEXT NOT NULL DEFAULT '',
    environment TEXT NOT NULL DEFAULT 'demo'
);
CREATE TABLE IF NOT EXISTS withdraw_plans (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    created_at TEXT NOT NULL,
    monthly_target_brl REAL,
    fx_at_creation REAL,
    days_per_month INTEGER NOT NULL,
    daily_target_usd REAL NOT NULL,
    monthly_target_usd REAL NOT NULL,
    required_capital_usd REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    reached_at TEXT,
    last_withdraw_at TEXT,
    withdrawals TEXT NOT NULL DEFAULT '[]',
    notified_reached INTEGER NOT NULL DEFAULT 0,
    notified_ready INTEGER NOT NULL DEFAULT 0,
    reserve_pct REAL NOT NULL DEFAULT 20
);
CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    amount REAL NOT NULL,
    ref TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_credit_consume ON credit_ledger (account_id, ref) WHERE kind = 'consume';
CREATE UNIQUE INDEX IF NOT EXISTS idx_credit_asaas ON credit_ledger (account_id, ref) WHERE ref LIKE 'asaas:%';
CREATE TABLE IF NOT EXISTS pix_charges (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    asaas_payment_id TEXT NOT NULL UNIQUE,
    amount_brl REAL NOT NULL,
    net_brl REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    external_reference TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL DEFAULT '',
    qr_image TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    paid_at TEXT,
    credited_ref TEXT,
    last_event TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS asaas_webhook_events (
    event_id TEXT PRIMARY KEY,
    received_at TEXT NOT NULL,
    event TEXT NOT NULL DEFAULT '',
    payment_id TEXT NOT NULL DEFAULT '',
    processed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS assistant_conversations (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    created_at TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS assistant_messages (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES assistant_conversations(id),
    ts TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    model TEXT,
    cost_usd REAL
);
CREATE INDEX IF NOT EXISTS idx_assistant_msgs_conv ON assistant_messages (conversation_id, id);
CREATE TABLE IF NOT EXISTS assistant_reports (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    day TEXT NOT NULL,
    created_at TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    facts_json TEXT NOT NULL DEFAULT '{}',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL,
    UNIQUE (account_id, day)
);
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_ok_at TEXT,
    fail_count INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD'   -- moeda do painel naquele aparelho (USD | BRL)
);
-- Uma linha por sessão aberta no painel (o cookie leva o sid); sem a linha o cookie não vale.
-- shortcut: cookie abandonado vence sozinho mas a linha fica; limpar por data se a tabela crescer.
CREATE TABLE IF NOT EXISTS sessions (
    sid TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL
);
-- Extrato da corretora guardado pela thread income-ledger (web/income_ledger.py): a corretora só devolve 90 dias.
-- Uma linha por lançamento (realizado, comissão, funding, transferência, outros); a chave deduplica as releituras.
-- balance = saldo que a corretora informou no lançamento (NULL se ela não manda); key_id = chave de API que o leu.
CREATE TABLE IF NOT EXISTS income_ledger (
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    tran_id TEXT NOT NULL,
    income_type TEXT NOT NULL,
    symbol TEXT NOT NULL DEFAULT '',
    time_ms INTEGER NOT NULL,
    amount REAL NOT NULL,
    asset TEXT NOT NULL DEFAULT 'USDT',
    environment TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    balance REAL,
    key_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (account_id, tran_id, income_type)
);
CREATE INDEX IF NOT EXISTS idx_income_ledger_time ON income_ledger (account_id, time_ms);
-- Períodos do extrato já lidos por inteiro, por conta, ambiente e chave de API (key_id = hash curto, não a chave):
-- diz de onde a leitura continua e quais meses o relatório tem completos. Buraco na leitura = outra linha.
CREATE TABLE IF NOT EXISTS income_coverage (
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    environment TEXT NOT NULL,
    key_id TEXT NOT NULL,
    from_ms INTEGER NOT NULL,
    to_ms INTEGER NOT NULL,
    PRIMARY KEY (account_id, environment, key_id, from_ms)
);
-- PTAX de fechamento do Banco Central (USD/BRL), um boletim por dia útil (web/income_ledger.py)
CREATE TABLE IF NOT EXISTS fx_ptax (
    day TEXT PRIMARY KEY,
    buy REAL NOT NULL,
    sell REAL NOT NULL,
    quoted_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
"""


def fernet_from_secret(secret: str) -> Optional[Fernet]:
    """Chave Fernet determinística a partir de um segredo textual; None sem segredo."""
    secret = (secret or "").strip()
    if not secret:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest()))


class PlatformStore:
    def __init__(self, db_path: str, secret: str = "") -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._fernet = fernet_from_secret(secret)

    def _migrate(self) -> None:
        """Colunas novas em bancos da fase 1 (ALTER idempotente); o usuário 1 é sempre admin."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(users)")}
        with self._conn:
            if "role" not in cols:
                self._conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
            if "active" not in cols:
                self._conn.execute("ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
            for col, ddl in (("totp_secret_enc", "TEXT"), ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
                             ("totp_recovery_enc", "TEXT"), ("layout", "TEXT NOT NULL DEFAULT 'orbita'")):
                if col not in cols:
                    self._conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
            self._conn.execute("UPDATE users SET role = 'admin' WHERE id = 1")
            acols = {r["name"] for r in self._conn.execute("PRAGMA table_info(accounts)")}
            for col, ddl in (("active", "INTEGER NOT NULL DEFAULT 1"), ("last_check_at", "TEXT"),
                             ("last_check_ok", "INTEGER"), ("last_check_msg", "TEXT NOT NULL DEFAULT ''"),
                             ("environment", "TEXT NOT NULL DEFAULT 'demo'"),
                             ("credit_pct", "REAL NOT NULL DEFAULT 20.0"), ("cpf", "TEXT"), ("asaas_customer_id", "TEXT"),
                             ("strategy_profile", "TEXT NOT NULL DEFAULT 'aggressive'"),
                             ("strategy_profile_auto", "INTEGER NOT NULL DEFAULT 1"),
                             ("blocked_coins", "TEXT NOT NULL DEFAULT ''"), ("blocked_all", "INTEGER NOT NULL DEFAULT 0"),
                             ("auto_rotate", "INTEGER NOT NULL DEFAULT 0"),   # troca automática pelo ranking (só o dono liga)
                             ("target_order", "INTEGER NOT NULL DEFAULT 0"),   # ordem pronta no alvo (só o dono liga)
                             ("start_coins", "TEXT"),   # NULL = o dono ainda não escolheu a moeda inicial
                             ("key_withdraw", "INTEGER")):   # a chave permite saque? NULL = não deu para conferir
                if col not in acols:
                    self._conn.execute(f"ALTER TABLE accounts ADD COLUMN {col} {ddl}")
            if "strategy_profile_auto" not in acols:   # contas de antes já escolheram: a banca não mexe mais nelas
                self._conn.execute("UPDATE accounts SET strategy_profile_auto = 0")
            self._conn.execute("UPDATE accounts SET credit_pct = 0 WHERE id = 1")   # a conta do operador não paga
            if "balance" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(income_ledger)")}:
                self._conn.execute("DELETE FROM income_coverage")   # lido sem o saldo e sem a liquidação: relê a janela inteira
            for table, cols in (("assistant_messages", ("model TEXT", "cost_usd REAL")), ("assistant_reports", ("cost_usd REAL",)),
                                ("credit_ledger", ("amount_brl REAL", "rate REAL")),
                                ("income_ledger", ("balance REAL", "key_id TEXT NOT NULL DEFAULT ''")),
                                ("withdraw_plans", ("reserve_pct REAL NOT NULL DEFAULT 20",)),
                                ("push_subscriptions", ("currency TEXT NOT NULL DEFAULT 'USD'",))):
                have = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
                for ddl in cols:
                    if ddl.split()[0] not in have:
                        self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            # a coluna acabou de nascer: o seed ajusta a conta do bot ao ambiente do processo (fase 2b)
            self._environment_added = "environment" not in acols

    def _select(self, sql: str, params: tuple = ()) -> list:
        """Leitura serializada: a conexão é uma só (check_same_thread=False) e o Flask atende em threads —
        duas consultas em paralelo no mesmo cursor devolviam None uma pra outra (401 aleatório no painel)."""
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ---- cifra ----
    def encrypt(self, plain: str) -> str:
        if not plain:
            return ""
        if self._fernet is None:
            raise RuntimeError("sem TRADING_BOT_PLATFORM_SECRET/DASHBOARD_SECRET_KEY: não dá pra cifrar chaves")
        return self._fernet.encrypt(plain.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        if not token or self._fernet is None:
            return ""
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken:
            logger.error("🔐 Chave da conta não decifra com o segredo atual (segredo mudou?)")
            return ""

    # ---- usuários ----
    def create_user(self, username: str, password: str, display_name: str = "", role: str = "user") -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            cur = self._conn.execute(
                # layout explícito: banco já criado tem DEFAULT 'mesa' na coluna, e o SQLite não troca DEFAULT com ALTER
                "INSERT INTO users (username, password_hash, display_name, created_at, role, layout) VALUES (?, ?, ?, ?, ?, 'orbita')",
                (username, generate_password_hash(password), display_name or username, now, role),
            )
            user_id = int(cur.lastrowid)
            if user_id == 1:
                self._conn.execute("UPDATE users SET role = 'admin' WHERE id = 1")
            return user_id

    def user_by_name(self, username: str) -> Optional[Dict[str, Any]]:
        rows = self._select("SELECT * FROM users WHERE username = ?", (username,))
        return dict(rows[0]) if rows else None

    def user(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Usuário sem o hash; None se não existe."""
        rows = self._select("SELECT id, username, display_name, created_at, role, active, totp_enabled, layout FROM users WHERE id = ?",
                            (user_id,))
        return dict(rows[0]) if rows else None

    def users(self) -> List[Dict[str, Any]]:
        rows = self._select(
            "SELECT u.id, u.username, u.display_name, u.created_at, u.role, u.active,"
            " (SELECT COUNT(*) FROM accounts a WHERE a.user_id = u.id) AS accounts FROM users u ORDER BY u.id")
        return [dict(r) for r in rows]

    def verify_login(self, username: str, password: str) -> Optional[Dict[str, Any]]:
        """Usuário (sem o hash) se a senha bate e está ativo; None se não existe, não bate ou inativo."""
        row = self.user_by_name(username)
        if not row or not row["active"] or not check_password_hash(row["password_hash"], password):
            return None
        return {k: v for k, v in row.items() if k not in ("password_hash", "totp_secret_enc", "totp_recovery_enc")}

    def verify_password(self, user_id: int, password: str) -> bool:
        rows = self._select("SELECT password_hash FROM users WHERE id = ?", (user_id,))
        return bool(rows) and check_password_hash(rows[0]["password_hash"], password)

    def set_password(self, user_id: int, password: str) -> None:
        """Grava a senha e encerra todas as sessões do usuário."""
        with self._lock, self._conn:
            self._conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(password), user_id))
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def set_active(self, user_id: int, active: bool) -> None:
        """Ativa ou desativa; nos dois casos as sessões que existiam deixam de valer."""
        with self._lock, self._conn:
            self._conn.execute("UPDATE users SET active = ? WHERE id = ?", (1 if active else 0, user_id))
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    # ---- sessões do painel ----
    def open_session(self, user_id: int) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock, self._conn:
            self._conn.execute("INSERT INTO sessions (sid, user_id, created_at) VALUES (?, ?, ?)",
                               (sid, user_id, datetime.now(timezone.utc).isoformat()))
        return sid

    def session_alive(self, sid: Optional[str]) -> bool:
        """A sessão está aberta e o usuário dela, ativo."""
        return bool(sid) and bool(self._select(
            "SELECT 1 FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.sid = ? AND u.active = 1", (sid,)))

    def close_session(self, sid: Optional[str]) -> None:
        if sid:
            with self._lock, self._conn:
                self._conn.execute("DELETE FROM sessions WHERE sid = ?", (sid,))

    def set_role(self, user_id: int, role: str) -> None:
        if role not in ("admin", "user"):
            raise ValueError("papel precisa ser admin ou user")
        with self._lock, self._conn:
            self._conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))

    def set_layout(self, user_id: int, layout: str) -> None:
        """Layout do painel escolhido pelo usuário (Mesa ou Órbita); vale em qualquer navegador dele."""
        if layout not in LAYOUTS:
            raise ValueError("layout precisa ser mesa ou orbita")
        with self._lock, self._conn:
            self._conn.execute("UPDATE users SET layout = ? WHERE id = ?", (layout, user_id))

    # ---- aceite dos termos de uso (web/terms.py) ----
    def accept_terms(self, user_id: int, version: str) -> None:
        """Grava quem aceitou, a versão e a hora (UTC). Aceitar de novo a mesma versão mantém a data do primeiro aceite."""
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO terms_acceptances (user_id, version, accepted_at) VALUES (?, ?, ?)",
                               (user_id, version, datetime.now(timezone.utc).isoformat()))

    def terms_accepted_at(self, user_id: int, version: str) -> Optional[str]:
        rows = self._select("SELECT accepted_at FROM terms_acceptances WHERE user_id = ? AND version = ?", (user_id, version))
        return rows[0]["accepted_at"] if rows else None

    # ---- 2FA (TOTP) ----
    @staticmethod
    def _recovery_hash(code: str) -> str:
        # códigos têm 40 bits aleatórios: sha256 basta e checar 10 por login não custa nada
        return hashlib.sha256(code.strip().lower().encode("utf-8")).hexdigest()

    def totp_secret(self, user_id: int) -> str:
        """Segredo TOTP decifrado ('' se 2FA desligado ou sem segredo). Nunca sai pela API."""
        rows = self._select("SELECT totp_secret_enc FROM users WHERE id = ? AND totp_enabled = 1", (user_id,))
        return self.decrypt(rows[0]["totp_secret_enc"] or "") if rows else ""

    def enable_totp(self, user_id: int, secret: str, recovery_codes: List[str]) -> None:
        hashes = json.dumps([self._recovery_hash(c) for c in recovery_codes])
        with self._lock, self._conn:
            self._conn.execute("UPDATE users SET totp_secret_enc = ?, totp_recovery_enc = ?, totp_enabled = 1 WHERE id = ?",
                               (self.encrypt(secret), self.encrypt(hashes), user_id))

    def disable_totp(self, user_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE users SET totp_secret_enc = NULL, totp_recovery_enc = NULL, totp_enabled = 0 WHERE id = ?",
                               (user_id,))

    def consume_recovery(self, user_id: int, code: str) -> bool:
        """True se `code` é um código de recuperação ainda não usado; ele é apagado da lista."""
        rows = self._select("SELECT totp_recovery_enc FROM users WHERE id = ? AND totp_enabled = 1", (user_id,))
        if not rows or not rows[0]["totp_recovery_enc"]:
            return False
        hashes = json.loads(self.decrypt(rows[0]["totp_recovery_enc"]) or "[]")
        wanted = self._recovery_hash(code)
        if wanted not in hashes:
            return False
        hashes.remove(wanted)
        with self._lock, self._conn:
            self._conn.execute("UPDATE users SET totp_recovery_enc = ? WHERE id = ?", (self.encrypt(json.dumps(hashes)), user_id))
        return True

    # ---- contas ----
    def create_account(self, user_id: int, exchange: str, label: str = "", api_key: str = "",
                       api_secret: str = "", passphrase: str = "", environment: str = "demo",
                       profile: str = "aggressive") -> int:
        if environment not in ENVIRONMENTS:
            raise ValueError("ambiente precisa ser demo ou prod")
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO accounts (user_id, exchange, label, api_key_enc, api_secret_enc, passphrase_enc, created_at,"
                " environment, strategy_profile) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, exchange, label or exchange, self.encrypt(api_key), self.encrypt(api_secret),
                 self.encrypt(passphrase), now, environment, profile),
            )
            return int(cur.lastrowid)

    _ACCOUNT_COLS = ("a.id, a.user_id, a.exchange, a.label, a.created_at, a.active, a.last_check_at, a.last_check_ok,"
                     " a.last_check_msg, a.environment, a.credit_pct, a.cpf, a.asaas_customer_id, a.strategy_profile, a.strategy_profile_auto, a.key_withdraw, a.api_key_enc,"
                     " u.username AS owner")

    def _account_row(self, row) -> Dict[str, Any]:
        """Linha pública da conta: nunca secret/passphrase; da key só os 4 últimos caracteres."""
        key = self.decrypt(row["api_key_enc"])
        out = {k: row[k] for k in row.keys() if k not in ("api_key_enc", "cpf")}
        cpf = row["cpf"] or ""
        out.update(active=bool(row["active"]), strategy_profile_auto=bool(row["strategy_profile_auto"]), has_keys=bool(key), key_last4=key[-4:] if key else "",
                   cpf=f"***.{cpf[3:6]}.{cpf[6:9]}-**" if cpf else "", has_cpf=bool(cpf),
                   last_check_ok=None if row["last_check_ok"] is None else bool(row["last_check_ok"]),
                   key_withdraw=None if row["key_withdraw"] is None else bool(row["key_withdraw"]))
        return out

    def account(self, account_id: int) -> Optional[Dict[str, Any]]:
        rows = self._select(f"SELECT {self._ACCOUNT_COLS} FROM accounts a JOIN users u ON u.id = a.user_id WHERE a.id = ?",
                            (account_id,))
        return self._account_row(rows[0]) if rows else None

    def accounts_for(self, user_id: int) -> List[Dict[str, Any]]:
        rows = self._select(f"SELECT {self._ACCOUNT_COLS} FROM accounts a JOIN users u ON u.id = a.user_id"
                            " WHERE a.user_id = ? ORDER BY a.id", (user_id,))
        return [self._account_row(r) for r in rows]

    def all_accounts(self) -> List[Dict[str, Any]]:
        rows = self._select(f"SELECT {self._ACCOUNT_COLS} FROM accounts a JOIN users u ON u.id = a.user_id ORDER BY a.id")
        return [self._account_row(r) for r in rows]

    def set_account_label(self, account_id: int, label: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET label = ? WHERE id = ?", (label, account_id))

    def set_account_keys(self, account_id: int, api_key: str, api_secret: str, passphrase: str) -> None:
        """Substitui as 3 chaves de uma vez (cifradas) e zera a última checagem."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE accounts SET api_key_enc = ?, api_secret_enc = ?, passphrase_enc = ?, last_check_at = NULL,"
                " last_check_ok = NULL, last_check_msg = '', key_withdraw = NULL WHERE id = ?",
                (self.encrypt(api_key), self.encrypt(api_secret), self.encrypt(passphrase), account_id))

    def set_account_environment(self, account_id: int, environment: str) -> None:
        if environment not in ENVIRONMENTS:
            raise ValueError("ambiente precisa ser demo ou prod")
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET environment = ?, last_check_at = NULL, last_check_ok = NULL,"
                               " last_check_msg = '' WHERE id = ?", (environment, account_id))

    def set_account_active(self, account_id: int, active: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET active = ? WHERE id = ?", (1 if active else 0, account_id))

    def account_profile(self, account_id: int) -> str:
        """Chave do perfil de estratégia da conta (strategy_profiles.PROFILES); KeyError se a conta não existe."""
        rows = self._select("SELECT strategy_profile FROM accounts WHERE id = ?", (account_id,))
        if not rows:
            raise KeyError(f"conta {account_id} não existe")
        return str(rows[0]["strategy_profile"])

    def set_account_profile(self, account_id: int, profile: str, auto: bool = False) -> None:
        """auto=False é escolha do usuário: a conta sai do modo automático pela banca e não muda mais sozinha."""
        from ..services.strategy_profiles import PROFILES
        if profile not in PROFILES:
            raise ValueError("perfil precisa ser " + ", ".join(PROFILES))
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET strategy_profile = ?, strategy_profile_auto = ? WHERE id = ?",
                               (profile, 1 if auto else 0, account_id))

    def account_blocked(self, account_id: int) -> List[str]:
        """Moedas (bases, ex. "ADA") que o dono tirou do robô nesta conta; KeyError se a conta não existe."""
        rows = self._select("SELECT blocked_coins FROM accounts WHERE id = ?", (account_id,))
        if not rows:
            raise KeyError(f"conta {account_id} não existe")
        return [c for c in str(rows[0]["blocked_coins"] or "").split(",") if c]

    def account_blocked_all(self, account_id: int) -> bool:
        """Marca "bloquear todas, inclusive as novas" (conta de antes da coluna = desligada); KeyError se não existe."""
        rows = self._select("SELECT blocked_all FROM accounts WHERE id = ?", (account_id,))
        if not rows:
            raise KeyError(f"conta {account_id} não existe")
        return bool(rows[0]["blocked_all"])

    def set_account_blocked(self, account_id: int, coins, universe=None, all_coins: bool = False) -> List[str]:
        """Grava a lista já validada (pair_blocklist.normalize: só moedas de `universe`) e a marca, e devolve a lista."""
        from ..services.pair_blocklist import normalize
        clean = normalize(coins, universe)
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET blocked_coins = ?, blocked_all = ? WHERE id = ?",
                               (",".join(clean), 1 if all_coins else 0, account_id))
        return clean

    def _account_switch(self, column: str, account_id: int) -> bool:
        """Chave da conta (conta de antes da coluna = desligada); KeyError se a conta não existe. `column` vem do código."""
        rows = self._select(f"SELECT {column} AS on_ FROM accounts WHERE id = ?", (account_id,))
        if not rows:
            raise KeyError(f"conta {account_id} não existe")
        return bool(rows[0]["on_"])

    def _set_account_switch(self, column: str, account_id: int, on: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE accounts SET {column} = ? WHERE id = ?", (1 if on else 0, account_id))

    def account_auto_rotate(self, account_id: int) -> bool:
        """Troca automática de moedas pelo ranking."""
        return self._account_switch("auto_rotate", account_id)

    def set_account_auto_rotate(self, account_id: int, on: bool) -> None:
        self._set_account_switch("auto_rotate", account_id, on)

    def account_target_order(self, account_id: int) -> bool:
        """Ordem pronta no alvo (core/martingale_target.py)."""
        return self._account_switch("target_order", account_id)

    def set_account_target_order(self, account_id: int, on: bool) -> None:
        self._set_account_switch("target_order", account_id, on)

    def account_start_coins(self, account_id: int) -> Optional[List[str]]:
        """Moedas iniciais (bases, ex. "ADA") que o dono escolheu no painel; None = ainda não escolheu. KeyError se a conta
        não existe."""
        rows = self._select("SELECT start_coins FROM accounts WHERE id = ?", (account_id,))
        if not rows:
            raise KeyError(f"conta {account_id} não existe")
        raw = rows[0]["start_coins"]
        return None if raw is None else [c for c in str(raw).split(",") if c]

    def set_account_start_coins(self, account_id: int, coins, universe, slots: int) -> List[str]:
        """Grava 1..`slots` moedas de `universe` (pair_blocklist.normalize confere formato e universo) e as devolve."""
        from ..services.pair_blocklist import normalize
        clean = normalize(coins, universe)
        if not 1 <= len(clean) <= max(1, int(slots)):
            raise ValueError(f"escolha de 1 a {max(1, int(slots))} moeda(s)")
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET start_coins = ? WHERE id = ?", (",".join(clean), account_id))
        return clean

    def set_account_cpf(self, account_id: int, cpf: str) -> None:
        """CPF só dígitos (já validado pela rota); vazio apaga. Nunca sai inteiro em `account()` (só mascarado)."""
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET cpf = ? WHERE id = ?", (cpf or None, account_id))

    def account_cpf(self, account_id: int) -> str:
        rows = self._select("SELECT cpf FROM accounts WHERE id = ?", (account_id,))
        return (rows[0]["cpf"] or "") if rows else ""

    def set_asaas_customer(self, account_id: int, customer_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET asaas_customer_id = ? WHERE id = ?", (customer_id, account_id))

    def record_account_check(self, account_id: int, ok: bool, msg: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET last_check_at = ?, last_check_ok = ?, last_check_msg = ? WHERE id = ?",
                               (datetime.now(timezone.utc).isoformat(), 1 if ok else 0, msg[:200], account_id))

    def record_key_withdraw(self, account_id: int, withdraw: Optional[bool]) -> None:
        """Guarda se a chave permite saque. None (não deu para ler) mantém o que já se sabia: falha não apaga o aviso."""
        if withdraw is not None:
            with self._lock, self._conn:
                self._conn.execute("UPDATE accounts SET key_withdraw = ? WHERE id = ?", (int(withdraw), account_id))

    def account_credentials(self, account_id: int) -> Dict[str, str]:
        rows = self._select("SELECT api_key_enc, api_secret_enc, passphrase_enc FROM accounts WHERE id = ?", (account_id,))
        if not rows:
            return {}
        row = rows[0]
        return {"api_key": self.decrypt(row["api_key_enc"]), "api_secret": self.decrypt(row["api_secret_enc"]),
                "passphrase": self.decrypt(row["passphrase_enc"])}

    # ---- créditos pré-pagos (docs/PLATAFORMA.md §4, PR 6): saldo = topup − consume ----
    def set_credit_pct(self, account_id: int, pct: float) -> None:
        if not 0 <= pct <= 100:
            raise ValueError("percentual precisa estar entre 0 e 100")
        with self._lock, self._conn:
            self._conn.execute("UPDATE accounts SET credit_pct = ? WHERE id = ?", (float(pct), account_id))

    def add_credit(self, account_id: int, kind: str, amount: float, ref: str = "", note: str = "",
                   amount_brl: Optional[float] = None, rate: Optional[float] = None) -> bool:
        """Lança topup/consume (amount em USDT > 0). consume é idempotente por (account_id, ref): repetido → False.
        amount_brl/rate: o que o cliente pagou em R$ e a cotação USDT/BRL usada (só recarga por PIX)."""
        if kind not in ("topup", "consume"):
            raise ValueError("kind precisa ser topup ou consume")
        if not amount > 0:
            raise ValueError("valor precisa ser positivo")
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO credit_ledger (account_id, ts, kind, amount, ref, note, amount_brl, rate) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (account_id, datetime.now(timezone.utc).isoformat(), kind, float(amount), ref, note[:200], amount_brl, rate))
            return cur.rowcount > 0

    def credit_balance(self, account_id: int, trading_only: bool = False) -> float:
        """Saldo = topup − consume. `trading_only` ignora o consumo do assistente (ref `ia:`): a trava new_cycles
        olha só o que o robô consumiu, IA nunca trava ciclo (docs/PLATAFORMA.md §6, PR D)."""
        extra = " AND ref NOT LIKE 'ia:%'" if trading_only else ""
        rows = self._select("SELECT COALESCE(SUM(CASE kind WHEN 'topup' THEN amount ELSE -amount END), 0) AS bal"
                            f" FROM credit_ledger WHERE account_id = ?{extra}", (account_id,))
        return float(rows[0]["bal"])

    def credit_ledger(self, account_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self._select("SELECT id, ts, kind, amount, ref, note, amount_brl, rate FROM credit_ledger WHERE account_id = ?"
                            " ORDER BY id DESC LIMIT ?", (account_id, int(limit)))
        return [dict(r) for r in rows]

    def credit_topups(self, account_id: int, ts_from: str, ts_to: str) -> List[Dict[str, Any]]:
        """Recargas da conta com ts em [ts_from, ts_to) (ISO UTC): {amount (USDT), amount_brl (None se lançada em USDT)}."""
        rows = self._select("SELECT amount, amount_brl FROM credit_ledger WHERE account_id = ? AND kind = 'topup'"
                            " AND ts >= ? AND ts < ? ORDER BY id", (account_id, ts_from, ts_to))
        return [dict(r) for r in rows]

    def last_topup(self, account_id: int) -> Optional[float]:
        """Valor da recarga mais recente (referência do semáforo do card Créditos); None sem recarga."""
        row = self.credit_last(account_id, "topup")
        return float(row["amount"]) if row else None

    def credit_last(self, account_id: int, kind: str) -> Optional[Dict[str, Any]]:
        """Último lançamento {ts, amount} do tipo (topup/consume) da conta; None sem lançamento."""
        rows = self._select("SELECT ts, amount FROM credit_ledger WHERE account_id = ? AND kind = ? ORDER BY id DESC LIMIT 1", (account_id, kind))
        return dict(rows[0]) if rows else None

    def credit_daily(self, since: str) -> List[Dict[str, Any]]:
        """Página Créditos (admin): por conta e dia UTC desde `since` (ISO) — {account_id, day, consumed (tudo),
        rounds_usd/rounds (só rodadas: ref não `ia:`), topups}. Agregado no SQL: não carrega o ledger."""
        rows = self._select(
            "SELECT account_id, substr(ts, 1, 10) AS day,"
            " SUM(CASE WHEN kind = 'consume' THEN amount ELSE 0 END) AS consumed,"
            " SUM(CASE WHEN kind = 'consume' AND ref NOT LIKE 'ia:%' THEN amount ELSE 0 END) AS rounds_usd,"
            " SUM(CASE WHEN kind = 'consume' AND ref NOT LIKE 'ia:%' THEN 1 ELSE 0 END) AS rounds,"
            " SUM(CASE WHEN kind = 'topup' THEN amount ELSE 0 END) AS topups"
            " FROM credit_ledger WHERE ts >= ? GROUP BY account_id, day", (since,))
        return [dict(r) for r in rows]

    def credit_by_ref(self, account_id: int, ref: str) -> Optional[float]:
        rows = self._select("SELECT amount FROM credit_ledger WHERE account_id = ? AND ref = ? LIMIT 1", (account_id, ref))
        return float(rows[0]["amount"]) if rows else None

    # ---- cobranças PIX do Asaas (docs/PLATAFORMA.md §4b): 1 linha por QR gerado; crédito idempotente por ref asaas:<pay_id> ----
    def create_pix_charge(self, account_id: int, asaas_payment_id: str, amount_brl: float, external_reference: str,
                          payload: str, qr_image: str, expires_at: str) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO pix_charges (account_id, asaas_payment_id, amount_brl, external_reference, payload, qr_image, created_at,"
                " expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (account_id, asaas_payment_id, float(amount_brl), external_reference, payload, qr_image,
                 datetime.now(timezone.utc).isoformat(), expires_at))
            return int(cur.lastrowid)

    def pix_charge(self, charge_id: int) -> Optional[Dict[str, Any]]:
        rows = self._select("SELECT * FROM pix_charges WHERE id = ?", (charge_id,))
        return dict(rows[0]) if rows else None

    def pix_charge_by_payment(self, asaas_payment_id: str, external_reference: str = "") -> Optional[Dict[str, Any]]:
        """Pelo id da cobrança no Asaas; na falta, pelo nosso externalReference (ambos únicos)."""
        rows = self._select("SELECT * FROM pix_charges WHERE asaas_payment_id = ? OR (external_reference = ? AND ? != '')",
                            (asaas_payment_id, external_reference or "", external_reference or ""))
        return dict(rows[0]) if rows else None

    def pix_charges_open(self) -> List[Dict[str, Any]]:
        rows = self._select("SELECT * FROM pix_charges WHERE status IN ('pending', 'paid_pending_fx') ORDER BY id")
        return [dict(r) for r in rows]

    def update_pix_charge(self, charge_id: int, **fields: Any) -> None:
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE pix_charges SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                               (*fields.values(), charge_id))

    def record_webhook_event(self, event_id: str, event: str, payment_id: str) -> bool:
        """True na primeira vez ou se a anterior não chegou a `processed` (nosso 500 → o Asaas reenvia o mesmo id);
        False se já foi processado (entrega at-least-once do Asaas)."""
        with self._lock, self._conn:
            cur = self._conn.execute("INSERT OR IGNORE INTO asaas_webhook_events (event_id, received_at, event, payment_id)"
                                     " VALUES (?, ?, ?, ?)", (event_id, datetime.now(timezone.utc).isoformat(), event, payment_id))
            if cur.rowcount > 0:
                return True
            row = self._conn.execute("SELECT processed FROM asaas_webhook_events WHERE event_id = ?", (event_id,)).fetchone()
            return not row["processed"]

    def mark_webhook_processed(self, event_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE asaas_webhook_events SET processed = 1 WHERE event_id = ?", (event_id,))

    # ---- plano de saque (um ativo por conta; criar outro cancela o anterior) ----
    _PLAN_FIELDS = ("monthly_target_brl", "fx_at_creation", "days_per_month", "daily_target_usd", "monthly_target_usd",
                    "required_capital_usd", "reserve_pct")

    def plan_for(self, account_id: int) -> Optional[Dict[str, Any]]:
        """Plano `active`/`reached` da conta (saques como lista); None sem plano."""
        rows = self._select("SELECT * FROM withdraw_plans WHERE account_id = ? AND status IN ('active', 'reached')"
                            " ORDER BY id DESC LIMIT 1", (account_id,))
        if not rows:
            return None
        plan = dict(rows[0])
        plan["withdrawals"] = json.loads(plan["withdrawals"] or "[]")
        return plan

    def create_plan(self, account_id: int, **fields: Any) -> Dict[str, Any]:
        with self._lock, self._conn:
            self._conn.execute("UPDATE withdraw_plans SET status = 'cancelled' WHERE account_id = ? AND status IN ('active', 'reached')",
                               (account_id,))
            self._conn.execute(
                f"INSERT INTO withdraw_plans (account_id, created_at, {', '.join(self._PLAN_FIELDS)}) VALUES (?, ?, {', '.join('?' * len(self._PLAN_FIELDS))})",
                (account_id, datetime.now(timezone.utc).isoformat(), *(fields.get(k) for k in self._PLAN_FIELDS)))
        return self.plan_for(account_id)

    def update_plan(self, plan_id: int, **fields: Any) -> None:
        if "withdrawals" in fields:
            fields["withdrawals"] = json.dumps(fields["withdrawals"])
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE withdraw_plans SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                               (*fields.values(), plan_id))

    def cancel_plan(self, account_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE withdraw_plans SET status = 'cancelled' WHERE account_id = ? AND status IN ('active', 'reached')",
                               (account_id,))

    # ---- assistente da conta (histórico + cota diária) ----
    def create_conversation(self, user_id: int, account_id: int, title: str = "") -> int:
        with self._lock, self._conn:
            cur = self._conn.execute("INSERT INTO assistant_conversations (user_id, account_id, created_at, title) VALUES (?, ?, ?, ?)",
                                     (user_id, account_id, datetime.now(timezone.utc).isoformat(), title[:80]))
            return int(cur.lastrowid)

    def conversation(self, conversation_id: int, user_id: int, account_id: int) -> Optional[Dict[str, Any]]:
        """Conversa se existe E é deste usuário nesta conta (uma conversa nunca atravessa conta/usuário)."""
        rows = self._select("SELECT * FROM assistant_conversations WHERE id = ? AND user_id = ? AND account_id = ?",
                            (conversation_id, user_id, account_id))
        return dict(rows[0]) if rows else None

    def add_message(self, conversation_id: int, role: str, content: str, tool_calls: Optional[List[str]] = None,
                    input_tokens: int = 0, output_tokens: int = 0, model: Optional[str] = None,
                    cost_usd: Optional[float] = None) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO assistant_messages (conversation_id, ts, role, content, tool_calls_json, input_tokens, output_tokens,"
                " model, cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (conversation_id, datetime.now(timezone.utc).isoformat(), role, content, json.dumps(tool_calls or []),
                 int(input_tokens), int(output_tokens), model, cost_usd))
            return int(cur.lastrowid)

    def messages(self, conversation_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        """Últimas `limit` mensagens em ordem cronológica."""
        rows = self._select("SELECT * FROM (SELECT * FROM assistant_messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?)"
                            " ORDER BY id ASC", (conversation_id, int(limit)))
        out = []
        for r in rows:
            m = dict(r)
            m["tool_calls"] = json.loads(m.pop("tool_calls_json") or "[]")
            out.append(m)
        return out

    def user_messages_today(self, user_id: int) -> int:
        """Mensagens `role='user'` deste usuário no dia UTC corrente (todas as contas/conversas): base da cota."""
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        rows = self._select("SELECT COUNT(*) AS n FROM assistant_messages m JOIN assistant_conversations c ON c.id = m.conversation_id"
                            " WHERE c.user_id = ? AND m.role = 'user' AND substr(m.ts, 1, 10) = ?", (user_id, day))
        return int(rows[0]["n"])

    # ---- relatório diário (1 por conta por dia) ----
    def report(self, account_id: int, day: str) -> Optional[Dict[str, Any]]:
        rows = self._select("SELECT * FROM assistant_reports WHERE account_id = ? AND day = ?", (account_id, day))
        return dict(rows[0]) if rows else None

    def save_report(self, account_id: int, day: str, model: str, content: str, facts_json: str,
                    input_tokens: int = 0, output_tokens: int = 0, replace: bool = False,
                    cost_usd: Optional[float] = None) -> bool:
        """INSERT OR IGNORE (idempotente por conta/dia); `replace` troca o existente (regenerar do admin)."""
        verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
        with self._lock, self._conn:
            cur = self._conn.execute(
                f"{verb} INTO assistant_reports (account_id, day, created_at, model, content, facts_json, input_tokens, output_tokens,"
                " cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (account_id, day, datetime.now(timezone.utc).isoformat(), model, content, facts_json, int(input_tokens),
                 int(output_tokens), cost_usd))
            return cur.rowcount > 0

    # ---- Web Push (assinaturas do navegador por usuário) ----
    def push_subscribe(self, user_id: int, endpoint: str, p256dh: str, auth: str, currency: str = "USD") -> None:
        """Upsert por endpoint: o mesmo navegador re-assinado (ou logado como outro usuário) fica com 1 linha, zerada."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth, created_at, currency) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(endpoint) DO UPDATE SET user_id = excluded.user_id, p256dh = excluded.p256dh,"
                " auth = excluded.auth, fail_count = 0, currency = excluded.currency",
                (user_id, endpoint, p256dh, auth, datetime.now(timezone.utc).isoformat(), currency))

    def push_set_currency(self, user_id: int, endpoint: str, currency: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE push_subscriptions SET currency = ? WHERE user_id = ? AND endpoint = ?", (currency, user_id, endpoint))

    def push_unsubscribe(self, user_id: int, endpoint: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute("DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?",
                                      (user_id, endpoint)).rowcount > 0

    def push_subscriptions_for(self, user_id: int) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._select("SELECT * FROM push_subscriptions WHERE user_id = ? ORDER BY id", (user_id,))]

    def push_delete(self, sub_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM push_subscriptions WHERE id = ?", (sub_id,))

    def push_mark(self, sub_id: int, ok: bool, max_fails: int = 5) -> None:
        """Envio OK zera fail_count e carimba last_ok_at; falha soma 1 e apaga a assinatura em `max_fails`."""
        with self._lock, self._conn:
            if ok:
                self._conn.execute("UPDATE push_subscriptions SET fail_count = 0, last_ok_at = ? WHERE id = ?",
                                   (datetime.now(timezone.utc).isoformat(), sub_id))
            else:
                self._conn.execute("UPDATE push_subscriptions SET fail_count = fail_count + 1 WHERE id = ?", (sub_id,))
                self._conn.execute("DELETE FROM push_subscriptions WHERE id = ? AND fail_count >= ?", (sub_id, max_fails))

    # ---- extrato guardado (income_ledger) e PTAX (fx_ptax): web/income_ledger.py ----
    def income_save(self, account_id: int, environment: str, rows: List[Dict[str, Any]], key_id: str = "") -> int:
        """Grava lançamentos {tran_id, type, symbol, time_ms, amount, asset, balance}; o já guardado (mesma conta, tran_id
        e tipo) fica como está, só ganha o saldo se estava sem. Devolve quantas linhas entraram ou mudaram."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            before = self._conn.total_changes
            self._conn.executemany(
                "INSERT INTO income_ledger (account_id, tran_id, income_type, symbol, time_ms, amount, asset, environment,"
                " fetched_at, balance, key_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (account_id, tran_id, income_type) DO UPDATE SET balance = excluded.balance, key_id = excluded.key_id"
                " WHERE balance IS NULL AND excluded.balance IS NOT NULL",
                [(account_id, r["tran_id"], r["type"], r["symbol"], r["time_ms"], r["amount"], r["asset"], environment, now,
                  r.get("balance"), key_id) for r in rows])
            return self._conn.total_changes - before

    def income_cursor(self, account_id: int, environment: str, key_id: str) -> Optional[int]:
        """Até onde (epoch ms) o extrato já foi lido com esta chave neste ambiente; None se nunca foi."""
        rows = self._select("SELECT MAX(to_ms) AS t FROM income_coverage WHERE account_id = ? AND environment = ? AND key_id = ?",
                            (account_id, environment, key_id))
        return int(rows[0]["t"]) if rows and rows[0]["t"] is not None else None

    def income_covered(self, account_id: int, environment: str, key_id: str, from_ms: int, to_ms: int) -> None:
        """Anota que [from_ms, to_ms] foi lido por inteiro: estica o período que encosta nele ou abre outro (buraco)."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE income_coverage SET to_ms = MAX(to_ms, ?) WHERE account_id = ? AND environment = ? AND key_id = ?"
                " AND from_ms <= ? AND to_ms >= ?", (int(to_ms), account_id, environment, key_id, int(from_ms), int(from_ms)))
            if cur.rowcount == 0:
                self._conn.execute("INSERT OR REPLACE INTO income_coverage (account_id, environment, key_id, from_ms, to_ms)"
                                   " VALUES (?, ?, ?, ?, ?)", (account_id, environment, key_id, int(from_ms), int(to_ms)))

    def income_coverage(self, account_id: int, environment: str) -> List[List[int]]:
        """Períodos [de, até] (epoch ms) lidos por inteiro neste ambiente, com as chaves todas, já unidos e em ordem."""
        out: List[List[int]] = []
        for r in self._select("SELECT from_ms, to_ms FROM income_coverage WHERE account_id = ? AND environment = ?"
                              " ORDER BY from_ms, to_ms", (account_id, environment)):
            if out and r["from_ms"] <= out[-1][1]:
                out[-1][1] = max(out[-1][1], int(r["to_ms"]))
            else:
                out.append([int(r["from_ms"]), int(r["to_ms"])])
        return out

    def income_rows(self, account_id: int, from_ms: int = 0, to_ms: Optional[int] = None) -> List[Dict[str, Any]]:
        """Lançamentos guardados da conta em [from_ms, to_ms), do mais antigo ao mais novo."""
        rows = self._select(
            "SELECT tran_id, income_type, symbol, time_ms, amount, asset, environment, balance FROM income_ledger"
            " WHERE account_id = ? AND time_ms >= ? AND time_ms < ? ORDER BY time_ms, tran_id, income_type",
            (account_id, int(from_ms), int(to_ms) if to_ms is not None else 2 ** 62))
        return [dict(r) for r in rows]

    def income_daily(self, account_id: int, environment: str, from_ms: int, to_ms: int, tz_offset_s: int) -> List[Dict[str, Any]]:
        """Extrato guardado de [from_ms, to_ms) somado por dia do fuso, tipo e moeda: {day, income_type, asset, pos
        (soma dos positivos), neg (soma dos negativos), n}. Soma no banco: um ano de martingale passa de 300 mil linhas."""
        rows = self._select(
            "SELECT date(time_ms / 1000 + ?, 'unixepoch') AS day, income_type, asset, SUM(MAX(amount, 0)) AS pos,"
            " SUM(MIN(amount, 0)) AS neg, COUNT(*) AS n FROM income_ledger"
            " WHERE account_id = ? AND environment = ? AND time_ms >= ? AND time_ms < ? GROUP BY 1, 2, 3 ORDER BY 1, 2, 3",
            (int(tz_offset_s), account_id, environment, int(from_ms), int(to_ms)))
        return [dict(r) for r in rows]

    def income_balance_gaps(self, account_id: int, environment: str, from_ms: int, to_ms: int) -> List[float]:
        """Por moeda, quanto o saldo informado pela corretora andou em [from_ms, to_ms) além da soma dos lançamentos guardados:
        0 = nada faltando nem sobrando. Cada lançamento é comparado com o anterior lido pela mesma chave de API (outra chave
        pode ser outra carteira). Vazio sem saldo informado ou com menos de dois lançamentos."""
        rows = self._select(
            "WITH bills AS (SELECT asset, time_ms, CAST(tran_id AS INTEGER) AS seq, key_id, balance, SUM(amount) AS total"
            " FROM income_ledger WHERE account_id = ? AND environment = ? AND time_ms >= ? AND time_ms < ? AND balance IS NOT NULL"
            " GROUP BY tran_id),"
            " steps AS (SELECT asset, key_id = LAG(key_id) OVER w AS same_key, balance - LAG(balance) OVER w - total AS gap"
            " FROM bills WINDOW w AS (PARTITION BY asset ORDER BY time_ms, seq))"
            " SELECT SUM(gap) AS gap FROM steps WHERE same_key GROUP BY asset",
            (account_id, environment, int(from_ms), int(to_ms)))
        return [float(r["gap"]) for r in rows]

    def ptax_save(self, rows: List[Dict[str, Any]]) -> int:
        """Grava boletins {day, buy, sell, quoted_at}; dia já guardado fica como está. Devolve quantos entraram."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            before = self._conn.total_changes
            self._conn.executemany("INSERT OR IGNORE INTO fx_ptax (day, buy, sell, quoted_at, fetched_at) VALUES (?, ?, ?, ?, ?)",
                                   [(r["day"], r["buy"], r["sell"], r["quoted_at"], now) for r in rows])
            return self._conn.total_changes - before

    def ptax_last_day(self) -> Optional[str]:
        rows = self._select("SELECT MAX(day) AS d FROM fx_ptax")
        return rows[0]["d"] if rows else None

    def ptax_rows(self, day_from: str, day_to: str) -> List[Dict[str, Any]]:
        """Boletins de [day_from, day_to] (YYYY-MM-DD), em ordem de dia; dia sem boletim (fim de semana, feriado) não aparece."""
        rows = self._select("SELECT day, buy, sell, quoted_at FROM fx_ptax WHERE day >= ? AND day <= ? ORDER BY day",
                            (day_from, day_to))
        return [dict(r) for r in rows]

    # ---- seed ----
    def seed_from_env(self, config) -> Dict[str, int]:
        """Migração da fase 1: usuário 1 = login do dashboard (.env), conta 1 = exchange ativa com as
        chaves do .env. Idempotente: só cria o que falta; nunca sobrescreve senha ou chaves já gravadas."""
        username = str(getattr(config, "DASHBOARD_USERNAME", "") or "").strip()
        password = str(getattr(config, "DASHBOARD_PASSWORD", "") or "")
        user = self.user_by_name(username) if username else None
        user_id = int(user["id"]) if user else (self.create_user(username, password) if username and password else 0)
        if not user_id:
            return {"user_id": 0, "account_id": 0}
        exchange = str(getattr(config, "EXCHANGE", "binance") or "binance").lower()
        # a conta do bot segue o ambiente do processo; as demais escolhem no cadastro
        demo = bool(getattr(config, "BITGET_DEMO", True)) if exchange == "bitget" else bool(getattr(config, "USE_TESTNET", False))
        environment = "demo" if demo else "prod"
        existing = self.accounts_for(user_id)
        if existing:
            if self._environment_added:
                self.set_account_environment(int(existing[0]["id"]), environment)
                self._environment_added = False
            return {"user_id": user_id, "account_id": int(existing[0]["id"])}
        prefix = exchange.upper()
        creds = {k: str(getattr(config, f"{prefix}_{k.upper()}", "") or "") for k in ("api_key", "api_secret", "passphrase")}
        if self._fernet is None and any(creds.values()):
            logger.warning("🔐 Sem segredo da plataforma: conta 1 criada sem as chaves (defina TRADING_BOT_PLATFORM_SECRET)")
            creds = {k: "" for k in creds}
        account_id = self.create_account(user_id, exchange, label=f"{exchange} principal", environment=environment, **creds)
        self.set_credit_pct(account_id, 0)   # a conta do operador não paga crédito (banco novo: a migração rodou antes dela existir)
        logger.info(f"🧩 Plataforma: usuário {user_id} ({username}) e conta {account_id} ({exchange}) criados do .env")
        return {"user_id": user_id, "account_id": account_id}
