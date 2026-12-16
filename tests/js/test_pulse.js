// Célula do Pulso (pulseNum em main.js, sem DOM): node tests/js/test_pulse.js
// Extrai sgn e pulseNum do main.js e avalia com a moeda/cotação controladas pelo teste.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['sgn', 'pulseNum'].map(n => main.match(new RegExp(`const ${n} = [^\\n]+;[^\\n]*\\n`))[0]).join('');
let rate = null;
const fmt = {   // cur como no main.js: converte só com o toggle em R$ e cotação disponível
    brl: false,
    cur(v) { return this.brl && rate !== null ? v * rate : v; },
    num(v, d) { return Number(v).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d }); },
};
const { pulseNum } = new Function('fmt', `${src}return { pulseNum };`)(fmt);

// US$: valor como está, sinal explícito, sem símbolo
assert.strictEqual(pulseNum(0.76), '+0,76');
assert.strictEqual(pulseNum(-13.29), '−13,29');
assert.strictEqual(pulseNum(0.004), '0,00');
// R$ a 5,77: converte antes de arredondar e de decidir o sinal
fmt.brl = true; rate = 5.77;
assert.strictEqual(pulseNum(0.76), '+4,39');
assert.strictEqual(pulseNum(-43.7), '−252,15');
assert.strictEqual(pulseNum(0.001), '+0,01');   // 0,001 US$ some em US$, mas vale 0,006 R$
// R$ sem cotação: fica em US$
rate = null;
assert.strictEqual(pulseNum(2.16), '+2,16');
console.log('ok test_pulse');
