#!/usr/bin/env bash
# Liga o acesso público ao dashboard: troca o Caddyfile "em breve" (503) pelo final
# (reverse_proxy 127.0.0.1:8080). Rodar NA VM, dentro de ~/trading_bot, após deploy do login.
# Para fechar de novo: ver docs/DASHBOARD_PUBLIC_ACCESS.md.
set -euo pipefail
cd "$(dirname "$0")"
# A VM serve outros hosts no mesmo Caddyfile; copiar por cima apagaria eles.
if [ -f /etc/caddy/Caddyfile ]; then
	for h in $(grep -oE '^[a-z0-9.-]+ \{' /etc/caddy/Caddyfile | cut -d' ' -f1); do
		grep -qE "^$h \{" Caddyfile || { echo "ABORT: Caddyfile da VM tem outros hosts ($h); mescle à mão." >&2; exit 1; }
	done
fi
sudo cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak.$(date +%Y%m%d_%H%M%S)"
sudo cp Caddyfile /etc/caddy/Caddyfile
sudo mkdir -p /etc/caddy/orbe && sudo cp maintenance.html /etc/caddy/orbe/maintenance.html   # página do deploy (handle_errors)
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
echo "OK: acesso publico ligado. Teste: curl -I https://app.orbe.trade"
