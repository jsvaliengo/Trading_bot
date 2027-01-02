// Cartão da ordem pronta no alvo (sem DOM): node tests/js/test_target_card.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const root = path.join(__dirname, '../../trading_bot');
const main = fs.readFileSync(path.join(root, 'web/static/js/main.js'), 'utf8');
const from = main.indexOf('    function targetInfo('), to = main.indexOf('    const coinsSt = {');
assert.ok(from > 0 && to > from);
const listPt = main.match(/const listPt = [^\n]+;\n/)[0];
const { targetInfo, targetStats } = new Function(`${listPt}${main.slice(from, to)}return { targetInfo, targetStats };`)();

const T = { on: true, supported: true, demo: false, near: 0.6, wait: 8, stats: {}, live: [] };
const info = (t, x) => targetInfo(t, { on: true, hasBot: true, stuck: '', price: (v) => String(v).replace('.', ','), ...x });

// ligada: com e sem ordem parada na corretora
assert.deepStrictEqual(info(T), { title: 'Nenhuma ordem pronta agora', text: 'Ela aparece quando falta 0,6% ou menos para o alvo de uma posição.' });
const ada = { symbol: 'ADAUSDT', side: 'LONG', price: 1.01 }, eth = { symbol: 'ETHUSDT', side: 'SHORT', price: 2970.5 };
assert.deepStrictEqual(info({ ...T, live: [ada] }), { run: true, title: '1 ordem pronta agora', text: 'ADA long a 1,01.' });
assert.strictEqual(info({ ...T, live: [ada, eth] }).text, 'ADA long a 1,01 e ETH short a 2970,5.');

// desligada: diz o que acontece hoje; com ordem ainda na corretora, avisa que ela sai
assert.strictEqual(info(T, { on: false }).title, 'Hoje o Kepi fecha a mercado');
assert.ok(info({ ...T, live: [ada] }, { on: false }).text.endsWith('o Kepi vai cancelar.'));

// sem efeito: sem robô, robô parado, outra corretora; e state antigo (sem `target_order`) não quebra
assert.ok(info(undefined, { hasBot: false }).title.includes('não tem robô'));
assert.deepStrictEqual(info(T, { stuck: 'parado' }), { title: 'Ligada, mas sem efeito agora', text: 'parado' });
assert.ok(info({ ...T, supported: false }).title.includes('nesta corretora'));
assert.ok(info(undefined).text.includes('0,6%') && !/undefined|NaN/.test(JSON.stringify(info(undefined))));

// resultado: taxa poupada menos o que o preço passou do alvo; na demo não há estimativa
assert.strictEqual(targetStats(undefined), null);
assert.strictEqual(targetStats(T), null);
const stats = { fills: 9, market: 3, saved: 1.5, missed: 0.4 };
assert.deepStrictEqual(targetStats({ ...T, stats }), { fills: '9 de 12', saved: 1.5, net: 1.1 });
assert.strictEqual(targetStats({ ...T, demo: true, stats }).net, null);
// os campos que a tela lê são os que o robô manda
const py = fs.readFileSync(path.join(root, 'core/martingale_target.py'), 'utf8');
for (const k of ['on', 'supported', 'demo', 'near', 'wait', 'stats', 'live', 'fills', 'market', 'saved', 'missed', 'symbol', 'side', 'price']) assert.ok(py.includes(`"${k}":`), k);
console.log('ok');
