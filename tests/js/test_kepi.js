// Kepi no computador (kepi.js de verdade, DOM mínimo). A regra por estado (calm/pose/idle) está em test_mobile_app.js, que usa este mesmo arquivo.
// node tests/js/test_kepi.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const web = path.join(__dirname, '../../trading_bot/web'), read = (f) => fs.readFileSync(path.join(web, f), 'utf8');
const js = read('static/js/kepi.js'), css = read('static/css/kepi-web.css'), dash = read('templates/dashboard.html'), login = read('templates/login.html');
const tick = () => new Promise(r => setTimeout(r, 0));

function boot({ layout = 'orbita', view = 'simple', replies = {}, bot = true, live = {}, sum = {} } = {}) {
    const ids = {}, calls = [], store = {}, on = {}, timers = [];
    const node = (id) => { let html = '', src = ''; const kids = {}, cls = new Set(); return { id, dataset: {}, hidden: true, textContent: '', writes: 0, srcs: 0, cls,
        classList: { add: (c) => cls.add(c), toggle: (c, v) => { if (v) cls.add(c); else cls.delete(c); }, contains: (c) => cls.has(c) },
        get innerHTML() { return html; }, set innerHTML(h) { html = h; this.writes++; }, get src() { return src; }, set src(s) { src = s; this.srcs++; },
        querySelector(q) { return q === '.kepi-empty' && !html.includes('kepi-empty') ? null : kids[q] = kids[q] || node(q); }, addEventListener: (k, f) => { on[k] = f; }, click() { calls.push('click ' + id); } }; };
    const byId = (id) => ids[id] = ids[id] || node(id), body = Object.assign(node('body'), { dataset: { view } }), window = {};
    const fetch = async (url) => { calls.push(url); const r = replies[url]; return { ok: !!r, json: async () => r }; };
    vm.runInNewContext(js, { window, URL, fetch, location: { reload() { calls.push('reload'); } }, setInterval: (f) => timers.push(f), localStorage: { setItem: (k, v) => { store[k] = v; } },
        document: { currentScript: { src: 'https://x.test/static/js/kepi.js?v=abc' }, documentElement: { dataset: { layout } }, body, getElementById: byId } });
    const M = { state: { live: { summary: { running: true }, stop: { effective: true }, ...live }, hist: { recent_trades: [] }, sum: { stale: false, robot: 'on', level: 'ok', ...sum } }, stopOf: (l) => l.stop, accountHasBot: () => bot, observer: false,
        esc: (v) => String(v).replace(/</g, '&lt;'), fmt: { money: (v) => '$' + v }, reqRefresh() { calls.push('refresh'); }, openStartCoin() { calls.push('coin'); } };
    const K = window.orbeKepi, web_ = (text) => K.web(K.ctx(M), text);
    return { K, M, byId, body, calls, store, timers, web: web_, act: (a) => on.click({ target: { closest: () => ({ dataset: { start: a } }) } }) };
}
const ON = 'Robô funcionando · Última operação fechada há 3 min', OFF = 'Robô pausado: mantém as posições abertas e não abre operações novas.';

(async () => {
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

    // primeiros passos: anda com o servidor, e cada botão chama a ação que o painel já tem
    const me = (a) => ({ '/api/me': { accounts: a ? [{ id: 9, label: '<b>x', last_check_ok: true, has_bot: true, ...a }] : [] }, '/api/accounts/9/credits': { balance: a && a.c || 0, level: 'ok' } });
    const start = async (o) => { const s = boot(o); s.K.start(s.M); await tick(); await tick(); await tick(); s.html = s.byId('start-body').innerHTML; return s; };
    t = await start({ replies: me(null), bot: false, live: { summary: {} } });
    assert.ok(/São 5 passos/.test(t.html) && (t.html.match(/<li /g) || []).length === 5 && !/class="done"/.test(t.html) && t.byId('start-body').writes === 1 && !t.byId('start-kepi').hidden);
    t.act('connect'); assert.ok(t.calls.includes('click accounts-new')); assert.ok(!t.calls.some(c => /credits/.test(c)), 'sem conta não pergunta por conta nenhuma');
    t = await start({ replies: me({}), bot: false, live: { summary: {} } });
    assert.ok(/Quase lá/.test(t.html) && /data-start="buy"/.test(t.html) && t.html.includes('&lt;b>x') && t.body.dataset.accountId === 9 && t.body.dataset.hasBot === undefined);
    t = await start({ replies: me({ c: 9 }), live: { summary: { running: true, paused: true }, start_coin: { needed: true } } });
    assert.ok(/btn-primary" data-start="coin"/.test(t.html) && t.body.dataset.hasBot === '1'); t.act('coin'); assert.ok(t.calls.includes('coin'));
    t = await start({ replies: me({ c: 9 }), live: { summary: { running: true, paused: true }, start_coin: { needed: false, chosen: ['ADA'] } } }); assert.ok(/ADA/.test(t.html)); t.act('on'); assert.ok(t.calls.includes('click btn-resume'), 'ligar passa pela confirmação do painel');
    t = await start({ replies: me({ last_check_ok: false }), bot: false }); assert.ok(/href="#accounts"/.test(t.html) && t.byId('start-kepi').hidden, 'chave recusada: sem Kepi');
    t = await start({ replies: {}, bot: false }); assert.ok(/role="alert"/.test(t.html) && t.byId('start-kepi').hidden, 'servidor fora: sem Kepi');

    // marcação: só cliente sem conta vê os passos; Kepi fora do Operador, da confirmação e do 2FA; nada de container (salto do WebKit)
    assert.strictEqual((dash.match(/not accounts and user\.role != 'admin'/g) || []).length, 2);
    assert.ok(/\{% if not error %\}<div class="login-kepi/.test(login.slice(login.indexOf('{% else %}', login.indexOf('/login/2fa')))) && (login.match(/login-kepi/g) || []).length === 1);
    assert.ok(/body:has\(\.modal:not\(\[hidden\]\), \[data-close="yes"\]\) :is\(\.kepi-now/.test(css) && !/container(-type)?\s*:/.test(css) && !/\[data-scope="operator"\] \.ai-avatar img/.test(css.replace(/:not\(\[data-scope="operator"\]\)/g, '')));
    console.log('kepi: ok');
})().catch((e) => { console.error(e); process.exit(1); });
