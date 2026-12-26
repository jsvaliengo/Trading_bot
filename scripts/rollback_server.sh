#!/usr/bin/env bash
set -euo pipefail

# Rollback seguro no servidor:
# 1) Escolhe backup (informado ou último disponível)
# 2) Restaura código no PROJECT_DIR sem sobrescrever .env/runtime/venv
# 3) Reaplica update_server.sh (sem git pull) para validar e reiniciar

PROJECT_DIR="${PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BACKUP_ROOT="${BACKUP_ROOT:-$HOME/deploy_backups/trading_bot}"
BACKUP_DIR="${BACKUP_DIR:-}"
SKIP_RESTART="${SKIP_RESTART:-0}"

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

if [[ ! -d "$PROJECT_DIR" ]]; then
  log "Diretório do projeto não encontrado: $PROJECT_DIR"
  exit 1
fi

if [[ -z "$BACKUP_DIR" ]]; then
  if [[ ! -d "$BACKUP_ROOT" ]]; then
    log "BACKUP_ROOT não encontrado: $BACKUP_ROOT"
    exit 1
  fi
  BACKUP_DIR="$(ls -1dt "$BACKUP_ROOT"/* 2>/dev/null | head -n1 || true)"
fi

if [[ -z "$BACKUP_DIR" || ! -d "$BACKUP_DIR" ]]; then
  log "Backup inválido ou inexistente: ${BACKUP_DIR:-<vazio>}"
  exit 1
fi

log "Projeto: $PROJECT_DIR"
log "Backup selecionado: $BACKUP_DIR"

# Standby órfão de um deploy interrompido: o update_server.sh de versões anteriores não o conhece, conta 2 instâncias
# e aborta com o código já trocado no disco. Sai antes do rsync, só com prova de que NÃO é o motor ativo: o
# TRADING_BOT_STANDBY=1 do ambiente inicial não basta (o motor que assumiu num deploy o mantém no /proc), então
# o engine.lock da conta tem de estar seguro por OUTRO processo vivo. Na dúvida, não recebe sinal.
PROC_DIR="${PROC_DIR:-/proc}"
is_waiting_standby() {
  local pid="$1" cmd rt holder rc=0
  [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]] || return 1
  tr '\0' '\n' 2>/dev/null < "$PROC_DIR/$pid/environ" | grep -qx 'TRADING_BOT_STANDBY=1' || return 1
  cmd="$(tr '\0' ' ' 2>/dev/null < "$PROC_DIR/$pid/cmdline" || true)"
  if [[ "$cmd" =~ -m\ trading_bot\.core\.worker\ ([0-9]+) ]]; then
    rt="$PROJECT_DIR/runtime/accounts/${BASH_REMATCH[1]}"
  elif [[ "$cmd" =~ -m\ trading_bot\.core\.bot ]]; then
    rt="$PROJECT_DIR/runtime"
  else
    return 1
  fi
  flock -n -E 75 "$rt/engine.lock" true 2>/dev/null || rc=$?
  [[ "$rc" -eq 75 ]] || return 1   # livre (ele pode assumir agora) ou sem flock(1)
  holder="$(sed -n 's/^pid=\([0-9][0-9]*\).*/\1/p' "$rt/engine.lock" 2>/dev/null | head -n1 || true)"
  [[ -n "$holder" && "$holder" != "$pid" ]] && kill -0 "$holder" 2>/dev/null
}

for pid in $(pgrep -f 'python.*-m[[:space:]]+trading_bot\.core\.(bot|worker)' || true); do
  is_waiting_standby "$pid" || continue
  log "Standby órfão (pid $pid), esperando o lock de outro motor: encerrando..."
  wrapper="$(ps -o ppid= -p "$pid" 2>/dev/null | tr -dc '0-9' || true)"
  if [[ -n "$wrapper" && "$wrapper" -gt 1 ]] && ps -o args= -p "$wrapper" 2>/dev/null | grep -q 'run_bot_loop\.sh'; then
    kill -TERM "$wrapper" 2>/dev/null || true   # antes dele, senão relança
  fi
  kill -TERM "$pid" 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  if is_waiting_standby "$pid"; then kill -KILL "$pid" 2>/dev/null || true; sleep 1; fi
  if kill -0 "$pid" 2>/dev/null; then
    log "Standby (pid $pid) não saiu. Abortando antes de trocar o código; investigue o processo."
    exit 1
  fi
done

rsync -a --delete \
  --exclude ".git/" \
  --exclude ".venv/" \
  --exclude "venv/" \
  --exclude "__pycache__/" \
  --exclude ".pytest_cache/" \
  --exclude ".env" \
  --exclude "runtime/" \
  --exclude "deploy_backups/" \
  "$BACKUP_DIR/" "$PROJECT_DIR/"

if [[ "$SKIP_RESTART" == "1" || "$SKIP_RESTART" == "true" ]]; then
  log "SKIP_RESTART ativo. Código restaurado sem restart."
  exit 0
fi

UPDATE_SCRIPT=""
if [[ -f "$PROJECT_DIR/scripts/update_server.sh" ]]; then
  UPDATE_SCRIPT="$PROJECT_DIR/scripts/update_server.sh"
elif [[ -f "$PROJECT_DIR/update_server.sh" ]]; then
  UPDATE_SCRIPT="$PROJECT_DIR/update_server.sh"
fi

if [[ -z "$UPDATE_SCRIPT" ]]; then
  log "update_server.sh não encontrado após rollback."
  exit 1
fi

chmod +x "$UPDATE_SCRIPT"
log "Executando update_server.sh após rollback..."
# a CI já validou esta versão; na VM a suíte atrasaria minutos e uma falha abortaria com o código já trocado
SKIP_GIT_PULL=1 SKIP_TESTS=1 "$UPDATE_SCRIPT"

log "Rollback concluído com sucesso."
