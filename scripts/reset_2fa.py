#!/usr/bin/env python3
"""Desliga o 2FA de um usuário direto no platform.db (perdeu o celular e os códigos de recuperação).

Na VM, dentro do repo:  .venv/bin/python scripts/reset_2fa.py admin
O usuário volta a entrar só com a senha; admin verá o aviso pra ativar o 2FA de novo. Não precisa reiniciar o bot.
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("username")
    ap.add_argument("--db", default=str(PROJECT_ROOT / "runtime" / "platform.db"), help="caminho do platform.db")
    args = ap.parse_args()
    con = sqlite3.connect(args.db)
    with con:
        n = con.execute("UPDATE users SET totp_secret_enc = NULL, totp_recovery_enc = NULL, totp_enabled = 0 WHERE username = ?",
                        (args.username,)).rowcount
    print(f"2FA desligado para {args.username!r}" if n else f"usuário {args.username!r} não existe em {args.db}")


if __name__ == "__main__":
    main()
