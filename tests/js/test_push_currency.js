// Moeda do push: o aparelho conta ao servidor a moeda do painel dele (main.js, DOM falso): node tests/js/test_push_currency.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const cut = (a, b) => { const i = main.indexOf(a), j = main.indexOf(b, i); assert(i >= 0 && j > i, `trecho sumiu: ${a}`); return main.slice(i, j); };
const src = cut("    const CUR_KEY = ", '    const fxRate = ') + cut("    $('fx-toggle').addEventListener", '    function initChips()')
    + cut("    const pushBtn = $('push-btn')", '    // Usuários (só admin');

async function open(saved, subscribed) {
    const els = {}, calls = [], store = { 'tradingbot-currency': saved };
    const $ = (id) => els[id] = els[id] || { on: [], addEventListener(ev, fn) { this.on.push(fn); }, async click() { for (const f of this.on) await f(); } };
    const sub = { endpoint: 'https://push.example/a', toJSON: () => ({ endpoint: 'https://push.example/a', keys: {} }), unsubscribe: async () => {} };
    const reg = { pushManager: { getSubscription: async () => subscribed ? sub : null, subscribe: async () => sub } };
    new Function('$', 'localStorage', 'document', 'navigator', 'window', 'matchMedia', 'Notification', 'apiPost', `
        const state = {}, clientsRows = [], chartSync = () => {};${src}`)(
        $, { getItem: (k) => store[k] || null, setItem: (k, v) => { store[k] = v; } }, { body: { dataset: { pushKey: 'AAAA' } } },
        { userAgent: '', serviceWorker: { register: async () => reg } }, { PushManager: 1 }, () => ({}),
        { permission: 'granted', requestPermission: async () => 'granted' },
        async (url, body, method = 'POST') => { calls.push([method, body.endpoint, body.currency]); });
    const settle = () => new Promise(r => setTimeout(r, 5));
    await settle();
    return { calls, settle, $ };
}
(async () => {
    const e = 'https://push.example/a';
    // já estava em real antes desta versão: abrir o painel basta
    let p = await open('BRL', true);
    assert.deepStrictEqual(p.calls, [['PATCH', e, 'BRL']]);
    await p.$('fx-toggle').click(); await p.$('fx-toggle').click(); await p.settle();
    assert.deepStrictEqual(p.calls.slice(1).map(c => c[2]).pop(), 'BRL');
    await p.$('fx-toggle').click(); await p.settle();
    assert.deepStrictEqual(p.calls.pop(), ['PATCH', e, 'USD']);
    // sem notificação ligada não chama o servidor; ao ligar, já vai com a moeda
    p = await open('BRL', false);
    await p.$('fx-toggle').click(); await p.$('fx-toggle').click(); await p.settle();
    assert.deepStrictEqual(p.calls, []);
    await p.$('push-btn').click();
    assert.deepStrictEqual(p.calls, [['POST', e, 'BRL']]);
    console.log('ok test_push_currency');
})().catch((err) => { console.error(err); process.exit(1); });
