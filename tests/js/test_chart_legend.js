// Teste da legenda do gráfico (chartLegendRows em main.js, sem DOM): node tests/js/test_chart_legend.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const src = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const body = src.match(/const chartLegendRows = \(legs, positions\) => \{[\s\S]*?\n {4}\};\n/)[0];
const isNum = (v) => v !== null && v !== undefined && !isNaN(v);   // eslint-disable-line no-unused-vars
let brl = false;
const inBrl = () => brl;   // eslint-disable-line no-unused-vars
const fmt = { price: (v) => String(v), num: (v, d) => v.toFixed(d), _brl: (v, signed) => `${v < 0 ? '−' : signed ? '+' : ''}R$ ${Math.abs(v * 5).toFixed(2)}` };   // eslint-disable-line no-unused-vars
const chartLegendRows = eval('(' + body.replace('const chartLegendRows = ', '').trim().replace(/;$/, '') + ')');

// Caso do print: LONG e SHORT abertos em BTC; posições primeiro, depois níveis do maior preço pro menor.
const legs = [
    { symbol: 'BTCUSDT', side: 'LONG', quantity: 0.002415, avg_price: 72879.4, unrealized_pnl_usd: -10.2959, tp_price: 73608.2, next_add_price: 71786.2, level: 7 },
    { symbol: 'BTCUSDT', side: 'SHORT', quantity: 0.0007963, avg_price: 69100.4, unrealized_pnl_usd: 0.3856, tp_price: 68409.4, next_add_price: 70136.9, level: 3 },
];
const positions = [{ symbol: 'BTCUSDT', side: 'LONG', unrealized_pnl_percent: -5.85 }, { symbol: 'BTCUSDT', side: 'SHORT', unrealized_pnl_percent: 0.7 }];
const rows = chartLegendRows(legs, positions);
assert.deepStrictEqual(rows.map(r => r.text), [
    'LONG 0.002415 · −10.2959 USDT (−5.85%) @ 72879.4',
    'SHORT 0.0007963 · +0.3856 USDT (+0.70%) @ 69100.4',
    'Alvo LONG 73608.2', 'Degrau 8 LONG 71786.2', 'Degrau 4 SHORT 70136.9', 'Alvo SHORT 68409.4',
]);
assert.deepStrictEqual(rows.map(r => r.cls), ['pos', 'neg', 'pos lvl', 'warn lvl', 'warn lvl', 'pos lvl']);
// Sem P&L nem nível: só a entrada; sem pernas, legenda vazia.
assert.deepStrictEqual(chartLegendRows([{ symbol: 'X', side: 'LONG', quantity: 1, avg_price: 2 }], []), [{ cls: 'pos', text: 'LONG 1 @ 2' }]);
assert.deepStrictEqual(chartLegendRows([], []), []);
// Toggle em R$: o P&L da perna vai pra reais (o % e os preços não mudam).
brl = true;
assert.strictEqual(chartLegendRows(legs, positions)[0].text, 'LONG 0.002415 · −R$ 51.48 (−5.85%) @ 72879.4');
brl = false;
console.log('chart-legend: ok');
