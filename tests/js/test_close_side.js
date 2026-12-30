// Fechar uma perna no hedge só trava o botão daquele lado, e ele volta na 1ª leitura feita depois do fechamento
// (closeCell, onClose e a limpeza do renderLive em main.js, sem DOM): node tests/js/test_close_side.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = main.match(/ {4}const legKey = .+\n/)[0] + main.match(/ {4}const closing = new [\s\S]+? {4}const onClose = async [\s\S]+?\n {4}};\n/)[0]
    + `const read = (l) => { const pos = l.positions; ${main.match(/ {8}for \(const .+ of closing\).+\n/)[0]} };`;
// celular: morph (mobile.js) redesenha a folha sem recriar os nós
const morph = eval(`(${fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/mobile.js'), 'utf8').match(/ {4}(function morph\([\s\S]+?\n {4}\})\n/)[1]})`);
const T = (s) => new Date(Date.UTC(2026, 11, 30, 12, 0, s)).toISOString();

function boot() {
    const log = { posts: [], fails: [], refresh: 0 };
    // cada POST fica pendente até o teste responder
    const apiPost = (url, body) => new Promise((ok, fail) => log.posts.push({ url, body, ok: (s, note = '') => ok({ ok: true, server_time: T(s), note }), fail: () => fail(new Error('recusada')) }));
    const f = new Function('accountHasBot', 'esc', 'fmt', 'askCode', 'apiPost', 'failModal', 'reqRefresh', src + 'return { closeCell, onClose, read };')(
        () => true, String, { money: String }, async () => '', apiPost, (t) => log.fails.push(t), () => { log.refresh++; });
    const p = (side, symbol = 'BNBUSDT') => ({ symbol, side, unrealized_pnl_usd: 1 });
    const has = (side, symbol) => { const h = f.closeCell(p(side, symbol)); assert.ok(/data-close="ask"/.test(h) !== /fechando…/.test(h)); return /data-close="ask"/.test(h); };
    const confirm = async (side, symbol = 'BNBUSDT') => {
        const cell = { dataset: { symbol, side, pnl: '1' }, innerHTML: '' };
        const done = f.onClose({ target: { closest: () => ({ dataset: { close: 'yes' }, closest: () => cell }) } });
        await new Promise(setImmediate);
        return { post: log.posts[log.posts.length - 1], done, cell };
    };
    return { closeCell: f.closeCell, log, p, has, confirm, read: (s, ...positions) => f.read({ server_time: T(s), positions }) };
}

const cases = {
    async 'posição sem confirmação da corretora leva o aviso ao lado do Fechar'() {
        const { closeCell, p } = boot();
        assert.ok(/sem confirmação da corretora/.test(closeCell({ ...p('LONG'), unconfirmed: true })));
        assert.ok(!/sem confirmação/.test(closeCell(p('LONG'))));
    },
    async 'fechar LONG mantém o Fechar do SHORT'() {
        const { p, has, confirm, read, log } = boot();
        const c = await confirm('LONG');
        assert.deepStrictEqual(c.post.body, { confirm: 'BNBUSDT', side: 'LONG' });
        assert.deepStrictEqual([has('LONG'), has('SHORT')], [false, true]);
        c.post.ok(10); await c.done; assert.strictEqual(log.refresh, 1);
        read(11, p('SHORT')); assert.strictEqual(has('SHORT'), true);
    },
    async 'aviso da rota aparece e a perna segue fechando'() {
        const { has, confirm, log } = boot();
        const c = await confirm('LONG');
        c.post.ok(10, 'pode restar uma parte'); await c.done;
        assert.deepStrictEqual([log.fails, has('LONG'), log.refresh], [['BNBUSDT: ordem de fechamento enviada'], false, 1]);
    },
    async 'os dois lados ao mesmo tempo: cada um solta na sua vez'() {
        const { p, has, confirm, read } = boot();
        const l = await confirm('LONG'), s = await confirm('SHORT');
        assert.deepStrictEqual([has('LONG'), has('SHORT')], [false, false]);
        l.post.ok(10); await l.done;
        read(11, p('LONG'), p('SHORT')); assert.deepStrictEqual([has('LONG'), has('SHORT')], [true, false]);
        s.post.ok(12); await s.done;
        read(13, p('LONG'), p('SHORT')); assert.deepStrictEqual([has('LONG'), has('SHORT')], [true, true]);
    },
    async 'mesmo lado reaberto logo em seguida volta a ter botão, sem Fechar sobre dado velho'() {
        const { p, has, confirm, read } = boot();
        const c = await confirm('LONG');
        read(9, p('LONG'), p('SHORT')); assert.strictEqual(has('LONG'), false, 'ainda sem resposta da rota');
        c.post.ok(10); await c.done;
        read(9, p('LONG'), p('SHORT')); assert.strictEqual(has('LONG'), false, 'leitura começada antes de fechar, chegou depois');
        read(11, p('LONG'), p('SHORT')); assert.strictEqual(has('LONG'), true, 'leitura nova: é outra posição');
    },
    async 'erro na rota devolve o botão só naquele lado'() {
        const { has, confirm, log } = boot();
        const l = await confirm('LONG'), s = await confirm('SHORT');
        l.post.fail(); await l.done;
        assert.deepStrictEqual([has('LONG'), has('SHORT'), log.fails.length, log.refresh], [true, false, 1, 0]);
        assert.ok(/data-close="ask"/.test(l.cell.innerHTML) && /fechando…/.test(s.cell.innerHTML));
    },
    async 'posição única: trava até sumir e a reentrada tem botão; outra moeda não é afetada'() {
        const { p, has, confirm, read } = boot();
        const c = await confirm('LONG');
        read(5, p('LONG'), p('LONG', 'ADAUSDT')); assert.deepStrictEqual([has('LONG'), has('LONG', 'ADAUSDT')], [false, true]);
        c.post.ok(10); await c.done; assert.strictEqual(has('LONG'), false);
        read(11, p('LONG', 'ADAUSDT')); read(20, p('LONG')); assert.strictEqual(has('LONG'), true);
    },
    async 'celular: o poll troca "fechando…" pelo botão, mas não desfaz a confirmação aberta nem recria o que já está certo'() {
        const cell = (side, ...buttons) => ({ nodeType: 1, nodeName: 'SPAN', classList: { contains: (c) => c === 'pr-close' }, dataset: { symbol: 'BNBUSDT', side, pnl: buttons.join() },
            querySelector: () => buttons[0] || null, replaceWith(n) { this.by = n; } });
        const swaps = (a, b) => { morph(a, b); return a.by === b; };
        assert.strictEqual(swaps(cell('LONG'), cell('LONG', 'ask')), true, 'fechando… → Fechar');
        assert.strictEqual(swaps(cell('LONG', 'yes', 'no'), cell('LONG', 'ask')), false, 'confirmação aberta fica');
        assert.strictEqual(swaps(cell('LONG'), cell('LONG')), false);
        assert.strictEqual(swaps(cell('LONG'), cell('SHORT', 'ask')), true, 'mudou de lado na folha');
    },
};
(async () => {
    let bad = 0;
    for (const [name, run] of Object.entries(cases)) await run().catch((e) => { bad++; console.error(`FALHOU ${name}: ${e.message}`); });
    if (bad) process.exit(1);
    console.log('ok test_close_side');
})();
