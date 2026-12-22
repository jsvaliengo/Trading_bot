# Termos de uso da plataforma — rascunho

**Versão 1.3 — 08/12/2026**

> **Rascunho para revisão do operador e de um advogado; não é aconselhamento jurídico.**
> Os números vêm de `docs/PLATAFORMA.md`,
> `docs/MARTINGALE_HEDGE.md` e do código (`trading_bot/web/credits.py`, `ai_billing.py`).

## Resumo em 1 minuto

- O robô opera **na sua conta Bitget**, com uma chave de API que só negocia. O operador nunca toca no seu dinheiro.
- A estratégia é **martingale com hedge**: abre LONG e SHORT, dobra a ordem a cada queda contra a posição, até 9 níveis, com alavancagem 20×.
- **Você pode perder todo o capital.** O stop de portfólio ajuda, mas não garante. Não existe promessa de retorno.
- Cobrança: **20% do lucro líquido** de cada rodada que fecha no positivo. Rodada negativa não paga nada. Sem mensalidade.
- Os créditos são **pré-pagos** e **não são devolvidos no encerramento**: use-os antes de pedir o desligamento. Saldo zerado = o robô não começa rodada nova, mas termina as que estão abertas.
- Você controla tudo pelo painel: pausar, retomar, fechar posições. Revogar a chave de API encerra o serviço na hora.

## 1. O que é o serviço

A plataforma roda um robô de negociação automatizada em contratos perpétuos (futuros USDT-M) da Bitget, **dentro da conta do próprio cliente**.

A estratégia é o *martingale com hedge*, seguindo a tabela de referência por faixa de banca (estilo CoinTech2u): o tamanho da primeira ordem, o número de moedas e o stop dependem do saldo da conta.

O operador (Josias) configura o robô, acompanha o funcionamento e atualiza o software. Cada cliente tem um processo próprio do robô, isolado dos demais.

**Nenhum retorno é prometido ou garantido.** O serviço é uma ferramenta de execução; a decisão de usá-la, e o risco, são do cliente.

## 2. O que o cliente precisa fazer

- Ter uma conta própria na Bitget, com futuros habilitados e em **Hedge Mode** (posições LONG e SHORT ao mesmo tempo).
- Criar uma **chave de API com Futuros: leitura e escrita (ordens e posições)**, **sem permissão de saque**, liberada para o IP do servidor, e cadastrá-la no painel. Chave só de leitura não deixa o robô operar: o painel recusa na checagem. A chave é guardada cifrada e nunca é exibida de volta (só os 4 últimos caracteres).
- Depositar o capital na própria Bitget. A estratégia de referência começa na faixa de 90 USDT; depósito mínimo recomendado: **90 USDT** (primeira faixa da estratégia).
- Manter a chave válida (não revogar, não expirar, não trocar permissões) enquanto quiser o serviço ativo. Chave inválida = robô parado.
- Não operar manualmente no mesmo par enquanto o robô roda: posições abertas à mão confundem a escada.

## 3. Riscos, em linguagem direta

- **Perda total do capital é possível.** O backtest da própria estratégia (2022–2026, 31 moedas) liquidou uma conta de $300 dezenas de vezes na versão sem stop, e nenhuma variante teve queda de equity menor que 20%.
- **Martingale aumenta a exposição a cada entrada.** Cada nível dobra a ordem anterior (até 9 níveis). Uma queda longa e sem volta leva a posição ao tamanho máximo com o prejuízo máximo.
- **Alavancagem 20×.** Pequenas variações de preço viram grandes variações no saldo.
- **Liquidação.** Em bancas pequenas, o stop em USDT da estratégia pode ser maior que a própria banca; nesse caso a corretora liquida a posição **antes** do stop agir.
- **O stop de portfólio é uma proteção, não uma garantia.** Ele fecha tudo a mercado quando a perda desde o pico atinge o valor configurado e pausa o robô. Depende de preço disponível, de a corretora aceitar a ordem e do robô estar rodando. Após o stop, só uma pessoa retoma o robô.
- **Resultados passados não garantem resultados futuros.** Taxa de acerto alta convive com perda do capital inteiro.
- **Mercado 24 horas.** Movimentos acontecem de madrugada e em fins de semana; o robô opera o tempo todo.
- **Falhas técnicas.** Corretora fora do ar, servidor (VM) parado, internet, erro de software. O robô pode ficar parado em reinícios e atualizações (deploys), inclusive com posições abertas.
- **Taxas e funding** da corretora reduzem o resultado e são cobrados pela Bitget, não pela plataforma.

## 4. Cobrança

- **Créditos pré-pagos.** O cliente recarrega um saldo com o operador. Forma de pagamento: **PIX, em reais**, combinado diretamente com o operador. Após a confirmação do pagamento, o operador lança a recarga no painel e o valor em reais é **convertido para USDT pela cotação USDT/BRL do momento do lançamento** (a mesma cotação mostrada no painel); o saldo, a cobrança e o extrato ficam em USDT. A recarga vale na hora e o extrato guarda o valor em reais e a cotação usada. **Recarga mínima: R$ 50,00.** A chave PIX e o QR code ficam no painel, ao clicar no saldo de créditos.
- **Recarga automática via Asaas.** Quando o pagamento automático está ativo, o painel gera uma cobrança PIX pelo **Asaas** (intermediador de pagamentos) e o crédito é lançado sozinho assim que o banco confirma, sem comprovante. Regras: **mínimo R$ 50,00 e máximo R$ 5.000,00 por cobrança**; a cobrança **vale 30 minutos** (depois é preciso gerar outra; um pagamento atrasado ainda é creditado); é preciso **informar o CPF do titular ao operador** (o Asaas exige CPF para emitir a cobrança; fica guardado só com dígitos e aparece mascarado no painel); o crédito é pelo **valor líquido após a tarifa do Asaas** — hoje **R$ 1,99 por PIX recebido** (ex.: R$ 100,00 pagos → R$ 98,01 creditados) — convertido para USDT pela cotação do momento do pagamento. Se a cotação estiver indisponível na hora, o pagamento fica registrado e o crédito é lançado automaticamente em alguns minutos.
- **20% do lucro líquido de cada rodada positiva.** Rodada (ciclo) = abertura da ordem base até o fechamento no alvo. Líquido = já descontadas as taxas e o funding da corretora. A cobrança acontece pelo menos 1 hora após o fechamento, para as taxas serem conferidas.
- **Rodada negativa não paga nada** e não gera abatimento. **Não há mensalidade** nem taxa fixa.
- **Saldo zerado ou negativo:** o robô **não começa rodada nova**, mas as rodadas já abertas continuam (podem adicionar níveis) e fecham normalmente no alvo. Por isso o saldo pode ficar **negativo uma vez**: uma rodada fecha positiva quando o saldo já estava pequeno e consome mais do que havia. A próxima recarga cobre essa diferença.
- **Extrato visível no painel**: saldo, percentual, cada recarga e cada consumo, com referência à rodada.
- **Assistente de IA:** 20 mensagens por dia (UTC) grátis por usuário. Da 21ª em diante, cada mensagem é descontada dos créditos: custo da API × 2, mínimo 0,01 USDT por mensagem, e só se houver saldo. O uso do assistente **nunca** trava o robô: sem saldo, só o chat para.

## 5. O que o operador faz e não faz

Faz: configura o robô conforme a estratégia e a faixa de banca; monitora o funcionamento; atualiza o software; pode **pausar o robô por segurança** (falha técnica, mercado anormal, suspeita de problema) e avisar o cliente.

Não faz: **não acessa fundos**; **não saca**; não transfere; **não garante resultado**; **não dá conselho de investimento**; não escolhe por conta própria aumentar o risco combinado.

O assistente de IA do painel **só lê dados** (estado, trades, P&L, créditos, documentação). Ele não envia ordens, não pausa, não muda parâmetros e não recarrega créditos, nem a pedido.

## 6. Controle do cliente

- **Pausar, retomar e fechar posições** a qualquer momento pelo painel (também "fechar tudo"). Pausado, o robô não abre nem adiciona; posições abertas ainda fecham no alvo.
- **Escolher em quais moedas o robô opera**, na página Moedas do painel. Por padrão todas as moedas da estratégia estão liberadas; o cliente pode bloquear até 10 delas, e a mudança vale em até 30 segundos. Moeda bloqueada não recebe ordem nova nem reforço, mas **bloquear não fecha posição**: a que já estiver aberta segue até o alvo (para sair antes, use Fechar posição). **A escolha é do cliente, e o resultado dela também:** bloquear ou liberar moedas muda o resultado da conta, para melhor ou para pior, e o operador não responde por essa diferença nem a compensa.
- Pedir o **desligamento** do robô ao operador.
- **Retirar o dinheiro é na Bitget**, fora da plataforma. A plataforma não tem acesso a saques.
- **Revogar a chave de API na Bitget encerra o serviço na hora.** Posições abertas nesse momento ficam sob responsabilidade do cliente, que as fecha na própria Bitget.

## 7. Dados e privacidade

O que é guardado: usuário e senha (com hash); chave de API **cifrada**; histórico de operações do robô; extrato de créditos; mensagens trocadas com o assistente de IA (enviadas ao provedor do modelo para gerar a resposta).

Quem vê: o cliente vê só os dados da própria conta. O operador (admin) vê todas as contas para operar e dar suporte; nunca vê a chave de API em claro.

Tratamento conforme a LGPD (Lei 13.709/2018): os dados servem apenas para prestar o serviço e o cliente pode pedir acesso ou exclusão.

Retenção após o encerramento: **3 meses**. Depois disso a chave de API é apagada e o histórico removido.

## 8. Encerramento, suporte e alterações

- Qualquer lado pode encerrar a qualquer momento (cliente: revogando a chave ou pedindo; operador: pausando/desligando o robô). **Créditos pré-pagos não utilizados não são devolvidos no encerramento do serviço; use-os antes de pedir o desligamento.** Os dados ficam guardados por 3 meses após o encerramento (seção 7).
- Suporte: **WhatsApp (11) 98590-9902**, em horário comercial, de segunda a sexta, das 9h às 18h (horário de Brasília).
- Estes termos podem mudar. Mudanças serão avisadas pelo painel com pelo menos **7 dias** de antecedência; continuar usando a plataforma após esse prazo é aceitar a nova versão.

## 9. Aceite

Li e entendi os termos acima, inclusive a seção de riscos, e aceito usar o serviço na minha conta Bitget.

Data: ____/____/______  Nome: ______________________________  Conta (id/rótulo): ______________

Versão dos termos: **1.3 — 08/12/2026**

## Histórico de versões

- 1.3 (08/12/2026): o cliente escolhe em quais moedas o robô opera (página Moedas); o resultado dessa escolha é responsabilidade do cliente.
- 1.2 (28/11/2026): recarga automática via Asaas (PIX dinâmico): CPF necessário, cobrança válida 30 min, R$ 50 a R$ 5.000, crédito pelo líquido após a tarifa do Asaas (R$ 1,99).
- 1.1 (28/11/2026): recarga em reais via PIX (mínimo R$ 50,00), convertida para USDT pela cotação do dia.
- 1.0 (28/11/2026): primeira versão.
