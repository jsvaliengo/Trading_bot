# Plataforma de trading para terceiros — arquitetura alvo e fases

> Destino: cada usuário com sua conta Bitget (futuros perpétuos USDT-M), suas posições e seu bot,
> num único painel. Hoje existe um processo, um bot e uma conta (Josias). Este documento é o plano
> para o shell atual não virar beco sem saída. Nada aqui executa ordem para terceiros ainda.

## 1. Arquitetura alvo

```
                 ┌──────────────── processo web (Flask + Socket.IO) ────────────────┐
browser ─login──▶│ auth (users) ─▶ rotas /api/*?account=N ─▶ resolve conta ─▶ coleta │
                 │   │                                            │                  │
                 │   └── PlatformStore (runtime/platform.db)      ├─ bot da conta    │
                 │        users / accounts (chaves cifradas)      │   (hoje: in-proc)│
                 └────────────────────────────────────────────────┼──────────────────┘
                                                                  │
                        fase 2/3 ─────────────────────────────────┼─ worker por conta
                                                                  │   (processo próprio,
                                                                  │    TradeStore próprio)
                                                                  └─ Bitget (chaves da conta)
```

Camadas e quem é dono de quê:

| Camada | Hoje (fase 1) | Alvo |
|---|---|---|
| Identidade | `users` (username, senha com hash scrypt/pbkdf2 do Werkzeug) | idem + papéis (admin/cliente) |
| Contas de exchange | `accounts` (user_id, exchange, label, chaves cifradas com Fernet) | idem + status (ativa/pausada), limites por conta |
| Resolução conta → bot | `app.config["BOTS"] = {account_id: bot}`; só a conta 1 tem bot (o do processo) | registro de workers por conta (processo/container por conta) |
| Coleta (`collect_live/history/snapshot`, fills, posições) | recebem o **bot da conta** resolvido pela rota (`?account=N`) | mesma assinatura; o bot vira um *handle* do worker (RPC/arquivo/DB) |
| Dados de trading | `TradeStore` (SQLite) do processo | um TradeStore por conta (`trades.<account>.db`) |
| UI | shell CryptoZone com menu, KPIs de perpétuo, páginas | + seletor de conta no topo, telas Contas/Usuários |

Decisões que valem desde já:

- **`account_id` é o eixo.** Toda rota de dados e de controle recebe `?account=N` (default: a 1ª conta
  do usuário logado). Conta de outro usuário, inexistente ou sem bot no processo → 404. Assim as
  rotas não assumem bot global; trocar o mapa `BOTS` por um registro de workers não muda o contrato.
- **Segredos nunca em claro no banco.** Chaves de exchange ficam cifradas com Fernet; a chave vem de
  `TRADING_BOT_PLATFORM_SECRET` (ou, na falta, de `TRADING_BOT_DASHBOARD_SECRET_KEY`). Trocar o
  segredo invalida as chaves gravadas (recadastrar); é deliberado.
- **Login pela tabela, .env como compatibilidade.** `users` é consultada primeiro; o .env só vale
  para um nome que não existe na tabela (e é dele que o seed cria o usuário 1).
- **Nenhum caminho de ordem por terceiros.** `/api/control/*` e `/api/positions/*/close` continuam
  agindo só sobre o bot da conta resolvida — hoje só a conta 1 tem bot.

## 2. Fase 1 (este PR e os dois seguintes)

Entregue aqui:

- `trading_bot/web/platform.py`: `PlatformStore` (SQLite `runtime/platform.db`), tabelas `users`
  e `accounts`, cifra Fernet, `seed_from_env(config)` idempotente (usuário 1 = login do dashboard;
  conta 1 = exchange ativa com as chaves do .env, cifradas).
- Login: `auth.authenticate()` (hash da tabela; .env como fallback), sessão guarda `user_id`/`username`.
- Rotas: `account_bot()` resolve `?account=N`; `/api/me` lista usuário e contas (sem chaves).
- Shell: menu lateral (Visão geral, P&L, Estratégia, Sistema; "Contas" e "Usuários" como *em breve*),
  perfil com o usuário logado, tema claro/escuro, KPIs de **perpétuo** (equity, margem usada ×
  disponível, P&L não realizado por perna, realizado do dia UTC, funding acumulado) e, por posição,
  alavancagem, notional, margem, marca, liquidação e ROE.

PR 2 (Mercado BTC) e PR 3 (fills da conta) seguem o mesmo eixo: fills são **da conta** (`?account=N`),
mercado é público (sem conta).

Fora da fase 1: telas de cadastro de usuário/conta, seletor de conta no topo (só há uma),
papéis/permissões, multi-processo.

## 3. Fase 2 — contas de terceiros, só leitura (feita: PRs #316 e o seguinte)

Entregue:

1. **Usuários** (`web/users.py`, página `#users`, só admin): papéis `admin`/`user` (coluna `role`; usuário 1 é
   sempre admin), `active` (desativado não loga e a sessão aberta cai), criar usuário com senha gerada
   mostrada **uma** vez ou definida pelo admin, redefinir senha, promover/rebaixar; admin não age sobre si.
   **Meu perfil** (avatar do topo): trocar a própria senha. CSRF nos POSTs JSON pelo header `X-CSRF-Token`
   (mesmo token da sessão); rate limit do login por IP **e** por usuário.
2. **Contas** (`web/accounts.py`, página `#accounts`): cadastrar exchange + rótulo + chaves (cifradas na
   gravação; nunca devolvidas — só `key_last4`), editar rótulo, **substituir chaves** (as 3 juntas),
   **Testar conexão** (`/api/v2/mix/account/accounts` + posições + permissões da chave em `/api/v2/spot/account/info`
   — sem `coow`/`cpow`, futuros leitura+escrita, a checagem falha; resultado gravado em `last_check_*`; a 40014 no
   setup do worker também grava falha e apaga `worker.enabled`; com `wwow`, saque, a chave é recusada ao cadastrar ou
   trocar, e conta que já conectou só ganha o aviso do topo, relido a cada 6 h em `accounts.key_withdraw`; permissões
   ilegíveis = "não conferida", nunca "segura"), ativar/desativar (a conta do bot deste processo não desativa). Admin vê todas as contas com
   o dono e pode criar conta para outro usuário; `user` só as próprias.
3. **Seletor de conta no topo** (só com >1 conta ativa; lembrado em `localStorage`): o `main.js` anexa
   `?account=N` a toda rota de dados (`/api/me|users|accounts|market|klines|healthz` ficam fora).
4. **Conta sem bot = só leitura**: `account_bot()` devolve um `ReadOnlyAccount` (`web/accounts.py`) com o
   mesmo shape que `collect_*` lê do bot — `exchange` = `BitgetConnection(credentials=...)` da conta,
   `known_positions` = posições abertas na corretora (cache 5 s), `trade_store=None`. Assim `/api/live`,
   `/api/summary`, `/api/fills` funcionam (saldo, margem, não realizado, realizado do dia, funding, posições,
   fills); `/api/history`, `/api/pnl_report` respondem vazios (sem TradeStore). Pausar/Retomar/Fechar → **409**.
   Conta sem chaves → 404. A etiqueta "só leitura" aparece no topo e os botões de controle somem.
5. Socket.IO só conecta para quem é dono da conta do bot (os eventos são broadcast do bot deste processo);
   os demais usuários ficam no polling HTTP, que resolve a conta deles.

## 3b. Fase 2b — ambiente por conta, cache por conta (PR C)

Entregue:

1. **Ambiente por conta**: coluna `accounts.environment` (`demo`|`prod`, ALTER idempotente no boot). A conta do
   bot (conta 1) segue o processo: o seed grava `BITGET_DEMO` do `.env` nela (na criação e na migração da coluna)
   e `POST /api/accounts/<id>/environment` responde 400 para ela. As outras escolhem no cadastro (campo
   Ambiente) ou em **Editar**; trocar o ambiente zera a última checagem e descarta o handle só-leitura.
   `BitgetConnection(credentials=..., demo=...)`: `demo` por conta (header `paptrading`); `None` = processo.
   Badge DEMO (amarelo) / PROD (vermelho) na tabela de Contas e ao lado do seletor do topo.
2. **Cache dos KPIs por conta**: `data._binance_summary` guarda uma entrada por objeto exchange (bot e cada
   handle só-leitura têm o seu) com TTL de 15 s; **rate limit** simples: mesmo com falha da corretora, no mínimo
   5 s entre rajadas de chamadas privadas da mesma conta (antes, a falha era re-tentada a cada poll de 5 s).
   Entradas vencidas são descartadas a cada chamada (handle trocado não vaza).

## 3c. Fase 2b — histórico/P&L de conta sem bot (PR D)

Entregue (sem TradeStore por conta):

1. **`/api/pnl_report?account=N`** em conta sem bot usa o **extrato da corretora** como fonte de trades
   (`web/pnl_report.py`): cada lançamento `REALIZED_PNL` vira um "trade" (fechamento na corretora, sem
   qty/preços/lado: o bill não traz), o por-símbolo soma realizado + taxas + funding por par, hoje/7d/30d e o
   calendário vêm do extrato como já vinham. O piso `PNL_SINCE_UTC` (reset de banca do bot) **não** se aplica a
   essas contas; sem snapshots de equity, a % usa a equity ao vivo.
2. **Card "P&L da conta"** na visão geral da conta só-leitura (`#ro-pnl-card`: hoje/7d/30d + por símbolo), com
   link para a análise completa em P&L; a página P&L inteira (abas da conta, trading, detalhes, símbolo, income)
   funciona para a conta.
3. `/api/fills?account=N` já lia os fills com as chaves da conta; coberto por teste com respostas fake.

Fica para depois:

- Outras exchanges no cadastro (só Bitget hoje).
- Round-trips (qty/preços/lado) de conta sem bot a partir dos fills, se a lista de "Detalhes" precisar deles.

## 4. Fase 3 — um bot por conta (multi-processo)

**Feito (PR 1): worker por conta.** `python -m trading_bot.core.worker N` (ou `TRADING_BOT_ACCOUNT_ID=N`)
lê a conta N no `platform.db`, decifra as chaves em memória, popula `os.environ` e só então importa
`trading_bot.core.bot` (o `config` é montado do env no import; `.env` não sobrescreve o que já está no
ambiente). Força: `BITGET_API_KEY/SECRET/PASSPHRASE` da conta, `BITGET_DEMO` (prod → false),
`TRADING_BOT_EXCHANGE=bitget`, `TRADING_BOT_RUNTIME_DIR=runtime/accounts/N` (lock, state, trades.db e log
isolados), Telegram/relatório diário/dashboard/métricas desligados, `TRADING_BOT_START_PAUSED=true` e
`TRADING_BOT_CONTROL_FILE_ENABLED=true` (sem efeito até o PR 2). O resto (MARTINGALE_*, STRATEGY,
TRADING_BOT_ENVIRONMENT...) herda do `.env`, igual à conta 1. Recusa conta 1, inexistente, inativa, não-bitget
ou sem chaves. Conferir antes de subir: `TRADING_BOT_ACCOUNT_DRY=1 .venv/bin/python -m trading_bot.core.worker N`
imprime o env com os segredos mascarados e sai sem importar o bot. Não subir na VM antes do PR 3
(o `update_server.sh` atual não conhece o worker).

**Feito (PR 2): canal de controle `control.json`.** O dashboard escreve `runtime/accounts/N/control.json`
(`trading_bot/core/control_file.py: write_control`); o worker lê a cada ciclo do monitor
(`TradingBot._apply_control_file`, só com `TRADING_BOT_CONTROL_FILE_ENABLED=true` — a conta 1 nunca lê).
Formato: `{"paused": bool, "new_cycles": bool, "commands": [{"id", "cmd": "close_all"|"close_position"|"drain"|"undrain"|"swap",
"symbol", "side", "to" (só no `swap`: a moeda de destino), "reason"}]}`. `paused` e os comandos são consumidos (somem do arquivo depois de
aplicados; assim o stop de portfólio/kill switch pausam sem o arquivo religar); cada comando ganha um ack
`{"id", "ok", "error", "at"}` em `control_ack.json`. `new_cycles` é estado e fica: `false` = conta
pré-paga sem crédito — o martingale não abre ciclo novo (base de uma perna zerada), mas ciclos abertos
continuam adicionando níveis e fecham no TP normalmente; `true` libera. Latência = ciclo do monitor.
Retomar uma conta à mão: acrescentar `"paused": false` em `runtime/accounts/N/control.json` (editar, não
sobrescrever: `new_cycles` deve ser preservado).

**Feito (PR 3): supervisor no `update_server.sh`.** Além do screen `bot` da conta 1 (inalterado), o
deploy (e o restart manual `SKIP_GIT_PULL=1 SKIP_TESTS=1 bash scripts/update_server.sh`) sobe um screen
`bot-accN` para cada `runtime/accounts/N/worker.enabled` (marcador criado à mão; N ≠ 1), rodando
`scripts/run_bot_loop.sh` (mesmo wrapper de auto-restart com backoff) com `BOT_MODULE=trading_bot.core.worker
BOT_ARGS=N RESTART_LOG=runtime/accounts/N/restart.log`; stdout/stderr do worker vão para
`runtime/accounts/N/worker.out.log`, o log do bot continua em `runtime/accounts/N/trading_bot.*.log`. A cada
rodada, os workers existentes são parados como a conta 1 (SIGTERM → SIGKILL por padrão de processo
`trading_bot\.core\.worker N`, nunca `pkill -f run_bot_loop`) e relançados só se o marcador ainda existir;
sem marcador = parado e não relançado. Sem `runtime/accounts/` nada muda. O comando do screen vive só em
`scripts/start_worker.sh N` (idempotente: screen já listado = não relança; recusa N não inteiro ou 1), chamado
pelo deploy e pelo supervisor em runtime abaixo. Caminho da 2ª conta na VM hoje é **automático**:

1. Cadastrar a conta N no painel (prod). Testar conexão OK (na criação ou no botão) cria
   `runtime/accounts/N/worker.enabled` sozinho — **o marcador continua sendo a fonte de verdade**.
2. Em até 30 s o supervisor em runtime sobe `bot-accN` (pausado, `START_PAUSED`); `screen -ls` lista `bot` e
   `bot-accN`; `tail runtime/accounts/N/worker.out.log runtime/accounts/N/trading_bot.*.log`.
3. Retomar pelo painel. Desligar: botão "Desligar bot" na tabela Contas (admin) ou desativar a conta — ambos
   removem o marcador; trocar o ambiente também remove (o worker nasce com o ambiente da conta) e a próxima
   checagem ok religa. À mão ainda vale: `touch`/`rm runtime/accounts/N/worker.enabled`.

**Feito: supervisor em runtime (`trading_bot/web/worker_supervisor.py`).** Thread daemon do dashboard (padrão
de credits/webpush, `TRADING_BOT_WORKER_SUPERVISOR`, default true) a cada 30 s: desejado = conta ativa, com
chaves, `last_check_ok`, fora do processo (`id ∉ BOTS`) e com marcador; real = screens `bot-accN` em
`screen -ls`. Falta → `scripts/start_worker.sh N` (N inteiro validado; sem chave em argumento — o worker lê o
`platform.db`); sobra (marcador removido/conta inativa) → `screen -S bot-accN -X quit` (o bot trata SIGHUP como
shutdown limpo e salva o estado; nunca `pkill -f`). Checagem falhando numa conta já viva **não** derruba o
worker. Teto `TRADING_BOT_MAX_WORKERS` (default 15; worker ≈ 90 MB RSS): além dele não lança (WARNING) e a
conta fica na fila. Falha de lançamento = WARNING e tenta no ciclo seguinte. Durante o deploy o
`update_server.sh` mantém `runtime/deploy.lock` (trap no EXIT) e o supervisor pula o ciclo (lock > 10 min é
ignorado: deploy abortado sem trap). Rotas: `POST /api/accounts/<id>/worker {enabled}` (admin; cria/remove o
marcador), `/api/accounts` traz `worker_enabled`; `/api/admin/clients` traz `worker_state` por conta
(`running | starting | queued_full | disabled | readonly`) e `workers: {running, max}` — a página Clientes
mostra "Bots: 3/15 neste servidor" e "fila: servidor cheio (N/15)"/"iniciando" no status.

**Feito (PR 4): heartbeat por conta.** O mesmo `scripts/heartbeat.py` do cron (a cada 2 min, entrada do
cron inalterada) vigia, além da conta 1, cada `runtime/accounts/N/worker.enabled`: processo
`-m trading_bot.core.worker N` vivo (pgrep ancorado — `worker 2` não casa `worker 22`) e mtime do
`trading_bot.*.log` mais novo do diretório dentro de `HEARTBEAT_STALE_MINUTES` (sem log = caído). Estado e
re-aviso (30 min) independentes por conta em `heartbeat_state.json["accounts"][N]`; o aviso vai para o mesmo
Telegram do operador com o rótulo ` conta N` (as mensagens da conta 1 não mudam). Sem marcador = não vigia e
esquece o estado; sem `runtime/accounts/` nada muda.
   Parar de vez: `rm runtime/accounts/N/worker.enabled` e rerodar o passo 4.

**Feito (PR 5): `WorkerAccount` no dashboard.** `account_bot()` (`trading_bot/web/app.py`) devolve, para uma
conta com `runtime/accounts/N/` (marcador `worker.enabled` ou um `bot_state.*.json` já gravado), um
`WorkerAccount` (`trading_bot/web/accounts.py`, subclasse do `ReadOnlyAccount`) em vez do handle só-leitura.
Estado (`paused`, posições, capital inicial, pico, contadores, `start_time`) vem do `bot_state.*.json` mais novo
do diretório (releitura a cada 2 s); trades/P&L/calendário/ranking do `trades.*.db` do worker (mesmo
`TradeStore` da conta 1, aberto no processo do dashboard — SQLite em WAL aceita o leitor); saldo, mark price e
extrato continuam vindo da Bitget com as chaves da conta, como na só-leitura. `running` = log
`trading_bot.*.log` do worker escrito há < 5 min. Escada do card Posições abertas, das linhas do gráfico do par e dos pares do Pulso: `ladder` no `/api/live`, montada por
`core/martingale.build_ladder` (a mesma da conta 1) com `martingale_view` + `martingale_legs` do `bot_state` (gravados a cada
mudança de nível) e as posições da corretora; conta só leitura recebe as posições com degrau e alvo "—". Controles: Pausar/Retomar escrevem `paused` no `control.json`
(merge; `new_cycles` preservado) e voltam na hora — o worker aplica no ciclo seguinte e agora salva o state
imediatamente (o payload do state ganhou a chave `paused`), então o painel reflete a pausa em segundos; Fechar
posição / Fechar tudo acrescentam um comando com id e esperam o ack em `control_ack.json` por até 15 s
(erro do worker → 500 com a mensagem; sem resposta → 500 "não respondeu", o comando fica na fila). `has_bot`
(`/api/me`, `/api/accounts`, `data-has-bot` do painel) passa a valer para contas com worker — os botões aparecem;
trocar ambiente/desativar uma conta com worker remove o marcador e o supervisor desliga o worker (ver acima; antes
era recusado). Conta sem `runtime/accounts/N/` segue só-leitura
(409 nos controles); conta 1 e `?account` ausente continuam no bot do processo. Fora: painel do martingale
(escada/pernas) para a conta com worker — precisa do runner, fica `null` (a planilha renderiza sem score).
**Primeiro PR da fase que mexe no processo do dashboard: o deploy reinicia a conta 1 (~1 min de 502).**

**Feito (PR 6): créditos pré-pagos ("gás").** Cada conta tem `accounts.credit_pct` (default 20; conta 1 = 0,
editável pelo admin) e um extrato `credit_ledger(id, account_id, ts, kind 'topup'|'consume', amount > 0, ref, note)`
no `platform.db`; saldo = Σ topup − Σ consume. O consumo é DERIVADO do `trades.*.db` da conta
(`trading_bot/web/credits.py`): cada ciclo do martingale é uma linha de `trades` (a base abre, o TP fecha a mesma
linha), então `ref` = `"{trades.id}@{opened_at}"`; cobra `credit_pct`% do `pnl_net` de cada ciclo fechado POSITIVO há mais de 1 h
(carência pro `pnl_reconciler` acertar fees/funding); ciclo negativo não consome nem compensa; idempotente por
`(account_id, ref)` (índice único), por isso pode rodar quantas vezes quiser. O arquivo é lido só-leitura
(`mode=ro`, sem abrir `TradeStore`). Roda em dois lugares, ambos fail-open: no `GET /api/live?account=N` de uma
conta com worker (no máximo 1× por minuto por conta; a resposta ganha `credits: {balance, credit_pct, exhausted,
low, ledger}`) e numa thread daemon do processo do dashboard a cada 5 min para todas as `runtime/accounts/N/`
(a trava vale com o painel fechado). **Trava:** saldo ≤ 0 → `new_cycles: false` no `control.json` da conta (PR 2:
o martingale não abre ciclo novo, os abertos terminam no TP); saldo > 0 → `true`; só escreve quando o valor
desejado difere do que está no arquivo. O saldo pode ficar negativo uma vez (ciclo fechando com saldo pequeno) —
aceito, a recarga seguinte cobre. Conta 1, conta com `credit_pct` 0 e conta sem `runtime/accounts/N/` nunca
consomem nem são travadas. Painel: chip no topo da conta com worker — verde `créditos $X · 20%`, amarelo quando
saldo < max($5, 2× o último consumo), vermelho `sem crédito — ciclos novos não abrem`; conta 1 não mostra nada.
Saldo ≤ US$ 2 (`credits.NOTICE_USD`, campo `notice`: `low` | `blocked` | `empty`): faixa no topo de todas as páginas, sem botão
de fechar, até a recarga cair. `empty` = o saldo zerou por causa do assistente de IA e o robô ainda abre ciclos (a trava ignora `ia:`).
Admin: botão **Créditos** na página Contas (saldo, últimos lançamentos, recarga, percentual).

Operação: créditos. O cliente paga **em reais, por PIX**, fora da plataforma (a API da Bitget não transfere
entre contas de terceiros); o admin lança o valor em R$ e o painel converte para USDT pela cotação USDT/BRL de
`fx.usd_brl()` no ato (a mesma do badge de câmbio): `amount_usdt = round(amount_brl / rate, 4)`, ledger com
`ref 'pix'`, colunas `amount_brl`/`rate` e note `PIX R$ 50.00 @ 5.6200 (binance, <horário>) → 8.8968 USDT`. Sem
cotação em nenhuma fonte → **503** e nada é lançado (nunca chuta cotação). Recarga mínima `credits.MIN_TOPUP_BRL`
(R$ 50) → abaixo disso **400**. O saldo e o consumo seguem em USDT.
**Como o cliente paga:** clicando no chip de créditos do topo abre "Comprar créditos": valor em R$ (mínimo 50),
equivalente em USDT pela cotação de agora, QR code e copia-e-cola gerados no servidor por `GET
/api/pix/credits?amount_brl=X` (`trading_bot/web/pix.py`: BR Code EMV estático com valor, CRC16-CCITT; QR via
`segno`), mais a chave e o nome do recebedor e a instrução de mandar o comprovante no WhatsApp. Os dados do
recebedor vêm SÓ do env (`TRADING_BOT_PIX_KEY/NAME/CITY`, §5): com a chave vazia a rota responde 404 e o modal só
explica que a recarga é combinada com o operador.
Pelo painel: Contas › Créditos › Valor em R$ (mostra cotação e o equivalente em USDT) › Lançar; "avançado: valor
em USDT" lança USDT direto, sem conversão. Por API, com o cookie de sessão de um admin e o CSRF da página
(`X-CSRF-Token`, o mesmo das outras rotas `/api/accounts`):

```bash
# saldo, percentual, extrato (dono da conta ou admin) e rate_brl (cotação atual ou null)
curl -b cookies.txt https://app.orbe.trade/api/accounts/2/credits
# recarga de R$ 50 por PIX (admin): vira USDT pela cotação de agora; a resposta traz topup {amount_brl, rate, amount_usdt}
curl -b cookies.txt -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
     -d '{"amount_brl": 50, "note": "PIX 28/11", "credit_pct": 20}' https://app.orbe.trade/api/accounts/2/credits
# lançamento manual em USDT (sem conversão); amount 0 só troca o percentual
curl -b cookies.txt -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
     -d '{"amount": 10, "note": "ajuste"}' https://app.orbe.trade/api/accounts/2/credits
```

A recarga liquida na hora: se o saldo voltar a > 0 o `control.json` recebe `new_cycles: true` na mesma resposta e o
worker libera a base no ciclo seguinte do monitor. Para zerar a cobrança de uma conta (ex. a sua), `credit_pct: 0`.
`reset_bot_state.py` apaga o `trades.db` da conta, mas o extrato vive no `platform.db` e sobrevive; um `trades.db`
novo recomeça os ids em 1, por isso o `ref` leva o `opened_at` junto — ciclos novos continuam sendo cobrados.

### 4b. Pagamento automático via Asaas (PR I)

Com `TRADING_BOT_ASAAS_API_KEY` no env o botão do chip de créditos troca o PIX estático por uma **cobrança dinâmica
do Asaas** (`trading_bot/web/asaas.py`): o cliente digita o valor (R$ 50 a R$ 5.000), clica **Gerar cobrança
PIX**, paga o QR/copia-e-cola e o crédito cai sozinho. Sem a chave nada muda (fica o fluxo de §4).

Desenho (pesquisa em `docs.asaas.com`, API v3): 1 conta da plataforma = 1 `customer` no Asaas (criado na primeira
compra com `name` = display name do dono, `cpfCnpj` = **CPF da conta**, `externalReference acct:<id>`,
`notificationDisabled`; o `cus_...` fica em `accounts.asaas_customer_id`). O CPF é obrigatório para criar cliente no
Asaas, por isso **o operador cadastra o CPF do titular** na página Contas (Editar › CPF, ou na criação); validado
pelos dígitos verificadores, guardado só com dígitos, devolvido sempre mascarado (`***.456.789-**`). Sem CPF a rota
responde 400 `cadastre o CPF` e o modal pede para falar com o operador.

- `POST /api/pix/charges[?account=N]` `{amount_brl}` (dono ou admin; CSRF): `POST /v3/payments` com `billingType
  PIX`, `value`, `dueDate` = hoje (BRT), `description "Créditos Orbe"`, `externalReference
  credits:<account>:<uuid4>`; depois `GET /v3/payments/{id}/pixQrCode`. Linha em `pix_charges` (status `pending`,
  `expires_at` = agora + 30 min: validade **no painel e no poller**; o QR do Asaas vale mais e um pagamento tardio ainda
  credita pelo webhook). Resposta `{charge_id, amount_brl, payload, qr_image (data URI PNG), expires_at}`.
  404 com Asaas desligado, 400 fora da faixa/sem CPF, 502 se o Asaas falhar.
- `GET /api/pix/charges/<id>` → `{status, amount_brl, net_brl, credited_usdt, expires_at}`; o modal consulta a cada 5 s.
  Status: `pending` → `paid` (ou `paid_pending_fx` enquanto não há cotação) · `expired`.
- `POST /api/pix/webhook` (sem login, sem CSRF): exige header `asaas-access-token` igual a
  `TRADING_BOT_ASAAS_WEBHOOK_TOKEN` (comparação em tempo constante; token vazio no env = recusa tudo, 401). Deduplica
  por `event.id` (`asaas_webhook_events`). Só `PAYMENT_RECEIVED` com `billingType PIX` (conta PF: `CONFIRMED` pode ficar em cautela até 72 h e ser estornado, por isso não credita) interessam;
  acha a cobrança por `payment.id` (ou `externalReference`); desconhecida → 200 e log. **Re-consulta** `GET
  /v3/payments/{id}` e só credita se a API disser `RECEIVED` (nunca pelo payload). Responde 200 para tudo
  que não é nosso/repetido/ainda pendente, **500 só em erro nosso** (o Asaas retenta até 15× e aí interrompe a fila).
- `credit_paid_charge(platform, charge, payment, rate)` (webhook e poller): `net = netValue` (líquido após a tarifa
  do Asaas; fallback `value`), `rate = fx.usd_brl()`, `usdt = round(net / rate, 4)`, `add_credit(..., "topup", ref
  "asaas:<pay_id>", note "PIX Asaas R$ 100.00 (líquido R$ 98.01) @ 5.6200 → 17.4395 USDT", amount_brl=net,
  rate=rate)`. Índice único em `credit_ledger (account_id, ref) WHERE ref LIKE 'asaas:%'`: repetido não dobra.
  Sem cotação → `paid_pending_fx` (nunca perde pagamento). Depois `settle_credits` religa `new_cycles` na hora.
- Poller: o daemon de créditos (5 min) chama `reconcile_pending_charges`: `pending` vencida → `expired`; `pending`
  com > 2 min → `GET /v3/payments/{id}` e credita se pago (webhook perdido/fila interrompida); `paid_pending_fx` →
  tenta creditar de novo com a cotação atual.

Setup do operador:
1. Conta Asaas (produção) com chave PIX cadastrada; gerar a chave de API em Integrações › API. Para testar, conta
   separada em `sandbox.asaas.com` com chave própria e `TRADING_BOT_ASAAS_SANDBOX=true` (base
   `https://api-sandbox.asaas.com/v3`).
2. `.env` da VM: `TRADING_BOT_ASAAS_API_KEY`, `TRADING_BOT_ASAAS_WEBHOOK_TOKEN` (≥ 32 chars aleatórios, ex.
   `openssl rand -hex 24`), `TRADING_BOT_ASAAS_SANDBOX`. Reiniciar o dashboard.
3. Painel Asaas › Integrações › Webhooks › novo: URL `https://app.orbe.trade/api/pix/webhook`, **Token de
   autenticação** = o mesmo valor do env, API v3, fila **não sequencial**, e-mail do operador, eventos
   `PAYMENT_RECEIVED` (pode habilitar `PAYMENT_CONFIRMED` também; é ignorado com 200). Caddy já termina TLS; a rota não exige
   cookie nem Bearer (o Asaas não manda — exigir derruba a fila com 403).
4. Cadastrar o CPF do titular de cada conta cliente (Contas › Editar › CPF).
5. Teste em sandbox: gerar uma cobrança pelo modal, pagar com uma segunda conta sandbox via `POST
   /v3/pix/qrCodes/pay` `{"qrCode": {"payload": "<copia e cola>"}, "value": 50}` (chave da conta pagadora) e conferir
   o crédito no extrato; se o pagamento do QR dinâmico não for aceito no sandbox, usar "Confirmar recebimento" no painel
   sandbox (vira `RECEIVED_IN_CASH`, que **não** credita: só confirma a entrega do webhook) e validar o crédito pelo
   poller com a cobrança marcada `RECEIVED`.

Atenção: após **15 falhas consecutivas** o Asaas **interrompe a fila** daquele webhook e para de enviar (eventos
ficam guardados 14 dias); reativar em Integrações › Webhooks (ou `PUT /v3/webhooks/{id}` `{"interrupted": false}`).
O poller cobre o período sem webhook. Tarifa atual do Asaas: R$ 1,99 por PIX recebido, já descontada no `netValue`
que é creditado (TERMOS §4).

Ainda exige (fora do código): **faturamento/termos** — responsabilidade por ordens em conta de terceiros é
jurídica antes de técnica; definir antes de abrir a plataforma a terceiros. Opcional (PR 7): Prometheus/Telegram
por conta, perfil por conta, Socket.IO para workers, systemd no lugar do screen.

## 5. Variáveis novas

| Env | Para quê | Default |
|---|---|---|
| `TRADING_BOT_PLATFORM_DB_PATH` | caminho do `platform.db` | `runtime/platform.db` |
| `TRADING_BOT_PLATFORM_SECRET` | segredo da cifra das chaves | cai em `TRADING_BOT_DASHBOARD_SECRET_KEY` |
| `TRADING_BOT_ASSISTANT_ENABLED` | liga o assistente de IA do painel (§6) | `false` |
| `ANTHROPIC_API_KEY` | chave do SDK `anthropic` usada só pelo assistente (processo do dashboard) | vazio → rotas respondem 502 |
| `TRADING_BOT_PIX_KEY` | chave PIX do recebedor para a compra de créditos (§4) | vazio → `/api/pix/credits` 404 e o painel não mostra como pagar |
| `TRADING_BOT_PIX_NAME` | nome do recebedor no BR Code (ASCII, ≤ 25) | vazio |
| `TRADING_BOT_PIX_CITY` | cidade do recebedor no BR Code (≤ 15) | vazio |
| `TRADING_BOT_ASAAS_API_KEY` | chave da API do Asaas: liga o PIX automático (§4b) | vazio → desligado, fica o PIX estático |
| `TRADING_BOT_ASAAS_SANDBOX` | `true` usa `api-sandbox.asaas.com` (chave do sandbox) | `false` (produção) |
| `TRADING_BOT_ASAAS_WEBHOOK_TOKEN` | `authToken` do webhook no painel Asaas; o endpoint compara com o header `asaas-access-token` | vazio → webhook responde 401 |
| `TRADING_BOT_WEBPUSH_ENABLED` | liga o Web Push a cada trade fechado (§7) | `false` |
| `TRADING_BOT_WEBPUSH_VAPID_PUBLIC` / `_PRIVATE` | par VAPID (base64url, 87 e 43 chars); sem os dois o recurso fica desligado | vazio |
| `TRADING_BOT_WEBPUSH_CONTACT` | `mailto:` do operador, exigido pelos push services (Apple/Google/Mozilla) | `mailto:admin@localhost` |
| `TRADING_BOT_CREDITS_CHARGE_DEMO` | cobra crédito também em conta demo pelo `credit_pct` cadastrado (medir o uso); só ciclos fechados depois de ligar (marco `credits_since` no control.json) | `false` |
| `TRADING_BOT_WORKER_SUPERVISOR` | thread do dashboard que liga/desliga o screen `bot-accN` conforme `worker.enabled` (§4) | `true` |
| `TRADING_BOT_INCOME_LEDGER` | thread do dashboard que guarda o extrato da corretora e a PTAX do BCB no `platform.db` a cada 6 h (§10) | `true` |
| `TRADING_BOT_PAIR_BLACKLIST` | blacklist de pares da plataforma (todas as contas/workers): nunca entra por score, auto-pairs, vaga livre nem planilha, não aparece no painel; perna já aberta segue até o TP (sem adição nem ciclo novo); `/undrain` recusa | `BCHUSDT` |
| `TRADING_BOT_MAX_WORKERS` | teto de workers por servidor; além dele a conta fica na fila ("servidor cheio") | `15` |

Sem segredo nenhum, o seed cria a conta 1 **sem** as chaves e avisa no log (o bot continua usando o
.env normalmente; só a tabela fica sem elas).

## 6. Assistente de IA (PR A)

Chat lateral no dashboard (botão **Assistente** no topo, só com `TRADING_BOT_ASSISTANT_ENABLED=true` e numa conta
com bot/worker) que explica a conta ao dono dela com os números reais: estado, trades, P&L, taxas/faixa da planilha,
créditos e trechos desta documentação. Desenho em `trading_bot/ai/assistant.py` + `trading_bot/web/assistant_routes.py`.

**O que faz.** `POST /api/assistant?account=N {message, conversation_id?}` → `{conversation_id, reply, tool_calls,
usage, remaining_today}`; `GET /api/assistant/history?account=N&conversation_id=` → últimas 50 mensagens. Modelo
`claude-sonnet-5-5` (constante, SDK oficial `anthropic`, thinking desligado, effort low, `max_tokens` 1024, timeout 60 s)
num loop tool-use de até 4 leituras por mensagem. Ferramentas, todas só-leitura e amarradas ao handle que `account_bot()`
resolveu para a sessão (o modelo nunca escolhe a conta): `estado` (pausado/rodando, equity, P&L, pico, posições,
pernas do martingale), `trades` (últimos ≤ 50 fechados do `TradeStore` da conta), `pnl` (mesmo `build_report` do
`/api/pnl_report`), `taxas_planilha` (`build_fees` + faixa CoinTech2u da equity), `creditos` (`credits.summary`; vazio
na conta 1), `docs` (trechos de `MARTINGALE_HEDGE.md`/`PLATAFORMA.md` por palavra-chave, ≤ 4k chars). Resultado de
ferramenta vai como JSON passado por `redact()` e truncado: é dado, não instrução (o system diz isso). Histórico em
`platform.db` (`assistant_conversations`, `assistant_messages`), uma conversa nunca atravessa usuário/conta.

**O que nunca faz.** Não opera: nenhuma ferramenta de ordem, pausa, `control.json`, parâmetros ou recarga — nem com
confirmação. Não sugere ordens específicas, não dá conselho de investimento, não promete retorno; sem dado, diz que
não tem. Nunca roda dentro do bot/worker (só no processo web) e nunca vê chaves (as ferramentas usam o handle já
autenticado; `ANTHROPIC_API_KEY` fica no cliente do SDK).

**Limites.** `login_required` + CSRF (`X-CSRF-Token`) no POST; conta que não é do usuário → 404 antes de tocar no
modelo; cota e cobrança abaixo (429/402); 1 pedido em voo por usuário → 409; erro/timeout do provedor → 502 e nada
gravado. A chamada roda num `ThreadPoolExecutor(2)` do módulo para não ocupar os workers do Flask.

### Cobrança do assistente (PR D)

Regra em `trading_bot/web/ai_billing.py`, aplicada na rota antes de tocar no modelo (`decide`) e depois da resposta
(`charge`); preços em `trading_bot/ai/pricing.py`.

- **20 mensagens grátis por usuário por dia UTC** (`role='user'` em `assistant_messages`, todas as contas do
  usuário). Da 21ª em diante a mensagem é **cobrada do ledger de créditos da conta** (`credit_ledger`, mesmo saldo
  que o robô consome: um número só), e só é aceita se o saldo era **> 0 antes** da chamada; sem saldo → **402**
  `sem crédito para o assistente; recarregue créditos` e o provedor não é chamado.
- **Valor** = `max(custo × IA_MARKUP, IA_MIN_CHARGE)` USDT, com `IA_MARKUP = 2.0` (cobre a API e a margem) e
  `IA_MIN_CHARGE = 0.01`; 1 USDT = 1 USD. Linha `kind='consume'`, `ref='ia:<conversa>:<mensagem>'` (idempotente pelo
  índice único: repetir a cobrança não dobra), `note='assistente IA (N tokens, modelo)'` — aparece no extrato de
  `GET /api/accounts/<id>/credits` como qualquer consumo. Cada mensagem do assistente grava `model` e `cost_usd` em
  `assistant_messages` (o relatório diário grava `cost_usd` em `assistant_reports`: custo do operador, não cobrado).
- **Isentos.** Admin (operador): ilimitado, nunca cobra. Conta com `credit_pct ≤ 0` (conta 1): nunca cobra, mas a
  cota de 20/dia continua valendo para usuário não-admin → 429 como antes.
- **IA nunca trava ciclo.** A trava `new_cycles` do `settle_credits` olha `credit_balance(trading_only=True)`, que
  ignora as linhas `ia:`; saldo zerado pela IA só para o chat (402), o martingale segue. O caminho 402 não escreve
  `control.json`.
- **Resposta** ganha `billing: {free_remaining, charged_usdt, balance}` (`free_remaining` `null` para admin;
  `balance` só quando a mensagem foi cobrada). O painel mostra "N grátis restantes hoje" e, zerado, "cobrando dos
  créditos (≈ $X por mensagem · saldo Y)"; 402 mostra a mensagem e desliga o Enviar.
- **Rate limit.** 10 POSTs por usuário por minuto (janela deslizante em memória, por processo) → 429 com
  `Retry-After`, além do 409 de pedido em voo. Login é obrigatório na rota, então não há limite por IP.
- **Tabela de preços** (USD por 1M tokens, conferida em 2026-11-28 na tabela da skill `claude-api`, cache
  2026-11-03): `claude-sonnet-5-5` 2,00 / 10,00 / cache-read 0,10; `claude-haiku-5-5` 0,10 / 0,50 / cache-read 0,01
  (10% da entrada, razão padrão; a skill não lista). Modelo fora da tabela → custo `None`, cobra o mínimo e avisa no
  log (nunca zero). A rota ainda não soma `cache_read_input_tokens` (o loop do PR A agrega só input/output), então o
  custo gravado é um teto: tokens lidos do cache entram a preço de entrada cheia.

**Custo (estimativa do desenho).** ≈ US$ 0,10–0,15 por conversa de 6 mensagens com Sonnet 5.5 (system+tools em
cache, ~2 leituras/turno); 20 msgs/dia × 10 contas ≈ US$ 3–5/dia no pior caso (teto pela cota).

**Deploy.** `update_server.sh` roda `pip install -r requirements.txt` (nova dependência `anthropic`). Com a flag
desligada (default) nada muda no painel; ligar = `TRADING_BOT_ASSISTANT_ENABLED=true` + `ANTHROPIC_API_KEY` no `.env`
da VM e restart do dashboard (~1 min de 502, como todo PR que mexe no processo).

### Relatório diário (PR B)

Card **Resumo de ontem** no painel (só com a flag do assistente e numa conta com bot/worker): três blocos **ONTEM /
ATENÇÃO / HOJE** sobre o dia de trading anterior (fuso de `DAILY_PNL_TZ_OFFSET_HOURS`, 0 = UTC, o mesmo do P&L).
Padrão da LeituraHead do CRM: o código (`trading_bot/ai/daily_report.py::collect`) junta os fatos — ciclos fechados
(contagem, ganhos/perdas, líquido, taxas, melhor/pior), pernas abertas (nível, não realizado), equity/pausado, créditos
(saldo, consumo do dia; não na conta 1) e quedas do worker (`restart.log` cruzado com o log do bot: parada pedida, como
deploy, não conta; chave sem permissão de Futuros vira aviso próprio) — e o modelo `claude-haiku-5-5` só escreve
a prosa (system de 3 linhas, `max_tokens` 400, effort low, sem ferramentas). `GET /api/report/daily?account=N[&day=]`
devolve `{day, content, generated_at, model, fallback}`: gravado em `assistant_reports` (1 por conta/dia, `INSERT OR
IGNORE`) ou gerado na hora; `?force=1` (só admin, link "regenerar") substitui. Um daemon no processo do dashboard
(`daily_report.start_daemon`, a cada 5 min) pré-gera o de ontem para a conta 1 e para cada conta com worker na
primeira passagem após 00:10 do dia — uma passagem por dia, então o card abre instantâneo. **Fallback:** sem chave,
erro/timeout do provedor ou resposta sem os três títulos, o mesmo dict vira um texto fixo gerado por código
("resumo automático (sem IA)") e **não é gravado**, para a próxima tentativa usar o modelo. Custo ≈ **US$ 0,0005 por
relatório** (≈ 2–4k tokens de entrada, ≤ 300 de saída no Haiku 5.5): 10 contas × 365 dias < US$ 2/ano.

### Agente do operador (PR C)

Mesmo painel do assistente, com um toggle **Conta | Operador** que só o `admin` vê: o escopo `operator` manda
`POST /api/assistant {message, conversation_id?, scope: "operator"}` (e `GET /api/assistant/history?scope=operator`)
para o agente de `trading_bot/ai/operator.py`, que roda o mesmo loop do `Assistant` (≤ 4 leituras por mensagem) com
outro system e outras ferramentas, no modelo `claude-haiku-5-5` (thinking adaptativo default, effort low, `max_tokens`
1500). Não-admin com `scope=operator` → 403 antes de tocar no modelo. Conversas gravadas nas mesmas tabelas com
`account_id = 0`; a cota de 20 mensagens/dia é a mesma do usuário admin. Tudo atrás de `TRADING_BOT_ASSISTANT_ENABLED`.

**Escopo: uma conta por pedido.** O agente diagnostica só a conta exibida no painel (`?account=N`, que o `fetch` do
painel já anexa; sem ela, a 1ª conta ativa do usuário). A rota valida no servidor que a conta existe e é do usuário
(admin: qualquer uma) — 404 senão — e amarra o id em `OperatorTools(platform, N)`; nenhuma ferramenta recebe conta do
modelo. No navegador a conversa do operador fica separada por conta.

**Ferramentas (só-leitura, arquivos de `RUNTIME_DIR` com nomes fixos da conta amarrada; o modelo nunca passa conta nem
caminho).** `conta` (id, usuário, ambiente, ativa, pasta/`worker.enabled`, pausada pelo
`bot_state`, rodando = log do bot escrito há < 5 min, saldo de créditos); `log_bot(linhas≤200, filtro?)` (cauda
de `trading_bot.*.log` da conta — `runtime/` para a 1, `runtime/accounts/N/` para as outras — com filtro de substring
antes da cauda); `log_worker_out(linhas≤200)` (`worker.out.log` do wrapper; conta 1 → `restart.log`);
`reinicios` (entradas do `restart.log` das últimas 48 h + contagem de "Iniciando bot"); `heartbeat`
(só a fatia da conta em `heartbeat_state.json` + 20 linhas dela em `heartbeat.log`); `controle` (conta>1: `control.json` via `read_control` +
últimos acks); `deploy` (`deploy_info.json`); `erros(horas≤48)` (linhas ERROR/Traceback/WARNING na janela,
agrupadas pelos 80 primeiros chars da mensagem, top 15 com contagem e último horário; horário do log = hora local da
VM). Toda saída passa por `redact()` de novo (arquivos antigos podem ser anteriores ao filtro) e é cortada pela cauda em
6k chars.

**O que nunca faz.** Não executa comando (sem `subprocess`), não reinicia, não faz deploy, não escreve `control.json`
nem qualquer arquivo, não sugere mudar parâmetros de trading. Explica o que o log mostra, a causa provável e o que o
operador pode verificar/rodar **à mão** (comandos citados como texto). Sem dado no log, diz que não mostra.

**Custo.** ≈ **US$ 0,003 por pergunta** (Haiku 5.5: ~15–20k tokens de entrada com 2 leituras de log de 200 linhas,
system em cache, ≤ 1,5k de saída). Teto pela cota diária do admin.

### Agente de onboarding (PR G)

Mesmo painel, chip **Primeiros passos** (todo usuário logado vê; o chip **Conta**/**Minha conta** só aparece numa conta
com bot, e **Operador** só para o admin — botão **Assistente** visível para qualquer usuário, mesmo sem conta ou robô). O
escopo `onboarding` manda `POST /api/assistant {message, conversation_id?, scope: "onboarding"}` (e
`GET /api/assistant/history?scope=onboarding`) para o agente de `trading_bot/ai/onboarding.py`: mesmo loop do
`Assistant`, mesmo modelo/provider do operador (`claude-haiku-5-5`, effort low, `max_tokens` 1500) e **uma só
ferramenta**, `docs`, que lê `docs/TERMOS.md` (prioridade no desempate), `docs/MARTINGALE_HEDGE.md` e, de
`docs/PLATAFORMA.md`, só a §6 (assistente e sua cobrança) — nada de conta, nada fora de `docs/`; a busca por seção é a
mesma função `search_docs` do assistente da conta. O system fala com um cliente novo: serviço, riscos, créditos (20% do
lucro líquido, pré-pagos, não devolvidos), o que fazer (conta Bitget, chave só-trade, 90 USDT), pausar/retomar, suporte
(WhatsApp); cita a seção dos Termos nas regras; nunca promete retorno, nunca minimiza perda total, não dá conselho;
fora dos docs → "não sei" + suporte. Sem `account_bot()`: não exige conta nem bot. Conversas gravadas com
`account_id = -1` (`onboarding.ACCOUNT_ID`); `platform.conversation(cid, user, account_id)` segue isolando — o escopo
da conta passa id ≥ 1 e o operador 0, então uma conversa de onboarding não abre em outro escopo (404). **Cobrança:**
`decide` roda com o id -1, não acha conta (`credit_pct` 0) → **nunca cobra crédito** e **nunca 402**; mas a mensagem
entra na mesma cota de **20/dia** do usuário → 21ª = **429**. Rate limit e 409 iguais. Custo ≈ US$ 0,002 por pergunta.

Página **`/termos`** (`login_required`): `docs/TERMOS.md` servido por `GET /api/docs/termos` (markdown, `login_required`)
e renderizado no cliente pelo `assistant-md.js` (sem `innerHTML`), link **Termos de uso** no menu do perfil.

## 7. Web Push — notificação do navegador a cada trade fechado

Opt-in por usuário, sem Telegram. `web/webpush.py` + `static/sw.js` (servido em **`/sw.js`** pra ter escopo na raiz).
Só existe com `TRADING_BOT_WEBPUSH_ENABLED=true` **e** as duas chaves VAPID: sem isso não há rota, botão nem thread.

- **Assinar**: menu do perfil → **Ativar notificações** → permissão do navegador → `pushManager.subscribe(chave pública)`
  → `POST /api/push/subscribe` (login + CSRF) grava em `push_subscriptions(user_id, endpoint UNIQUE, p256dh, auth, currency, …)`.
  **Desativar** → `DELETE /api/push/subscribe {endpoint}`. O menu mostra ativas / desativadas / bloqueadas pelo navegador.
- **Moeda**: a escolha US$/R$ do painel fica no navegador; ele a manda em `PATCH /api/push/subscribe {endpoint, currency}` ao
  abrir o painel e a cada troca. Cada aparelho recebe na moeda dele (`fx.usd_brl`); sem cotação, o valor sai em dólar.
- **Disparo**: thread `webpush-notify` do dashboard a cada 10 s lê os trades fechados novos de cada conta com bot/worker
  (`exit_at` depois do cursor da conta; cursor em memória + `runtime/push_cursor.json`, inicial = agora, então restart
  não re-envia nem manda histórico) e envia a cada assinatura do **dono da conta**: `"Fechou UNI LONG +$2,01 · conta X"`,
  prefixo `DEMO · ` em conta demo. Admin recebe só das contas dele. 404/410 apaga a assinatura; outro erro soma
  `fail_count` (apaga em 5) e avisa 1× no log. O valor é o `pnl_net` no momento do fechamento (o reconciler pode
  ajustar depois; o painel mostra o final).
- **Avisos de segurança** (`web/security_alerts.py`, só admin ativo): login bloqueado por tentativas, muitas senhas erradas de
  vários endereços ou contra vários usuários, código do autenticador errado várias vezes depois da senha certa (no máximo um
  aviso de cada tipo por hora) e usuário criado como admin ou promovido no painel (sempre avisa).
- **iPhone**: Safari só entrega push a site instalado na Tela de Início (iOS 16.4+); o menu avisa.
- **Gerar as chaves** (na VM, dentro do repo; anexa ao `.env` sem exibir):

```bash
.venv/bin/python -c "from py_vapid import Vapid, b64urlencode as b; from cryptography.hazmat.primitives import serialization as s; v = Vapid(); v.generate_keys(); print('TRADING_BOT_WEBPUSH_VAPID_PRIVATE=' + b(v.private_key.private_numbers().private_value.to_bytes(32, 'big'))); print('TRADING_BOT_WEBPUSH_VAPID_PUBLIC=' + b(v.public_key.public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)))" >> .env
printf 'TRADING_BOT_WEBPUSH_ENABLED=true\nTRADING_BOT_WEBPUSH_CONTACT=mailto:SEU@EMAIL\n' >> .env
```

Trocar o par depois invalida todas as assinaturas (os navegadores precisam ativar de novo). HTTPS é obrigatório (o Caddy já serve).

## 8. 2FA — verificação em duas etapas (app autenticador)

TOTP (RFC 6238, `pyotp`) compatível com Google Authenticator/Authy. `web/twofa.py` + passo 2 em `login.html`.

- **Ativar**: menu do perfil → **Segurança: 2FA inativo** (ou o aviso bloqueante do admin) → `POST /api/2fa/setup` gera um
  segredo **só na sessão** e devolve URI `otpauth://` + QR (SVG via `segno`, o mesmo do PIX) → o usuário digita o código →
  `POST /api/2fa/enable` valida (janela ±1 passo) e só então grava `users.totp_secret_enc` (Fernet da plataforma, como as
  chaves de exchange), `totp_enabled=1` e `totp_recovery_enc` (hashes SHA-256 de **10 códigos de recuperação** `xxxxx-xxxxx`,
  mostrados uma vez). O segredo nunca sai em `/api/*` nem no log.
- **Login em 2 passos**: senha certa + 2FA ativo → `session['2fa_pending']` (não é login: `login_required` recusa) e a mesma
  tela pede o código; `POST /login/2fa` aceita código do app **ou** de recuperação (consumido). Rate limit próprio:
  5 erros / 5 min por IP e por usuário, o mesmo contador do código das ações sensíveis. `/api/*` só aceita a sessão do login.
- **Admin obrigatório** (`TRADING_BOT_DASHBOARD_2FA_REQUIRE_ADMIN`, default `true`): admin sem 2FA vê o aviso "Ative o 2FA para
  continuar" e toda rota com login responde **403**, exceto `/`, `/termos`, `/api/me`, `/api/2fa/setup|enable` e `/logout`.
  Usuário comum: opcional.
- **Ações sensíveis** (`auth.require_2fa_code`): Pausar/Retomar, Fechar tudo, Fechar posição, Substituir chaves, Trocar senha,
  Desativar 2FA e, na página Usuários, criar, trocar papel e redefinir senha exigem o header `X-2FA-Code` válido quando o usuário tem 2FA ativo (o painel pede num modal); sem 2FA passam.
  **Desativar** (`POST /api/2fa/disable`) pede senha atual + código. A senha atual pedida de novo (aqui e em Trocar senha) segue
  o limite do login: 5 erros / 15 min.
- **Sessões** (tabela `sessions`, uma linha por login; o cookie leva o `sid`): **Sair** encerra a deste navegador; trocar ou
  redefinir a senha encerra todas as do usuário (quem trocou a própria continua, com `sid` novo); desativar o usuário também.
  O socket confere a sessão antes de cada envio e é desconectado quando ela acaba. Restart do bot não encerra sessões.
- **Perdeu o celular e os códigos**: na VM, `.venv/bin/python scripts/reset_2fa.py <usuário>` desliga o 2FA direto no
  `platform.db` (sem restart); o admin volta a ver o aviso e cadastra o app de novo.

## 9. Moedas — o dono da conta escolhe em quais moedas o robô opera

Página **Moedas** (`#coins`, grupo Trading): as moedas que o robô pode escolher (as 28 da planilha menos a
`PAIR_BLACKLIST` da plataforma, hoje 27), todas marcadas por padrão. Desmarcar =
bloquear **nesta conta** (regra do robô em `docs/MARTINGALE_HEDGE.md`, "Moedas bloqueadas pelo dono da conta").

- **Troca automática**: `POST /api/accounts/<id>/auto_rotate {on}`, só o dono; ligar pede 2FA ativo e `X-2FA-Code`
  (`docs/MARTINGALE_HEDGE.md`, "Troca automática").
- **Ordem pronta no alvo**: `POST /api/accounts/<id>/target_order {on}`, com as mesmas regras (`docs/ORDEM_NO_ALVO.md`).
- **Rotas** (`web/accounts.py`): `GET /api/accounts/<id>/blocklist` → `{blocked, all, coins: [{coin, color, reasons,
  rank}], avoided, auto_rotate, target_order, scores_updated_at, has_bot, can_edit}` (quem vê a conta lê); `POST {blocked: ["ADA", ...], all}` substitui a
  lista inteira e só o **dono** grava (admin observando → 403, como no perfil; CSRF pelo `X-CSRF-Token`). Moeda fora da
  estratégia ou `all` que não é booleano → 400 (sem teto: dá para bloquear todas). `all: true` = marca "bloquear todas,
  inclusive as novas" (`accounts.blocked_all`; ausente = desligada). `/api/live` devolve `blocked_coins` e `blocked_all`
  da conta com bot/worker.
- **Avaliação e ordem** (`color`, `rank`) vêm do score do runner de um bot **deste processo** (dado público de mercado,
  igual para toda conta). Sem runner com seleção automática a lista aparece sem avaliação; a página não sobe thread de score.
- **Painel** (`main.js`, bloco "Moedas"): busca por nome (ignora caixa e o sufixo USDT), filtros Todas / Liberadas /
  Bloqueadas / Em uso agora, contador "N de 27 liberadas" e, por moeda, a avaliação do robô, a ordem de opção e se há
  posição aberta. Nada vale até **Salvar**: a barra de pendências mostra o que muda e a confirmação avisa quando a moeda
  bloqueada tem posição aberta (o robô não aumenta, ela fecha no alvo). Observador vê tudo desabilitado. Conta sem robô
  salva a escolha para quando ele for ligado. **Bloquear todas** + Salvar liga a marca (aviso "Todas bloqueadas, inclusive
  moedas que entrarem depois. O robô não abre ciclos novos."; moeda nova aparece desmarcada); liberar qualquer moeda (uma
  ou **Liberar todas**) desliga a marca e grava a lista explícita; **Desfazer** volta ao salvo, marca incluída.
- **Onde mais aparece**: selo "bloqueada" nas posições do Início (tabela, pernas e anel) e moeda riscada na lista da
  página Estratégia. Os botões Trocar e Drenar/Manter somem na moeda bloqueada na página Moedas (desfaz-se lá); se
  já havia uma troca pedida, fica o Cancelar.

## 10. Extrato guardado e PTAX — base do Relatório Impostos

O painel lê o extrato da corretora ao vivo e a Bitget (e a OKX) só devolve os **últimos 90 dias**: sem guardar, um mês
sai da janela e o relatório dele não pode mais ser montado. `web/income_ledger.py` guarda os dados brutos; a tela e as
planilhas são a página Relatório Impostos (§11).

- **Thread `income-ledger`** do dashboard (`TRADING_BOT_INCOME_LEDGER`, padrão ligada): 1ª passagem 2 min depois do boot,
  depois a cada 6 h. Sem custo: usa a chave da própria conta e a API pública do Banco Central.
- **Extrato** → tabela `income_ledger(account_id, tran_id, income_type, symbol, time_ms, amount, asset, environment,
  fetched_at, balance, key_id)`, chave `(account_id, tran_id, income_type)`. Por conta **ativa com chaves**, lê desde onde a última
  leitura parou menos 1 dia (sobreposição: lançamento publicado com atraso não escapa; a chave deduplica). Na 1ª vez, os
  últimos 89 dias. Guarda tudo (REALIZED_PNL, inclusive liquidação; COMMISSION; FUNDING_FEE; TRANSFER; e qualquer
  outro tipo da Bitget com o próprio nome, para nada sumir em silêncio) e sem o piso `PNL_SINCE_UTC`: filtrar
  é papel do relatório. `environment` é o da conta na hora da leitura (a do bot deste processo segue `BITGET_DEMO`), para
  o relatório do IR ler só `prod` mesmo que a conta troque de ambiente.
- **Saldo** → `balance` é o saldo que a Bitget informa em cada lançamento e `key_id` a chave que o leu;
  `income_balance_gaps` compara quanto o saldo andou com a soma guardada (§11). Banco criado antes dessas colunas relê os 89
  dias na 1ª passagem. Binance e OKX não mandam o saldo, e a OKX só devolve operação e funding.
- **Cobertura** → tabela `income_coverage(account_id, environment, key_id, from_ms, to_ms)`: que período foi lido por
  inteiro, por ambiente e por chave de API (`key_id` = hash curto, nunca a chave). Conta que passa de demo para real, ou que
  troca de chave, volta a ler os 89 dias em vez de continuar de onde a outra parou. Leitura que falha não conta como lida;
  ficar parado mais de 89 dias abre outro período, e o buraco aparece no relatório como mês parcial.
- **PTAX** → tabela `fx_ptax(day, buy, sell, quoted_at, fetched_at)`: boletim de fechamento USD/BRL (compra e venda) da
  API Olinda do BCB, um por dia útil, desde o dia seguinte ao último guardado; na 1ª vez, desde 1º de janeiro do ano
  anterior. Qual cotação usar, e de que dia, é regra do relatório (§11).
- **Falhas**: uma conta que falha (429, chave revogada) ou o BCB fora do ar só gera WARNING; as outras seguem e a passagem
  seguinte retoma do que está guardado. Cada passagem loga `🧾 Extrato guardado: N lançamentos novos em M contas…`.
- **Leitura** (`PlatformStore`): `income_rows(account_id, from_ms, to_ms)`, `income_daily` (somado por dia), `income_coverage`,
  `ptax_rows(day_from, day_to)`.
- **Limites**: o que já saiu da janela de 90 dias da corretora antes da 1ª passagem não volta. Conta desativada não é
  lida (ao reativar, a próxima passagem lê o que ainda estiver na janela). A Binance pagina pelo horário (1000 por página,
  até 50 páginas por passagem).

## 11. Relatório Impostos — resultado da conta real em R$, mês a mês

Página `#tax` do menu (abaixo de P&L, nos layouts Mesa e Órbita). É uma **prévia para conferência com o contador**: não calcula
imposto devido. Só lê o que o §10 guardou (não fala com a corretora). Regras em `web/tax_report.py`:

- Só lançamentos `prod`. Conta demo que nunca teve leitura real mostra o próprio extrato como **teste**: selo e aviso na
  tela, `TESTE_` no nome do arquivo e TESTE em cada linha das planilhas. Real e demo nunca se somam: a conta que já foi
  real segue mostrando só o real.
- R$ = valor × PTAX de **venda** do dia do lançamento; sem boletim no dia, a do último dia útil anterior (até 10 dias). Sem
  cotação, o lançamento fica fora do R$ e é contado no aviso. USDT = 1 dólar.
- Dia e mês no horário de Brasília. O ano soma os meses já arredondados, então a tabela fecha com o total ao centavo.
- Ganhos, perdas, taxas e financiamento pago/recebido separados, com dois resultados: ganhos menos perdas, e com taxas e
  financiamento. Não há posição oficial sobre descontar esses custos.
- Selo do topo (`outlook`): "pode haver imposto" (os dois resultados com ganho), "sem imposto nestas operações" (os dois com
  prejuízo, e pede para declarar mesmo assim, porque ele abate ganhos futuros) ou "depende do contador" (um de cada). Começa com
  "Até agora" enquanto o ano não fechou ou falta algum dado (`final`). Não há limite mensal nem anual: a Receita não prevê isenção
  para ganho no exterior (Perguntas e Respostas IRPF 2026, 653; perdas: 476; quem declara: 001). Nunca diz que a pessoa não precisa
  declarar, porque a página só vê esta conta.
- Situação do mês (pela `income_coverage`): completo, em andamento, parcial ou sem dados.
- Fora da conta, só informação: transferências entre carteiras, créditos comprados na plataforma e o que não é operação (bônus,
  juros, copy trade), com o valor de cada tipo. Tipo que o relatório não conhece aparece com o código da corretora e gera aviso.
- Conferência (`check`): a soma de tudo que está guardado no ano contra o saldo informado pela corretora, até 1 dia antes da
  última leitura. Bateu: "A soma confere com o saldo da corretora" acima da tabela. Não bateu (mais de 1 centavo de dólar): aviso
  no topo com a diferença. O saldo de cada lançamento também sai na planilha de lançamentos.
- Não cobre: variação cambial do USDT (falta o custo em R$) e o limite da DeCripto (faltam depósitos e saques da corretora).

```bash
curl -b cookies "$HOST/api/tax_report?account=2&year=2026"                  # JSON da página
curl -b cookies "$HOST/api/tax_report?account=2&year=2026&format=csv"       # mês a mês (";" e vírgula decimal: Excel pt-BR)
curl -b cookies "$HOST/api/tax_report?account=2&year=2026&format=entries"   # cada lançamento com a PTAX usada
```

Cada usuário só vê as próprias contas (admin vê todas); ano sem dados guardados → 400.
