# Martingale/DCA com hedge (estilo CoinTech2u)

Estratégia opcional em `trading_bot/core/martingale.py`, ligada por `TRADING_BOT_STRATEGY=martingale_hedge`.
Nada muda quando a env não está setada (padrão segue o de hoje). Pullback e Donchian não foram alterados.

## ⚠️ AVISO OBRIGATÓRIO — leia antes de ligar

A pesquisa pré-registrada (`scripts/backtest_v2/MARTINGALE_PREREG.md` e `MARTINGALE_RELATORIO.md`, 2022→2026,
5m, 31 moedas e BTC/ETH/ADA) deu **FAIL em 0/360 células**:

- **V1 (original, sem stop):** conta de **$300 liquidada 48 vezes** no universo de 31 moedas (17× em BTC/ETH/ADA);
  1ª liquidação no dia 35.
- **Nenhuma célula** (variantes, grids, capitais) teve drawdown de equity **< 20%**.
- **V3 (N=7 + stop de portfólio 20%)**, a única que não liquidou, **sangra até zero** em 44–73 stops
  quando reinicia sozinha. Taxa de acerto de 97–100% convive com a perda do capital inteiro.

Esta implementação é a V3 **sem reinício automático**: o stop de portfólio fecha tudo e **pausa o bot**; só um
humano retoma (`/resume`). Esse stop é a única coisa entre a estratégia e a liquidação e **não pode ser
desligado** (a env é limitada a 5–25%).

- **Só testnet** até o usuário decidir o contrário.
- **NUNCA na mesma conta do forward test Donchian 4h**: as duas estratégias dividem equity, pico e posições;
  o stop de portfólio fecharia posições Donchian e o drawdown do martingale invalidaria o forward test.

## Como liga

```
TRADING_BOT_STRATEGY=martingale_hedge
# sem par default: a moeda inicial é escolhida por conta no painel (ver "Moeda inicial")
```

Requisito: conta em **Hedge Mode** (dual-side). O bot já o ativa no setup; se a Binance recusar (há posição
aberta em one-way), a estratégia **não inicia** e o bot fica pausado, com log + Telegram.

## Regras (por par, pernas LONG e SHORT independentes e simultâneas)

1. Abre a ordem base `B` a mercado em cada perna.
2. Preço anda `X%` contra o **último fill** da perna → adiciona `B×m^k` a mercado (o runner lê o ticker a cada
   tick do monitor e envia MARKET quando o gatilho cruza; não há ordens limite pré-colocadas).
3. Preço atinge `média × (1 ± TP)` → fecha a perna inteira (`close_reason="Martingale TP nível k"`) e reabre
   na base no tick seguinte.
4. A partir do nível `N−1` não adiciona mais; espera o TP.
5. **Stop de portfólio:** equity ≤ pico × (1 − STOP) → fecha **todas** as posições a mercado
   (`close_reason="Stop de portfólio"`), Telegram e `paused=True`. O pico é persistido no state
   (`martingale_peak_equity`) para um restart não zerar um drawdown aberto.
6. Sizing: `B = capital × alavancagem × 0,5 / (n_pares × 2 × S)`, `S = Σ_{k=0}^{N−1} m^k`, capital = saldo da
   carteira no start. Par cuja `B` fica abaixo do `minNotional` é pulado com log.

Com o bot **pausado** (manual ou pelo stop): TPs ainda fecham pernas; nada abre nem adiciona.

### Saque e depósito

Transferência não é ganho nem perda: ao ser confirmada no extrato da corretora, sai do pico do stop, uma vez por registro.

| Stop em uso | Novo pico | Exemplo: pico 1.000, equity 850, saque de 300 (equity 550) |
|---|---|---|
| em $ (agressivo) | pico − saque | 700: a queda segue $150 |
| em % (moderado, conservador) | pico × equity depois ÷ equity antes | 647: a queda segue 15% (com 700 ela viraria 21,4% e o saque dispararia o stop de 20%) |

Depósito é o mesmo cálculo com o sinal trocado: não apaga a queda acumulada. Saque total zera a referência.

- **Só com registro.** Na Bitget, `GET /api/v2/mix/account/bill` com `businessType` `trans_from_*` / `trans_to_*` em USDT
  ([doc](https://www.bitget.com/docs/catalog/classic-contract-account/classic-contract-account), 10 chamadas/s por usuário).
  P&L, taxa, funding, liquidação, bônus e fundo de seguro não contam; queda de saldo sozinha nunca mexe no pico.
- **Quando consulta:** a cada `CAPITAL_TRANSFER_CHECK_INTERVAL_SECONDS` (`check_for_deposit`, relê 24 h) e sempre antes de
  disparar o stop (no máximo 3 s por tick).
- **O saldo cai antes de o registro aparecer.** Se é a queda da *carteira* desde o último tick bom que cruza o piso, o stop espera
  até 20 s pela confirmação, sem abrir nem adicionar; sem ela, dispara. Perda não realizada que cruza o piso por si só não espera.
- **Persistência:** `martingale_transfers` no `bot_state`, no mesmo save do pico (ids aplicados, último tick, mudanças da carteira).
  Estado antigo sem o campo: o pico salvo vale como está e só conta transferência posterior àquele save.
- **Casamento:** cada registro é ligado à mudança de carteira de valor mais próximo. Se um P&L oposto de pelo menos metade da
  transferência cair no mesmo tick, a ligação pode errar; o erro no pico nunca passa do valor transferido e o stop segue ativo.
- **Limites:** saque pequeno cujo registro atrase além da checagem deixa o pico alto (stop mais apertado) até chegar. Cruzar para
  uma faixa menor da planilha usa o stop em $ dessa faixa. A OKX não devolve transferências: lá vale o comportamento antigo.

## Parâmetros (env `TRADING_BOT_MARTINGALE_*`)

| env | padrão | o que é |
|---|---|---|
| `PAIRS` | `ADAUSDT` | pares (máx. 3) |
| `STEP_PERCENT` | 1.5 | X: passo contra o último fill |
| `MULTIPLIER` | 2.0 | m |
| `TP_PERCENT` | 1.0 | take profit sobre a média |
| `MAX_LEVELS` | 7 | N |
| `PORTFOLIO_STOP_PERCENT` | 20 | stop de portfólio (limitado a 5–25) |
| `LEVERAGE` | 10 | alavancagem por par (margem segue a da conta) |
| `MIN_ADD_INTERVAL_SECONDS` | 60 | intervalo mínimo entre adições na mesma perna (freio da cascata de 08/11/26) |
| `FIRST_ORDER_USDT` | 0 (off) | > 0 troca a fórmula por capital por **sizing fixo**: B = valor × `LEVERAGE` (margem) — ver perfil planilha |
| `FIRST_ORDER_IS_NOTIONAL` | false | lê `FIRST_ORDER_USDT` como valor da ordem (notional), não como margem |
| `DOUBLE_FIRST` | false | CoinTech2u "Double First Order": só a 1ª ordem vale 2B (2B, 2B, 4B, 8B, …) |
| `STOP_LOSS_USDT` | 0 (off) | > 0 prevalece sobre o %: fecha tudo quando equity ≤ pico − valor; **sem clamp** (log de aviso se > 25% da banca) |
| `FOLLOW_SHEET` | false | com `FIRST_ORDER_USDT > 0`: 1ª ordem e double first da linha da planilha pela equity; stop da linha do pico de equity (ver perfil planilha) |

## Score dinâmico dos pares — regras

Classificação por regras (sem IA) do **universo de moedas** + vermelhas fixas da planilha, mostrada no card
"Planilha CoinTech2u" do dashboard (`martingale.sheet.scores` em `/api/live`). **Só leitura**: não troca
par, não pausa nada. Klines da fonte de sinal (mainnet), candles fechados, recalculado em thread de fundo
a cada `TRADING_BOT_MARTINGALE_SCORE_REFRESH_MINUTES` (720). Falha de rede mantém o último resultado;
sem resultado anterior a moeda fica cinza (`unknown`). Código: `services/martingale_pair_score.py`.

**Universo** (`strategy_universe`, 15/12/26): as 28 verdes da planilha (sem prefiltro de volume) ∪ todo perpétuo
USDT-M de cripto da exchange (sem RWA, `isRwa=YES`) com volume 24h ≥
`MARTINGALE_SCORE_MIN_VOLUME_USD` (1 chamada de tickers, cache 1h), menos vermelhas fixas, `PAIR_BLACKLIST` e
`missing_symbols` (40034); falha ou lista vazia → a última lista boa (sem nenhuma, `COINTECH2U_GREEN`). Klines da rodada com pausa de 0,25 s por moeda.

| critério | como | verde | vermelho | env `TRADING_BOT_MARTINGALE_SCORE_*` |
|---|---|---|---|---|
| `vol_pct` | média de (high−low)/close dos últimos 14 candles diários, em % | < 5,0 | > 8,0 | `VOL_GREEN`, `VOL_RED` |
| `adx` | ADX(14) no 4h, último valor | < 25 | > 35 | `ADX_GREEN`, `ADX_RED` |
| `max_move_pct` | maior variação close-to-close numa só direção (pico-a-vale) nos últimos 30 dias | < alcance da escada (`STEP_PERCENT × MAX_LEVELS`; `MOVE_GREEN` > 0 fixa outro valor) | > 20 | `MOVE_GREEN`, `MOVE_RED` |
| `volume_usd` | média do volume diário 14d (candles da exchange) | — | < 5M (calibrado na Bitget) | `MIN_VOLUME_USD` |

Cor final: **vermelho** se qualquer critério vermelho; **verde** se todos verdes; senão **amarelo**. `reasons`
lista em pt-BR os critérios fora do verde (ex.: `vol 5,2% (>4,0%)`). As vermelhas fixas da planilha (NOT,
1000PEPE, SNX, SUI, 1000SHIB, DOGE, APE, SOL) também são avaliadas, com o marcador "planilha: evitar".
Par ativo vermelho gera um aviso em linha no card.

**Ranking** (`sheet.ranking`, `web/data.py:rank_pairs`): ordena as 36 moedas por cor (verde < amarelo < vermelho
< sem dado) e, dentro da cor, por `rank_score` = `vol_pct/VOL_GREEN + adx/ADX_GREEN + max_move_pct/MOVE_GREEN`
(+ `MIN_VOLUME/volume_usd` se abaixo do piso; menor = melhor). As vermelhas fixas da planilha vão sempre pro fim
(`sheet_red`). O card mostra "Melhores agora" com N = moedas da faixa atual e onde os pares ativos caíram no ranking.

Limiares calibrados em 09/11/26 contra a mainnet: com vol 4/7 só BNB saía verde; 5/8 porque a faixa diária
normal de alts é 4–6 % (≈3 degraus de 1,5 %/dia, o que o martingale quer). No mês da queda (ADA −30 % em
30 d) 34/36 ficaram vermelhas por `adx`/`max_move_pct` — leitura correta, não defeito do score.

## Seleção automática de pares pelo ranking

`TRADING_BOT_MARTINGALE_AUTO_PAIRS=true` (default). O runner é o dono do `PairScoreCache` (thread de fundo,
mesmo sem dashboard aberto; o dashboard lê dele) e, a cada tick, antes de mexer nas pernas, roda
`MartingaleRunner._rebalance` (`core/martingale.py`):

1. **Escada em andamento não é trocada.** Um par só muda de vaga quando **ambas** as pernas estão zeradas:
   exchange sem posição no símbolo **e** perna local já resetada (uma leitura vazia transitória da exchange não troca)
   — ou pela **saída no zero-a-zero** (regra 8), já que a perna que bate TP reabre na hora e o par quase nunca zera.
2. **Vagas** = coluna `moedas` da faixa atual da planilha pela equity (`sheet_row_index`; $300–500 → 2). Abaixo da 1ª
   faixa mantém o número atual. Faixa menor solta as vagas excedentes (só pares zerados, pior colocado primeiro);
   faixa maior ocupa as vagas livres com os melhores candidatos; sem verde/amarelo elegível, a vaga livre vai pro
   **1º vermelho** do ranking (nunca as vermelhas fixas da planilha) — e esse par pode ser trocado por um verde
   depois do cooldown, como qualquer vermelho (regras 4 e 8).
3. **Candidatos** = o universo (`strategy_universe`; as vermelhas fixas da planilha nunca entram) com cor verde ou
   amarela, na ordem de `rank_pairs`, pulando quem já ocupa vaga, quem tem posição aberta na exchange (órfã) e
   quem tem `minNotional` acima da 1ª ordem (`level_notional(base, …, 0)`).
4. **Troca**: par zerado **vermelho** → melhor candidato; par verde/amarelo fica (evita churn); sem score
   (`unknown`/cache vazio) nada muda. Antes da 1ª ordem o par novo recebe `set_leverage` (hedge mode é da conta).
5. **Cooldown**: a vaga recém-ocupada não troca de novo por `TRADING_BOT_MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES`
   (360); pares iniciais/restaurados não têm cooldown.
6. **Persistência**: `martingale_pairs` no `bot_state`; no boot prevalece sobre a moeda inicial já aplicada
   (`martingale_start_coins`). Com `AUTO_PAIRS=false` a moeda inicial fica fixa.

**Moeda inicial** (17/12/26): não há par default (`TRADING_BOT_MARTINGALE_PAIRS` só serve aos scripts de smoke). O dono
escolhe 1..N moedas (N = vagas da faixa da planilha) no aviso do painel, gravadas em `accounts.start_coins` do
platform.db (`NULL` = não escolheu). Conta sem escolha e sem par no `bot_state` liga pausada, sem par, o ranking não
escolhe por ela e o play fica travado (409). Conta que já tinha par no state (ou posição aberta na exchange) segue
operando igual. Trocar depois: robô pausado e sem posição aberta na moeda atual; o runner aplica em ≤30 s. Todo
(re)início liga pausado (`START_PAUSED` agora é `true` por padrão).
7. Cada troca gera log INFO `🎰 Martingale: trocando slot ADAUSDT → BNBUSDT (ADA vermelho: …; BNB verde, 1º no
   ranking)` e a mesma mensagem no Telegram. O dashboard mostra os pares ativos contornados na planilha.
8. **Saída no zero-a-zero** (`TRADING_BOT_MARTINGALE_RED_EXIT_AT_BREAKEVEN=true`, default): par **vermelho** com
   perna(s) aberta(s), cooldown vencido, **candidato** verde/amarelo disponível (mesma lista da regra 3; só espiado
   até o fechamento confirmar) e soma do `unrealized_pnl` das pernas presentes na leitura ≥
   `TRADING_BOT_MARTINGALE_RED_EXIT_MIN_PNL_USDT` (0.0) → fecha as pernas a mercado (`bot.close_position`, ordem
   reduce-only com `positionSide` da perna, registrada no TradeStore/Telegram como "Martingale: par vermelho saindo
   no zero-a-zero"), reseta as pernas, tira o par da vaga e ocupa-a com o candidato no mesmo tick (a base do par
   novo abre neste tick; o par fechado não reabre). Se um fechamento falhar, o par fica na vaga. Não roda com o
   bot pausado. **Atenção**: o `unRealizedProfit` da Binance é bruto (mark − média × qty), sem a taxa de abertura
   já paga nem a de fechamento; `0.0` é zero-a-zero bruto (≈ −0,1% do notional líquido no taker) — suba o piso
   pra cobrir fees. Log/Telegram: `🎰 Martingale: fechando ADAUSDT no zero-a-zero (+0.03$) para liberar vaga: ADA
   vermelho (…); candidato BNB verde 1º` seguido do `trocando slot`.

Limites: o `B` por capital (sem `FIRST_ORDER_USDT`) é calculado com o nº de pares do boot e não é refeito ao
mudar o conjunto; o cooldown não é persistido (restart zera). Desligar: `TRADING_BOT_MARTINGALE_AUTO_PAIRS=false`.

### Ordem recusada pela corretora

- **Falta de margem** (Bitget 40762/43012/40754, OKX 51008/51127/51131, Binance −2018/−2019; `is_margin_error`): é condição da
  conta, não da moeda. A base espera 5 min e tenta de novo, com um aviso no log; a moeda nunca é marcada como inexistente.
- **Outro motivo, 3 vezes seguidas na base**: par zerado sai da vaga e a moeda é marcada como indisponível; par com a
  outra perna aberta **fica na escada** e só espera 5 min.
- **Par com posição aberta nunca sai da escada**, nem com o símbolo marcado: o alvo segue valendo. No boot, símbolo
  marcado que tem posição aberta é desmarcado e volta a ser gerido.
- **Adição recusada** (qualquer motivo): nova tentativa em 5 min.

### Drenagem de par (`TRADING_BOT_MARTINGALE_DRAIN_PAIRS`)

Pra tirar um par sem fechar as pernas na mão (ex.: "ADA para de comprar, BNB entra agora"):
`TRADING_BOT_MARTINGALE_DRAIN_PAIRS=ADAUSDT` (lista separada por vírgula; default vazio) ou, em runtime,
`/drain ADAUSDT` no Telegram (`/undrain ADAUSDT` tira; `/drain` sem argumento lista). O conjunto é persistido em
`martingale_drain_pairs` no `bot_state` e unido à env no boot (a env sempre volta no restart; pra parar de drenar
de vez, tire da env). Um par drenando:

- **não abre base**: o lado zerado fica zerado e a perna que fecha não reabre;
- **perna aberta continua a escada** do lado dela (desde 24/12/2026; antes congelava no nível e, com o preço contra, a
  média nunca alcançava o alvo): mesmo degrau, multiplicador, intervalo mínimo e teto `MARTINGALE_MAX_LEVELS`, uma ordem
  por vez medida do último fill. Fecha no TP, ou na saída no zero-a-zero da regra 8 se ficar vermelho — nesse caso a
  vaga libera e a substituta entra no mesmo tick, se couber (com pares em excesso ela sai do mesmo jeito). Pausa segura as adições; crédito esgotado e freio de mercado não (como em toda perna);
- **segura a vaga da planilha até zerar** (desde 24/12/2026; antes o substituto entrava na hora e as exposições somavam):
  a substituta só entra no tick em que a drenada sai. Se já houver mais pares que vagas, ninguém é fechado nem retirado e os
  ativos seguem ciclando; só não entra (nem troca) par novo até caber. Na faixa de $90–150 (1ª ordem $5 dobrada, 20x) uma
  perna até o 9º degrau chega a $2.560 de posição ($128 de margem, mais a perda em aberto), acima da banca: a drenada ainda
  pode consumir a conta sozinha;
- **nunca é candidato** enquanto estiver na lista;
- **a marca sai sozinha** (desde 28/12/2026; antes ficava para sempre e a moeda nunca mais era opção): depois de
  `TRADING_BOT_MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES` (6 h) seguidos fora de `self.pairs` e sem posição na exchange, a
  moeda volta ao ranking como qualquer outra. A vaga vai primeiro às outras; sem outra elegível, fica vazia até o fim da
  espera. A hora do fechamento fica em `martingale_drain_closed` no `bot_state` (o restart não reinicia a espera); marca
  antiga sem essa hora conta do 1º tick depois do deploy; posição que reaparece zera a contagem. `/undrain` ou escolher a
  moeda como inicial no painel encerra a espera na hora. A env e a `PAIR_BLACKLIST` **não** expiram. Para não operar mais
  a moeda, o caminho é bloqueá-la na página Moedas;
- `TRADING_BOT_PAIR_BLACKLIST` (default vazio desde 15/12/26; era `BCHUSDT`) entra na drenagem de todas as contas, mas
  **sem adicionar nem segurar a vaga** (perna aberta só espera o TP), e ainda some do score/ranking/painel; `/undrain` e o botão do painel recusam tirar um par da blacklist.
- com **ambas as pernas zeradas** sai de `self.pairs` (`🎰 Martingale: ADAUSDT drenado: ambas as pernas zeradas,
  par removido`, também no Telegram). Roda independente de `AUTO_PAIRS`.

Dashboard: `draining` no JSON do martingale, chip "drenando" ao lado do símbolo em Pernas ativas e na tabela
Posições, badge do anel esmaecido. O dono da conta drena/mantém pelo botão **Drenar/Manter** do card Posições abertas
(`POST /api/control/drain {symbol, on}`, com confirmação; em conta com worker vira comando `drain`/`undrain` no
`control.json`, validado pelo worker; admin em conta de terceiro recebe 403; grava o `bot_state` na hora e desfaz a
drenagem antes de a moeda fechar).

### Trocar de moeda (drenagem com destino)

Botão **Trocar** do card Posições abertas, ao lado do Drenar (`POST /api/control/swap {symbol, to}`; em conta com worker,
comando `swap` no `control.json`; mesmas regras de acesso do Drenar). A moeda atual drena exatamente como acima; a
diferença é quem entra depois: no Drenar é a melhor do ranking, no Trocar é a moeda que o dono escolheu. Código:
`set_pair_swap` e `MartingaleRunner._run_swaps` (`core/martingale.py`).

- **Nada é vendido pela troca**: a moeda atual segue a escada e fecha no alvo. A saída a mercado no zero-a-zero da regra 8
  não vale para ela. Fechar na mão adianta a troca. Trocar **não evita prejuízo**: até fechar, a posição corre o mesmo
  risco de antes, inclusive o do stop de portfólio;
- **a vaga fica reservada**: a escolhida não entra por outra vaga e o ranking não preenche a dela. Entra no tick em que a
  atual sai. Moeda bloqueada na página Moedas, que normalmente libera a vaga, também a segura se havia troca pedida;
- **depois de abrir a 1ª posição, é um par como os outros**: o ranking pode trocá-la quando ficar vermelha e zerada, com
  o intervalo de `TRADING_BOT_MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES` contado dessa abertura;
- **quando a escolhida não pode entrar** (bloqueada, sem contrato, recusada pela corretora, 1ª ordem abaixo do mínimo, faixa
  sem vaga), a vaga espera: aviso no Telegram e no topo do card, com **Mudar** e **Cancelar**. O robô não escolhe outra
  sozinho. As mesmas condições já são conferidas no pedido, e aí a recusa volta na hora;
- **pausa, falta de crédito e freio de mercado** seguram a 1ª ordem da escolhida, não a troca. O **stop de portfólio**
  cancela a troca (`Troca cancelada: ADA → ETH` no aviso);
- **desfazer**: Cancelar (`/api/control/drain` com `on: false`) antes de a atual fechar volta ao normal; depois, devolve a
  vaga ao ranking. Mudar troca só o destino. Drenar, `/drain`, `/undrain` e uma moeda inicial nova também valem por cima;
- **persistência**: `martingale_swaps` (`{"ADAUSDT": "ETHUSDT"}`) no `bot_state`; o restart continua a troca, mesmo sem
  nenhum par na conta: a vaga segue reservada, a moeda inicial não entra no lugar e a conta não fica pausada à espera dela;
- **uma troca por moeda**: a que está saindo em outra troca não pode ser escolhida como destino. No painel,
  `swaps: [{from, to, wait}]` no JSON do martingale (`wait` = por que a escolhida ainda não entrou).

### Troca automática (chave por conta, desligada por padrão)

Interruptor **Trocar sozinho** no topo da página Moedas (`accounts.auto_rotate` no `platform.db`). Ligada, a moeda em
operação que saiu das melhores do ranking é drenada sozinha, uma por vez, e a melhor entra no lugar quando ela fecha.
**Não garante lucro nem evita prejuízo**: até fechar, a moeda que sai segue fazendo degraus e conta no stop. Código:
`Rotation` (`core/martingale_rotation.py`), chamada pelo `_tick` e pelo `_rebalance`.

- **Ligar** exige 2FA ativo e o código (sem 2FA: "ative o 2FA primeiro"); **desligar** não pede código, só confirmação. Só o dono:
  `POST /api/accounts/<id>/auto_rotate {on}` (admin observando → 403, conta alheia → 404, conta sem robô → 409). O robô relê
  em ≤30 s, no processo do painel e no worker; banco ilegível mantém o último valor, também gravado no `bot_state`;
- **quando avalia**: na seleção de pares, a cada tick. O ranking só muda quando o score é refeito
  (`TRADING_BOT_MARTINGALE_SCORE_REFRESH_MINUTES`), então na prática a decisão acompanha essa rodada;
- **as melhores** = as N primeiras do ranking, N = vagas da faixa, entre as moedas em operação e as que podem entrar agora
  (liberadas, com avaliação, com contrato, 1ª ordem acima do mínimo, sem posição fora do robô: `swap_refusal`);
- **começa** quando a moeda está fora das N melhores, ocupa a vaga há `TRADING_BOT_MARTINGALE_PAIR_SWAP_COOLDOWN_MINUTES`
  (6 h) e a melhor candidata tem cor melhor **ou** nota ao menos 0,25 menor (`MIN_SCORE_GAP`). Sai a pior colocada que
  cumpra isso. Não começa com robô pausado, freio ativo, sem crédito, `AUTO_PAIRS=false`, outra moeda saindo (Drenar,
  Trocar ou bloqueada), pares diferentes do nº de vagas, ou banca abaixo da 1ª faixa. Moeda sem avaliação nunca sai;
- **enquanto sai** é uma drenagem comum: degraus até o último e fechamento no alvo. Nenhuma ordem nasce da troca automática;
- **cancela** se a moeda voltar às N melhores (aqui sem margem), se a chave for desligada (vale até pausado), se o dono
  mandar outra moeda sair ou bloquear a que está saindo, e no stop de portfólio. A moeda volta a operar normalmente;
- **leitura que falha não cancela**: "voltou às melhores" só vale se cada moeda que estava à frente foi avaliada e piorou, saiu do
  universo ou deixou de poder entrar. Nota, universo ou contrato que não veio conta como dúvida e a moeda segue saindo (`_doubt`),
  por no máximo duas rodadas de nota (`DOUBT_ROUNDS`; 2 h com a nota de hora em hora): depois disso decide sem ela. O prazo zera
  quando a leitura volta, e também num reinício. Lista de contratos lida em que a moeda não está é resposta, não dúvida: foi
  deslistada. Enquanto espera, o cartão diz "Aguardando a avaliação de X para confirmar a troca" (`view.unsure`).
  Sem a lista de contratos (`contracts_ready`) nada começa, cancela nem conclui naquele tick;
- **termina** quando as duas pernas zeram: entra a melhor **daquele momento**, no mesmo tick. A moeda fechada segura a própria
  vaga até lá, sem abrir nada: pausa, freio ou reinício no meio não deixam a vaga vazia. Se a faixa encolheu, ela só sai. Depois
  vale a espera de 6 h da drenagem antes de ela voltar a ser opção;
- **o dono vence**: Manter cancela e dá 6 h de folga; Drenar e Trocar na moeda que sai a tornam uma saída manual (desligar a
  chave não a desfaz). `/drain` e `/undrain` do Telegram contam igual. Se o painel age enquanto a moeda nova está entrando, vale
  o que o dono pediu e a nova sai da vaga, ainda sem ordem.

**Precedência sobre as regras 4 e 8**: com a chave ligada, as duas saídas por cor vermelha (par zerado e zero-a-zero a mercado)
ficam suspensas nos pares em operação, porque a troca automática cobre os mesmos casos (cor melhor não exige margem) e sai
no alvo. Nunca há duas regras tirando moeda. A drenada pelo **dono** também espera o alvo enquanto a chave estiver ligada; a
regra 8 só continua valendo para a bloqueada. Desligada, as regras 4 e 8 valem como sempre: desligar com a moeda
vermelha e sem prejuízo pode fechá-la a mercado logo em seguida (a confirmação ao desligar avisa).

**Consultas à corretora**: desligada, nenhuma. A comparação que o cartão mostra é refeita quando o ranking, os pares ou a faixa
mudam (e a cada minuto, pela espera de 6 h), sem conferir o mínimo da 1ª ordem se a lista de contratos não estiver em cache. A
lista de contratos da Bitget vale 6 h; renovação que falha mantém a anterior e tenta de novo em 5 min (`_contract`), e sem lista
nenhuma só uma ordem consulta antes disso. O universo de moedas também mantém a última lista boa quando a leitura falha.

**Persistência**: `martingale_rotation` no `bot_state` (`on`, `coin` = moeda saindo, `since` = desde quando cada par ocupa a vaga,
`log` = últimos 6 acontecimentos). `since` é separado do `PairPlan.since` das regras 4 e 8, que continua zerando no restart. State
antigo sem o campo carrega normalmente e os pares já abertos contam as 6 h do **primeiro tick** da versão nova. Começo,
cancelamento e entrada vão para o log, o Telegram e o cartão; `rotation` no JSON do martingale leva também a última
comparação com o ranking (`view`), com a chave desligada inclusive, para o cartão dizer o que faria.

### Moedas bloqueadas pelo dono da conta (página Moedas)

Cada conta tem a própria lista de moedas que o **dono** tirou do robô (`accounts.blocked_coins` no `platform.db`,
bases da planilha: `ADA,BNB`). É só de **exclusão**: o ranking continua escolhendo, mas pula as bloqueadas. Código:
`services/pair_blocklist.py` (validação + leitor com cache de 30 s), `MartingaleRunner.excluded` (`core/martingale.py`).

- **Como a drenagem, mas sem adicionar nem segurar a vaga** (vence se a moeda também estiver drenada), decidida e desfeita pelo cliente: `excluded = drain ∪ bloqueadas` é o que o tick e o
  `_rebalance` consultam. Moeda bloqueada não abre base, não adiciona nível, nunca é candidata (nem como "1º vermelho"
  da vaga livre) e sai de `self.pairs` com ambas as pernas zeradas (`🎰 Martingale: ADAUSDT bloqueado pelo dono da
  conta: ambas as pernas zeradas, par removido`). Perna aberta segue até o TP (ou a saída no zero-a-zero da regra 8).
  Bloquear **não fecha** posição: sair antes é o botão Fechar posição.
- **Universo, sem teto**: são bloqueáveis as moedas do universo (`strategy_universe`, mais as já bloqueadas que saíram
  dele; as vermelhas fixas já não operam e as da `PAIR_BLACKLIST` nem aparecem), todas se o dono quiser (o teto de 10
  caiu em 16/12/2026). Com todas bloqueadas as vagas ficam vazias e o robô não abre ciclo novo: não há volta para a
  lista padrão (env/planilha), pernas abertas seguem até o TP. A lista é de moedas: moeda que **entrar** no universo
  depois (volume subiu) nasce liberada, **exceto** com a marca abaixo.
- **Marca "bloquear todas, inclusive as novas"** (`accounts.blocked_all`, mesmo registro; conta de antes da coluna =
  desligada): ligada, `excluded` vira "todo símbolo" (`_ALL_SYMBOLS`, `in` sempre verdadeiro), então nenhuma moeda abre
  base nem adiciona nível, nem a que entrar no universo depois de salvar; pernas abertas seguem até o TP. A lista
  explícita continua gravada, mas não decide nada enquanto a marca estiver ligada. Liga só pelo "Bloquear todas" do
  painel; liberar qualquer moeda desliga a marca e grava a lista explícita.
- **Aplicação**: o runner relê o banco a cada 30 s (conta 1 no processo principal, workers pelo
  `TRADING_BOT_ACCOUNT_ID`); desbloquear devolve a moeda ao ranking na leitura seguinte. Falha de leitura mantém a
  última lista; ela também é gravada em `martingale_blocked_pairs` (a marca em `martingale_blocked_all`) no
  `bot_state`, então um restart com o banco ilegível não libera moeda. `snapshot()["draining"]` inclui as bloqueadas
  (o painel as rotula "bloqueada").
- Com `MARTINGALE_AUTO_PAIRS=false` a moeda bloqueada sai da lista fixa e **ninguém entra no lugar**.
- Rotas e painel: `docs/PLATAFORMA.md` §9.

## Freio de mercado (modo defensivo)

Incidente 04/12/2026 19:44–19:49 BRT: alts −10% em 5 min, conta liquidada. O freio (`services/market_breaker.py`,
sem IA) mede o **BTCUSDT** pelo ticker público a cada 15 s numa janela em memória de 60 min e dispara quando a queda
do máximo da janela até o preço atual chega a `TRADING_BOT_MARKET_BREAKER_DROP_15M_PCT` (4%) em 15 min **ou**
`_DROP_1H_PCT` (8%) em 1 h. Disparado, por `_HOLD_MINUTES` (120) o runner **não abre ciclo novo (base) nem par novo**;
escadas abertas seguem com adições, TP e stop de portfólio normais. Queda nova durante o hold só estende o prazo. Cada
processo (conta 1 e cada worker) mede sozinho. `TRADING_BOT_MARKET_BREAKER_ENABLED=false` desliga a parte automática.
Ticker indisponível = sem amostra = **não dispara** (fail-open, 1 warning).

Convive com as outras travas sem se misturar: pausa (`paused`: nada novo, nem adição), crédito (`new_cycles`:
só a base não reabre) e freio (`breaker.active`: base e par novo). O card Controle rápido mostra "Novos ciclos OFF"
se qualquer uma barra. **Manual**: botão *Modo defensivo* no Controle rápido (dono, 2FA como Pausar) e coluna *Freio*
na página Clientes (admin, qualquer conta, inclusive "em todas"); vai pelo `control.json` (`defensive`, consumido como
`paused`) pro worker e direto no runner pro bot do processo. Desligar à mão não solta um hold automático em curso.
Estado em `/api/live.breaker` (`active, manual, until, reason, drop_15m, drop_1h, price, last_events`) e no chip do
topo (`● defensivo`, amarelo). Aviso: log 1 linha, Telegram (se ligado) e Web Push ao dono da conta no disparo e na
liberação (a thread do webpush lê `last_events` do bot_state; nada é enviado do tick).

## O que fica desligado sob esta estratégia

TP/SL/trailing por ordem, IA, kill switches (sequência negativa, win rate, drawdown do pullback), meta de
lucro diária, stop loss global, regime swap, scoring/rotação de pares do pullback (a seleção pelo ranking acima é própria). Mesmo gate do Donchian em `bot.py`
(`strategy_runner is not None`).

## Limites conhecidos

- O registro de abertura no SQLite guarda preço/qty da **base**; o P&L do fechamento usa a média e a quantidade
  reais da exchange (corretos). Adições não geram linha própria.
- Estado da perna (nível, último fill, média/qty locais) é persistido no `bot_state`; sem state o nível é
  inferido do notional na exchange e o último fill = média da exchange.
- Leitura de posições vazia (ou sem um lado) com sucesso não é fechamento: a posição rastreada segue como aberta, sem
  ordem nova, até o fill de fechamento aparecer na corretora (`_confirm_closes`: 1 consulta por símbolo a cada 5 s, em
  rodízio; a que falha ou demora espera mais). Sem fill ela fica presa; aos 10 min sai um aviso único (log, Telegram e marca
  no painel). Destrava quando ela volta à leitura ou quando é fechada: no app, no Fechar do painel, em Fechar tudo ou pelo
  stop de portfólio. Os três últimos mandam a ordem direto, com o tamanho rastreado, e o fill dá o P&L. Se a corretora responde
  que não há posição (22002), os fills ainda têm 10 min para mostrar o
  fechamento; até lá ela não conta como fechada (o stop segue pendente), e sem fill sai do rastreamento sem P&L.
  Fora isso, só é largada a que foi vista pela última vez há mais de 6 dias, fora do alcance dos fills.
- Stop de portfólio com perna cujo fechamento a corretora não mostra nem confirma fica pendente (`martingale_stop_pending` no
  `bot_state`): pausa e tenta fechar a cada ciclo, também depois de reiniciar ou de o saldo se recuperar.
- Não há fechamento intrabar: o gatilho é avaliado no intervalo do monitor, a mercado (slippage real > simulado). Com a chave **Ordem
  pronta no alvo** ligada (por conta, só Bitget, desligada por padrão), a perna perto do alvo ganha uma ordem limite com taxa de
  maker, e o mercado vira o plano B, uns 9 s depois de o alvo bater: `docs/ORDEM_NO_ALVO.md`.

## Incidente 2026-11-08: cascata de adições (nível 3→9 em 18 s)

Às 18:55 BRT a perna LONG ADAUSDT adicionou um nível a cada tick (~2,5 s) até o teto: notional $1.562 com ADA
caindo 1,9% em vez dos ~12% da escada. Cada fill foi reportado em 0,1762 (a média da posição) com o ticker em
0,1731, então o gatilho seguinte (0,1762 × 0,985 = 0,17356) já nascia satisfeito e o tick seguinte adicionava
de novo. Fix: o degrau é medido do **pior** entre fill e mark do momento da ordem; média/qty da perna são
mantidas localmente a partir do próprio fill e a leitura da exchange só as substitui quando já reflete a qty (ou 30 s após o fill);
intervalo mínimo entre adições (`MIN_ADD_INTERVAL_SECONDS`, 60 s); no restart o último fill = média da exchange
(não o preço atual) e nível/último fill/média são persistidos no `bot_state`.

## Perfil planilha CoinTech2u — banca $300

Linha "banca 300 USDT" da planilha *Binance – Estratégia Padrão* do CoinTech2u: **Millionaire Strategy 9**,
Long/Short 1st Order Size **3**, Leverage **20**, Stop Loss **180**, Double First LONG/SHORT **ON**, **2 moedas**.
**Escala Bitget (2026-11-11, revista 2026-11-29):** a ordem mínima da Bitget é **$5 notional**, então a 1ª faixa da
`COINTECH2U_SHEET` sobe de 3 pra **5** e as faixas 300–2.000 sobem **+1 por faixa** (6, 7, 8, 9) até encostar na
linha 3.000 original (10); banca mínima e nº de moedas inalterados. Em **todas** as linhas vale a regra da planilha
**stop = 60 × 1ª ordem** (assert no módulo). Os números abaixo (3/180) são a planilha original.
**Double first por perfil (17/12/26):** Conservador e Moderado seguem a coluna da planilha; o **Agressivo** usa
double first **ON em todas as faixas** (`ALWAYS_DOUBLE_FIRST` em `services/strategy_profiles.py`).
**1ª ordem por perfil (01/01/27):** a tabela abaixo é a da planilha (Agressivo). O **Moderado** usa **$5 em todas as faixas
abaixo de 3.000** e a planilha dali em diante; o Conservador usa metade (mínimo $5). Faixas e moedas são iguais nos três.

| Faixa (banca ≥) | Conservador (stop 15%) | Moderado (stop 25%) | Agressivo (stop 60 × 1ª ordem) |
|---|---|---|---|
| 90–150 | 5 | 5 | 5 |
| 300 | 5 | 5 | 6 |
| 500 | 5 | 5 | 7 |
| 1.000 | 5 | 5 | 8 |
| 2.000 | 5 | 5 | 9 |
| 3.000 | 5 | 10 | 10 |
| 4.000 | 6 | 12 | 12 |
| 5.000 | 8 | 15 | 15 |
| 6.000 | 9 | 17 | 17 |
| 7.000 | 10 | 20 | 20 |
| 8.000 | 11 | 21 | 21 |
| 9.000 | 12 | 24 | 24 |
| 10.000 | 14 | 28 | 28 |

Tabela da planilha:

| Faixa (banca ≥) | 1ª ordem L/S | Stop | Double first | Moedas |
|---|---|---|---|---|
| 90–150 | 5 | 300 | ON | 1 |
| 300 | 6 | 360 | ON | 2 |
| 500 | 7 | 420 | ON | 4 |
| 1.000 | 8 | 480 | ON | 6 |
| 2.000 | 9 | 540 | ON | 9 |
| 3.000 | 10 | 600 | OFF (Agressivo: ON) | 9 |
| 4.000 | 12 | 720 | OFF (Agressivo: ON) | 10 |
| 5.000 | 15 | 900 | OFF (Agressivo: ON) | 11 |
| 6.000 | 17 | 1.020 | ON | 11 |
| 7.000 | 20 | 1.200 | ON | 11 |
| 8.000 | 21 | 1.260 | ON | 12 |
| 9.000 | 24 | 1.440 | ON | 12 |
| 10.000 | 28 | 1.680 | ON | 12 |

**Seguir a planilha (`TRADING_BOT_MARTINGALE_FOLLOW_SHEET=true`, default false):** com sizing fixo
(`FIRST_ORDER_USDT > 0`), a cada tick — no mesmo ponto em que o nº de vagas segue a equity — o runner pega a linha
da planilha (`sheet_row_index`) e usa dela a 1ª ordem (mesma leitura margem/notional de `FIRST_ORDER_IS_NOTIONAL`),
o stop em USDT e o double first; os envs `FIRST_ORDER_USDT`/`STOP_LOSS_USDT`/`DOUBLE_FIRST` ficam como fallback
abaixo da 1ª faixa (equity < 90) — no runtime, cair abaixo de 90 mantém a última faixa. **O stop vem da faixa do
pico de equity** (o mesmo `peak` do stop de portfólio, persistido em `martingale_peak_equity`), não da equity atual:
se caísse junto com a faixa, o piso (pico − stop) subiria no meio do drawdown e dispararia ao cruzar a fronteira
(pico 650, faixa 500, stop 420, piso 230; equity 299 → faixa 90, stop 300, piso 350 → stop imediato). Assim, num
drawdown o stop nunca aperta; ele só muda com pico novo, e aí sobe junto. **Base nova só vale pra ciclo novo:** cada perna guarda em `Leg.base` (persistido no
`bot_state`) o B com que a escada abriu e as adições de nível usam esse B; a 1ª ordem seguinte (após TP) já nasce com
a base da faixa nova. Mudança de faixa (da equity ou do pico) gera log INFO + Telegram `planilha: faixa 300 (pico $500 → stop $420) ·
1ª ordem $6, double first ON`; `start()` loga se os valores em uso vieram da `planilha` ou do `env`. `martingale.params` em
`/api/live` (`first_order_usdt`, `stop_loss_usdt`, `double_first`, `follow_sheet`) mostra os valores **em uso**.
Limite: o bump de base pelo `minNotional` feito em `start()` não é refeito ao trocar de faixa (irrelevante com 1ª
ordem ≥ $5 × 20x).
Moedas verdes da planilha: ADAUSDT TRXUSDT ARBUSDT XRPUSDT APTUSDT FILUSDT SUSHIUSDT ATOMUSDT CFXUSDT 1INCHUSDT
MASKUSDT THETAUSDT OPUSDT COMPUSDT CHZUSDT NEARUSDT SANDUSDT CRVUSDT DOTUSDT (vermelhas, evitar: NOTUSDT
1000PEPEUSDT SNXUSDT SUIUSDT 1000SHIBUSDT DOGEUSDT APEUSDT SOLUSDT).

**Stop que nunca dispara.** Stop em $ ≥ pico dá piso ≤ 0: o saldo acaba antes do corte. No Agressivo isso vale com pico de até
$360 (faixas de $300 e $360). O painel mostra "Stop sem efeito" e a rota do perfil recusa (409) a troca para um perfil nessa
situação, ou com o saldo ilegível (`stop_refusal` em `web/accounts.py`). A conta que já está assim não é alterada: só recebe o aviso.
Conta criada pelo painel sem saldo conhecido (zerada ou checagem falhou) nasce no Moderado, ainda no automático; a checagem com
saldo decide pela banca (< $2.000 = Moderado). Contas já criadas não mudam.

### O que a pesquisa confirmou (2026-11-08) e o que ficou como premissa

| Item | Status | Fonte |
|---|---|---|
| Ordens dobram a cada nível (m = 2): "2u, 4u, 8u, 16u"; "5U, 10U, 20U, 40U" | **confirmado** (help center oficial) | [Double first order](https://cointech2u.tawk.help/article/double-first-order-button), [Change first order size](https://cointech2u.tawk.help/article/what-would-happen-to-my-trades-if-i-change-the-first-order-size) |
| "Double First" dobra **só a 1ª ordem**: "4u, 4u, 8u, 16u"; existe para cumprir o mínimo da exchange | **confirmado** | mesmo artigo |
| Millionaire 9 = **9 níveis** ("Auto 9 Layer Up & Down", "9-layer DCA grid") | **confirmado** (material do vendedor) | [Four AI Strategies](https://www.cointech2vip.com/resource?id=25), [Vídeos](https://www.cointech2vip.com/videos) |
| Reabre a base após o TP ("Cycle Strategy") | **confirmado** | [Cycle Strategy](https://cointech2u.tawk.help/article/what-is-the-function-of-cycle-strategy) |
| "First Order Size" é **margem** ou **notional** ("u"/"U" = USDT, base não dita) | **NÃO confirmado** → premissa: margem (notional = 3 × 20 = $60); env `FIRST_ORDER_IS_NOTIONAL=true` lê como notional ($3) | artigos acima só dizem "5U" |
| "Stop Loss 180" = perda total em USDT (equity) vs % vs por moeda | **NÃO confirmado** → premissa: perda em $ desde o pico de equity, fecha tudo (coerente com o "Equity Guard" do vendedor) | [Change stop loss](https://cointech2u.tawk.help/article/how-to-change-stop-loss-value-for-an-activated-coin-which-is-currently-running), [Tutorial hub / Equity Guard](https://www.cointech2vip.com/resource?id=85) |
| Passo (%) entre adições e TP (%) da Strategy 9 | **NÃO encontrado** → premissa: `STEP_PERCENT=1.5`, `TP_PERCENT=1.0` (knobs atuais) | — |
| Tabela de multiplicador/passo **por nível** | **NÃO encontrado** → não implementado (só m fixo + double first) | — |

Observação: a leitura "notional" é a única em que a planilha fecha com a banca: o "Double First" existe para
cumprir o mínimo da exchange ($5 na Binance), o que só faz sentido se $3 é o valor da ordem (3 → 6 ≥ 5); com
margem ($60 → $120) a opção seria inútil. Ainda assim, isto é inferência, não confirmação.

### Envs exatas para a VM (ainda NÃO aplicadas)

```
TRADING_BOT_STRATEGY=martingale_hedge
TRADING_BOT_MARTINGALE_PAIRS=ADAUSDT,TRXUSDT
TRADING_BOT_MARTINGALE_LEVERAGE=20
TRADING_BOT_MARTINGALE_FIRST_ORDER_USDT=5              # planilha escalada (Bitget mín. $5); original 3
TRADING_BOT_MARTINGALE_FIRST_ORDER_IS_NOTIONAL=false   # premissa "margem"; true = ler como notional ($5)
TRADING_BOT_MARTINGALE_DOUBLE_FIRST=true
TRADING_BOT_MARTINGALE_STOP_LOSS_USDT=300              # 60 × 1ª ordem; 100% da banca de $300: start() loga aviso
TRADING_BOT_MARTINGALE_FOLLOW_SHEET=false              # true: 1ª ordem/double first da faixa pela equity; stop da faixa do pico
TRADING_BOT_MARTINGALE_MAX_LEVELS=9
TRADING_BOT_MARTINGALE_MULTIPLIER=2.0
TRADING_BOT_MARTINGALE_STEP_PERCENT=1.5                # premissa (não achado)
TRADING_BOT_MARTINGALE_TP_PERCENT=1.0                  # premissa (não achado)
```

### Escada resultante (m = 2, 9 níveis, 1ª ordem dobrada) vs capital × alavancagem = $300 × 20 = $6.000

Pior caso = 2 pares × 2 pernas todas no nível máximo ao mesmo tempo (irreal: a perna oposta bate o TP na
mesma direção, mas é o teto); "2 pernas" = uma perna profunda por par.

**Leitura margem (`FIRST_ORDER_IS_NOTIONAL=false`, B = $60, 1ª ordem $120):**

| nível k | ordem | acumulado/perna | 2 pernas | 4 pernas (pior caso) |
|---|---|---|---|---|
| 0 | 120 | 120 | 240 | 480 |
| 1 | 120 | 240 | 480 | 960 |
| 2 | 240 | 480 | 960 | 1.920 |
| 3 | 480 | 960 | 1.920 | 3.840 |
| 4 | 960 | 1.920 | 3.840 | **7.680 — estoura** |
| 5 | 1.920 | 3.840 | **7.680 — estoura** | 15.360 |
| 6 | 3.840 | 7.680 | 15.360 | 30.720 |
| 7 | 7.680 | 15.360 | 30.720 | 61.440 |
| 8 | 15.360 | 30.720 | 61.440 | 122.880 |

**NÃO cabe:** estoura no 5º fill (k=4) com 4 pernas e no 6º (k=5) com 2 pernas; a escada completa precisa de
$30.720 de notional por perna (20× a banca). Alternativas, a decidir pelo usuário: `MAX_LEVELS=4` (4 pernas,
$3.840) ou `MAX_LEVELS=5` (só 2 pernas profundas, $3.840); ou ler a planilha como notional (abaixo).

**Leitura notional (`FIRST_ORDER_IS_NOTIONAL=true`, B = $3, 1ª ordem $6):**

| nível k | ordem | acumulado/perna | 2 pernas | 4 pernas (pior caso) |
|---|---|---|---|---|
| 0 | 6 | 6 | 12 | 24 |
| 1 | 6 | 12 | 24 | 48 |
| 2 | 12 | 24 | 48 | 96 |
| 3 | 24 | 48 | 96 | 192 |
| 4 | 48 | 96 | 192 | 384 |
| 5 | 96 | 192 | 384 | 768 |
| 6 | 192 | 384 | 768 | 1.536 |
| 7 | 384 | 768 | 1.536 | 3.072 |
| 8 | 768 | 1.536 | 3.072 | **6.144 — estoura por 2,4%** |

**Cabe** com 2 pernas profundas (3.072 = 51% de $6.000); no pior caso de 4 pernas cheias passa de $6.000 só
no 9º fill (k=8), por $144. Margem da escada cheia: $1.536/20 = $76,80 por perna ≈ $307 nas 4 pernas — a banca
inteira, sem folga para o P&L negativo que a escada carrega nesse ponto (liquidação antes do stop de $180 é
possível). O stop de $180 = 60% da banca: o stop em % de hoje (20%) dispararia bem antes.

**Planilha escalada (B = $5, 1ª ordem $10):** multiplique as duas tabelas por 5/3 — 9ª perna $1.280,
acumulado $2.560/perna, 2 pernas $5.120 (cabe), 4 pernas $10.240 (estoura no 9º fill; no 8º, $5.120, cabe).
Stop $300 = 100% da banca de $300 (e 3× uma banca de $100): na prática a liquidação chega antes do stop.

minNotional: ADAUSDT/TRXUSDT têm $5 na Binance; a 1ª ordem ($6 notional ou $120 margem×lev) cumpre. Se uma
moeda da lista exigir mais, `start()` sobe a base para cumprir (log ⚠️) em vez de pular o par.
