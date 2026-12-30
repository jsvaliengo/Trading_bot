// Tutorial por página (tour.js de verdade, num DOM mínimo feito aqui) + as dicas do template. node tests/js/test_tour.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const web = path.join(__dirname, '../../trading_bot/web'), read = (f) => fs.readFileSync(path.join(web, f), 'utf8');
const js = read('static/js/tour.js'), css = read('static/css/tour.css'), html = read('templates/dashboard.html'), mobile = read('static/js/mobile.js');

// ───────── DOM mínimo: HTML simples, seletores (tag #id .classe [attr] [attr="v"] :not([attr]), descendente e vírgula), visibilidade, eventos ─────────
const ENT = { amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" }, dec = (s) => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, k) => ENT[k]);
const kebab = (k) => k.replace(/[A-Z]/g, (c) => '-' + c.toLowerCase()), camel = (k) => k.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
let doc = null;
class Text { constructor(t) { this.nodeType = 3; this.textContent = t; this.parentElement = null; } }
class El {
    constructor(tag) {
        this.nodeType = 1; this.tagName = tag.toUpperCase(); this.attrs = {}; this.childNodes = []; this.parentElement = null; this.listeners = {}; this.rect = null;
        const st = {}; st.setProperty = (k, v) => { st[k] = v; }; this.style = st;
        const self = this;
        this.dataset = new Proxy({}, { get: (_, k) => self.attrs['data-' + kebab(String(k))], set: (_, k, v) => { self.attrs['data-' + kebab(String(k))] = String(v); return true; },
            has: (_, k) => ('data-' + kebab(String(k))) in self.attrs, ownKeys: () => Object.keys(self.attrs).filter(a => a.startsWith('data-')).map(a => camel(a.slice(5))),
            getOwnPropertyDescriptor: (_, k) => ({ enumerable: true, configurable: true, value: self.attrs['data-' + kebab(String(k))] }) });
        this.classList = { add: (c) => this.cls(c, true), remove: (c) => this.cls(c, false), toggle: (c, on) => this.cls(c, on === undefined ? !this.classList.contains(c) : !!on), contains: (c) => this.classes().includes(c) };
    }
    classes() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
    cls(c, on) { const s = new Set(this.classes()); if (on) s.add(c); else s.delete(c); this.attrs.class = [...s].join(' '); return on; }
    get className() { return this.attrs.class || ''; } set className(v) { this.attrs.class = v; }
    get id() { return this.attrs.id || ''; }
    get hidden() { return 'hidden' in this.attrs; } set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get disabled() { return 'disabled' in this.attrs; } set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
    get src() { return this.attrs.src || ''; } set src(v) { this.attrs.src = v; }
    setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; } hasAttribute(k) { return k in this.attrs; } removeAttribute(k) { delete this.attrs[k]; }
    get children() { return this.childNodes.filter(n => n.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    get textContent() { return this.childNodes.map(n => n.textContent).join(''); }
    set textContent(v) { this.childNodes = []; if (v !== '') this.appendChild(new Text(String(v))); }
    set innerHTML(h) { this.childNodes = []; parse(h, this); }
    appendChild(n) { if (n.parentElement) n.parentElement.childNodes.splice(n.parentElement.childNodes.indexOf(n), 1); n.parentElement = this; this.childNodes.push(n); return n; }
    append(...ns) { ns.forEach(n => this.appendChild(n)); }
    remove() { if (this.parentElement) { this.parentElement.childNodes.splice(this.parentElement.childNodes.indexOf(this), 1); this.parentElement = null; } }
    contains(n) { for (let x = n; x; x = x.parentElement) if (x === this) return true; return false; }
    get isConnected() { return doc.documentElement.contains(this); }
    matches(sel) { return sel.split(',').some(s => matchParts(this, s.trim().split(/\s+/))); }
    closest(sel) { for (let x = this; x && x.nodeType === 1; x = x.parentElement) if (x.matches(sel)) return x; return null; }
    querySelectorAll(sel) { const out = []; const walk = (n) => n.children.forEach(c => { if (c.matches(sel)) out.push(c); walk(c); }); walk(this); return out; }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    shown() { for (let x = this; x; x = x.parentElement) if (x.hidden || x.style.display === 'none') return false; return this.isConnected; }
    getClientRects() { return this.shown() ? [this.getBoundingClientRect()] : []; }
    getBoundingClientRect() { const r = Object.assign({ top: 200, left: 100, width: 300, height: 100 }, this.rect || {}); return Object.assign(r, { bottom: r.top + r.height, right: r.left + r.width }); }
    get offsetWidth() { return this.shown() ? this.getBoundingClientRect().width : 0; } get offsetHeight() { return this.shown() ? this.getBoundingClientRect().height : 0; }
    focus() { doc.activeElement = this; }
    addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); } removeEventListener(t, f) { this.listeners[t] = (this.listeners[t] || []).filter(x => x !== f); }
    click() { if (!this.disabled) fire(this, { type: 'click' }); }
}
function parse(h, into) {
    const stack = [into];
    for (const m of h.matchAll(/<(\/?)([a-zA-Z0-9]+)((?:\s+[^\s=>]+(?:="[^"]*")?)*)\s*\/?>|([^<]+)/g)) {
        const top = stack[stack.length - 1];
        if (m[4] !== undefined) { top.appendChild(new Text(dec(m[4]))); continue; }
        if (m[1]) { stack.pop(); continue; }
        const e = new El(m[2]);
        for (const a of m[3].matchAll(/([^\s=]+)(?:="([^"]*)")?/g)) e.attrs[a[1]] = a[2] === undefined ? '' : dec(a[2]);
        top.appendChild(e);
        if (!/^(img|input|br)$/i.test(m[2])) stack.push(e);
    }
}
function matchOne(el, s) {
    const m = s.match(/^([a-zA-Z][a-zA-Z0-9]*)?(.*)$/); if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
    for (const t of m[2].matchAll(/#([\w-]+)|\.([\w-]+)|:not\(\[([\w-]+)\]\)|\[([\w-]+)(?:="([^"]*)")?\]/g)) {
        if (t[1] && el.id !== t[1]) return false;
        if (t[2] && !el.classList.contains(t[2])) return false;
        if (t[3] && t[3] in el.attrs) return false;
        if (t[4] && (!(t[4] in el.attrs) || (t[5] !== undefined && el.attrs[t[4]] !== t[5]))) return false;
    }
    return true;
}
function matchParts(el, parts) {
    if (!matchOne(el, parts[parts.length - 1])) return false;
    let i = parts.length - 2;
    for (let x = el.parentElement; x && i >= 0; x = x.parentElement) if (x.nodeType === 1 && matchOne(x, parts[i])) i--;
    return i < 0;
}
function fire(target, ev) {
    const e = Object.assign({ target, defaultPrevented: false, stopped: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; } }, ev);
    for (let x = target; x && !e.stopped; x = x.parentElement) (x.listeners[e.type] || []).slice().forEach(f => f(e));
    if (!e.stopped) (doc.listeners[e.type] || []).slice().forEach(f => f(e));
    return e;
}

const PAGE = `<div class="main"><header class="top"></header><div class="wrap">
  <div class="headline"><h2 id="page-title">Sua banca</h2><div class="headline-acts"><button id="tour-btn">Tutorial</button></div></div>
  <section class="kpis kpis-top">
    <article class="kpi"><span class="kpi-l">Saldo total<button class="info" data-info="Quanto a conta vale.">i</button></span></article>
    <article class="kpi" hidden><span class="kpi-l">Margem em uso<button class="info" data-info="Garantia.">i</button></span></article>
    <article class="kpi"><span class="kpi-l">Resultado de hoje<button class="info" data-info="Realizado hoje." data-tip="Vira às 21h.">i</button></span></article>
  </section>
  <section class="bot-st"><div class="bot-st-in"><h2>Status do robô<button class="info" data-info="O que o robô faz.">i</button></h2></div>
    <section class="bot-ctl" id="ctl-card"><header><h2>Controle rápido<button class="info" data-info="Comandos." data-tip="Fechar tudo não pausa.">i</button></h2></header></section></section>
  <div class="page" data-page="overview">
    <section class="card" id="risk-card"><header><h2>Risco da conta<button class="info" data-info="Exposição.">i</button></h2></header>
      <div class="risk-i"><span class="tl">Queda<button class="info" data-info="Queda.">i</button></span></div></section>
    <div id="app-pos" data-tour-title="Posições" data-tour-text="As posições abertas." data-tour-tip="Drenar antes de bloquear."></div>
    <section class="card" id="legs-card"><header><h2>Posições abertas<button class="info" data-info="Escada." data-tip="Drene, espere fechar, bloqueie.">i</button></h2></header></section>
    <section class="card"><h2>Fora do tutorial<button class="info" data-tour="0" data-info="x">i</button></h2></section>
  </div>
  <div class="page" data-page="pnl" hidden><section class="card"><h2>P&amp;L<button class="info" data-info="Lucros.">i</button></h2></section></div>
  <div class="page" data-page="system" hidden><p>Sem "i" aqui.</p></div>
</div></div>
<aside class="sidebar"><nav class="nav"><a class="nav-item" data-page="overview"><span>Início</span></a><a class="nav-item" data-page="pnl"><span>P&amp;L</span></a></nav></aside>
<div id="profile"><button id="profile-btn"></button><div id="user-menu" hidden><button id="tour-menu">Tutorial desta página</button></div></div>
<span id="state-pill">Funcionando</span>`;

function boot({ role = 'user', seen = false, kepiOk = false, extra = '', app = false } = {}) {
    const htmlEl = new El('html'), body = new El('body'); htmlEl.appendChild(body); htmlEl.clientWidth = 1280; if (app) htmlEl.attrs['data-app'] = '';
    const store = seen ? { 'orbe-tour:7': '1' } : {}, timers = [], scrolls = [], win = {};
    doc = { documentElement: htmlEl, body, activeElement: body, listeners: {}, createElement: (t) => new El(t), getElementById: (id) => htmlEl.querySelector('#' + id),
        querySelector: (s) => htmlEl.querySelector(s), querySelectorAll: (s) => htmlEl.querySelectorAll(s),
        addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }, removeEventListener(t, f) { this.listeners[t] = (this.listeners[t] || []).filter(x => x !== f); } };
    body.innerHTML = PAGE + extra; Object.assign(body.attrs, { 'data-user-id': '7', 'data-role': role, 'data-page-now': 'overview' });
    if (kepiOk) body.classList.add('kepi-ok');
    const ctx = { document: doc, location: { hash: '' }, localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
        matchMedia: () => ({ matches: false }), setTimeout: (f, ms) => { const x = { f, ms }; timers.push(x); return x; }, clearTimeout: (x) => { const i = timers.indexOf(x); if (i >= 0) timers.splice(i, 1); }, requestAnimationFrame: (f) => { f(); return 1; }, cancelAnimationFrame: () => {},
        innerHeight: 800, scrollBy: (o) => scrolls.push(o), addEventListener: (t, f) => { (win[t] = win[t] || []).push(f); }, removeEventListener() {}, orbeKepi: { art: (n) => `https://x.test/static/img/kepi-${n}.webp?v=abc` } };
    ctx.window = ctx; vm.createContext(ctx); vm.runInContext(js, ctx);
    const $ = (id) => doc.getElementById(id), q = (s) => doc.querySelector(s);
    const run = () => { const t = timers.splice(0); t.forEach(x => x.f()); };
    const key = (k, extra = {}) => fire(body, Object.assign({ type: 'keydown', key: k }, extra));
    const view = () => { const p = q('.tour-pop'); return p && { n: p.querySelector('.tour-n').textContent, t: p.querySelector('.tour-t').textContent, d: p.querySelector('.tour-d').textContent,
        tip: p.querySelector('.tour-tip').hidden ? '' : p.querySelector('.tour-tip p').textContent, next: p.querySelector('.tour-next').textContent,
        more: p.querySelector('.tour-more').hidden ? '' : p.querySelector('.tour-more').textContent, prevOff: p.querySelector('.tour-prev').disabled }; };
    const page = (p) => { body.dataset.pageNow = p; (win.hashchange || []).forEach(f => f()); };   // main.js já trocou a página quando o tour.js recebe o hashchange
    return { page, T: ctx.orbeTour, ctx, body, store, timers, scrolls, $, q, run, key, view };
}

// 1) passos = blocos visíveis com "i" ou data-tour-text, na ordem da tela; um por bloco; oculto, data-tour="0" e outras páginas ficam de fora
let t = boot();
const st = [...t.T.steps()];
assert.deepStrictEqual([...st.map(s => s.title)], ['Saldo total', 'Resultado de hoje', 'Status do robô', 'Controle rápido', 'Risco da conta', 'Posições', 'Posições abertas']);
assert.deepStrictEqual([...st.map(s => s.tip)], ['', 'Vira às 21h.', '', 'Fechar tudo não pausa.', '', 'Drenar antes de bloquear.', 'Drene, espere fechar, bloqueie.']);
assert.strictEqual(st[4].block.id, 'risk-card', 'o "i" de um item dentro do card não vira passo próprio');
assert.strictEqual(st[3].block.id, 'ctl-card', 'Controle rápido é bloco próprio dentro do cartão do robô');
assert.strictEqual(st[5].text, 'As posições abertas.');
// bloco vazio (lista sem posição) não vira passo
t.$('app-pos').rect = { height: 0 }; assert.ok(!t.T.steps().some(s => s.title === 'Posições'));

// 2) navegação: botão do topo abre no 1º; Próximo, setas; dica só quando há; Voltar desligado no 1º; quem abre não recebe mais o convite
t = boot();
t.$('tour-btn').click();
assert.deepStrictEqual(t.view(), { n: '1 de 7', t: 'Saldo total', d: 'Quanto a conta vale.', tip: '', next: 'Próximo', more: '', prevOff: true });
assert.strictEqual(t.store['orbe-tour:7'], '1');
assert.strictEqual(t.ctx.document.activeElement, t.q('.tour-next'), 'foco no Próximo');
assert.ok(t.q('.tour-shade') && !t.q('.tour-ring').hidden && t.q('.tour-pop').getAttribute('aria-modal') === 'true');
t.q('.tour-next').click(); assert.deepStrictEqual([t.view().n, t.view().tip, t.view().prevOff], ['2 de 7', 'Vira às 21h.', false]);
t.key('ArrowRight'); assert.strictEqual(t.view().t, 'Status do robô');
t.key('ArrowLeft'); assert.strictEqual(t.view().t, 'Resultado de hoje');
assert.ok(/Atenção: Vira às 21h\./.test(t.q('.tour-pop [aria-live]').textContent), 'leitor de tela ouve o passo e a dica');
// clique fora do balão não chega ao painel
const shadeClick = fire(t.q('.tour-shade'), { type: 'click' }); assert.ok(shadeClick.stopped);
// Tab fica no balão
const btns = ['.tour-x', '.tour-prev', '.tour-next'].map(s => t.q(s)); t.ctx.document.activeElement = btns[2]; t.key('Tab'); assert.strictEqual(t.ctx.document.activeElement, btns[0]);
t.key('Tab', { shiftKey: true }); assert.strictEqual(t.ctx.document.activeElement, btns[2]);
// bloco que some no meio do tutorial é pulado
t.$('risk-card').hidden = true; t.key('ArrowRight'); t.key('ArrowRight'); t.key('ArrowRight'); assert.deepStrictEqual([t.view().t, t.view().n], ['Posições', '6 de 7']);
t.key('ArrowRight'); const last = t.view();
assert.deepStrictEqual([last.t, last.next, last.more], ['Posições abertas', 'Concluir', 'Continuar em P&L →']);
// Continuar: troca a página e abre o tutorial dela quando o main.js já mostrou os cards
t.q('.tour-more').click(); assert.strictEqual(t.ctx.location.hash, 'pnl'); assert.strictEqual(t.q('.tour-pop'), null);
t.q('.page[data-page="overview"]').hidden = true; t.q('.kpis-top').hidden = true; t.q('.bot-st').hidden = true; t.q('.page[data-page="pnl"]').hidden = false; t.body.dataset.pageNow = 'pnl';
t.run(); assert.deepStrictEqual([t.view().n, t.view().t, t.view().next, t.view().more], ['1 de 1', 'P&L', 'Concluir', ''], 'última página do menu não oferece continuar');
t.q('.tour-next').click(); assert.strictEqual(t.q('.tour-pop'), null, 'Concluir fecha');

// bloco fora da tela (abaixo ou acima da dobra): rola até o bloco e o balão caberem juntos, abaixo do topo fixo
for (const top of [1000, 760, -500]) {
    t = boot(); t.$('ctl-card').rect = { top }; t.T.start(); for (let i = 0; i < 3; i++) t.key('ArrowRight');
    assert.strictEqual(t.view().t, 'Controle rápido');
    const y = t.scrolls.reduce((s, o) => s + o.top, 0), r = { top: top - y, bottom: top - y + 100 }, ph = t.q('.tour-pop').offsetHeight + 16;
    assert.ok(r.top >= 114 && r.bottom <= 792 && (r.bottom + ph <= 792 || r.top - ph >= 114), `bloco em ${top}: fora da tela depois de rolar (${JSON.stringify(r)})`);
}
t = boot(); t.T.start(); assert.strictEqual(t.scrolls.length, 0, 'já à vista: não rola');

// 3) Esc fecha e devolve o foco; o menu do perfil fecha ao abrir o tutorial por ele
t = boot(); t.$('tour-btn').focus(); t.$('tour-btn').click(); t.key('Escape');
assert.deepStrictEqual([t.q('.tour-pop'), t.q('.tour-ring'), t.q('.tour-shade'), t.ctx.document.activeElement], [null, null, null, t.$('tour-btn')]);
t = boot(); let toggled = 0; t.$('profile-btn').addEventListener('click', () => { toggled++; t.$('user-menu').hidden = true; });
t.$('user-menu').hidden = false; t.$('tour-menu').click(); assert.ok(toggled === 1 && t.$('user-menu').hidden && t.view().t === 'Saldo total');

// 4) página sem nenhum bloco explicado: avisa em vez de abrir vazio
t = boot(); t.q('.page[data-page="overview"]').hidden = true; t.q('.kpis-top').hidden = true; t.q('.bot-st').hidden = true; t.q('.page[data-page="system"]').hidden = false;
t.T.start(); assert.deepStrictEqual([t.view().t, t.view().next, t.q('.tour-ring').hidden, t.q('.tour-prev').hidden], ['Nada para explicar aqui', 'Fechar', true, true]);
t.q('.tour-next').click(); assert.strictEqual(t.q('.tour-pop'), null);

// 5) Kepi no balão só com a conta em ordem
t = boot(); t.T.start(); assert.ok(t.q('.tour-pop .tour-kepi').hidden);
t = boot({ kepiOk: true }); t.T.start(); const k = t.q('.tour-pop .tour-kepi'); assert.ok(!k.hidden && k.src === 'https://x.test/static/img/kepi-explicando-passos.webp?v=abc');

// 6) convite da 1ª visita: cliente sim, admin não, quem já viu não; espera o que estiver aberto por cima; "Agora não" grava
t = boot(); t.run(); let inv = t.q('.tour-invite');
assert.ok(inv && inv.querySelector('.tour-t').textContent === 'Quer conhecer esta página?' && inv.querySelector('.tour-kepi').hidden);
inv.querySelector('[data-inv="no"]').click(); assert.ok(!t.q('.tour-invite') && t.store['orbe-tour:7'] === '1' && !t.q('.tour-pop'));
t = boot({ kepiOk: true }); t.run(); inv = t.q('.tour-invite'); assert.ok(inv.querySelector('.tour-t').textContent === 'Oi, eu sou o Kepi' && !inv.querySelector('.tour-kepi').hidden);
inv.querySelector('[data-inv="go"]').click(); assert.ok(!t.q('.tour-invite') && t.view().t === 'Saldo total');
for (const o of [{ role: 'admin' }, { seen: true }]) { t = boot(o); t.run(); t.run(); assert.strictEqual(t.q('.tour-invite'), null, JSON.stringify(o)); assert.strictEqual(t.timers.length, 0); }
t = boot({ extra: '<div class="modal" id="m"></div>' }); t.run(); assert.strictEqual(t.q('.tour-invite'), null, 'modal aberto (ex.: escolher a moeda inicial): espera');
t.$('m').hidden = true; t.run(); assert.ok(t.q('.tour-invite'), 'modal fechado: convida');
t = boot(); t.$('state-pill').textContent = 'Carregando'; t.run(); assert.strictEqual(t.q('.tour-invite'), null, 'painel carregando: espera');
t.$('state-pill').textContent = 'Funcionando'; t.run(); assert.ok(t.q('.tour-invite'));
t = boot(); t.run(); t.$('tour-btn').click(); assert.strictEqual(t.q('.tour-invite'), null, 'abrir o tutorial tira o convite');

// convite só no Início: sai ao trocar de página, volta no Início se ficou sem resposta; o texto diz onde reabrir em cada layout
t = boot(); t.run(); assert.ok(t.q('.tour-invite')); t.page('pnl'); assert.strictEqual(t.q('.tour-invite'), null, 'outra página: some na hora');
t.run(); t.run(); assert.ok(!t.q('.tour-invite') && !t.timers.length && !t.store['orbe-tour:7'], 'fora do Início não convida nem conta como visto');
t.page('overview'); t.page('overview'); assert.strictEqual(t.timers.length, 1, 'uma espera por vez'); t.run(); assert.strictEqual(t.body.querySelectorAll('.tour-invite').length, 1, 'de volta ao Início: convida de novo');
t.q('[data-inv="no"]').click(); t.page('pnl'); t.page('overview'); t.run(); assert.strictEqual(t.q('.tour-invite'), null, 'respondido: não volta');
t = boot({ role: 'admin' }); t.page('overview'); assert.strictEqual(t.timers.length, 0, 'admin não recebe nem ao trocar de página');
t = boot(); t.run(); assert.ok(/abrir de novo pelo menu do seu perfil\.$/.test(t.q('.tour-invite .tour-d').textContent));
t = boot({ app: true }); t.run(); assert.ok(/abrir de novo em Mais, Tutorial do Início\.$/.test(t.q('.tour-invite .tour-d').textContent), 'no celular o menu do perfil não existe');
assert.ok(/body:has\(> \.tour-invite\) \{ padding-bottom:\d+px; \}/.test(css), 'folga para rolar os botões do robô para fora do convite');

// 7) template: dica pelo mesmo "i"; as dicas que pedem atenção estão nos blocos certos e dizem a ordem certa
assert.ok(/\{% macro info\(text, tip=''\) %\}.*\{% if tip %\} data-tip="\{\{ tip \}\}"\{% endif %\}/.test(html));
const set = (n) => html.match(new RegExp(`\\{% set ${n} = "([^"]+)" %\\}`))[1];
const swap = set('tip_swap'), close = set('tip_close'), robot = set('tip_robot');
assert.ok(swap.indexOf('toque em Trocar') > 0 && swap.indexOf('toque em Trocar') < swap.indexOf('Drenar') && swap.indexOf('Drenar') < swap.indexOf('espere ela fechar') && swap.indexOf('espere ela fechar') < swap.indexOf('bloqueie') && /Bloquear antes de fechar trava os degraus/.test(swap), 'Trocar (ou Drenar), esperar fechar, só então bloquear');
assert.ok(/não pausa o robô/.test(close) && /pause antes de fechar/.test(close) && !/vende/i.test(close), 'short não se vende: encerra');
assert.ok(/não volta sozinho/.test(robot) && /Sem créditos/.test(robot));
const infoOf = (id) => { const i = html.indexOf(`id="${id}"`); return html.slice(i, html.indexOf('</h2>', i)); };
assert.ok(/também para os degraus/.test(infoOf('ctl-h')) && /nas moedas atuais/.test(infoOf('ctl-h')), 'pausado não faz degraus; moeda inicial pede todas as atuais zeradas');
assert.ok(/, tip_swap\) \}\}/.test(infoOf('legs-h')) && /, tip_robot\) \}\}/.test(infoOf('bot-st-h')) && /tip_close/.test(infoOf('ctl-h')));
assert.ok(/Primeiro toque em Trocar ou Drenar/.test(infoOf('coins-h')) && /bloqueie só depois que ela fechar/.test(infoOf('coins-h')) && /modo Completo; no celular, na aba Posições/.test(infoOf('coins-h')));
assert.ok(/21h no horário de Brasília/.test(html.slice(html.indexOf('id="kpi-pnl"'), html.indexOf('id="kpi-net"'))));
assert.ok(/stop do perfil novo ficar acima do saldo/.test(html) && /sem permissão de saque/.test(infoOf('accounts-h')) && /meses Completos/.test(infoOf('tax-months-h')));
for (const m of html.matchAll(/data-tip="([^"]*)"|data-tour-tip="([^"]*)"/g)) assert.ok((m[1] || m[2]).trim(), 'dica vazia');
// celular: os blocos sem "i" têm texto; o Mais leva ao Início
const tpl = html.split('<template id="app-tpl">')[1];
for (const id of ['app-hero', 'app-robot', 'app-home-pos', 'app-pos', 'app-close-all']) assert.ok(new RegExp(`id="${id}"[^>]*data-tour-title="[^"]+" data-tour-text="[^"]+"`).test(tpl), id);
assert.ok(/data-tour-tip="\{\{ tip_swap \}\}"/.test(tpl) && /id="app-close-all"[^>]*data-tour-tip="\{\{ tip_close \}\}"/.test(tpl) && /window\.orbeTour\.startAt\('overview'\)/.test(mobile));
// entradas e carga: botão no topo, item no menu do perfil, tour.js depois do main.js, CSS entre o balão do "i" (95) e os modais (100)
assert.ok(/id="tour-btn"[^>]*>Tutorial<\/button>/.test(html) && /id="tour-menu">Tutorial desta página</.test(html));
assert.ok(html.indexOf("js/main.js") < html.indexOf("js/tour.js") && html.includes("css/tour.css"));
const z = [...css.matchAll(/z-index:(\d+)/g)].map(m => +m[1]); assert.ok(z.length && z.every(v => v >= 94 && v < 100), z.join());
console.log('tour: ok');
