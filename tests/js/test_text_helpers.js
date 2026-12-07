// Helpers de texto do painel (sem DOM): node tests/js/test_text_helpers.js
// pl/span/reasonText vivem no main.js e pairList no assistant.js; extrai o texto de cada um e avalia isolado.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const read = (f) => fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js', f), 'utf8');
const main = read('main.js'), asst = read('assistant.js');

// ───────── plural e prazo ─────────
const plSrc = main.match(/const pl = \(n, one, many\) => [^\n]+;\n/)[0];
const spanSrc = main.match(/const span = \(days\) => \{[\s\S]*?\n {4}\};\n/)[0];
const reasonSrc = main.match(/const reasonText = \(r\) => [^\n]+;\n/)[0];
const { pl, span, reasonText } = new Function(`${plSrc}${spanSrc}${reasonSrc}return { pl, span, reasonText };`)();

assert.strictEqual(pl(1, 'operação', 'operações'), '1 operação');
assert.strictEqual(pl(0, 'operação', 'operações'), '0 operações');
assert.strictEqual(pl(12, 'moeda', 'moedas'), '12 moedas');

// mesmos casos do _span do simulation.py (tests/test_simulation.py): o card e a recomendação não podem divergir
const cases = { 1: '1 dia', 2: '2 dias', 59: '59 dias', 60: 'cerca de 2 meses', 330: 'cerca de 11 meses', 365: 'cerca de 1 ano',
    400: 'cerca de 1 ano e 1 mês', 730: 'cerca de 2 anos', 1892: 'cerca de 5 anos e 2 meses', 3650: 'cerca de 10 anos' };
for (const [d, txt] of Object.entries(cases)) assert.strictEqual(span(Number(d)), txt, d);
assert.strictEqual(span(null), '0 dias');   // quem chama trata "sem prazo" antes (dz: 'não alcança')
assert.strictEqual(span('x'), '—');

// motivo de saída: só a exibição é traduzida
assert.strictEqual(reasonText('Take Profit (Binance)'), 'Alvo de lucro (Binance)');
assert.strictEqual(reasonText('Donchian: Stop Loss'), 'Stop de perda');
assert.strictEqual(reasonText('Manual (dashboard)'), 'Manual (dashboard)');
assert.strictEqual(reasonText(null), '—');

// ───────── "Atenção" do resumo de ontem: frase que enumera pares vira lista ─────────
const itemSrc = asst.match(/const PAIR_ITEM = [^\n]+;\n/)[0];
const listSrc = asst.match(/function pairList\(line\) \{[\s\S]*?\n {4}\}\n/)[0];
const pairList = new Function(`${itemSrc}${listSrc}return pairList;`)();

const many = 'Em 4 posições o robô já fez 3 ou mais entradas e está esperando o preço voltar para fechar com lucro: '
    + 'ADAUSDT (aposta na alta, 4 entradas), BNBUSDT (aposta na baixa, 3 entradas), 1000PEPEUSDT (aposta na alta, 5 entradas), SOLUSDT (aposta na baixa, 7 entradas).';
const got = pairList(many);
assert.strictEqual(got.intro, 'Em 4 posições o robô já fez 3 ou mais entradas e está esperando o preço voltar para fechar com lucro.');
assert.deepStrictEqual(got.items, [{ sym: 'ADA', note: 'na alta · 4 entradas' }, { sym: 'BNB', note: 'na baixa · 3 entradas' },
    { sym: '1000PEPE', note: 'na alta · 5 entradas' }, { sym: 'SOL', note: 'na baixa · 7 entradas' }]);
// duas chamadas seguidas dão o mesmo resultado (regex global não guarda posição entre chamadas)
assert.strictEqual(pairList(many).items.length, 4);
// lista fechada com "e" também vale
assert.strictEqual(pairList('Pares no limite: ADAUSDT (alta), BNBUSDT (baixa) e SOLUSDT (alta).').items.length, 3);
// menos de 3 itens, frase sem lista ou texto sobrando depois da lista: continua parágrafo
assert.strictEqual(pairList('Em ADAUSDT (aposta na alta) o robô já fez 4 entradas e está esperando o preço voltar.'), null);
assert.strictEqual(pairList('Atenção: ADAUSDT (alta), BNBUSDT (baixa).'), null);
assert.strictEqual(pairList('Pares: ADAUSDT (alta), BNBUSDT (baixa), SOLUSDT (alta), mas nada disso exige ação.'), null);
assert.strictEqual(pairList('Créditos esgotados: o robô não começa rodada nova.'), null);

console.log('ok');
