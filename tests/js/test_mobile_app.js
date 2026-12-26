// Casca de celular (mobile.js + #app-tpl), sem navegador: node tests/js/test_mobile_app.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const web = path.join(__dirname, '../../trading_bot/web'), read = (f) => fs.readFileSync(path.join(web, f), 'utf8');
const html = read('templates/dashboard.html'), js = read('static/js/mobile.js'), main = read('static/js/main.js'), css = read('static/css/mobile-app.css');

// 1) Critério de ativação: o script do <head>, rodado como está
const head = html.match(/<script>(try\{if\(\(matchMedia\('\(pointer: coarse\)'\)[\s\S]*?)<\/script>/)[1];
const mode = (w, h, coarse, saved = null) => { const dataset = {};
    vm.runInNewContext(head, { matchMedia: () => ({ matches: coarse }), navigator: { maxTouchPoints: coarse ? 5 : 0 }, screen: { width: w, height: h }, localStorage: { getItem: () => saved }, document: { documentElement: { dataset } }, Math });
    return Object.keys(dataset).join(); };
for (const [w, h] of [[440, 956], [956, 440], [390, 844], [375, 667]]) assert.strictEqual(mode(w, h, true), 'app', `${w}x${h}`);
for (const [w, h] of [[744, 1133], [820, 1180], [1180, 820]]) assert.strictEqual(mode(w, h, true), '', `tablet ${w}x${h}`);
for (const [w, h] of [[1280, 800], [1440, 900], [400, 800]]) assert.strictEqual(mode(w, h, false), '', `sem toque ${w}x${h}`);
assert.strictEqual(mode(440, 956, true, 'full'), 'appOff', 'quem escolheu a versão completa fica nela');
// fora do celular nada pode mudar: toda regra do CSS é presa ao [data-app] e nada vira container (salto do WebKit)
const flat = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/@font-face[^}]*\}/g, '').replace(/@keyframes app-up[^\n]*/, '').replace(/@media[^{]*\{/g, '');
for (const m of flat.matchAll(/(?:^|[{}])\s*([^{}]+?)\s*\{/g)) assert.ok(/^(:root)?\[data-app\]/.test(m[1]), 'regra sem [data-app]: ' + m[1]);
assert.ok(!/container(-type)?\s*:/.test(css));

// 2) Nada do painel fica inalcançável: toda página tem caminho nas abas ou em Mais, e todo cartão do Início antigo tem destino
const [full, tpl] = html.split('<template id="app-tpl">');
const pages = [...full.matchAll(/<div class="page" data-page="([^"]+)"/g)].map(m => m[1]);
const links = [...tpl.matchAll(/arow\('[^']*', '[^']*', '([^']+)'/g), ...tpl.matchAll(/<a href="#([a-z]+)" data-page=/g)].map(m => m[1]);
for (const n of [...pages, ...[...tpl.matchAll(/<div class="page" data-page="([^"]+)"/g)].map(m => m[1])]) assert.ok(links.includes(n), 'página sem caminho: ' + n);
const moved = vm.runInNewContext('(' + js.match(/const MOVES = (\{[\s\S]*?\});/)[1] + ')'), ids = Object.values(moved).flat();
const overview = full.slice(full.indexOf('<div class="page" data-page="overview"'), full.indexOf('<div class="page" data-page="pnl"'));
const cards = [...overview.matchAll(/<(?:section|details|div)\b[^>]*\bid="([a-z-]+-card)"/g)].map(m => m[1]);
assert.ok(cards.length >= 12, cards.join());
for (const id of cards) assert.ok(ids.includes(id) || ['legs-card', 'perf-card'].includes(id), 'cartão sem destino no celular: ' + id);   // legs = página Posições; perf vai dentro de eqperf-row
for (const a of ['pause', 'resume', 'close_all']) assert.ok(tpl.includes(`data-action="${a}"`), a);
for (const id of [...tpl.matchAll(/arow\('[^']*', '[^']*', '', '([^']+)'/g)].map(m => m[1]).filter(x => x !== 'app-full')) assert.ok(full.includes(`id="${id}"`), 'Mais aponta para ' + id);
assert.ok(/id="app-return" hidden/.test(full) && /setVersion\(false\)/.test(js) && /setVersion\(true\)/.test(js), 'ida e volta entre as versões');
assert.strictEqual(tpl.split('id="app-kepi"').length, 2, 'um ponto só para o mascote');

// 3) Posições e folha: mesma tela para martingale (conta do processo) e ladder (worker); observador sem botão nenhum
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`), isNum = (v) => v !== null && v !== undefined && !isNaN(v);
const legs = [{ symbol: 'SOLUSDT', side: 'LONG', level: 3, max_levels: 9, quantity: 2, avg_price: 100, breakeven_price: 101, tp_price: 102, mark_price: 98, next_add_price: 97, next_add_pnl_usd: -8, stop_price: 80, unrealized_pnl_usd: -5, notional: 196 },
    { symbol: 'SOLUSDT', side: 'SHORT', level: 9, max_levels: 9, quantity: 1, avg_price: 95, breakeven_price: 94, tp_price: 93, mark_price: 98, next_add_price: null, unrealized_pnl_usd: -4 },
    { symbol: '<X>USDT', side: 'LONG', level: 0, max_levels: 9, quantity: 0, next_add_price: 1 }];
const drainSrc = main.match(/function drainButton\(m, sym\) \{[\s\S]*?\n {4}\}/)[0], pnlSrc = main.match(/const legPnlAt = ([^\n]*?);   \/\//)[1];
const block = js.slice(js.indexOf('    let M = null'), js.indexOf('    const SHEETS'));
function screen(key, { observer = false, bot = true, draining = [], blocked = false, paused = false } = {}) {
    const out = {}, el = (id) => (out[id] = out[id] || { classList: {}, querySelector: () => ({}) });
    const live = { summary: { running: true, paused, last_balance: 1000 }, positions: legs.filter(l => l.quantity).map(l => ({ symbol: l.symbol, side: l.side, leverage: 10, roe_percent: -5, unrealized_pnl_percent: -1, margin_usd: 9 })) };
    live[key] = { legs, draining, pairs: { SOLUSDT: {}, '<X>USDT': {} } };
    const legOut = (m, s) => blocked ? 'bloqueada' : (m.draining || []).includes(s) ? 'drenando' : '', mgOf = (l) => l.martingale || l.ladder || {}, accountHasBot = () => bot;
    const drainButton = new Function('legOut', 'accountHasBot', 'observer', 'esc', drainSrc + '; return drainButton;')(legOut, accountHasBot, observer, esc);
    const M = { state: { live, sum: {} }, fmt: new Proxy({}, { get: (_, k) => (v) => isNum(v) ? `${k}:${v}` : '—' }), esc, isNum, cls: (v) => v < 0 ? 'neg' : 'pos', sum: (a) => a.reduce((x, y) => x + y, 0), coinBase: (s) => s.replace('USDT', ''), mgOf, accountHasBot, observer,
        legFlag: () => '', legOut, legPnlAt: eval(pnlSrc), liqCell: () => '—', drainButton, closeCell: (p) => `<span class="pr-close" data-symbol="${esc(p.symbol)}"><button data-close="ask">Fechar</button></span>`, legOrder: () => ['SOLUSDT_LONG', 'SOLUSDT_SHORT'] };
    const f = new Function('$', 'draw', 'document', block + '; return { set(m, s) { M = m; sheet = s; }, pairs, positions, homePositions, coinSheet, rule };')(el, (e, h) => { e.html = h; }, {});
    f.set(M, { sym: 'SOLUSDT' });
    const ps = f.pairs(); f.positions(ps); f.homePositions(ps);
    const long = f.coinSheet()[1]; f.set(M, { sym: 'SOLUSDT', side: 'SHORT' });
    return { pos: out['app-pos'].html, home: out['app-home-pos'].html, long, short: f.coinSheet()[1] };
}
const own = screen('martingale');
assert.deepStrictEqual(screen('ladder'), own, 'conta de worker e conta principal: mesma tela');
assert.ok(/Degrau <b>3<\/b> de 9/.test(own.pos) && /aguardando entrada/.test(own.pos) && !own.pos.includes('<X>'), 'degrau, lado sem posição e texto escapado');
assert.ok(/Short no degrau 9 de 9/.test(own.home) && !own.home.includes('&#60;X'), 'Início resume só o que está aberto, pelo degrau mais fundo');
assert.ok(own.long.includes('data-drain="SOLUSDT" data-on="1"') && own.long.includes('data-close="ask"'), 'dono: Drenar e Fechar');
assert.ok(own.long.includes('money:-42'), 'perda no stop sai do empate (legPnlAt), como na régua do computador');
assert.ok(/Degrau 4/.test(own.long) && !/robô reforça/.test(own.short) && /<b>Teto<\/b>/.test(own.pos), 'último degrau não promete outro');
assert.ok(screen('ladder', { draining: ['SOLUSDT'] }).long.includes('data-on="0"'), 'drenando: o botão vira Manter');
// o texto segue o motor: drenada continua os degraus até o limite, fecha no alvo e não reabre; bloqueada e pausado não fazem degrau
const hint = (h) => h.match(/<p class="hint">([^<]*)/)[1], drained = screen('ladder', { draining: ['SOLUSDT'] }), blk = screen('ladder', { blocked: true }), paused = screen('ladder', { paused: true });
assert.strictEqual(hint(own.short), 'Drenar: continua os degraus até o limite da conta, fecha no alvo e não reabre. Fechar: sai agora do Short, a mercado.');
assert.strictEqual(hint(drained.long), 'Drenando: continua os degraus até o limite da conta, fecha no alvo e não reabre. Manter: volta a operar normalmente. Fechar: sai agora do Long, a mercado.');
assert.ok(/Degrau 4/.test(drained.long) && /robô reforça aqui/.test(drained.long), 'drenada mostra o próximo degrau');
assert.strictEqual(hint(blk.long), 'Moeda bloqueada: não faz novos degraus, fecha no alvo e não reabre. Fechar: sai agora do Long, a mercado.');
for (const [s, why] of [[blk, 'moeda bloqueada'], [paused, 'robô pausado']]) assert.ok(!/Degrau 4|robô reforça/.test(s.long) && s.pos.includes(`<b>—</b><small>${why}</small>`), why);
assert.ok(!/aos poucos/.test(js + tpl), 'drenar não é sair aos poucos');
for (const o of [{ observer: true }, { bot: false }]) for (const k of ['martingale', 'ladder']) { const s = screen(k, o); assert.ok(!/data-drain|data-close/.test(s.long + s.short + s.pos + s.home), 'sem ação para ' + JSON.stringify(o)); }
assert.ok(/if \(!own\) document\.querySelectorAll\('#app-robot button, #app-close-all'\)\.forEach\(b => b\.remove\(\)\)/.test(js), 'Pausar/Retomar/Fechar tudo saem do DOM para quem só observa');
console.log('mobile-app: ok');
