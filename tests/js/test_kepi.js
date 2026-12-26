// Kepi no computador (kepi.js de verdade, DOM mínimo). A regra por estado (calm/pose/idle) está em test_mobile_app.js, que usa este mesmo arquivo.
// node tests/js/test_kepi.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const web = path.join(__dirname, '../../trading_bot/web'), read = (f) => fs.readFileSync(path.join(web, f), 'utf8');
const js = read('static/js/kepi.js'), css = read('static/css/kepi-web.css'), login = read('templates/login.html');

function boot({ layout = 'orbita', view = 'simple', bot = true, live = {}, sum = {} } = {}) {
    const ids = {}, store = {};
    const node = (id) => { let html = '', src = ''; const kids = {}, cls = new Set(); return { id, dataset: {}, hidden: true, textContent: '', writes: 0, srcs: 0, cls,
        classList: { add: (c) => cls.add(c), toggle: (c, v) => { if (v) cls.add(c); else cls.delete(c); }, contains: (c) => cls.has(c) },
        get innerHTML() { return html; }, set innerHTML(h) { html = h; this.writes++; }, get src() { return src; }, set src(s) { src = s; this.srcs++; },
        querySelector(q) { return q === '.kepi-empty' && !html.includes('kepi-empty') ? null : kids[q] = kids[q] || node(q); } }; };
    const byId = (id) => ids[id] = ids[id] || node(id), body = Object.assign(node('body'), { dataset: { view } }), window = {};
    vm.runInNewContext(js, { window, URL, localStorage: { setItem: (k, v) => { store[k] = v; } },
        document: { currentScript: { src: 'https://x.test/static/js/kepi.js?v=abc' }, documentElement: { dataset: { layout } }, body, getElementById: byId } });
    const M = { state: { live: { summary: { running: true }, stop: { effective: true }, ...live }, hist: { recent_trades: [] }, sum: { stale: false, robot: 'on', level: 'ok', ...sum } }, stopOf: (l) => l.stop, accountHasBot: () => bot, observer: false };
    const K = window.orbeKepi, web_ = (text) => K.web(K.ctx(M), text);
    return { K, M, byId, body, store, web: web_ };
}
const ON = 'Robô funcionando · Última operação fechada há 3 min', OFF = 'Robô pausado: mantém as posições abertas e não abre operações novas.';

// o mesmo nó sempre, e o src só muda com o desenho: atualização de dados não pisca
let t = boot(); t.web(ON); t.web(ON); const img = t.byId('kepi-now');
assert.deepStrictEqual([img.hidden, img.src, img.srcs], [false, 'https://x.test/static/img/kepi-trabalhando-folha.webp?v=abc', 1]);
assert.strictEqual(t.byId('sum-robot-t').textContent, 'Kepi está trabalhando · Última operação fechada há 3 min'); assert.strictEqual(t.byId('orb-robot').textContent, 'Kepi está trabalhando');
t.M.state.sum.robot = 'paused'; t.web(OFF); assert.ok(/kepi-pausado-folha/.test(img.src) && /^Kepi está pausado: mantém/.test(t.byId('sum-robot-t').textContent));
// alerta: some a imagem, o nome e o rosto do assistente, e o aparelho lembra para o próximo login
t.byId('sum-robot-t').textContent = ON; t.M.state.sum = { stale: false, robot: 'on', level: 'bad' }; t.web(ON);
assert.deepStrictEqual([img.hidden, t.byId('sum-robot-t').textContent, t.body.cls.has('kepi-ok'), t.store['orbe-calm']], [true, ON, false, '0']);
// Mesa: só na visão simples
t = boot({ layout: 'mesa' }); t.web(ON); assert.strictEqual(t.byId('kepi-now').hidden, false); t.body.dataset.view = 'full'; t.byId('sum-robot-t').textContent = ON; t.web(ON); assert.ok(t.byId('kepi-now').hidden && t.byId('sum-robot-t').textContent === ON);
// assistente: conta sem robô também tem o rosto; sem dado novo, não
for (const [o, ok] of [[{ bot: false, sum: { robot: 'watch' } }, true], [{ bot: false, sum: { robot: 'watch', stale: true } }, false], [{ live: { credits: { exhausted: true } } }, false]]) { t = boot(o); t.web(ON); assert.strictEqual(t.body.cls.has('kepi-ok'), ok, JSON.stringify(o)); }
// lista vazia: desenhada uma vez só; na Mesa, a frase sem Kepi
t = boot(); const list = t.byId('mg-list'); for (let i = 0; i < 3; i++) t.K.empty(list, t.K.ctx(t.M));
assert.deepStrictEqual([list.writes, list.querySelector('img').srcs, list.querySelector('img').hidden], [1, 1, false]); assert.ok(/Kepi está procurando/.test(list.querySelector('span').textContent));
t.M.state.sum.level = 'bad'; t.web(ON); assert.ok(list.querySelector('img').hidden && /^O robô está procurando/.test(list.querySelector('span').textContent) && list.writes === 1);
t = boot({ layout: 'mesa' }); t.K.empty(t.byId('mg-list'), t.K.ctx(t.M)); assert.ok(t.byId('mg-list').querySelector('img').hidden && !/Kepi/.test(t.byId('mg-list').querySelector('span').textContent));

// marcação: Kepi fora do Operador, da confirmação e do 2FA; nada de container (salto do WebKit)
assert.ok(/\{% if not error %\}<div class="login-kepi/.test(login.slice(login.indexOf('{% else %}', login.indexOf('/login/2fa')))) && (login.match(/login-kepi/g) || []).length === 1);
assert.ok(/body:has\(\.modal:not\(\[hidden\]\), \[data-close="yes"\]\) :is\(\.kepi-now/.test(css) && !/container(-type)?\s*:/.test(css) && !/\[data-scope="operator"\] \.ai-avatar img/.test(css.replace(/:not\(\[data-scope="operator"\]\)/g, '')));
console.log('kepi: ok');
