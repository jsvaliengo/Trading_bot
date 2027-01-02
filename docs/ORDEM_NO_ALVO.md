# Ordem pronta no alvo

Chave por conta, **desligada por padrão**, só na Bitget. Cartão **Ordem pronta no alvo** na página Moedas.

## Resumo

Hoje o robô espera o preço bater no alvo e fecha a mercado, pagando a taxa cheia da corretora (0,06%). Com a chave ligada,
quando o preço chega perto do alvo o robô já deixa a ordem de fechar na fila da corretora. Se ela for executada, a taxa é
0,02%. Se o alvo bater e ela ainda não tiver sido executada, o robô espera por uns 9 segundos e então fecha a mercado.

- **O que não muda**: alvo, degraus, stop, escolha de moedas. Alvo batido sempre fecha, mesmo que o preço volte durante a espera.
- **O lado bom**: cada fechamento feito pela ordem paga um terço da taxa. No teste com preços reais (abaixo), o
  lucro dos fechamentos no alvo ficou entre 1% e 2,5% maior: a cada US$ 100, de US$ 1 a US$ 2,50 a mais. É pouco, e é uma
  estimativa, não uma promessa.
- **O lado ruim**: às vezes fechar a mercado na hora sairia melhor, porque o preço atravessou o alvo de uma vez ou voltou um pouco
  durante a espera. No teste, 1 em cada 3 fechamentos saiu pior que hoje, em média 0,10% do valor da posição, e 59%
  saíram melhores, em média 0,08%. O cartão já desconta essa diferença no "Ganho a mais, estimado".
- **O que ela não faz**: não reduz o tamanho de um stop nem evita prejuízo.

## Teste com preços reais (02/01/2027)

Todos os negócios públicos da Bitget, sem conta e sem ordem real. A regra foi **escolhida em dois períodos, conferida em outros dois e
depois congelada**. A bateria maior, abaixo, rodou com ela congelada em dias que nunca tinham sido olhados.

### Bateria grande: 39 dias novos, 16 moedas

05/10 a 13/11/2026, em quatro períodos, com as 8 moedas de antes (ADA, LINK, AVAX, LTC, UNI, AAVE, DOT, BNB) e 8 nunca usadas (ATOM, ETC,
CRV, ARB, APT, OP, SAND, COMP). O robô inteiro (o código desta branch), perfil agressivo, banca de US$ 3.000, uma moeda por vez, conta
nova depois de cada stop. Cada fechamento no alvo é comparado com o que o robô de hoje receberia nele.

O critério foi escrito antes de abrir os dados: **vale a pena se** a faixa de 95% do ganho ficar toda acima de zero, com ganho em pelo menos
3 dos 4 períodos e também nas 8 moedas novas juntas. **Cumpriu os três.**

| Teste principal (5.061 fechamentos) | Ganho sobre o lucro dos fechamentos no alvo | Faixa de 95% |
|---|---|---|
| **Total** | **+1,5%** | 0,9% a 2,2% |
| 05/10 a 14/10 | +1,6% | |
| 14/10 a 24/10 | +1,3% | encosta em zero |
| 24/10 a 03/11 | +1,9% | |
| 03/11 a 13/11 | +1,5% | |
| 8 moedas já usadas | +2,5% | 1,7% a 3,2% |
| 8 moedas novas | +1,0% | −0,2% a 2,0% |

Em dinheiro: uns US$ 42 por conta de US$ 3.000 a cada 30 dias. 86% dos fechamentos saíram pela ordem. 34% saíram piores que hoje (em média
−0,10% da posição) e 59% melhores (+0,08%). 13 das 16 moedas ficaram positivas; COMP, ETC e OP, não. A mesma conta com a chave desligada
dá exatamente zero, como tem de dar.

**E se a vida real for diferente da simulação?** O ponto mais incerto é quando uma ordem parada seria mesmo executada:

| Como a execução foi contada | Ganho | Faixa de 95% |
|---|---|---|
| Principal: o preço tem de **ultrapassar** a ordem | +1,5% | 0,9% a 2,2% |
| Realista: fila medida no livro da Bitget, execução em partes, custo de vender a mercado | +2,6% | 1,9% a 3,3% |
| Realista, sem contar o custo de vender a mercado | +1,1% | 0,5% a 1,6% |
| Dura: o preço tem de passar **dois passos** da ordem | +0,8% | 0,2% a 1,3% |
| A mais dura: depois da ordem, ainda tem de passar um volume maior que ela | −0,8% | −1,6% a 0,0% |
| A mais dura, contando o custo de vender a mercado | +0,2% | −0,5% a 1,0% |

Ou seja: no cenário provável há um ganho pequeno; no pior imaginado, empata com hoje. Com a rede lenta (1 segundo por chamada) o ganho foi
+1,8%; no perfil moderado, +1,9%.

**Repetições**: as mesmas 64 partidas, começando 1, 2 e 4 segundos depois (15.291 fechamentos), deram +1,7% (1,3% a 2,1%), com ganho nos 4
períodos e nas moedas novas (+1,3%, de 0,7% a 1,9%). **Conta com 4 moedas ao mesmo tempo**: +1,6% (1,3% a 1,9%), em 16 partidas.

**Stops e saldo final**: aqui o teste **não consegue dar certeza**. Cada coluna soma as partidas de 10 dias com a mesma chave:

| | Desligada | Ligada | Diferença por partida (faixa de 95%) |
|---|---|---|---|
| Stops, uma moeda (256 partidas de cada) | 463 | 478 | +0,06 (−0,06 a +0,18) |
| Saldo médio por partida, uma moeda | −US$ 322 | −US$ 380 | −US$ 58 (−162 a +36) |
| Stops por partida, 4 moedas | 5,44 | 5,44 | 0,00 (−0,25 a +0,25) |
| Saldo médio por partida, 4 moedas | −US$ 1.433 | −US$ 1.511 | −US$ 78 (−309 a +143) |

As diferenças cabem no acaso: com uma moeda, a mesma chave, só mudando o segundo de início, varia até US$ 137 por partida. Mas esse acaso é
bem maior que o ganho medido nos fechamentos (uns US$ 15 por partida), então o saldo não comprova o ganho nem descarta um efeito pequeno
contra. Uma conta real sozinha também não resolve essa dúvida.

**O que o teste não mostra**: que a estratégia deu lucro. Nesses 39 dias simulados ela **perdeu dinheiro com ou sem a função** (cerca de 4
em cada 10 partidas de 10 dias terminaram no lucro, e houve uns 5 a 6 stops a cada 30 dias por conta). A simulação usa uma moeda fixa, sem a
escolha automática de moedas e sem o freio de mercado, então não mede o resultado de uma conta real. Mas mostra o limite da função: ela
melhora um pouco cada ganho e não protege das perdas grandes.

O "Ganho a mais, estimado" do cartão ficou uns 25% acima do medido aqui: leia como ordem de grandeza.

### Como a regra foi escolhida

Cada vez que o preço bateu num alvo (até 6.000 por moeda e período, 8 moedas; ganho em relação a fechar a mercado, em % da posição):

| Período | Uso | 1ª versão (0,3%, sem espera) | Versão atual (0,6%, espera de 9 s) |
|---|---|---|---|
| 23/12 a 02/01 | escolher | +0,0085% | **+0,0124%** |
| 28/11 a 08/12 | escolher | +0,0106% | **+0,0142%** |
| 08/12 a 18/12 | conferir | +0,0088% | **+0,0137%** |
| 13/11 a 23/11 | conferir | +0,0122% | **+0,0165%** |
| 05/10 a 13/11, 16 moedas | bateria grande | | **+0,0120%** |

Com o robô inteiro nos dois períodos de conferir, a 1ª versão rendeu +1,1% e a atual +2,1% (1,6% a 2,8%). Na bateria grande, com mais
moedas e mais dias, a atual ficou em +1,5%: é esse o número a usar.

**Ideias testadas e descartadas** (nos dois períodos de escolha):

| Ideia | Por que não |
|---|---|
| Ordem um pouco **depois** do alvo (0,01% a 0,15%) | Preenche menos; ganha menos em todas as distâncias |
| Ordem um pouco **antes** do alvo (0,01% a 0,08%) | Ganho quase igual, e cerca do dobro de fechamentos piores que hoje |
| Sem ordem pronta: tentar a taxa menor só depois de o alvo bater | Cerca de metade do ganho da versão atual |
| Abrir a base com taxa menor | Sem ganho: +0,003% num período, −0,002% no outro |
| Ligar só em certas moedas ou momentos (volatilidade, tendência, volume) | O ganho aparece em todos os grupos; filtrar só joga ganho fora |
| Esperar 30 s ou 60 s | Quase nada a mais, e mais fechamentos com perda acima de 0,1% |

O resultado final de uma conta varia muito mais que esse ganho por acaso: o robô de hoje comparado com ele mesmo, começando 1 segundo
depois, às vezes termina no stop em vez de no lucro. Por isso poucos dias numa conta real não provam nem desmentem o ganho.

## Antes de liberar para todos

A API real da Bitget ainda não foi usada com esta função: os testes rodam contra uma Bitget simulada, escrita a partir da
documentação. Ordem sugerida:

1. **Conta demo**, para ver a mecânica, não o ganho (os preços do simulador não são os do mercado):
   - a ordem aparece no app da Bitget quando falta 0,6% ou menos para o alvo e some quando o preço se afasta (1,2%);
   - ao preencher, o Histórico mostra um fechamento só, "Martingale TP nível N", e a base nova abre;
   - com uma ordem pronta na tela: **Fechar** na posição, **Fechar tudo** e o stop de portfólio fecham a posição inteira;
   - desligar a chave cancela as ordens em até 30 segundos;
   - reiniciar o robô com uma ordem pronta não cria outra.
2. **Uma conta real**, olhando "Fechou pela ordem" e "Ganho a mais, estimado" depois de uns 100 fechamentos, não o saldo.
3. Só então avisar os outros clientes. Cada um liga a própria chave; nada liga sozinho.

Para voltar atrás, basta desligar a chave.

## Como funciona

A cada ciclo (~3 s), para cada perna aberta que ainda não bateu no alvo (`core/martingale_target.py`, `TargetOrders`):

| Situação | O que o robô faz |
|---|---|
| Faltam até 0,6% para o alvo (`TRADING_BOT_MARTINGALE_TARGET_ORDER_NEAR_PERCENT`, de 0,05 a 0,8) | Põe a ordem limite da perna inteira, no preço do alvo, só como maker (`post_only`) |
| O preço se afasta mais que o dobro disso | Cancela |
| A perna mudou de tamanho, ou o alvo mudou de preço | Cancela e põe outra |
| Vai abrir um degrau | Cancela antes; sem confirmação da corretora, o degrau espera |
| A ordem preencheu | Registra como qualquer fechamento no alvo, com o preço e a taxa reais |
| O preço bateu no alvo e a ordem não preencheu, ou preencheu só em parte | Espera até a 3ª olhada seguinte, ~9 s (`TRADING_BOT_MARTINGALE_TARGET_ORDER_WAIT_SECONDS`, padrão 8, de 0 a 30; 0 = não espera). Depois cancela e fecha o resto a mercado |
| Durante a espera, o preço voltou mais de 0,05% para trás do alvo | Cancela e fecha a mercado já |
| O alvo bateu e não há ordem na corretora cobrindo a perna inteira | Fecha a mercado no mesmo ciclo, como com a chave desligada |
| A corretora recusou a ordem | Tenta de novo em 15 s; o fechamento a mercado segue valendo |

Com a chave desligada e sem ordem pendente, nenhuma chamada a mais vai à corretora.

A espera só existe com a ordem parada na corretora, e fica na memória do robô. Stop, fechamento manual e qualquer outro fechamento não
esperam. Se o robô reiniciar ou ficar parado no meio dela, volta a valer o preço do momento: no alvo, fecha; fora dele, a posição segue
aberta com a ordem pronta, como qualquer outra. Se o fechamento a mercado falhar, ele é repetido por até 30 segundos.

### Por que toda ordem de fechar cancela a ordem do alvo antes

Pela documentação da Bitget (Place Order, modo hedge), uma ordem limite de fechar **ocupa** a posição. Um fechamento a mercado por
cima dela pode:

1. ser recusado (posição insuficiente);
2. fechar **só a parte livre, sem erro nenhum**;
3. cancelar a ordem limite sozinho, quando ela cobre a posição inteira.

O caso 2 é o perigoso: um stop que fecha pela metade e responde "ok". Três defesas, todas em `infra/bitget_client.py`:

- `place_market_order` e `close_position` cancelam a ordem do alvo antes de mandar qualquer fechamento (`release_target_order`), seja
  quem for que pediu: alvo, stop, botão do painel, Telegram. O robô só a esquece quando a corretora confirma o fim dela;
- a ordem cobre sempre a perna **inteira**. Se a quantidade não couber no passo do contrato, ela não é posta;
- fechamento recusado, ou executado em tamanho menor que o pedido, procura ordens nossas esquecidas, cancela e fecha o resto.

Isso custa duas chamadas a mais (fração de segundo) em cada fechamento a mercado de uma perna que tem ordem pronta. No stop de
portfólio, são só as que estão perto do alvo.

### Reinício, queda de rede e ordens do dono

- As ordens ficam no `bot_state` (`martingale_target_orders`), gravadas no mesmo ciclo. No reinício o robô reconhece as que continuam
  lá e as que preencheram com ele parado.
- Sem resposta ao enviar, a ordem é procurada pelo identificador próprio (`clientOid` com o prefixo `orbe-alvo-`).
- Uma vez por processo, com a chave ligada, o robô cancela ordens com esse prefixo que não estejam no registro.
- Ordens que o **dono** criou no app não têm o prefixo e nunca são canceladas por esta função. A limpeza de sempre, depois de um
  fechamento, continua como era.
- Se o robô for desligado de vez com uma ordem pronta, ela fica na corretora e fecha a posição no alvo se o preço chegar lá.

### Registro e números do cartão

- Preenchimento parcial seguido de mercado vira **um** fechamento, com preço médio, tamanho e taxa somados.
- Se parte preenche, o preço volta e a perna só fecha mais tarde, o registro nasce com o ganho da parte final, e a conciliação
  automática (15 min) o acerta pelos preenchimentos reais da rodada inteira.
- "Taxa poupada" = o que a taxa de taker custaria menos a taxa paga. "Ganho a mais, estimado" = taxa poupada menos o que o preço já
  tinha passado do alvo quando o robô notou o fechamento (ou mais, se ele já tinha voltado), pelo
  lado do livro em que um fechamento a mercado sairia. Quando houve espera, a comparação é com o preço a mercado da hora em que o alvo
  bateu, também nos fechamentos que acabaram a mercado. Na conta demo o segundo número não aparece.
- Depois de um fechamento pela ordem, a base nova costuma abrir uns 3 s antes do que hoje, porque o robô já acorda com a perna fechada.

## Painel e API

- `POST /api/accounts/<id>/target_order {on}`: só o dono; ligar pede 2FA ativo e `X-2FA-Code`, desligar não (mesmas regras e mesmo
  código da Troca automática, `_account_switch` em `web/accounts.py`). O robô relê em até 30 s.
- `accounts.target_order` no `platform.db`, criada sozinha em banco antigo, com valor desligado.
- `target_order` no JSON do martingale: `{on, supported, demo, near, wait, stats, live: [{symbol, side, price}]}`.
- Binance e OKX: `supported: false`. O cartão avisa e a chave não liga; os fechamentos seguem a mercado.

## Testes

- `tests/test_martingale_target_order.py`: monitor, robô, registro, `bot_state` e cliente de verdade contra a Bitget simulada, nos três
  comportamentos acima. Inclui a espera, falha de rede em cada passo, limite de chamadas, reinício, stop, fechamento manual e 24 mercados
  aleatórios em que as posições e o ganho registrado têm de bater com os da corretora.
- `tests/js/test_target_card.js`: textos e contas do cartão. Rota e banco antigo: `tests/test_dashboard.py`.
