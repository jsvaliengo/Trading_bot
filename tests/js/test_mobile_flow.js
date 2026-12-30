// Telas cheias do celular (mobile-flow.js) com um DOM mínimo: o HTML é o que chega ao draw. node tests/js/test_mobile_flow.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const web = path.join(__dirname, '../../trading_bot/web'), read = (f) => fs.readFileSync(path.join(web, f), 'utf8');
const kepiWin = {}; vm.runInNewContext(read('static/js/kepi.js'), { window: kepiWin, document: { currentScript: { src: 'https://x.test/static/js/kepi.js' }, documentElement: { dataset: { app: '' } } } });
const src = read('static/js/mobile-flow.js'), css = read('static/css/mobile-flow.css'), dash = read('templates/dashboard.html'), login = read('templates/login.html');
const num = (v, d = 2) => Number(v).toFixed(d).replace('.', ','), tick = () => new Promise(r => setTimeout(r, 0));

function app({ me = {}, credits = null, observer = false, bot = true, calm = true, twofa = false, replies = {}, fx = 5, accountId = '1', live = {}, store = {} } = {}) {
    const html = {}, on = {}, els = {}, calls = [], node = (id) => ({ id, dataset: {}, hidden: true, textContent: '', style: {}, append() {}, replaceChildren() {}, addEventListener() {}, setAttribute() {}, scrollIntoView() {}, focus() {}, querySelector: () => node(''), click() { calls.push('click ' + id); } });
    const byId = (id) => els[id] = els[id] || node(id);
    byId('app-head').dataset = { name: 'Marina Alves', user: 'marina' }; byId('app-acct-n').textContent = 'Conta 1'; els['push-btn'] = els['push-state'] = null;
    const location = { hash: '', replace(h) { this.hash = h; }, reload() {} }, scr = {};
    const document = { documentElement: { dataset: {} }, body: { dataset: { accountId }, toggleAttribute() {} }, createElement: () => { const n = node(''); n.isPage = true; return n; }, getElementById: byId, activeElement: null,
        querySelector: (q) => { const p = (q.match(/^\.app-scr\[data-page="(\w+)"\]$/) || [])[1]; return p ? (scr[p] = scr[p] || Object.assign(node(p), { page: p })) : node(q); }, addEventListener: (k, f) => { (on[k] = on[k] || []).push(f); } };
    const APP = { draw: (el, h) => { html[el.page] = h; }, art: (n) => `/kepi-${n}.webp`, calm: () => calm, openSheet(o) { html.sheet = o.html; }, closeSheet() {} };
    const fetch = async (url) => { calls.push('GET ' + url); const [status, body] = url === '/api/me' ? [200, { pix_fee_brl: 2, ...me }] : replies[url.split('?')[0]] || [500, {}]; return { ok: status < 400, status, json: async () => body }; };
    const window = { orbeApp: APP, orbeKepi: kepiWin.orbeKepi, renderAssistantMarkdown: (t) => t, addEventListener() {}, scrollTo() {} };
    vm.runInNewContext(src, { window, document, location, fetch, history: { state: null }, MutationObserver: class { observe() {} }, FormData: class { constructor(f) { return Object.entries(f.values); } }, setTimeout: () => 0, clearTimeout() {}, navigator: {}, localStorage: { getItem: (k) => k in store ? store[k] : null, setItem: (k, v) => { store[k] = v; } }, Object, Promise });
    const notes = read('static/js/main.js'), M = { state: { live: { credits, summary: { running: true }, ...live } }, observer, twofa, esc: (v) => String(v).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`), isNum: (v) => v != null && !isNaN(v), accountHasBot: () => bot, fmt: { num, money: (v) => '$' + num(v), dateTime: (v) => v, time: () => '10:11' },
        creditPct: () => 20, creditNote: new Function('fmt', notes.match(/function creditNote\(c, observer\) \{[\s\S]*?\n {4}\}/)[0] + '; return creditNote;')({ money: (v) => '$' + num(v) }), pixNote: () => null, inBrl: () => false, fxRate: () => fx, fmtBrl: (v) => 'R$ ' + num(v), brlIn: (s) => parseFloat(String(s).replace(',', '.')), reqRefresh() {}, askCode: async () => '', acctId: () => accountId, selectAccount() {}, coinBase: (c) => c, MIN_TOPUP_BRL: 50, MAX_TOPUP_BRL: 5000, QUICK_BRL: [50, 100],
        buyConfirm: async (v, net) => { calls.push(`confirma ${v} ${num(net)}`); return true; }, apiPost: async (url, b) => { calls.push('POST ' + url); if (b) calls.push([url, b]); const [st, r] = replies[url]; if (st >= 400) throw new Error(r.error); return r; } };
    M.cls = (v) => v < 0 ? 'neg' : '';
    APP.flow.start(M);
    const click = async (f, data = {}) => { const b = { dataset: { f, ...data } }; for (const h of on.click) h({ target: { closest: () => b } }); await tick(); await tick(); await tick(); };
    return { html, calls, location, store, click, flow: APP.flow, go: async (p) => { APP.flow.page(p); await tick(); await tick(); await tick(); return html[p]; }, submit: async (name, values) => { for (const h of on.submit) h({ preventDefault() {}, target: { closest: () => ({ dataset: { form: name }, values }) } }); await tick(); await tick(); await tick(); } };
}
const C = (o) => ({ balance: 14.6, pct_of_topup: 80, cycles_left: 60, last_topup_usd: 18.15, level: 'ok', notice: null, ledger: [{ kind: 'topup', ref: 'asaas:1', amount: 18.15, ts: 'a' }, { kind: 'consume', ref: 'ia:9', amount: 0.01, ts: 'b' }, { kind: 'consume', ref: 'BTC:1', amount: 0.3, ts: 'c' }], ...o });

(async () => {
    // valor: no PIX automático a estimativa já desconta a tarifa que o servidor informa; no PIX direto ao operador não há tarifa nem teto
    let a = app({ me: { asaas: true }, credits: C(), replies: { '/api/pix/charges': [200, { charge_id: 7, amount_brl: 100, payload: 'COD', qr_image: 'x' }] } }), h = await a.go('comprar');
    assert.ok(h.includes('cerca de 19,60 USDT') && h.includes('já sem a tarifa do PIX') && h.includes('de R$ 50 a R$ 5000'), h);
    await a.click('buy');
    assert.ok(a.calls.includes('confirma 100 98,00') && a.calls.includes('POST /api/pix/charges') && a.location.hash === '#pix');
    h = await a.go('pix'); assert.ok(h.includes('COD') && /Aguardando o pagamento/.test(h) && !/WhatsApp/.test(h));
    a = app({ me: { asaas: false }, credits: C(), replies: { '/api/pix/credits': [200, { amount_brl: 100, code: 'COD', qr_svg: '<svg/>', name: 'Orbe', key: 'k@x' }] } }); h = await a.go('comprar');
    assert.ok(h.includes('cerca de 20,00 USDT') && !/tarifa/.test(h) && h.includes('a partir de R$ 50') && !h.includes('5000'));
    await a.click('buy'); h = await a.go('pix'); assert.ok(/Enviar comprovante no WhatsApp/.test(h) && h.includes('k@x') && !/Aguardando/.test(h), 'PIX direto pede o comprovante');
    a = app({ me: { asaas: false }, credits: C(), replies: { '/api/pix/credits': [404, {}] } }); await a.go('comprar'); await a.click('buy'); h = await a.go('pix');
    assert.ok(/chave PIX ainda não está configurada/.test(h) && /WhatsApp/.test(h));
    a = app({ me: { asaas: true }, credits: C(), replies: { '/api/pix/charges': [409, { error: 'cadastre o CPF' }] } }); await a.go('comprar'); await a.click('buy');
    assert.ok(/role="alert"/.test(a.html.comprar) && /Falta o seu CPF/.test(a.html.comprar));
    for (const [v, ok] of [['49', 0], ['5001', 0], ['', 0], ['50', 1]]) { a = app({ me: { asaas: true }, credits: C(), replies: { '/api/pix/charges': [500, { error: 'x' }] } }); await a.go('outro'); await a.submit('outro', { brl: v }); assert.strictEqual(a.calls.some(c => c.startsWith('confirma')), !!ok, 'valor ' + v); }

    // saldo: nomes do extrato, e Kepi só com crédito tranquilo
    h = await app({ credits: C() }).go('creditos');
    assert.ok(/Recarga por PIX/.test(h) && /Assistente/.test(h) && /Rodada no lucro/.test(h) && /kepi-explicando/.test(h) && !/fmsg/.test(h));
    for (const o of [{ notice: 'low', level: 'bad', balance: 1.95 }, { notice: 'empty', level: 'bad', balance: 0 }, { notice: 'blocked', level: 'bad', balance: -0.12 }]) { h = await app({ credits: C(o) }).go('creditos'); assert.ok(!/kepi/.test(h) && /fmsg/.test(h), o.notice); }
    h = await app({ credits: C({ notice: 'blocked', level: 'bad', balance: 0, last_topup_usd: null }) }).go('creditos'); assert.ok(/Você ainda não tem créditos/.test(h) && />Sem eles, o robô/.test(h) && !/acabaram|kepi/.test(h));
    assert.ok(!/kepi/.test(await app({ credits: C(), calm: false }).go('creditos')), 'painel fora do tranquilo: sem Kepi');
    h = await app({ credits: C({ level: 'exempt' }) }).go('creditos'); assert.ok(/não consome créditos/.test(h) && !/progressbar/.test(h));
    h = await app({ credits: C(), observer: true }).go('creditos'); assert.ok(!/#comprar/.test(h), 'quem só observa não compra');
    assert.ok(!/#creditos/.test(await app({ credits: C(), observer: true }).go('perfil')));

    // tela de passo aberta sem o passo anterior volta um nível; código pede número e o de recuperação, texto
    a = app(); await a.go('pix'); assert.strictEqual(a.location.hash, '#creditos'); a = app({ twofa: true }); await a.go('etapas'); assert.strictEqual(a.location.hash, '#ajustes'); assert.ok(!a.calls.includes('POST /api/2fa/setup'));
    h = await app({ twofa: true }).go('senha'); assert.ok(/name="code"[^>]*autocomplete="one-time-code"[^>]*inputmode="numeric"/.test(h) && /Usar um código de recuperação/.test(h));
    assert.ok(!/name="code"/.test(await app().go('senha')));
    // o erro não muda a quantidade de blocos: o draw compara por posição e a senha digitada não pode pular de campo
    a = app({ replies: { '/api/me/password': [403, { error: 'senha atual não confere' }] } }); const shape = (x) => x.replace(/<div class="fslot">[\s\S]*?<label/, '<label').match(/<(label|form|h1)\b/g).join(); h = await a.go('senha'); const before = shape(h);
    await a.submit('senha', { current: 'x', new: 'y', again: 'y' }); assert.ok(/senha atual não confere/.test(a.html.senha)); assert.strictEqual(shape(a.html.senha), before); assert.strictEqual((h.match(/class="fslot"/g) || []).length, (a.html.senha.match(/class="fslot"/g) || []).length);

    // primeiros passos: cliente sem conta cai na entrada; a tela de risco não tem Pular e nada passa por cima dela
    const NEW = { me: { accounts: [], terms: { version: '1.3', date: '08/12/2026', accepted_at: null } }, accountId: '', bot: false, live: { summary: {} } }, OK = { ...NEW.me.terms, accepted_at: 'x' };
    a = app(NEW); await a.go('overview'); assert.strictEqual(a.location.hash, '#boas'); h = await a.go('boas'); assert.ok(/href="#risco">Pular/.test(h) && /kepi-acenando/.test(h), 'cliente novo vê o Kepi');
    assert.ok(/href="#risco">Pular/.test(await a.go('opera'))); h = await a.go('risco'); assert.ok(!/Pular/.test(h) && !/kepi/.test(h) && /perder a banca inteira/.test(h));
    await a.go('passos'); assert.strictEqual(a.location.hash, '#risco', 'passos antes do risco volta para o risco'); await a.go('risco'); await a.click('risk'); assert.strictEqual(a.location.hash, '#paga'); assert.deepStrictEqual(a.store, { 'orbe-risk': '1' });
    h = await a.go('passos'); assert.ok(/Conectar a Bitget/.test(h) && !/class="done"/.test(h)); await a.go('overview'); assert.strictEqual(a.location.hash, '#passos', 'depois do risco, a volta é na lista');
    for (const o of [{ ...NEW, observer: true }, { live: { summary: {} } }]) { a = app(o); await a.go('overview'); assert.strictEqual(a.location.hash, '', 'observador e quem já tem conta seguem no painel'); }

    // termos antes da chave; real marcado
    a = app({ ...NEW, store: { 'orbe-risk': '1' }, replies: { '/api/docs/termos': [200, {}], '/api/me/terms': [200, { terms: OK }], '/api/accounts': [201, { account: { id: 9 } }] } }); await a.go('conecta1'); assert.strictEqual(a.location.hash, '#passos', 'sem aceite não há conexão');
    await a.go('passos'); await a.click('connect'); assert.strictEqual(a.location.hash, '#termos');
    await a.click('accept'); h = await a.go('conecta1'); assert.ok(a.calls.some(c => c[0] === '/api/me/terms' && c[1].version === '1.3') && /data-v="prod"/.test(h) && /aria-checked="true" data-f="env" data-v="prod"/.test(h));

    // cada passo é marcado pelo que o servidor diz; pedido de robô sem robô rodando é espera, não pronto
    const acc = (o) => ({ id: 1, label: 'Conta 1', last_check_ok: true, has_bot: true, ...o }), step = async (o, x = {}) => { const t = app({ me: { accounts: [acc(o)], terms: OK }, replies: { '/api/accounts/1/credits': [200, x.c || C()] }, store: { 'orbe-risk': '1' }, ...x }); const out = await t.go('passos'); return [(out.match(/class="done"/g) || []).length, out, t]; };
    let [n, o] = await step({}, { live: { summary: { running: false } } }); assert.ok(n === 2 && /Quase lá/.test(o) && /Falar com o suporte/.test(o));
    [n, o] = await step({}, { live: { summary: { running: true, paused: true }, start_coin: { needed: true, chosen: null } } }); assert.ok(n === 3 && /data-f="coin"/.test(o));
    [n, o, a] = await step({}, { live: { summary: { running: true, paused: true }, start_coin: { needed: false, chosen: ['ADA'] } } }); assert.ok(n === 4 && /data-f="ask-on"/.test(o)); await a.click('ask-on'); assert.ok(/ADA/.test(a.html.sheet) && !a.calls.includes('POST /api/control/resume'), 'ligar pede confirmação');
    [n, o] = await step({ last_check_ok: false }, {}); assert.ok(/data-f="rekey"/.test(o) && !/kepi/.test(o), 'chave recusada: sem Kepi');
    // troca de chave: o mesmo alerta da janela do computador; no primeiro cadastro não há chave antiga
    const KEEP = 'O robô ligado só usa a chave nova depois de reiniciar: não apague a antiga na Bitget antes disso.';
    assert.ok(read('static/js/main.js').includes(KEEP));
    { const x = app({ me: { accounts: [{ id: 1, active: true, last_check_ok: false }] } }); assert.ok(!(await x.go('conecta2') || '').includes(KEEP)); await x.click('rekey'); assert.ok((await x.go('conecta2')).includes(KEEP)); }
    [n, o] = await step({}, { c: C({ balance: 0, level: 'bad' }), calm: false, live: { summary: { running: true, paused: false }, start_coin: { needed: false } } }); assert.ok(n === 4 && /Faltam os créditos/.test(o) && !/ask-on/.test(o) && !/kepi/.test(o));
    for (const [x, kepi] of [[{}, true], [{ calm: false }, false]]) assert.strictEqual(/kepi-trabalhando/.test(await app({ ...x }).go('pronto')), kepi);

    // nada sensível guardado no aparelho nem no endereço; estilo preso ao celular, sem container
    assert.deepStrictEqual([...(src + read('static/js/login.js')).matchAll(/(?:local|session)Storage\.\w+\('([^']+)'/g)].map(m => m[1]), ['orbe-risk', 'orbe-risk']);   // só "já viu a tela de risco"
    assert.ok(!/console\./.test(src));
    const flat = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/@keyframes[^\n]*/g, '').replace(/@media[^{]*\{/g, '');
    for (const m of flat.matchAll(/(?:^|[{}])\s*([^{}]+?)\s*\{/g)) for (const part of m[1].split(/,(?![^(]*\))/)) assert.ok(/^\s*\[data-app\]/.test(part), 'regra sem [data-app]: ' + m[1]);
    assert.ok(!/container(-type)?\s*:/.test(css));
    // abertura e login: Kepi só quando o último estado visto era tranquilo, decidido antes do primeiro paint; a abertura sai mesmo sem JS
    for (const t of [dash, login]) assert.ok(/orbe-calm'\)!=='0'/.test(t) && t.indexOf('orbe-calm') < t.indexOf('</head>'));
    assert.ok(/id="app-splash" aria-hidden="true" hidden/.test(dash) && /app-splash-out 0s 6s forwards/.test(css) && /setTimeout\(opened, 3000\)/.test(read('static/js/mobile.js')));
    console.log('mobile-flow: ok');
})().catch((e) => { console.error(e); process.exit(1); });
