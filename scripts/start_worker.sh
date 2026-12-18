#!/usr/bin/env bash
# Sobe o worker da conta N (fase 3) num screen 'bot-accN' via run_bot_loop.sh.
# Único lugar que monta esse comando: chamado pelo update_server.sh (deploy) e pelo
# supervisor em runtime do dashboard (trading_bot/web/worker_supervisor.py).
# Idempotente: se o screen já existe, não relança. Nunca recebe chave: o worker lê do platform.db.
set -euo pipefail

acc="${1:-}"
if [[ ! "$acc" =~ ^[0-9]+$ || "$acc" == "1" ]]; then
  echo "uso: start_worker.sh N (inteiro, N != 1)" >&2
  exit 2
fi

PROJECT_DIR="${PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PYTHON_BIN="${PYTHON_BIN:-$PROJECT_DIR/.venv/bin/python}"
BOT_WRAPPER="${BOT_WRAPPER:-$PROJECT_DIR/scripts/run_bot_loop.sh}"
RUNTIME_DIR="${RUNTIME_DIR:-$PROJECT_DIR/runtime}"
acc_dir="$RUNTIME_DIR/accounts/$acc"
worker_screen="bot-acc${acc}"
standby_env=""
# WORKER_STANDBY=1 (update_server.sh, troca sem buraco): sobe em 'bot-accN-next' e o worker espera o lock de
# motor da conta enquanto o antigo opera. Sem ele, um 'bot-accN-next' vivo também conta como "já existe".
if [[ "${WORKER_STANDBY:-0}" == "1" ]]; then
  worker_screen="bot-acc${acc}-next"
  standby_env="TRADING_BOT_STANDBY=1 "
  screen_re="\.${worker_screen}[[:space:]]"
else
  screen_re="\.${worker_screen}(-next)?[[:space:]]"
fi

if screen -ls 2>/dev/null | grep -Eq "$screen_re"; then
  echo "Sessão screen '$worker_screen' já existe — nada a fazer."
  exit 0
fi

mkdir -p "$acc_dir"
echo "Subindo sessão screen '$worker_screen' (worker da conta $acc) via wrapper de auto-restart..."
screen -dmS "$worker_screen" bash -lc "${standby_env}PROJECT_DIR='$PROJECT_DIR' PYTHON_BIN='$PYTHON_BIN' BOT_MODULE='trading_bot.core.worker' BOT_ARGS='$acc' RESTART_LOG='$acc_dir/restart.log' '$BOT_WRAPPER' >> '$acc_dir/worker.out.log' 2>&1"
