// Filtros do "Desempenho da carteira" (rangeIdle em main.js, sem DOM): node tests/js/test_equity_range.js
// Filtro que cobre o histórico inteiro desenharia a mesma curva do "Tudo" e fica desligado.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['RANGE_MS', 'rangeIdle'].map(n => main.match(new RegExp(`const ${n} = [^\\n]+;[^\\n]*\\n`))[0]).join('');
const { rangeIdle } = new Function(`${src}return { rangeIdle };`)();
const H = 36e5;

// conta nova, 13 h de histórico: todos os filtros desligados, menos o "Tudo"
for (const r of ['24h', '7d', '30d', '90d', '365d']) assert.strictEqual(rangeIdle(r, 13 * H), true, r);
assert.strictEqual(rangeIdle('all', 13 * H), false);
// 10 dias: 1D e 7D recortam a curva; 1M em diante seria igual ao "Tudo"
assert.strictEqual(rangeIdle('24h', 240 * H), false);
assert.strictEqual(rangeIdle('7d', 240 * H), false);
assert.strictEqual(rangeIdle('30d', 240 * H), true);
// 200 dias: só o 1A cobre tudo
assert.strictEqual(rangeIdle('90d', 200 * 24 * H), false);
assert.strictEqual(rangeIdle('365d', 200 * 24 * H), true);
// sem histórico: nada a recortar
assert.strictEqual(rangeIdle('24h', 0), true);
console.log('ok test_equity_range');
