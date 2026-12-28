# Backup e restauração

`scripts/backup.py` gera por dia um pacote `orbe-backup-AAAAMMDD-HHMMSS.tar.gz` em `/home/ubuntu/orbe_backups`
(fora do projeto, o deploy não toca). `scripts/pull_backup.sh` roda no Mac e traz os pacotes cifrados.

**Entra:** `platform.db` (clientes, contas, créditos, extratos), `trades.*.db` e `bot_state.*.json` da conta principal e de
cada `accounts/N/`, `control.json`, `worker.enabled`, `missing_symbols.json` e `push_cursor.json`.

**Não entra:** `.env`, logs, locks, marcadores de deploy, `*.bak*` e pastas de arquivo morto. O código está no GitHub.

- Horário: 03:40 de Brasília. Longe do funding (05h, 13h, 21h), do relatório das 23:55 e do relatório da IA (a partir das
  21:10). A cobrança de créditos roda a cada 5 minutos o dia todo; não há janela sem ela, e a cópia não a impede:
  cada banco é lido em um passo só, de milissegundos.
- Retenção: os 7 dias mais recentes e o último pacote de cada uma das 4 semanas mais recentes. Só apaga arquivo com o
  nome exato dos pacotes, e só depois de um backup que deu certo.
- Cada pacote é restaurado em pasta temporária e conferido (`integrity_check`, JSON) antes de valer.
- Falha: `FALHOU` em `backup.log` e código de saída 1; os pacotes antigos ficam.

Nos comandos, troque `VM_PROD` pelo apelido SSH da VM no seu Mac.

## Instalar na VM (uma vez, depois do deploy)

```bash
ssh -o ClearAllForwardings=yes VM_PROD
mkdir -p -m 700 ~/orbe_backups
cd ~/trading_bot && python3 scripts/backup.py      # tem que terminar em "backup: OK"
JOB='40 3 * * * cd /home/ubuntu/trading_bot && nice -n 19 /usr/bin/python3 scripts/backup.py >> /home/ubuntu/orbe_backups/backup.log 2>&1'
crontab -l | grep -qF scripts/backup.py || (crontab -l; echo "$JOB") | crontab -
crontab -l                                         # o heartbeat continua lá e o backup aparece uma vez
```

## Guardar o segredo em separado (uma vez, e sempre que ele mudar)

Sem ele o banco volta, mas as chaves da Bitget e o 2FA guardados não abrem mais. No Mac:

1. Copie sem mostrar na tela:
   `ssh -o ClearAllForwardings=yes VM_PROD "grep -E '^TRADING_BOT_(PLATFORM_SECRET|DASHBOARD_SECRET_KEY)=' trading_bot/.env" | pbcopy`
2. Cole numa nota segura do gerenciador de senhas, com o nome "Orbe: segredo do servidor" e a data.
3. Limpe a área de transferência: `pbcopy < /dev/null`.

Não guarde na pasta dos backups, em e-mail ou em conversa.

## Cópia fora da VM (Mac)

1. Crie a chave, com senha: `gpg --quick-generate-key orbe-backup default default never`.
2. Guarde a chave privada e a senha dela no gerenciador de senhas; sem elas as cópias não abrem:
   `gpg --export-secret-keys --armor orbe-backup | pbcopy`, cole, depois `pbcopy < /dev/null`.
3. Na raiz do repositório, instale o script e teste. Tem que aparecer `pull_backup: OK`:

```bash
mkdir -p -m 700 ~/orbe_backups && cp scripts/pull_backup.sh ~/orbe_backups/
~/orbe_backups/pull_backup.sh VM_PROD orbe-backup
```

4. Agende para as 10h (se o Mac estiver dormindo, roda ao acordar):

```bash
cat > ~/Library/LaunchAgents/trade.orbe.backup.plist <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>trade.orbe.backup</string>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string><string>$HOME/orbe_backups/pull_backup.sh</string>
    <string>VM_PROD</string><string>orbe-backup</string>
  </array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$HOME/orbe_backups/pull.log</string>
  <key>StandardErrorPath</key><string>$HOME/orbe_backups/pull.log</string>
</dict></plist>
PLIST
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/trade.orbe.backup.plist
launchctl kickstart gui/$(id -u)/trade.orbe.backup && sleep 20 && cat ~/orbe_backups/pull.log
```

O Mac avisa por notificação se a cópia falhar ou se a VM passar 2 dias sem gerar backup. Cópias com mais de 90 dias são
apagadas, só enquanto a VM continua gerando.

## Restaurar

O comando só escreve em pasta nova ou vazia; não existe opção de sobrescrever. A troca é manual e guarda a pasta antiga.

> **Atenção: o estado do robô é uma foto antiga.** O `bot_state` diz quais posições existiam na hora do backup. De lá para
> cá a corretora pode ter fechado, aberto ou aumentado posições. Mesmo pausado, o robô acompanha as posições que ele acha
> que tem. **Confira na Bitget antes de ligar**, conta por conta. Se os arquivos atuais do robô ainda existirem e estiverem
> bons, use os atuais e recupere só o que se perdeu (por exemplo, só o `platform.db`).

1. Se o pacote veio do Mac, decifre no Mac e envie:

```bash
cd ~/orbe_backups && gpg --output /tmp/PACOTE.tar.gz --decrypt PACOTE.tar.gz.gpg
scp /tmp/PACOTE.tar.gz VM_PROD:orbe_backups/ && rm /tmp/PACOTE.tar.gz
```

2. Na VM, restaure em pasta nova. Isso não mexe em nada do que está rodando:

```bash
cd ~/trading_bot
python3 scripts/backup.py --restore ~/orbe_backups/PACOTE.tar.gz ~/runtime_restaurado
```

   O comando confere os bancos e tira do `control.json` as ordens que estavam pendentes (fechar posição, retomar).

3. Abra cada `~/runtime_restaurado/**/bot_state.*.json` e compare com as posições abertas na Bitget. Se não bater, pare aqui
   e resolva antes de ligar. Para uma conta de cliente não subir sozinha, apague o `worker.enabled` dela na pasta
   restaurada e ligue depois pelo painel.

4. Só com tudo conferido, pare os robôs, troque as pastas e suba tudo pausado (posições abertas ficam sem robô enquanto isso):

```bash
pkill -TERM -f run_bot_loop.sh; pkill -TERM -f 'trading_bot\.core\.(bot|worker)'
sleep 60; pgrep -af 'trading_bot\.core\.'          # tem que sair vazio; se não, não continue
mv runtime ~/runtime_antes_da_troca && mv ~/runtime_restaurado runtime
SKIP_GIT_PULL=1 SKIP_TESTS=1 FORCE_PAUSE=true bash scripts/update_server.sh
```

5. No painel, confira clientes, créditos e posições. Só então retome conta por conta.

Se o `.env` também se perdeu, recrie-o antes do passo 4 com o segredo do gerenciador de senhas. As outras chaves (Asaas, IA,
Bitget da conta principal) são geradas de novo em cada serviço.

Faça um ensaio dos passos 1 e 2 uma vez por mês: backup que nunca foi restaurado não é garantia.
