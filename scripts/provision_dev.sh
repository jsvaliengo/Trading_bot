#!/usr/bin/env bash
# Provisiona a VM de DEV (orbe-dev, OCI Always Free E2.1.Micro) espelhando a produção. Idempotente.
#
#   scripts/provision_dev.sh oci-dev      # do seu Mac, na raiz do repo (de preferência em origin/main)
#
# Modo local: rsync do código igual ao Deploy Oracle (sem .git/.env/runtime/) e roda a parte remota.
# Modo remoto (--remote, roda NA VM): apt, fuso, swap, firewall, Caddy placeholder, venv, .env seguro, cron.
# Nunca copia .env, runtime/ nem bancos da produção. Não liga o bot nem workers.
# URL futura: app.dev.orbe.trade (só configurar no Caddy depois que o DNS existir).
set -euo pipefail

APP_DIR=/home/ubuntu/trading_bot
DEV_HOSTNAME=orbe-dev

if [ "${1:-}" != "--remote" ]; then
	HOST="${1:?uso: $0 <ssh-host>  (ex.: oci-dev)}"
	cd "$(dirname "$0")/.."
	ssh -o ClearAllForwardings=yes "$HOST" "mkdir -p $APP_DIR"
	rsync -az --delete \
		--exclude ".git/" --exclude ".venv/" --exclude "venv/" --exclude "__pycache__/" \
		--exclude ".pytest_cache/" --exclude ".env" --exclude "runtime/" --exclude "deploy_backups/" \
		--exclude ".claude/" \
		-e "ssh -o ClearAllForwardings=yes" ./ "$HOST:$APP_DIR/"
	exec ssh -o ClearAllForwardings=yes "$HOST" "bash $APP_DIR/scripts/provision_dev.sh --remote"
fi

# Trava contra rodar na produção (trading-bot) por engano.
[ "$(hostname)" = "$DEV_HOSTNAME" ] || { echo "ABORT: hostname $(hostname) != $DEV_HOSTNAME" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive
APT="sudo -E apt-get -y -o Dpkg::Options::=--force-confold"

echo "== fuso (igual prod)"
sudo timedatectl set-timezone America/Sao_Paulo

echo "== repo do Caddy (mesmo da prod: cloudsmith caddy-stable)"
$APT update
if [ ! -f /etc/apt/sources.list.d/caddy-stable.list ]; then
	$APT install debian-keyring debian-archive-keyring apt-transport-https curl gnupg
	curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | sudo gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
	curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
fi

echo "== apt update/upgrade + pacotes da prod"
echo "iptables-persistent iptables-persistent/autosave_v4 boolean true" | sudo debconf-set-selections
echo "iptables-persistent iptables-persistent/autosave_v6 boolean true" | sudo debconf-set-selections
$APT update
$APT upgrade
$APT install python3-venv python3-dev build-essential screen rsync git cron htop curl iptables-persistent caddy

echo "== swap 2G (prod não tem swap; aqui a VM tem 1 GB)"
if ! swapon --show | grep -q /swapfile; then
	[ -f /swapfile ] || sudo fallocate -l 2G /swapfile
	sudo chmod 600 /swapfile
	sudo mkswap /swapfile >/dev/null
	sudo swapon /swapfile
fi
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-orbe-swap.conf >/dev/null
sudo sysctl -q -p /etc/sysctl.d/99-orbe-swap.conf

echo "== iptables: 80/443 antes do REJECT (igual prod), persistido"
for port in 443 80; do
	rule=(INPUT -p tcp -m state --state NEW -m tcp --dport "$port" -j ACCEPT)
	if ! sudo iptables -C "${rule[@]}" 2>/dev/null; then
		pos=$(sudo iptables -L INPUT --line-numbers | awk '/REJECT/{print $1; exit}')
		sudo iptables -I INPUT "${pos:-1}" -p tcp -m state --state NEW -m tcp --dport "$port" -j ACCEPT
	fi
done
sudo netfilter-persistent save >/dev/null

echo "== Caddy placeholder (sem site público até existir DNS de app.dev.orbe.trade)"
if ! grep -q '^app\.dev\.orbe\.trade' /etc/caddy/Caddyfile 2>/dev/null; then
	sudo tee /etc/caddy/Caddyfile >/dev/null <<'EOF'
# orbe-dev: placeholder, nenhum site servido.
# Quando o A record app.dev.orbe.trade -> IP desta VM existir, trocar pelo bloco app.orbe.trade de
# scripts/caddy/Caddyfile com o host app.dev.orbe.trade (traz a página de deploy); o mínimo é:
# app.dev.orbe.trade {
# 	encode zstd gzip
# 	reverse_proxy 127.0.0.1:8080
# }
EOF
	sudo caddy validate --config /etc/caddy/Caddyfile >/dev/null
	sudo systemctl reload-or-restart caddy
fi

echo "== venv (python3 do sistema, igual prod) + requirements"
cd "$APP_DIR"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt -r requirements-dev.txt
mkdir -p runtime

echo "== .env de dev (só cria se não existir: re-rodar não troca o SECRET_KEY, que cifra as chaves no platform.db)"
if [ ! -f .env ]; then
	umask 077
	cp .env.example .env
	setkv() { # substitui todas as ocorrências da chave (descomentadas) ou acrescenta no fim
		if grep -qE "^$1=" .env; then sed -i -E "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi
	}
	setkv TRADING_BOT_ENV dev
	setkv TRADING_BOT_ENVIRONMENT testnet
	setkv TRADING_BOT_EXCHANGE bitget
	setkv BITGET_DEMO true
	setkv TRADING_BOT_START_PAUSED true
	setkv TRADING_BOT_MAINNET_CONFIRM ""
	setkv TRADING_BOT_SIMULATED_BALANCE_USD 0
	setkv TRADING_BOT_TELEGRAM_ENABLED false
	setkv TRADING_BOT_DAILY_REPORT_ENABLED false
	setkv TRADING_BOT_AI_MODE off
	setkv TRADING_BOT_AI_TELEGRAM_ENABLED false
	setkv TRADING_BOT_ASSISTANT_ENABLED false
	setkv TRADING_BOT_MARKET_READ_ENABLED false
	setkv TRADING_BOT_WEBPUSH_ENABLED false
	setkv TRADING_BOT_ASAAS_API_KEY ""
	setkv TRADING_BOT_ASAAS_SANDBOX true
	setkv TRADING_BOT_DASHBOARD_HOST 127.0.0.1
	setkv TRADING_BOT_DASHBOARD_PORT 8080
	setkv TRADING_BOT_DASHBOARD_SECRET_KEY "$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
	chmod 600 .env
fi

echo "== cron do heartbeat (DESLIGADO até decidir o Telegram de dev)"
HB='*/2 * * * * cd /home/ubuntu/trading_bot && /usr/bin/python3 scripts/heartbeat.py >> /home/ubuntu/trading_bot/runtime/heartbeat.log 2>&1'
if ! crontab -l 2>/dev/null | grep -qF "scripts/heartbeat.py"; then
	(crontab -l 2>/dev/null || true; echo "# DESLIGADO (dev sem Telegram): $HB") | crontab -
fi

echo "== smoke"
.venv/bin/python -m compileall -q trading_bot
.venv/bin/python -c "import trading_bot.core.config, trading_bot.core.bot, trading_bot.web.app; print('import OK')"

free -m
df -h /
echo "OK: dev provisionado. Bot/workers NÃO iniciados."
