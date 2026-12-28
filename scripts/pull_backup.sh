#!/usr/bin/env bash
# Roda no Mac do dono: traz da VM os backups que faltam, cifrados com gpg antes de tocar o disco.
#
#   scripts/pull_backup.sh <ssh-host> <chave-gpg> [pasta]     # ex.: oci-bot orbe-backup
#
# A VM não ganha credencial nenhuma, então quem invadir a VM não alcança estas cópias. Ver docs/BACKUP.md.
set -euo pipefail
umask 077

HOST="${1:?uso: $0 <ssh-host> <chave-gpg> [pasta]}"
KEY="${2:?uso: $0 <ssh-host> <chave-gpg> [pasta]}"
DEST="${3:-$HOME/orbe_backups}"

fail() {
	echo "$(date '+%F %T') pull_backup: FALHOU $*" >&2
	osascript -e 'display notification "A cópia do backup do Orbe falhou. Veja pull.log." with title "Orbe"' >/dev/null 2>&1 || true
	exit 1
}
trap 'fail "linha $LINENO"' ERR

vm() { ssh -n -o BatchMode=yes -o ClearAllForwardings=yes -o ConnectTimeout=20 "$HOST" "$@"; }

mkdir -p "$DEST"
names="$(vm 'cd orbe_backups && ls')"
for name in $names; do
	[[ "$name" =~ ^orbe-backup-[0-9]{8}-[0-9]{6}\.tar\.gz$ && ! -e "$DEST/$name.gpg" ]] || continue
	vm "cat orbe_backups/$name" | gpg --batch --yes --quiet --encrypt --recipient "$KEY" --output "$DEST/.part"
	mv "$DEST/.part" "$DEST/$name.gpg"
	echo "$(date '+%F %T') pull_backup: OK $name.gpg"
done

[[ -n "$(vm "find orbe_backups -name 'orbe-backup-*.tar.gz' -mtime -2")" ]] || fail "a VM não gera backup há mais de 2 dias"
# Só chega aqui com a VM viva e gerando: se ela morrer, as últimas cópias ficam para sempre.
find "$DEST" -maxdepth 1 -type f -name 'orbe-backup-*.tar.gz.gpg' -mtime +90 -delete
