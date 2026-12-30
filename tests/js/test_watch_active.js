// Moedas da estratégia abre em "Ativas" (main.js + chip do template, sem DOM): node tests/js/test_watch_active.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const web = path.join(__dirname, '../../trading_bot/web');
const main = fs.readFileSync(path.join(web, 'static/js/main.js'), 'utf8');
const html = fs.readFileSync(path.join(web, 'templates/dashboard.html'), 'utf8');
const src = ['mgOf', 'ovChartSyms', 'rankedPairs', 'tv', 'watchFilter', 'watchSyms'].map(n => main.match(new RegExp(`    const ${n} = [^\\n]+\\n`))[0]).join('')
    + main.match(/ {4}function renderWatch\(\) \{[\s\S]+?\n {4}\}\n/)[0];

function setup(live) {
    const tb = { innerHTML: '' }, state = { live };
    const el = { querySelector: () => tb, classList: { contains: () => true } };
    const f = new Function('isNum', 'state', '$', 'coinBase', 'palette', 'tableView', 'dropCharts', 'ov', 'clsN', 'fmt', 'esc', 'coinCell', 'sparkline', `${src}return { tv, watchSyms, renderWatch };`)(
        (v) => typeof v === 'number', state, () => el, (s) => s.replace('USDT', ''), () => ({}), (_, rows) => rows, () => {}, { mini: {} }, () => '', { price: () => '', pct: () => '' }, String, String, () => {});
    return { ...f, tb, state };
}
const ranking = Array.from({ length: 10 }, (_, i) => ({ symbol: `R${i}USDT` }));

// chip marcado no HTML = filtro do estado
const chips = html.match(/id="watch-filters">[\s\S]*?<\/div>/)[0];
assert.deepStrictEqual([...chips.matchAll(/class="chip on" data-f="([^"]*)"/g)].map(m => m[1]), ['active']);

// par do robô sem posição, perna em drenagem e posição fora da lista do robô: todos são "ativos"
const t = setup({ martingale: { pairs: { ADAUSDT: {}, XRPUSDT: {} }, draining: ['XRPUSDT'], legs: [{ symbol: 'XRPUSDT', quantity: 2 }] }, positions: [{ symbol: 'LINKUSDT' }], sheet: { ranking } });
assert.strictEqual(t.tv.watch.f, 'active');
assert.deepStrictEqual(t.watchSyms(), ['ADAUSDT', 'XRPUSDT', 'LINKUSDT']);
t.renderWatch();
assert.strictEqual(t.tb.innerHTML.match(/★/g).length, 3);

t.tv.watch.f = '';   // "Todas" sobrevive à próxima leitura da conta
t.state.live = { ...t.state.live };
t.renderWatch();
assert.strictEqual(t.watchSyms().length, 8);
assert.strictEqual(t.tb.innerHTML.match(/★/g).length, 3);

// 12 vagas (faixa mais alta): nenhuma em operação é cortada
assert.strictEqual(setup({ ladder: { pairs: Object.fromEntries(Array.from({ length: 12 }, (_, i) => [`A${i}USDT`, {}])) }, sheet: { ranking } }).watchSyms().length, 12);

// nada em operação: explica em vez de lista vazia; sem filtro, a lista existe
const n = setup({ martingale: { pairs: {}, legs: [] }, positions: [], sheet: { ranking } });
n.renderWatch();
assert.match(n.tb.innerHTML, /Nenhuma moeda em operação agora\. Veja a lista completa em Todas\./);
assert.strictEqual(n.watchSyms({}).length, 8);
console.log('ok test_watch_active');
