// Assistente no celular (assistant.js de verdade, DOM mínimo): node tests/js/test_assistant_mobile.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const web = path.join(__dirname, '../../trading_bot/web/static/');
const js = fs.readFileSync(web + 'js/assistant.js', 'utf8'), css = fs.readFileSync(web + 'css/mobile-app.css', 'utf8');

function boot(app) {
    const ids = {}, state = { focus: null, y: 120 };
    const el = (id) => { const on = {}, cls = new Set(); return { id, dataset: {}, style: {}, hidden: false, scrollHeight: 0, value: '',
        classList: { contains: (c) => cls.has(c), toggle: (c, v) => { if (v) cls.add(c); else cls.delete(c); }, add: (c) => cls.add(c) },
        addEventListener: (t, f) => { on[t] = f; }, fire: (t) => on[t]({ preventDefault() {}, target: { closest: () => null } }),
        focus() { state.focus = this.id; }, setAttribute() {}, append() {}, appendChild: (c) => c, remove() {}, querySelector: () => el('x'), querySelectorAll: () => [] }; };
    const get = (id) => ids[id] || (ids[id] = el(id)), shell = el('shell'), vv = Object.assign(el('vv'), { height: 956, offsetTop: 0, scale: 1 });
    get('assistant').hidden = true;
    const document = { getElementById: (id) => ['report-card', 'report-regen', 'acct-sel'].includes(id) ? null : get(id), createElement: el, addEventListener() {},
        body: { dataset: { hasBot: '0' } }, documentElement: { dataset: app ? { app: '' } : {}, clientHeight: 956 },
        querySelector: (q) => q === '.shell' ? shell : get('linha-do-menu') };
    const window = { visualViewport: vv, get scrollY() { return state.y; }, scrollTo: (x, y) => { state.y = y; }, renderAssistantMarkdown: () => el('md') };
    vm.runInNewContext(js, { document, window, sessionStorage: { getItem: () => null, removeItem() {} }, console });
    return { get, state, shell, vv, panel: get('assistant'), keyboard: (o) => { Object.assign(vv, o); vv.fire('resize'); } };
}

// celular: abrir não puxa o teclado, a página de trás trava, e fechar devolve a rolagem e o foco
let t = boot(true);
t.get('assistant-btn').fire('click');
assert.deepStrictEqual([t.panel.hidden, t.shell.inert, t.state.focus], [false, true, 'assistant']);
// teclado aberto: o painel ocupa só a parte visível; pinça da pessoa não mexe nele; fechado volta ao CSS
t.keyboard({ height: 566, offsetTop: 80 });
assert.strictEqual(t.panel.style.cssText, 'top:80px;bottom:auto;height:566px'); assert.ok(t.panel.classList.contains('kb'));
t.keyboard({ height: 283, offsetTop: 200, scale: 2 });
assert.strictEqual(t.panel.style.cssText, 'top:80px;bottom:auto;height:566px');
t.keyboard({ height: 956, offsetTop: 0, scale: 1 });
assert.strictEqual(t.panel.style.cssText, ''); assert.ok(!t.panel.classList.contains('kb'));
t.state.y = 400;   // o iOS rola a página ao focar o campo
t.get('assistant-close').fire('click');
assert.deepStrictEqual([t.panel.hidden, t.shell.inert, t.state.y, t.state.focus], [true, false, 120, 'linha-do-menu']);

// computador: segue como sempre (foco no campo, nada travado)
t = boot(false);
t.get('assistant-btn').fire('click');
assert.deepStrictEqual([t.state.focus, t.shell.inert], ['assistant-input', undefined]);
t.get('assistant-close').fire('click');
assert.deepStrictEqual([t.state.focus, t.state.y], ['assistant-btn', 120]);

// letra < 16px num campo faz o iPhone ampliar a página: a regra única vale para todo campo
assert.ok(/\[data-app\] :is\(input, select, textarea\):not\(#ff-amount_brl\) \{ font-size:16px; \}/.test(css));
console.log('ok');
