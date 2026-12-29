// Lista do Trocar (onSwap em main.js, sem DOM; a mesma no computador e no celular): node tests/js/test_swap_picker.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = main.match(/ {4}const onSwap = async [\s\S]+?\n {4}};\n/)[0];
const esc = (v) => String(v), coinBase = (s) => s.replace('USDT', ''), swapOf = (m, sym) => (m.swaps || []).find(x => x.from === sym);
const COINS = ['ADA', 'BNB', 'ETH', 'LTC', 'TRX'];
async function offered(m, sym) {
    let list = null, cur = null;
    const coinPicker = (coins, type, sel) => { list = coins.map(c => c.coin); cur = [...sel]; return ''; };
    const fetch = async () => ({ json: async () => ({ ok: true, coins: COINS.map((coin, i) => ({ coin, rank: i + 1 })) }) });
    const f = new Function('esc', 'coinBase', 'swapOf', 'mgOf', 'state', 'accountId', 'document', 'fetch', 'coinPicker', 'formModal', 'apiPost', 'reqRefresh', src + 'return onSwap;')(
        esc, coinBase, swapOf, () => m, {}, () => 1, {}, fetch, coinPicker, async () => null, async () => ({}), () => {});
    await f({ target: { closest: () => ({ dataset: { swap: sym } }) } });
    return [list, cur];
}

(async () => {
    const pairs = (...s) => Object.fromEntries(s.map(x => [x + 'USDT', {}])), sw = (from, to) => ({ from: from + 'USDT', to: to + 'USDT' });
    assert.deepStrictEqual(await offered({ pairs: pairs('ADA', 'TRX') }, 'ADAUSDT'), [['BNB', 'ETH', 'LTC'], []], 'state sem swaps (worker antigo)');
    // ADA já fechou e espera ETH: nenhuma das duas aparece para TRX
    const waiting = { pairs: pairs('TRX'), swaps: [sw('ADA', 'ETH')] };
    assert.deepStrictEqual(await offered(waiting, 'TRXUSDT'), [['BNB', 'LTC'], []]);
    assert.deepStrictEqual(await offered(waiting, 'ADAUSDT'), [['BNB', 'ETH', 'LTC'], ['ETH']], 'Mudar: o destino atual vem marcado');
    // ETH na vaga, ainda sem ordem: dá para voltar para ADA
    assert.deepStrictEqual(await offered({ pairs: pairs('ETH', 'TRX'), swaps: [sw('ADA', 'ETH')] }, 'ETHUSDT'), [['ADA', 'BNB', 'LTC'], []]);
    console.log('ok test_swap_picker');
})().catch((e) => { console.error(e); process.exit(1); });
