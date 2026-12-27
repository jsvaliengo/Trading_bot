// Controle rápido (renderCtlSeg e renderStartCoin em main.js, DOM falso): node tests/js/test_ctl_seg.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['renderCtlSeg', 'renderStartCoin'].map(f => main.match(new RegExp(`function ${f}\\([\\s\\S]+?\\n {4}}\\n`))[0]).join('');

function render(layout, s, { brk = {}, sc = null, observer = false } = {}) {
    const els = {}, opened = [];
    const $ = (id) => els[id] || (els[id] = { cls: new Set(), classList: { toggle(c, on) { on ? els[id].cls.add(c) : els[id].cls.delete(c); } } });
    const f = new Function('$', 'ORBITA', 'observer', 'accountId', 'openStartCoin', 'APP', `let startCoinShown = null;${src}return { renderCtlSeg, renderStartCoin };`)(
        $, layout === 'orbita', observer, () => 9, (first) => opened.push(first), {});
    const poll = () => { f.renderCtlSeg(s, !!s.running && !s.paused, brk); f.renderStartCoin(sc); };
    poll(); poll();
    const now = ['ctl-resume', 'ctl-pause'].filter(id => els[id].cls.has('now'));
    return { resume: els['ctl-resume'], coin: els['ctl-start-coin'], now, opened };
}
const RUN = { running: true, paused: false }, PAUSED = { running: true, paused: true }, DOWN = { running: false, paused: false };
const HAS = { needed: false }, NEEDED = { needed: true };

let r = render('orbita', RUN, { sc: HAS });
assert.strictEqual(r.resume.textContent, 'Funcionando'); assert.deepStrictEqual(r.now, ['ctl-resume']);
assert.strictEqual(r.coin.textContent, 'Trocar moeda inicial'); assert.strictEqual(r.coin.hidden, false);
r = render('orbita', PAUSED, { sc: HAS });
assert.strictEqual(r.resume.textContent, 'Retomar'); assert.strictEqual(r.resume.disabled, false); assert.deepStrictEqual(r.now, ['ctl-pause']);
r = render('orbita', PAUSED, { sc: NEEDED });   // conta nova: os dois travados, só Pausar em destaque, e o aviso abre 1× mas o botão reabre
assert.strictEqual(r.resume.textContent, 'Retomar'); assert.strictEqual(r.resume.disabled, true); assert.deepStrictEqual(r.now, ['ctl-pause']);
assert.match(r.resume.title, /Escolha a moeda inicial/);
assert.strictEqual(r.coin.hidden, false); assert.strictEqual(r.coin.textContent, 'Escolher moeda inicial'); assert.deepStrictEqual(r.opened, [true]);
assert.deepStrictEqual(render('orbita', RUN, { brk: { active: true } }).now, []);   // defensivo: o destaque é do próprio botão
r = render('orbita', DOWN);
assert.strictEqual(r.resume.textContent, 'Retomar'); assert.deepStrictEqual(r.now, []); assert.strictEqual(r.coin.hidden, true);
r = render('orbita', PAUSED, { sc: NEEDED, observer: true });
assert.strictEqual(r.coin.hidden, true); assert.deepStrictEqual(r.opened, []);
assert.strictEqual(render('mesa', RUN).resume.textContent, 'Retomar');
console.log('ok test_ctl_seg');
