// Valor digitado no lançamento de créditos (moneyIn e creditsTopup em main.js): node tests/js/test_money_in.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const parser = (main.match(/    const moneyIn = [\s\S]*?\n    };\n/) || [''])[0];
const topup = main.match(/    async function creditsTopup[\s\S]*?\n    }\n/)[0];
let modal = null, posted = null;
const el = () => ({ addEventListener() {}, closest: () => ({}), value: '' });
const run = new Function('fetch', 'formModal', 'apiPost', '$', `
    const isNum = (v) => v !== null && v !== undefined && !isNaN(v), esc = String, fxRate = () => null, fmtBrl = String;
    const fmt = { money: String, moneyAlt: () => '', _usd: String, num: String };
    ${parser}${topup} return creditsTopup;`)(
    async () => ({ json: async () => ({ balance: 1, rate_brl: 5, ledger: [] }) }), (o) => { modal = o; return new Promise(() => {}); }, (u, b) => { posted = b; }, el);

(async () => {
    run(2, 'Conta 2', '20'); await new Promise(r => setTimeout(r));
    const send = (amount, amount_brl) => { posted = null; modal.onSubmit({ amount, amount_brl, credit_pct: '20', note: '' }); return posted; };
    for (const [txt, v] of [['1,5', 1.5], ['1.5', 1.5], ['10', 10], ['0', 0], ['', 0], [' 1234,56 ', 1234.56], ['0,125', 0.125], ['0.0528', 0.0528]]) {
        assert.strictEqual(send(txt, '').amount, v, `USDT "${txt}"`);
        assert.strictEqual(send('0', txt).amount_brl, v, `R$ "${txt}"`);
    }
    for (const txt of ['1.234,56', '1,234.56', '1.234', '1,234', '1.234.567', 'abc', '-5', '1e3', '5,', 'R$ 5']) {
        assert.throws(() => send(txt, ''), /Valor inválido/, `USDT "${txt}"`);
        assert.throws(() => send('0', txt), /Valor inválido/, `R$ "${txt}"`);
        assert.strictEqual(posted, null);
    }
    assert.strictEqual(send('2,5', undefined).amount, 2.5);   // sem cotação: campo em R$ desabilitado não vem no form
    console.log('ok test_money_in');
})().catch(e => { console.error(e); process.exit(1); });
