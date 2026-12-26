// Aviso fixo de créditos baixos (≤ US$ 2): node tests/js/test_credit_notice.js
// Extrai creditNote e renderCreditNotice do main.js e avalia com um DOM mínimo.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const js = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = js.match(/ {4}function creditNote\(c, observer\) \{[\s\S]*?\n {4}\}\n/)[0] + js.match(/ {4}function renderCreditNotice\(c\) \{[\s\S]*?\n {4}\}\n/)[0];
const els = { 'credit-banner': {}, 'credit-banner-t': { textContent: '' }, 'credit-banner-buy': {} };
const fmt = { money: (v) => (v < 0 ? '−$' : '$') + Math.abs(v).toFixed(2).replace('.', ',') };
const run = (c, observer = false) => {
    new Function('$', 'fmt', 'observer', 'pixNote', `${src}return renderCreditNotice;`)((id) => els[id], fmt, observer, (x) => x.pix || null)(c);
    return { hidden: els['credit-banner'].hidden, cls: els['credit-banner'].className, text: els['credit-banner-t'].textContent, buy: !els['credit-banner-buy'].hidden };
};

// sem aviso: saldo alto / conta isenta (notice null), saldo desconhecido (null) e conta sem o campo
for (const c of [{ balance: 2.01, notice: null }, null, undefined, { balance: 0 }]) assert.strictEqual(run(c).hidden, true);

const low = { hidden: false, cls: 'banner credit-banner', text: 'Seus créditos estão acabando: restam $2,00. Sem créditos, o robô para de abrir novas operações.', buy: true };
assert.deepStrictEqual(run({ balance: 2, notice: 'low' }), low);
assert.deepStrictEqual(run({ balance: 2, notice: 'low', pix: { k: 'wait' } }), { ...low, buy: false });   // PIX em andamento: não convida a pagar de novo
assert.deepStrictEqual(run({ balance: 0, notice: 'blocked' }), { hidden: false, cls: 'banner credit-banner bad', buy: true,
    text: 'Seus créditos acabaram (saldo: $0,00). O robô parou de abrir novas operações. As que já estão abertas continuam até fechar.' });
assert.match(run({ balance: -0.5, notice: 'empty' }).text, /saldo: −\$0,50\)\. O robô ainda abre novas operações/);

// conta nova, que nunca teve crédito: nada acabou nem parou, e o tom não é de erro; quem já teve crédito segue no aviso de esgotado
assert.deepStrictEqual(run({ balance: 0, notice: 'blocked', last_topup_usd: null }), { hidden: false, cls: 'banner credit-banner', buy: true, text: 'Você ainda não tem créditos. Sem eles, o robô não abre operações.' });
assert.match(run({ balance: 0, notice: 'blocked', last_topup_usd: null }, true).text, /^Esta conta ainda não tem créditos\./);
assert.match(run({ balance: 0, notice: 'blocked', last_topup_usd: 18 }).text, /^Seus créditos acabaram/);

// admin observando: vê o estado, sem botão e sem "seus"
const obs = run({ balance: 1.5, notice: 'low' }, true);
assert.strictEqual(obs.buy, false); assert.match(obs.text, /^Os créditos desta conta estão acabando: restam \$1,50\./);

// recarga caiu: some
assert.strictEqual(run({ balance: 12, notice: null }).hidden, true);
console.log('ok test_credit_notice');
