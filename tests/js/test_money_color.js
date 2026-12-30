// Cor dos valores com sinal (cls e clsN em main.js, sem DOM): a cor segue o valor MOSTRADO. node tests/js/test_money_color.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = main.match(/ {4}const sgn = [\s\S]+?(?=\n {4}\/\/ avatar redondo)/)[0];   // sgn, fmt e as cores, de verdade
const load = (currency, rate) => new Function('localStorage', 'window', 'state', 'isNum', `${src}
    return { fmt, cls, clsN: (v) => clsN(v), costCell: (v) => costCell(v) };`)(
    { getItem: () => currency }, {}, { fx: { usd_brl: rate } }, (v) => v !== null && v !== undefined && !isNaN(v));
const text = (m, v) => m.fmt.money(v, { signed: true }).replace(/\s/g, ' ');

// R$: −US$ 0,003 aparece como −R$ 0,02, então é vermelho (e o ganho, verde); o que vira R$ 0,00 não tem sinal nem cor
const brl = load('BRL', 5.5);
assert.deepStrictEqual([-0.003, 0.003, -0.0005, 0].map(v => [text(brl, v), brl.cls(v)]), [['−R$ 0,02', 'neg'], ['+R$ 0,02', 'pos'], ['R$ 0,00', ''], ['R$ 0,00', '']]);
// US$: o mesmo valor aparece como $0,00, sem cor; sem cotação o painel fica em US$ e a cor acompanha
for (const m of [load('USD', 5.5), load('BRL', null)]) assert.deepStrictEqual([-0.003, -0.02].map(v => [text(m, v), m.cls(v)]), [['$0,00', ''], ['−$0,02', 'neg']]);
// percentual e R não passam pela cotação
assert.deepStrictEqual([-0.003, -0.02, 0.02].map(brl.clsN), ['', 'neg', 'pos']);
// taxa e financiamento nas tabelas: vermelho quando negativo, cinza só no zero
assert.deepStrictEqual([-0.003, 0.2, 0].map(v => brl.costCell(v).match(/class="([^"]*)"/)[1]), ['r neg', 'r pos', 'r dim']);
console.log('ok test_money_color');
