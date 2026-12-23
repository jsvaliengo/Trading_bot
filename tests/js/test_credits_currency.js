// Créditos na moeda principal (main.js, DOM falso): node tests/js/test_credits_currency.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const cut = (a, b) => { const i = main.indexOf(a), j = main.indexOf(b, i); assert(i >= 0 && j > i, `trecho sumiu: ${a}`); return main.slice(i, j); };
const src = cut('    const sgn = ', '        // _tz: instante') + '};\n'          // moeda + fmt
    + cut('    function renderCredits(c)', '    // Card "Créditos" na linha de KPIs')               // chip do topo
    + cut('    function renderActivity()', '    // Atividade de trading')                                // Atividade recente
    + cut('    function histOnFx()', '    async function fetchHistory()')
    + cut("    $('fx-toggle').addEventListener", '    function initChips()')
    + cut("    const creditsTable = $('credits-table');", '    if (creditsTable) {');                // página + extrato

const els = {}, on = {}, body = { innerHTML: '' };
const $ = (id) => els[id] = els[id] || { style: {}, textContent: '', innerHTML: '', hidden: false, checked: false, querySelector: () => body, addEventListener: (ev, fn) => { on[id + ':' + ev] = fn; } };
const data = {
    updated_at: 'agora', totals: { balance: 31.64, consumed_today: 1, consumed_7d: 7, consumed_30d: 10, topups_30d: 20, warn: 0, bad: 0, exhausted: 0 },
    accounts: [[2, 9.5], [3, 100], [4, 20]].map(([id, balance]) => ({
        id, label: 'Conta ' + id, owner: 'x', active: true, credit_pct: 20, level: 'ok', balance, last_topup: { amount: 50, ts: '' },
        consumed_today: 0.5, consumed_7d: 2, consumed_30d: 3, rounds_30d: 4, avg_cycle_cost: 0.0528, cycles_left: 9, days_left: 3, pending_charges: [{ amount_brl: 80 }] })),
};
const ledger = { balance: 9.5, ledger: [{ kind: 'topup', amount: 10, amount_brl: 56.2, rate: 5.62, ts: '', ref: 'pix', note: 'PIX R$ 56.20' }, { kind: 'consume', amount: 0.5, ts: '', ref: '1@x' }] };
const state = { fx: null, live: { credits: { balance: 16.09, credit_pct: 20, pending_charges: [{ amount_brl: 80, ts: '2026-12-23T10:00:00Z' }],
    ledger: [{ kind: 'consume', amount: 0.3, ts: '2026-12-23T11:00:00Z', ref: '1@x' }, { kind: 'consume', amount: 0.02, ts: '2026-12-23T11:30:00Z', ref: 'ia:1:1' }] } }, hist: {} };
const modals = [], store = {}, noop = () => {};
const api = new Function('$', '$$', 'state', 'localStorage', 'fetch', 'formModal', 'noop', `
    const isNum = (v) => v !== null && v !== undefined && !isNaN(v), esc = String, observer = false, pixNote = () => null, fmtBrl = (v) => 'PIX' + v;
    const renderLive = noop, renderHistory = () => renderActivity(), clientsRows = [], cls = () => '', coinBase = (x) => x,
        ov = { trades: [{ exit_time: '2026-12-23T12:00:00Z', symbol: 'HYPE', side: 'LONG', pnl_net: 0.1 }] }, chartSync = noop, renderCreditsTile = noop, renderPixPending = noop;
    ${src}
    fmt.ago = String; fmt.time = fmt.date = fmt.dateTime = (v) => v || '—';
    return { loadCredits, creditsLedger, renderCredits, histOnFx };`)(
    $, () => [], state, { getItem: (k) => store[k] || null, setItem: (k, v) => { store[k] = v; } },
    async (u) => ({ ok: true, json: async () => (u === '/api/admin/credits' ? data : ledger) }), (o) => modals.push(o), noop);

const flat = (s) => s.replace(/\u00a0/g, ' ');
const page = () => flat($('credits-totals').innerHTML + body.innerHTML);
const order = () => [...body.innerHTML.matchAll(/data-id="(\d)"/g)].map(m => m[1]).join('');
const dollars = (s) => /(^|[^R])\$/.test(s);
(async () => {
    store['tradingbot-currency'] = 'USD';
    await api.loadCredits();
    assert(!/indispon/.test($('credits-error').textContent), $('credits-error').textContent);
    for (const t of ['$31,64', '$20,00', '$9,50', '$50,00', '$0,50', '0,0528']) assert(page().includes(t), t);
    assert(!page().includes('R$') && order() === '243');

    on['fx-toggle:click']();   // R$ sem cotação: continua em US$, sem NaN nem R$ 0,00
    assert(page().includes('$31,64') && !/NaN|R\$/.test(page()));

    state.fx = { usd_brl: 5 }; api.histOnFx();   // a cotação chega com a página já aberta
    for (const t of ['R$ 158,20', 'R$ 100,00', 'R$ 47,50', 'R$ 250,00', 'R$ 2,50', 'R$ 0,2640', 'PIX80']) assert(page().includes(t), t);
    assert(!dollars(page()), 'sobrou dólar na página');
    const act = () => flat($('act-list').innerHTML);   // operação, cobrança da rodada, cobrança da IA e PIX (R$ real)
    assert(act().includes('+R$ 0,50') && act().includes('−R$ 1,50') && act().includes('−R$ 0,10') && act().includes('PIX80') && !dollars(act()), 'Atividade recente');
    assert.strictEqual(order(), '243', 'ordem por saldo é numérica');
    assert(/pela cotação de agora \(5,00\)/.test($('credits-at').textContent));

    api.renderCredits(state.live.credits);
    assert.strictEqual(flat($('credits-tag').textContent), 'créditos R$ 80,45 (≈ $16,09) · 20%');
    await api.creditsLedger(2, 'Conta 2');
    const m = flat(modals[0].hint + modals[0].body);
    assert(m.includes('R$ 47,50') && m.includes('+R$ 50,00') && m.includes('−R$ 2,50') && m.includes('PIX R$ 56.20') && !dollars(m));

    on['fx-toggle:click']();   // botão com a página aberta: tudo volta para US$ na hora
    assert(page().includes('$31,64') && !page().includes('R$'));
    assert.strictEqual($('credits-tag').textContent, 'créditos $16,09 · 20%');
    assert(act().includes('+$0,10') && act().includes('−$0,30') && act().includes('−$0,02') && !act().includes('R$'));
    console.log('ok test_credits_currency');
})().catch(e => { console.error(e); process.exit(1); });
