// Valor redondo do Controle rápido (money0 em main.js, sem DOM): node tests/js/test_money0.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = main.match(/const money0 = [^\n]+;\n/)[0];
let rate = null, brl = false;
const fmt = {   // cur/curSym como no main.js: converte só com o toggle em R$ e cotação disponível
    cur(v) { return brl && rate !== null ? v * rate : v; },
    curSym() { return brl && rate !== null ? 'R$' : 'US$'; },
    num(v, d) { return Number(v).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d }); },
};
const { money0 } = new Function('fmt', `${src}return { money0 };`)(fmt);

assert.strictEqual(money0(24), '$24');
assert.strictEqual(money0(1440), '$1.440');
brl = true; rate = 5.4;
assert.strictEqual(money0(24), 'R$ 130');
assert.strictEqual(money0(1440), 'R$ 7.776');
rate = null;   // R$ sem cotação: fica em US$
assert.strictEqual(money0(24), '$24');
console.log('ok test_money0');
