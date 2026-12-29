// Drenar / Manter / Cancelar troca pedem confirmação no modal do painel (drainAsk e onDrain em main.js, sem DOM): node tests/js/test_exit_confirm.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = main.match(/ {4}function drainAsk\([\s\S]+?\n {4}\}\n/)[0] + main.match(/ {4}const onDrain = async [\s\S]+?\n {4}};\n/)[0];
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`), coinBase = (s) => s.replace('USDT', '');
const swapOf = (m, sym) => (m.swaps || []).find(x => x.from === sym);
function boot(m, answer) {
    const log = { asked: [], posts: [], refresh: 0 };
    const formModal = async (o) => { log.asked.push(o); return answer === 'ok' ? o.onSubmit({}) : null; };
    const apiPost = async (url, body) => { log.posts.push([url, body]); return { ok: true }; };
    const f = new Function('esc', 'coinBase', 'swapOf', 'mgOf', 'state', 'formModal', 'apiPost', 'reqRefresh', src + 'return { drainAsk, onDrain };')(esc, coinBase, swapOf, () => m, {}, formModal, apiPost, () => { log.refresh++; });
    return { ...f, log };
}
const click = (sym, on) => ({ target: { closest: () => ({ dataset: { drain: sym, on: on ? '1' : '0' } }) } });

(async () => {
    const open = { pairs: { ADAUSDT: {} }, swaps: [] }, swapping = { pairs: { ADAUSDT: {} }, swaps: [{ from: 'ADAUSDT', to: 'ETHUSDT' }] }, closed = { pairs: {}, swaps: swapping.swaps };
    const { drainAsk } = boot(open);
    // Drenar: agora / quando fechar / depois; diz o risco, aponta o Trocar e a ordem certa do bloqueio
    const d = drainAsk(open, 'ADAUSDT', true), text = d.body.replace(/<[^>]+>/g, ' ');
    assert.deepStrictEqual([d.title, d.submit, d.cancel], ['Drenar ADA?', 'Drenar ADA', undefined]);
    assert.deepStrictEqual([...d.body.matchAll(/<li><b>([^<]+)<\/b>/g)].map(x => x[1]), ['Agora', 'Quando fechar', 'Depois']);
    assert.ok(/não fecha na hora/.test(text) && /ainda pode dar prejuízo/.test(text) && /use Trocar/.test(text) && /bloqueie na página Moedas, só depois que ela fechar/.test(text));
    assert.strictEqual(drainAsk({ pairs: { ADAUSDT: {} } }, 'ADAUSDT', false).title, 'Manter ADA?', 'state sem swaps (worker antigo)');
    // Cancelar a troca: o botão de sair não pode se chamar "Cancelar" também
    const c = drainAsk(swapping, 'ADAUSDT', false), k = drainAsk(closed, 'ADAUSDT', false);
    assert.deepStrictEqual([c.title, c.submit, c.cancel], ['Cancelar a troca por ETH?', 'Cancelar troca', 'Voltar']);
    assert.ok(/volta a operar normalmente/.test(c.hint) && /já fechou/.test(k.hint) && /pelo ranking/.test(k.hint) && !/volta a operar/.test(k.hint));
    assert.ok(!drainAsk(open, '<b>USDT', true).body.includes('<b>&') && !drainAsk(open, '<i>USDT', true).body.includes('<i>') && !drainAsk(open, '<i>USDT', false).hint.includes('<i>'), 'nome escapado');
    // só envia depois de confirmar
    let t = boot(open, 'no'); await t.onDrain(click('ADAUSDT', true)); assert.deepStrictEqual([t.log.asked.length, t.log.posts, t.log.refresh], [1, [], 0]);
    t = boot(open, 'ok'); await t.onDrain(click('ADAUSDT', true)); assert.deepStrictEqual([t.log.posts, t.log.refresh], [[['/api/control/drain', { symbol: 'ADAUSDT', on: true }]], 1]);
    t = boot(swapping, 'ok'); await t.onDrain(click('ADAUSDT', false)); assert.deepStrictEqual(t.log.posts, [['/api/control/drain', { symbol: 'ADAUSDT', on: false }]]);
    t = boot(open, 'ok'); await t.onDrain({ target: { closest: () => null } }); assert.strictEqual(t.log.asked.length, 0);
    console.log('ok test_exit_confirm');
})().catch((e) => { console.error(e); process.exit(1); });
