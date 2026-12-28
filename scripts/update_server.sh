#!/usr/bin/env bash
set -euo pipefail

# Atualização segura do bot no servidor:
# 1) Atualiza código (git pull, se houver repositório)
# 2) Atualiza dependências
# 3) Roda pytest
# 4) Reinicia o bot em screen somente se os testes passarem

PROJECT_DIR="${PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
VENV_DIR="${VENV_DIR:-$PROJECT_DIR/.venv}"
SCREEN_NAME="${SCREEN_NAME:-bot}"
BOT_MODULE="${BOT_MODULE:-trading_bot.core.bot}"
BOT_PROCESS_PATTERN="${BOT_PROCESS_PATTERN:-python.*-m[[:space:]]+${BOT_MODULE//./\\.}}"
BOT_WRAPPER="${BOT_WRAPPER:-$PROJECT_DIR/scripts/run_bot_loop.sh}"
WRAPPER_PROCESS_PATTERN="${WRAPPER_PROCESS_PATTERN:-run_bot_loop\\.sh}"
# Órfãos de diagnóstico: one-liners manuais (python -c "...BinanceConnection...")
# ou scripts pos_diag que às vezes ficam presos consumindo CPU/RAM na VM Micro.
# Padrão NÃO casa com o bot (-m trading_bot.core.bot) nem com pytest.
DIAG_PROCESS_PATTERN="${DIAG_PROCESS_PATTERN:-python[0-9]*.*(BinanceConnection|pos_diag)}"
PYTHON_BIN="${PYTHON_BIN:-$VENV_DIR/bin/python}"
SKIP_GIT_PULL="${SKIP_GIT_PULL:-0}"
SKIP_TESTS="${SKIP_TESTS:-0}"
RUNTIME_DIR="${RUNTIME_DIR:-$PROJECT_DIR/runtime}"
DEPLOY_SHA="${DEPLOY_SHA:-local}"
DEPLOY_REF="${DEPLOY_REF:-manual}"
DEPLOY_ACTOR="${DEPLOY_ACTOR:-manual}"
# Teto da parada graciosa: no SIGTERM o bot termina o tick em andamento, salva o estado e sai.
# Passou disso, SIGKILL (o estado não sai como clean_shutdown e a conta volta pausada).
BOT_STOP_GRACE="${BOT_STOP_GRACE:-60}"
FORCE_PAUSE="${FORCE_PAUSE:-false}"
RESUME_MARKER="deploy_resume.lock"
# Troca sem buraco (etapa C): o processo novo sobe em standby (TRADING_BOT_STANDBY=1), pré-aquece e espera o
# lock de motor da conta; só quando ele grava runtime/standby.ready o antigo recebe SIGTERM (termina o tick,
# salva, sai e o kernel solta o lock). Sem "pronto" no prazo: o standby é encerrado e vale o caminho antigo.
STANDBY_HANDOFF="${STANDBY_HANDOFF:-true}"
STANDBY_READY_TIMEOUT="${STANDBY_READY_TIMEOUT:-180}"
STANDBY_TAKEOVER_TIMEOUT="${STANDBY_TAKEOVER_TIMEOUT:-30}"
READY_FILE="standby.ready"
ENGINE_LOCK_NAME="${ENGINE_LOCK_NAME:-engine.lock}"   # config.LOCK_FILE_NAME (trading_bot/core/config.py)
PROC_DIR="${PROC_DIR:-/proc}"
# Contas (runtime dir) cujo processo antigo já levou SIGTERM no handoff: o trap de falha não apaga o
# deploy_resume.lock delas (o processo novo decide; o marcador expira sozinho em 15 min).
HANDOFF_SIGNALED=" "

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

is_true() { [[ "$1" == "1" || "$1" == "true" ]]; }

# Sessão screen pelo id exato "pid.nome": `screen -S nome` pode casar por prefixo (bot -> bot-next, bot-acc2).
screen_id() { screen -ls 2>/dev/null | grep -Eo "[0-9]+\.${1}[[:space:]]" | head -n1 | tr -d '[:space:]' || true; }
screen_exists() { [[ -n "$(screen_id "$1")" ]]; }
# Args: <nome> <comando do -X...>
screen_x() {
  local id
  id="$(screen_id "$1")"
  shift
  [[ -n "$id" ]] && screen -S "$id" -X "$@" >/dev/null 2>&1
}

# Encerra UM pid (SIGTERM -> espera -> SIGKILL). Por pid, nunca por padrão. Args: <label> <pid> [grace]
stop_pid() {
  local label="$1" pid="$2" grace="${3:-8}" waited=0
  [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]] || return 0   # nunca `kill 0`/`kill -1` (grupo/tudo)
  kill -0 "$pid" 2>/dev/null || return 0
  log "$label (pid $pid): SIGTERM..."
  kill -TERM "$pid" 2>/dev/null || true
  while kill -0 "$pid" 2>/dev/null && [[ "$waited" -lt "$grace" ]]; do
    sleep 1
    waited=$((waited + 1))
  done
  if kill -0 "$pid" 2>/dev/null; then
    log "$label (pid $pid) não saiu em ${grace}s. SIGKILL..."
    kill -KILL "$pid" 2>/dev/null || true
    sleep 1
  fi
  ! kill -0 "$pid" 2>/dev/null
}

# Troca sem buraco só se o processo vivo segura o lock de motor da conta (flock -n falha por conflito). Livre com
# processo vivo = versão anterior (lock por rede) ou outro TRADING_BOT_LOCK_FILE_NAME: o standby pegaria o lock na
# hora e operaria junto com o antigo, então vale o caminho antigo. Sem flock(1) instalado, idem. Args: <runtime_dir>
engine_lock_held() {
  local rc=0
  command -v flock >/dev/null 2>&1 || return 1
  flock -n -E 75 "$1/$ENGINE_LOCK_NAME" true 2>/dev/null || rc=$?
  [[ "$rc" -eq 75 ]]
}

# pid é um processo do bot desta conta subido em standby? environ com TRADING_BOT_STANDBY=1 (o ambiente
# inicial, que o /proc mostra mesmo depois do os.environ.pop) e cmdline casando o padrão da conta.
# Sem as duas confirmações, nunca recebe sinal. Args: <pid> <padrão>
is_standby_pid() {
  local pid="$1"
  [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]] || return 1
  tr '\0' '\n' 2>/dev/null < "$PROC_DIR/$pid/environ" | grep -qx 'TRADING_BOT_STANDBY=1' || return 1
  tr '\0' ' ' 2>/dev/null < "$PROC_DIR/$pid/cmdline" | grep -Eq "$2"
}

# pid de quem segura engine.lock de fato (o dono grava "pid=N ..." no arquivo); vazio se livre ou incerto.
lock_holder_pid() {
  engine_lock_held "$1" || return 0
  sed -n 's/^pid=\([0-9][0-9]*\).*/\1/p' "$1/$ENGINE_LOCK_NAME" 2>/dev/null | head -n1 || true
}

# <pid> descende de <ancestral>? (sobe pelo ppid, no máximo 20 níveis)
descends_from() {
  local p="$1" i=0
  while [[ "$p" =~ ^[0-9]+$ && "$p" -gt 1 && "$i" -lt 20 ]]; do
    [[ "$p" == "$2" ]] && return 0
    p="$(ps -o ppid= -p "$p" 2>/dev/null | tr -dc '0-9' || true)"
    i=$((i + 1))
  done
  return 1
}

ready_pid() {
  local p
  p="$(tr -dc '0-9' 2>/dev/null < "$1/$READY_FILE" || true)"
  if [[ -n "$p" && "$p" -gt 1 ]]; then echo "$p"; fi
}

# Standby de um deploy anterior que morreu no meio: ainda esperando o lock (nunca operou; o bot apaga o
# standby.ready ao pegar o lock). Encerra antes de começar, só com identidade confirmada (is_standby_pid e não
# é o dono do lock). Um "<nome>-next" ao lado de "<nome>" é standby duplicado: sai, se o dono do lock não
# estiver nele. Um "<nome>-next" sozinho assumiu mas não foi renomeado: ganha o nome. Args: <runtime_dir> <screen> <padrão>
tidy_standby() {
  local rt="$1" name="$2" pattern="$3" spid holder="" lock_state next_id pid
  if ! command -v flock >/dev/null 2>&1; then
    lock_state=unknown
  elif engine_lock_held "$rt"; then
    holder="$(lock_holder_pid "$rt")"
    lock_state=held
    [[ -n "$holder" ]] || lock_state=unknown
  else
    lock_state=free
  fi
  spid="$(ready_pid "$rt")"
  if [[ -n "$spid" && "$spid" != "$holder" ]] && is_standby_pid "$spid" "$pattern"; then
    log "Standby de deploy anterior (pid $spid) ainda esperando o lock — encerrando."
    stop_pid "Standby antigo" "$spid" 10 || log "ALERTA: standby antigo (pid $spid) não morreu."
  elif [[ -n "$spid" ]]; then
    log "standby.ready aponta o pid $spid, que não é um standby desta conta — só apago o arquivo."
  fi
  rm -f "$rt/$READY_FILE"
  if screen_exists "${name}-next"; then
    if ! screen_exists "$name"; then
      screen_x "${name}-next" sessionname "$name" || true
      return 0
    fi
    next_id="$(screen_id "${name}-next")"
    if [[ "$lock_state" == "free" ]] || { [[ "$lock_state" == "held" ]] && ! descends_from "$holder" "${next_id%%.*}"; }; then
      log "Screen ${name}-next duplicado (standby de deploy anterior) — encerrando."
      for pid in $(pgrep -f "$pattern" || true); do
        if descends_from "$pid" "${next_id%%.*}" && is_standby_pid "$pid" "$pattern"; then
          stop_pid "Standby duplicado" "$pid" 10 || true
        fi
      done
      screen_x "${name}-next" quit || true
    else
      log "AVISO: ${name}-next existe junto com $name e pode conter o dono do lock — não mexo; verifique screen -ls."
    fi
  fi
}

# Troca sem buraco de UMA conta. Args: <label> <screen> <runtime_dir> <padrão> <pid_antigo> <comando que sobe o standby...>
# 0 = antigo parado e o novo assume (ou assume assim que o lock soltar). 1 = standby não ficou pronto:
# foi encerrado sem nunca ter o lock e o antigo segue operando intacto (o chamador cai no caminho antigo).
handoff() {
  local label="$1" name="$2" rt="$3" pattern="$4" old_pid="$5" waited=0 spid="" wrapper
  shift 5
  # renova a trava do supervisor a cada conta: várias trocas seguidas passariam dos 10 min dela
  if [[ -n "${DEPLOY_LOCK:-}" ]]; then date +%s > "$DEPLOY_LOCK"; fi
  rm -f "$rt/$READY_FILE"
  log "$label: subindo o processo novo em standby (screen ${name}-next), antigo pid $old_pid segue operando..."
  if ! "$@"; then
    log "$label: falha ao subir o standby."
  else
    while [[ "$waited" -lt "$STANDBY_READY_TIMEOUT" ]]; do
      spid="$(ready_pid "$rt")"
      if [[ -n "$spid" ]] && is_standby_pid "$spid" "$pattern"; then
        break
      fi
      spid=""
      sleep 1
      waited=$((waited + 1))
    done
  fi
  if [[ -z "$spid" ]]; then
    log "$label: standby não ficou pronto em ${STANDBY_READY_TIMEOUT}s — encerrando o standby e seguindo pelo caminho antigo (parar e subir)."
    screen_x "${name}-next" quit || true
    spid="$(ready_pid "$rt")"   # ficou pronto no último instante: SIGTERM antes do lock (ele sai sem operar)
    if [[ -n "$spid" ]] && is_standby_pid "$spid" "$pattern"; then
      stop_pid "Standby" "$spid" 10 || true
    fi
    rm -f "$rt/$READY_FILE"
    return 1
  fi
  log "$label: standby pronto (pid $spid) em ${waited}s. Parando o processo antigo (pid $old_pid)..."
  # o wrapper do antigo sai primeiro, senão relança o código velho; depois o antigo termina o tick e salva
  HANDOFF_SIGNALED+="$rt "
  wrapper="$(ps -o ppid= -p "$old_pid" 2>/dev/null | tr -dc '0-9' || true)"
  if [[ -n "$wrapper" ]] && ps -o args= -p "$wrapper" 2>/dev/null | grep -Eq "$WRAPPER_PROCESS_PATTERN"; then
    stop_pid "Wrapper do processo antigo" "$wrapper" 5 || true
  fi
  stop_pid "Processo antigo" "$old_pid" "$BOT_STOP_GRACE" \
    || log "ALERTA: processo antigo (pid $old_pid) sobreviveu ao SIGKILL — o standby só assume quando ele soltar o lock."
  waited=0
  while [[ -f "$rt/$READY_FILE" && "$waited" -lt "$STANDBY_TAKEOVER_TIMEOUT" ]]; do
    sleep 1
    waited=$((waited + 1))
  done
  if [[ -f "$rt/$READY_FILE" ]]; then
    log "ALERTA: $label: standby (pid $spid) ainda sem o lock ${STANDBY_TAKEOVER_TIMEOUT}s após o antigo sair; ele assume quando o lock soltar."
  elif kill -0 "$spid" 2>/dev/null; then
    log "$label: processo novo (pid $spid) assumiu a conta."
  else
    log "AVISO: $label: o processo novo (pid $spid) saiu depois de pegar o lock; o wrapper dele reinicia."
  fi
  screen_x "$name" quit || true
  screen_x "${name}-next" sessionname "$name" \
    || log "AVISO: não renomeei o screen ${name}-next para $name (o próximo deploy corrige)."
  return 0
}

start_main_standby() {
  chmod +x "$BOT_WRAPPER" 2>/dev/null || true
  screen -dmS "${SCREEN_NAME}-next" bash -lc "TRADING_BOT_STANDBY=1 PROJECT_DIR='$PROJECT_DIR' PYTHON_BIN='$PYTHON_BIN' BOT_MODULE='$BOT_MODULE' '$BOT_WRAPPER'"
}

start_worker_standby() {
  WORKER_STANDBY=1 PROJECT_DIR="$PROJECT_DIR" PYTHON_BIN="$PYTHON_BIN" BOT_WRAPPER="$BOT_WRAPPER" RUNTIME_DIR="$RUNTIME_DIR" \
    bash "$(dirname "${BASH_SOURCE[0]}")/start_worker.sh" "$1" 2>&1 | while IFS= read -r line; do log "$line"; done
  return "${PIPESTATUS[0]}"
}

# Encerra todos os processos que casam com um padrão, escalando SIGTERM -> SIGKILL.
# Verifica que morreram de fato antes de retornar — evita relançar o bot enquanto
# uma instância antiga ainda segura o lock (causa de duplicidade/crash-loop).
# Args: <label> <pgrep-pattern> [grace_seconds]
stop_pattern() {
  local label="$1"
  local pattern="$2"
  local grace="${3:-8}"

  if ! pgrep -f "$pattern" >/dev/null; then
    return 0
  fi

  log "$label detectado. Enviando SIGTERM..."
  pkill -TERM -f "$pattern" || true

  local waited=0
  while pgrep -f "$pattern" >/dev/null && [[ "$waited" -lt "$grace" ]]; do
    sleep 1
    waited=$((waited + 1))
  done

  if pgrep -f "$pattern" >/dev/null; then
    log "$label não encerrou em ${grace}s. Forçando SIGKILL..."
    pkill -KILL -f "$pattern" || true
    sleep 1
  fi

  if pgrep -f "$pattern" >/dev/null; then
    log "ALERTA: $label ainda presente após SIGKILL — verifique manualmente."
    return 1
  fi

  log "$label encerrado."
  return 0
}

cd "$PROJECT_DIR"

log "Projeto: $PROJECT_DIR"

if [[ "$SKIP_GIT_PULL" == "1" || "$SKIP_GIT_PULL" == "true" ]]; then
  log "SKIP_GIT_PULL ativo. Pulando git pull."
elif [[ -d .git ]]; then
  log "Atualizando código (git pull --ff-only)..."
  git pull --ff-only
else
  log "Diretório sem .git. Pulando etapa de git pull."
fi

if [[ ! -d "$VENV_DIR" ]]; then
  log "Criando virtualenv em $VENV_DIR..."
  python3 -m venv "$VENV_DIR"
fi

if [[ ! -x "$PYTHON_BIN" ]]; then
  log "Python do virtualenv não encontrado em $PYTHON_BIN"
  exit 1
fi

log "Atualizando pip e dependências..."
"$PYTHON_BIN" -m pip install --upgrade pip
"$PYTHON_BIN" -m pip install -r requirements.txt

if [[ "$SKIP_TESTS" == "1" || "$SKIP_TESTS" == "true" ]]; then
  log "SKIP_TESTS ativo. Pulando pytest (a CI do GitHub Actions já validou)."
else
  log "Executando testes (pytest) com ambiente isolado do .env de produção..."
  TRADING_BOT_ENV_FILE=/dev/null \
  TRADING_BOT_ENV=test \
  APP_ENV=test \
  "$PYTHON_BIN" -m pytest -q
fi

log "Reiniciando bot..."

# Premissa operacional: UM bot por VM. BOT_PROCESS_PATTERN casa com QUALQUER
# instância de trading_bot.core.bot — a rede (testnet/mainnet) vem do .env, não
# da linha de comando. Se houver >1 instância (ex.: testnet e mainnet rodando ao
# mesmo tempo), abortamos ANTES de matar qualquer coisa para não derrubar o
# ambiente errado. O `|| true` é necessário: sob `set -o pipefail`, o pgrep sem
# match retorna 1 e abortaria a atribuição.
mkdir -p "$RUNTIME_DIR"
tidy_standby "$RUNTIME_DIR" "$SCREEN_NAME" "$BOT_PROCESS_PATTERN"
bot_instances="$(pgrep -f "$BOT_PROCESS_PATTERN" | wc -l | tr -d ' ' || true)"
if [[ "${bot_instances:-0}" -gt 1 ]]; then
  log "ALERTA: $bot_instances instâncias de '$BOT_MODULE' rodando — esperado no máximo 1 (um bot por VM)."
  log "Abortando deploy para não encerrar o ambiente errado. Investigue: pgrep -af \"$BOT_PROCESS_PATTERN\""
  exit 1
fi

# Trava de deploy: o supervisor em runtime do dashboard (worker_supervisor.py) pula seus ciclos
# enquanto este arquivo existir (< 10 min), senão relançaria um worker entre o quit e o relançamento abaixo.
DEPLOY_LOCK="$RUNTIME_DIR/deploy.lock"
mkdir -p "$RUNTIME_DIR"
date +%s > "$DEPLOY_LOCK"
# Deploy que falha não deixa marcador de retomada: a conta sobe pausada (START_PAUSED), como antes.
# Exceção: conta cujo antigo já levou SIGTERM no handoff (HANDOFF_SIGNALED) mantém o marcador.
on_exit() {
  local rc="$1" m
  rm -f "$DEPLOY_LOCK"
  [[ "$rc" -eq 0 ]] && return 0
  for m in "$RUNTIME_DIR/$RESUME_MARKER" "$RUNTIME_DIR"/accounts/*/"$RESUME_MARKER"; do
    [[ "$HANDOFF_SIGNALED" == *" $(dirname "$m") "* ]] || rm -f "$m"
  done
}
trap 'on_exit $?' EXIT

# Marcador de retomada (por conta): o bot, ao subir, restaura o `paused` salvo só se este marcador
# for recente e o estado tiver sido salvo por uma parada limpa depois dele (trading_bot/core/bot_state_serde.py).
# FORCE_PAUSE=true (input force_pause do workflow) = comportamento antigo: tudo sobe pausado.
mark_resume() {
  if [[ "$FORCE_PAUSE" == "1" || "$FORCE_PAUSE" == "true" ]]; then
    rm -f "$1/$RESUME_MARKER"
  else
    date +%s > "$1/$RESUME_MARKER"
  fi
}
if [[ "$FORCE_PAUSE" == "1" || "$FORCE_PAUSE" == "true" ]]; then
  log "FORCE_PAUSE ativo: as contas sobem pausadas."
fi
mark_resume "$RUNTIME_DIR"

# Escrito ANTES de subir o bot: o dashboard lê deploy_sha uma vez no boot
# (versão ?v= dos assets); escrever depois faria o processo novo ver o SHA antigo.
mkdir -p "$RUNTIME_DIR"
DEPLOY_INFO_FILE="$RUNTIME_DIR/deploy_info.json"
cat > "$DEPLOY_INFO_FILE" <<EOF
{
  "deployed_at_utc": "$(date -u '+%Y-%m-%dT%H:%M:%SZ')",
  "deploy_sha": "$DEPLOY_SHA",
  "deploy_ref": "$DEPLOY_REF",
  "deploy_actor": "$DEPLOY_ACTOR",
  "host": "$(hostname)"
}
EOF
log "Metadados de deploy salvos em $DEPLOY_INFO_FILE"

# Troca sem buraco da conta 1: só com exatamente um processo antigo vivo (0 = nada a trocar).
main_handoff=0
old_pid="$(pgrep -f "$BOT_PROCESS_PATTERN" | head -n1 || true)"
if is_true "$STANDBY_HANDOFF" && [[ -n "$old_pid" ]] && ! engine_lock_held "$RUNTIME_DIR"; then
  log "Conta 1: processo vivo (pid $old_pid) sem o lock de motor $ENGINE_LOCK_NAME — sem troca sem buraco desta vez."
elif is_true "$STANDBY_HANDOFF" && [[ -n "$old_pid" ]]; then
  handoff "Conta 1" "$SCREEN_NAME" "$RUNTIME_DIR" "$BOT_PROCESS_PATTERN" "$old_pid" start_main_standby && main_handoff=1
fi

if [[ "$main_handoff" -eq 0 ]]; then
  # Caminho antigo (sem processo vivo, STANDBY_HANDOFF=false ou standby que não ficou pronto): parar e subir.
  # Tenta parada graciosa via screen (Ctrl+C), sem fechar posições no bot.
  if screen_exists "$SCREEN_NAME"; then
    log "Enviando Ctrl+C para sessão screen '$SCREEN_NAME'..."
    screen_x "$SCREEN_NAME" stuff $'\003' || true
    sleep 3
  fi

  # Mata o wrapper PRIMEIRO — senão ele relança o bot logo após o kill abaixo.
  # `|| log ...` evita que o set -e derrube o deploy se stop_pattern retornar !=0
  # (straggler imortal): preferimos seguir e relançar a deixar o bot fora do ar.
  stop_pattern "Wrapper de auto-restart antigo" "$WRAPPER_PROCESS_PATTERN" 5 \
    || log "AVISO: wrapper sobreviveu ao SIGKILL — seguindo com o deploy mesmo assim."

  # Encerra processo(s) antigo(s) do bot com escalonamento até SIGKILL.
  # Sem isso, uma instância presa (event loop morto) sobrevive ao SIGTERM e a
  # nova aborta por lock duplicado — exatamente a falha que derrubou o Telegram.
  # Idem: não deixamos um straggler imortal abortar o deploy (o wrapper já foi
  # morto acima, então abortar aqui significaria bot 100% fora do ar).
  stop_pattern "Processo antigo do bot" "$BOT_PROCESS_PATTERN" "$BOT_STOP_GRACE" \
    || log "AVISO: instância antiga sobreviveu ao SIGKILL — seguindo mesmo assim; bot novo pode entrar em crash-loop por lock duplicado até o straggler morrer (wrapper reinicia com backoff)."

  # Limpa órfãos de diagnóstico (one-liners BinanceConnection / pos_diag presos).
  if pgrep -f "$DIAG_PROCESS_PATTERN" >/dev/null; then
    log "Órfãos de diagnóstico detectados. Encerrando (SIGKILL)..."
    pkill -KILL -f "$DIAG_PROCESS_PATTERN" || true
    sleep 1
  fi

  # Fecha sessão screen anterior (se sobrou) para evitar duplicidade.
  screen_x "$SCREEN_NAME" quit || true

  log "Subindo nova sessão screen '$SCREEN_NAME' via wrapper de auto-restart..."
  chmod +x "$BOT_WRAPPER" 2>/dev/null || true
  screen -dmS "$SCREEN_NAME" bash -lc "PROJECT_DIR='$PROJECT_DIR' PYTHON_BIN='$PYTHON_BIN' BOT_MODULE='$BOT_MODULE' '$BOT_WRAPPER'"
fi

# Health check com polling. Em VM Micro o import do Python (logo após
# pip install/pytest) costuma levar mais que 2s, então esperar uma checagem
# única gera falso "Falha ao iniciar bot". Faz polling até o timeout.
HEALTHCHECK_TIMEOUT="${HEALTHCHECK_TIMEOUT:-20}"
# Blinda contra valor não-numérico: senão `[[ -lt ]]` o trata como 0, pula o
# polling e regride pro bug (checagem única) que estamos consertando.
if ! [[ "$HEALTHCHECK_TIMEOUT" =~ ^[0-9]+$ ]]; then
  log "HEALTHCHECK_TIMEOUT inválido ('$HEALTHCHECK_TIMEOUT') — usando 20s."
  HEALTHCHECK_TIMEOUT=20
fi
hc_waited=0
while [[ "$hc_waited" -lt "$HEALTHCHECK_TIMEOUT" ]]; do
  if pgrep -af "$WRAPPER_PROCESS_PATTERN" >/dev/null && pgrep -af "$BOT_PROCESS_PATTERN" >/dev/null; then
    break
  fi
  sleep 1
  hc_waited=$((hc_waited + 1))
done

if pgrep -af "$WRAPPER_PROCESS_PATTERN" >/dev/null && pgrep -af "$BOT_PROCESS_PATTERN" >/dev/null; then
  log "Bot iniciado com sucesso (wrapper ativo após ${hc_waited}s)."
else
  log "Falha ao iniciar bot (wrapper ou python não detectado em ${HEALTHCHECK_TIMEOUT}s)."
  exit 1
fi

# Workers por conta (fase 3): um screen 'bot-accN' por runtime/accounts/N/worker.enabled
# (marcador criado pelo painel ou à mão). Worker vivo com worker.enabled troca sem buraco (handoff, uma conta
# por vez); sem isso, para e sobe como antes. Diretório sem marcador = worker parado e não relançado. Sem runtime/accounts/ nada acontece.
# Fora do deploy quem liga/desliga é o supervisor em runtime (mesmo start_worker.sh).
for acc_dir in "$RUNTIME_DIR"/accounts/[0-9]*/; do
  acc_dir="${acc_dir%/}"
  acc="$(basename "$acc_dir")"
  [[ -d "$acc_dir" && "$acc" =~ ^[0-9]+$ && "$acc" != "1" ]] || continue
  worker_screen="bot-acc${acc}"
  worker_pattern="python.*-m[[:space:]]+trading_bot\\.core\\.worker[[:space:]]+${acc}([[:space:]]|\$)"
  # Só conta com worker.enabled ganha marcador; o marcador nunca liga nem desliga worker.
  if [[ -f "$acc_dir/worker.enabled" ]]; then
    mark_resume "$acc_dir"
  else
    rm -f "$acc_dir/$RESUME_MARKER"
  fi
  tidy_standby "$acc_dir" "$worker_screen" "$worker_pattern"
  if is_true "$STANDBY_HANDOFF" && [[ -f "$acc_dir/worker.enabled" ]]; then
    worker_pids="$(pgrep -f "$worker_pattern" || true)"
    if [[ -n "$worker_pids" && "$(wc -l <<< "$worker_pids" | tr -d ' ')" -eq 1 ]] && engine_lock_held "$acc_dir" \
      && handoff "Worker da conta $acc" "$worker_screen" "$acc_dir" "$worker_pattern" "$worker_pids" start_worker_standby "$acc"; then
      continue
    fi
  fi
  # screen primeiro: com a conta 1 trocada sem buraco o wrapper do worker ainda vive e relançaria o python
  screen_x "$worker_screen" quit || true
  stop_pattern "Worker da conta $acc" "$worker_pattern" "$BOT_STOP_GRACE" \
    || log "AVISO: worker da conta $acc sobreviveu ao SIGKILL — seguindo mesmo assim."
  if [[ ! -f "$acc_dir/worker.enabled" ]]; then
    log "Conta $acc sem worker.enabled — worker não relançado."
    continue
  fi
  PROJECT_DIR="$PROJECT_DIR" PYTHON_BIN="$PYTHON_BIN" BOT_WRAPPER="$BOT_WRAPPER" RUNTIME_DIR="$RUNTIME_DIR" \
    bash "$(dirname "${BASH_SOURCE[0]}")/start_worker.sh" "$acc" 2>&1 | while IFS= read -r line; do log "$line"; done \
    || log "AVISO: start_worker.sh falhou para a conta $acc — o supervisor em runtime tenta de novo."
done

log "Concluído."
