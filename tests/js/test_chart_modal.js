// Modal do gráfico 1m (#chart-modal): o X fecha a janela inteira, não só esvazia o gráfico. node tests/js/test_chart_modal.js
// Roda o openChart/closeChart e os ouvintes de verdade do main.js com um DOM falso: o clique entrega o evento como argumento,
// e o closeChart antigo o lia como `keepOpen` (o gráfico sumia e o modal ficava aberto, vazio). O voltar do celular
// (mobile-flow.js) fecha a janela clicando no mesmo X.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
// do dropChart aos ouvintes do modal (X, fundo, Esc), como estão no main.js
const from = main.indexOf('    function dropChart('), to = main.indexOf('    async function postControl(');
assert.ok(from > 0 && to > from, 'trecho do modal do gráfico não encontrado no main.js');
const src = main.slice(from, to);
assert.ok(src.includes('function openChart(') && src.includes('function closeChart(') && src.includes("$('chart-close').addEventListener"));

function page() {
    const on = {}, el = (id) => ({ id, hidden: id === 'chart-modal', textContent: '', focused: 0, focus() { this.focused++; },
        addEventListener(type, f) { (on[id + ':' + type] = on[id + ':' + type] || []).push(f); },
        click() { (on[id + ':click'] || []).forEach(f => f({ type: 'click', target: this })); } });
    const els = { 'chart-modal': el('chart-modal'), 'chart-close': el('chart-close'), 'chart-box': el('chart-box'), 'chart-title': el('chart-title') };
    const doc = { activeElement: el('leg-btn'), addEventListener: (type, f) => { (on['doc:' + type] = on['doc:' + type] || []).push(f); } };
    const timers = new Set(), removed = [];
    const env = {
        $: (id) => els[id] || assert.fail(`#${id} não existe`), chart: els['chart-modal'], document: doc, lastFocus: null,
        window: { LightweightCharts: {} }, buildChart: () => ({ api: { remove() { removed.push(1); } } }), chartLoad() {},
        setInterval: () => { const t = {}; timers.add(t); return t; }, clearInterval: (t) => timers.delete(t),
    };
    const api = new Function(...Object.keys(env), `let cg = null; ${src} return { openChart, closeChart, cg: () => cg };`)(...Object.values(env));
    return { els, doc, on, timers, removed, api, key: (key) => (on['doc:keydown'] || []).forEach(f => f({ key })) };
}

// X: fecha o modal, para o timer das velas e devolve o foco para quem abriu
let p = page();
p.api.openChart('ADAUSDT');
assert.strictEqual(p.els['chart-modal'].hidden, false); assert.strictEqual(p.els['chart-title'].textContent, 'ADAUSDT'); assert.strictEqual(p.timers.size, 1);
p.els['chart-close'].click();
assert.strictEqual(p.els['chart-modal'].hidden, true, 'o X fecha o modal');
assert.strictEqual(p.api.cg(), null); assert.strictEqual(p.timers.size, 0); assert.strictEqual(p.removed.length, 1);
assert.strictEqual(p.doc.activeElement.focused, 1);

// clique no fundo e Esc também fecham
p = page(); p.api.openChart('BTCUSDT');
(p.on['chart-modal:click'] || []).forEach(f => f({ target: p.els['chart-modal'] }));
assert.strictEqual(p.els['chart-modal'].hidden, true, 'clique no fundo fecha');
p = page(); p.api.openChart('BTCUSDT');
(p.on['chart-modal:click'] || []).forEach(f => f({ target: p.els['chart-box'] }));
assert.strictEqual(p.els['chart-modal'].hidden, false, 'clique dentro do gráfico não fecha');
p.key('Escape');
assert.strictEqual(p.els['chart-modal'].hidden, true, 'Esc fecha');

// trocar de par com o modal aberto: o gráfico anterior sai (sem timer sobrando) e o modal segue aberto
p = page(); p.api.openChart('ADAUSDT'); p.api.openChart('SOLUSDT');
assert.strictEqual(p.els['chart-modal'].hidden, false); assert.strictEqual(p.els['chart-title'].textContent, 'SOLUSDT');
assert.strictEqual(p.timers.size, 1); assert.strictEqual(p.removed.length, 1);
p.els['chart-close'].click();
assert.strictEqual(p.els['chart-modal'].hidden, true); assert.strictEqual(p.timers.size, 0);

// o voltar do celular fecha a janela de cima clicando no botão dela: o X do gráfico precisa estar nessa lista
const flow = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/mobile-flow.js'), 'utf8');
assert.ok(flow.includes("['chart-modal', 'chart-close']"));

console.log('ok');
