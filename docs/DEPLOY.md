# Deploy por ambiente (dev e prod)

| Ambiente | Branch | VM (hostname) | URL | GitHub Environment |
|---|---|---|---|---|
| dev | `development` | `orbe-dev` | https://app.dev.orbe.trade | `dev` |
| prod | `main` | VM `trading-bot` (conta 1, dinheiro real) | https://app.orbe.trade | `prod` (aprovação com 1 clique) |

O workflow `Deploy Oracle` roda os testes no runner do GitHub e, se passarem, faz o deploy:
push em `development` vai para o dev, push em `main` vai para a prod (depois da sua aprovação).
`workflow_dispatch` escolhe o ambiente pelo ref (main ou development; outro ref não faz deploy).
O `Rollback Oracle` segue a mesma regra. A suíte de testes nunca roda na VM (`SKIP_TESTS=1`).

## Fluxo de branches

1. Toda branch nasce da `main`: `git checkout -b feat/x origin/main`.
2. PR `feat/x` → `development`. Merge = deploy no dev. Teste em app.dev.orbe.trade.
3. PR da MESMA `feat/x` → `main`. Merge = deploy na prod, que espera seu clique em "Approve".
4. `development` nunca é mergeada na `main` (ela acumula coisa que pode não ir para a prod).

## Travas de segurança

Secret de Environment sobrepõe o de repositório, mas se faltar no Environment o GitHub usa o de
repositório (que é o da PROD). Por isso o job só faz ssh se:

- (a) a variável `DEPLOY_TARGET` do Environment for igual ao ambiente do job (`dev`/`prod`), e
  `EXPECTED_HOSTNAME` existir (no dev, tem que ser `orbe-dev`; na prod, não pode ser `orbe-dev`);
- (b) o `hostname` da VM for igual a `EXPECTED_HOSTNAME`. Isso é conferido antes de qualquer
  mudança no remoto (backup, rsync, restart).

**Nunca crie `DEPLOY_TARGET` nem `EXPECTED_HOSTNAME` como variável de repositório**: só nos Environments.

## O que fazer no GitHub (uma vez, ANTES do merge deste workflow)

Settings → Environments → New environment.

### Environment `prod`

1. Criar `prod`.
2. Required reviewers: marcar e adicionar você mesmo. Salvar.
3. Deployment branches and tags: "Selected branches and tags" → adicionar `main`.
4. Environment variables:
   - `DEPLOY_TARGET` = `prod`
   - `EXPECTED_HOSTNAME` = saída de `ssh oci-bot hostname`
5. Environment secrets: `OCI_SSH_KEY`, `OCI_HOST`, `OCI_USER`, `OCI_PORT`, `OCI_PATH`, com os mesmos
   valores dos secrets de repositório atuais. O GitHub não deixa ler um secret, então copie pela UI
   colando o valor que você guardou (a chave privada de deploy da prod, o IP etc.). Se não tiver mais
   a chave, gere um par novo como no dev abaixo e instale a pública com `ssh oci-bot`.
6. Depois que um deploy de prod funcionar pelo Environment, pode apagar os secrets OCI_* de
   repositório (Settings → Secrets and variables → Actions → Repository secrets). Assim, um secret
   faltando no `dev` falha em vez de cair na prod.

### Environment `dev`

1. Criar `dev`. Sem reviewers.
2. Deployment branches and tags: "Selected branches and tags" → adicionar `development`.
3. Variáveis e secrets pelo terminal (na raiz do repo, conta `jsvaliengo` ativa no `gh`):

```bash
# Par de chaves só para o deploy do dev. A privada vai direto para o secret, sem aparecer na tela.
ssh-keygen -t ed25519 -N '' -C 'github-deploy-orbe-dev' -f /tmp/orbe_dev_deploy
ssh oci-dev 'mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys' < /tmp/orbe_dev_deploy.pub
gh secret set OCI_SSH_KEY --env dev < /tmp/orbe_dev_deploy
rm -f /tmp/orbe_dev_deploy /tmp/orbe_dev_deploy.pub

gh secret set OCI_HOST --env dev --body "$(ssh -G oci-dev | awk '/^hostname /{print $2}')"
gh secret set OCI_USER --env dev --body ubuntu
gh secret set OCI_PORT --env dev --body 22
gh secret set OCI_PATH --env dev --body /home/ubuntu/trading_bot

gh variable set DEPLOY_TARGET --env dev --body dev
gh variable set EXPECTED_HOSTNAME --env dev --body orbe-dev
```

O primeiro deploy no dev testa a chave: o passo "Trava de host" mostra o hostname lido na VM.

### Branch `development`

Se ainda não existir: `git push origin origin/main:refs/heads/development` (dispara o primeiro deploy no dev).

## Recriar a `development` quando ela ficar suja

Ela acumula PRs que não foram para a prod. Para zerar a partir da `main` (force-push, feito por você;
se houver proteção de branch na `development`, libere o force-push antes):

```bash
git fetch origin
git push --force-with-lease=development origin origin/main:refs/heads/development
```

O push dispara um deploy no dev com o código da `main`. PRs abertos contra a `development` podem
precisar de rebase.

## Notas do dev

- A VM dev (1 GB + 2 GB de swap) roda o mesmo `update_server.sh` da prod (mesmo caminho, screen
  `bot`, workers). O deploy SOBE o bot, que nasce pausado (`TRADING_BOT_START_PAUSED=true` no `.env`
  criado pelo `scripts/provision_dev.sh`).
- O health check do restart espera até 90 s no dev (20 s na prod), porque o import é lento no Micro.
- O cron do heartbeat não é mexido pelo deploy (no dev ele fica comentado pelo provisionamento).

## Backup

Instalação do backup diário, cópia no Mac e restauração: [BACKUP.md](BACKUP.md).
