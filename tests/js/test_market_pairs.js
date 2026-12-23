// Cartões de moeda da página Mercado (sem DOM): node tests/js/test_market_pairs.js
// renderMarketPairs usa ovChartSyms (só moedas em operação): sem BTC de referência, troca pra 1ª se a escolhida sair, vazio sem fallback.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const isNum = (v) => typeof v === 'number' && isFinite(v);
const symsSrc = main.match(/const mgOf = [^\n]+;\n/)[0] + main.match(/const ovChartSyms = [^\n]+;\n/)[0];
const fnSrc = main.match(/ {4}function renderMarketPairs\(live\) \{[\s\S]*?\n {4}\}\n/)[0];

function setup() {
    const el = () => ({ hidden: false });
    const dom = { 'mk-none': el() }, sections = [el(), el()], calls = { mini: 0, fetch: 0 };
    const mk = { tf: '1m', sym: null, pairs: [], timer: 1, miniTimer: null };
    const render = new Function('isNum', 'mk', '$', '$$', 'renderMini', 'ovFetchMini', 'fetchMarket',
        `${symsSrc}${fnSrc}return renderMarketPairs;`)(isNum, mk, (id) => dom[id], () => sections,
        () => calls.mini++, () => {}, () => calls.fetch++);
    return { render, mk, dom, sections, calls };
}

const t = setup();
t.render({ martingale: { pairs: { ADAUSDT: {} }, legs: [{ symbol: 'HYPEUSDT', quantity: 2 }] }, positions: [{ symbol: 'LINKUSDT' }] });
assert.deepStrictEqual(t.mk.pairs, ['ADAUSDT', 'HYPEUSDT', 'LINKUSDT']);   // sem BTCUSDT de referência
assert.strictEqual(t.mk.sym, 'ADAUSDT');
assert.strictEqual(t.dom['mk-none'].hidden, true);
assert.ok(t.sections.every(s => !s.hidden));

t.mk.sym = 'LINKUSDT';   // usuário escolheu LINK; LINK fecha: segue a 1ª da lista
t.render({ martingale: { pairs: { ADAUSDT: {} }, legs: [{ symbol: 'HYPEUSDT', quantity: 2 }] }, positions: [] });
assert.deepStrictEqual(t.mk.pairs, ['ADAUSDT', 'HYPEUSDT']);
assert.strictEqual(t.mk.sym, 'ADAUSDT');

t.render({ martingale: { pairs: { BTCUSDT: {} }, legs: [] }, positions: [] });   // BTC só aparece se estiver operando
assert.deepStrictEqual(t.mk.pairs, ['BTCUSDT']);

t.render({ martingale: { pairs: {}, legs: [] }, positions: [] });   // nada operando: estado vazio, sem lista padrão
assert.deepStrictEqual(t.mk.pairs, []);
assert.strictEqual(t.mk.sym, null);
assert.strictEqual(t.dom['mk-none'].hidden, false);
assert.ok(t.sections.every(s => s.hidden));

// gráfico grande do Mercado abre em 1m (estado e chip marcado no HTML)
assert.match(main, /const mk = \{ tf: '1m',/);
const html = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/templates/dashboard.html'), 'utf8');
assert.match(html.match(/id="mk-tf">[\s\S]*?<\/div>/)[0], /class="chip on" role="tab" data-tf="1m"/);
console.log('ok test_market_pairs');
