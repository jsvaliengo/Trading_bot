// Casca de celular (mobile.js + #app-tpl), sem navegador: node tests/js/test_mobile_app.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const web = path.join(__dirname, '../../trading_bot/web'), read = (f) => fs.readFileSync(path.join(web, f), 'utf8');
const html = read('templates/dashboard.html'), js = read('static/js/mobile.js'), main = read('static/js/main.js'), css = read('static/css/mobile-app.css');

// 1) Critério de ativação: o script do <head>, rodado como está
const head = html.match(/<script>(try\{if\(\(matchMedia\('\(pointer: coarse\)'\)[\s\S]*?)<\/script>/)[1];
const mode = (w, h, coarse, saved = null) => { const dataset = {};
    vm.runInNewContext(head, { matchMedia: () => ({ matches: coarse }), navigator: { maxTouchPoints: coarse ? 5 : 0 }, screen: { width: w, height: h }, localStorage: { getItem: () => saved }, document: { documentElement: { dataset } }, Math });
    return Object.keys(dataset).filter(k => k !== 'kepi').join(); };
for (const [w, h] of [[440, 956], [956, 440], [390, 844], [375, 667]]) assert.strictEqual(mode(w, h, true), 'app', `${w}x${h}`);
for (const [w, h] of [[744, 1133], [820, 1180], [1180, 820]]) assert.strictEqual(mode(w, h, true), '', `tablet ${w}x${h}`);
for (const [w, h] of [[1280, 800], [1440, 900], [400, 800]]) assert.strictEqual(mode(w, h, false), '', `sem toque ${w}x${h}`);
assert.strictEqual(mode(440, 956, true, 'full'), 'appOff', 'quem escolheu a versão completa fica nela');
// fora do celular nada pode mudar: toda regra do CSS é presa ao [data-app] e nada vira container (salto do WebKit)
const flat = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/@font-face[^}]*\}/g, '').replace(/@keyframes app-up[^\n]*/, '').replace(/@(media|supports)[^{]*\{/g, '');
for (const m of flat.matchAll(/(?:^|[{}])\s*([^{}]+?)\s*\{/g)) assert.ok(/^(:root)?\[data-app\]/.test(m[1]), 'regra sem [data-app]: ' + m[1]);
assert.ok(!/container(-type)?\s*:/.test(css));
// iOS 26+ desfoca o topo da página: todo recuo do topo passa por --app-sat, que desvia do efeito
assert.strictEqual((css + read('static/css/mobile-flow.css')).split('\n').filter(l => l.includes('safe-area-inset-top') && !l.includes('--app-sat:')).length, 0, 'recuo do topo fora do --app-sat');

// 2) Nada do painel fica inalcançável: toda página tem caminho nas abas ou em Mais, e todo cartão do Início antigo tem destino
const [full, tpl] = html.split('<template id="app-tpl">');
const pages = [...full.matchAll(/<div class="page" data-page="([^"]+)"/g)].map(m => m[1]);
const links = [...tpl.matchAll(/arow\('[^']*', '[^']*', '([^']+)'/g), ...tpl.matchAll(/<a href="#([a-z]+)" data-page=/g)].map(m => m[1]);
for (const n of [...pages, ...[...tpl.matchAll(/<div class="page" data-page="([^"]+)"/g)].map(m => m[1])]) assert.ok(links.includes(n), 'página sem caminho: ' + n);
const moved = vm.runInNewContext('(' + js.match(/const MOVES = (\{[\s\S]*?\});/)[1] + ')'), ids = Object.values(moved).flat();
const overview = full.slice(full.indexOf('<div class="page" data-page="overview"'), full.indexOf('<div class="page" data-page="pnl"'));
const cards = [...overview.matchAll(/<(?:section|details|div)\b[^>]*\bid="([a-z-]+-card)"/g)].map(m => m[1]);
assert.ok(cards.length >= 12, cards.join());
for (const id of cards) assert.ok(ids.includes(id) || ['legs-card', 'perf-card', 'start-card'].includes(id), 'cartão sem destino no celular: ' + id);   // legs = página Posições; perf vai dentro de eqperf-row; start tem a tela própria (#passos)
for (const a of ['pause', 'resume', 'close_all']) assert.ok(tpl.includes(`data-action="${a}"`), a);
for (const id of [...tpl.matchAll(/arow\('[^']*', '[^']*', '', '([^']+)'/g)].map(m => m[1]).filter(x => !['app-full', 'tour'].includes(x))) assert.ok(full.includes(`id="${id}"`), 'Mais aponta para ' + id);
assert.ok(/'Tutorial do Início', '', 'tour'/.test(tpl) && /appClick === 'tour'\) \{ if \(window\.orbeTour\) window\.orbeTour\.startAt\('overview'\)/.test(js), 'Tutorial do Início: vai ao Início e abre o tutorial lá');
assert.ok(/id="app-return" hidden/.test(full) && /setVersion\(false\)/.test(js) && /setVersion\(true\)/.test(js), 'ida e volta entre as versões');
assert.ok(/<img id="app-kepi" alt="" width="56" height="56" hidden>/.test(tpl), 'tamanho fixo');

// 3) Posições e folha: mesma tela para martingale (conta do processo) e ladder (worker); observador sem botão nenhum
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`), isNum = (v) => v !== null && v !== undefined && !isNaN(v);
const legs = [{ symbol: 'SOLUSDT', side: 'LONG', level: 3, max_levels: 9, quantity: 2, avg_price: 100, breakeven_price: 101, tp_price: 102, mark_price: 98, next_add_price: 97, next_add_pnl_usd: -8, tp_pct: 4.08, tp_pnl_usd: 1.8, stop_price: 80, unrealized_pnl_usd: -5, notional: 196 },
    { symbol: 'SOLUSDT', side: 'SHORT', level: 9, max_levels: 9, quantity: 1, avg_price: 95, breakeven_price: 94, tp_price: 93, mark_price: 98, next_add_price: null, unrealized_pnl_usd: -4 },
    { symbol: '<X>USDT', side: 'LONG', level: 0, max_levels: 9, quantity: 0, next_add_price: 1 }];
// Trocar/Drenar e o aviso de vaga reservada: o código de verdade do main.js, igual ao do computador
const exitSrc = main.slice(main.indexOf('    const swapOf = '), main.indexOf('    // Liquidação só informa quando está perto')), pnlSrc = main.match(/const legPnlAt = ([^\n]*?);   \/\//)[1];
// a regra do Kepi é a do kepi.js de verdade
const kepiWin = {}; vm.runInNewContext(read('static/js/kepi.js'), { window: kepiWin, URL, document: { currentScript: { src: 'https://x.test/static/js/kepi.js?v=abc' }, documentElement: { dataset: { app: '' } } } });
const block = js.slice(js.indexOf('    let M = null'), js.indexOf('    const SHEETS'));
function screen(key, { observer = false, bot = true, draining = [], blocked = false, paused = false, swaps = [] } = {}) {
    const out = {}, el = (id) => (out[id] = out[id] || { classList: {}, querySelector: () => ({}) });
    const live = { summary: { running: true, paused, last_balance: 1000 }, positions: legs.filter(l => l.quantity).map(l => ({ symbol: l.symbol, side: l.side, leverage: 10, roe_percent: -5, unrealized_pnl_percent: -1, margin_usd: 9 })) };
    live[key] = { legs, draining, swaps, pairs: { SOLUSDT: {}, '<X>USDT': {} } };
    const legOut = (m, s) => blocked ? 'bloqueada' : (m.draining || []).includes(s) ? 'drenando' : '', mgOf = (l) => l.martingale || l.ladder || {}, accountHasBot = () => bot;
    const coinBase = (s) => s.replace('USDT', ''), exits = new Function('legOut', 'accountHasBot', 'observer', 'esc', 'coinBase', exitSrc + '; return { swapOf, exitButtons, exitBar, swapNotes };')(legOut, accountHasBot, observer, esc, coinBase);
    const M = { state: { live, sum: {} }, fmt: new Proxy({}, { get: (_, k) => (v) => isNum(v) ? `${k}:${v}` : '—' }), esc, isNum, cls: (v) => v < 0 ? 'neg' : 'pos', sum: (a) => a.reduce((x, y) => x + y, 0), coinBase, mgOf, accountHasBot, observer,
        legFlag: () => '', legOut, legPnlAt: eval(pnlSrc), liqCell: () => '—', ...exits, closeCell: (p) => `<span class="pr-close" data-symbol="${esc(p.symbol)}"><button data-close="ask">Fechar</button></span>`, legOrder: () => ['SOLUSDT_LONG', 'SOLUSDT_SHORT'] };
    const f = new Function('$', 'draw', 'document', 'KEPI', block + '; return { set(m, s) { M = m; sheet = s; }, pairs, positions, homePositions, coinSheet, rule };')(el, (e, h) => { e.html = h; }, { body: { dataset: {} } }, kepiWin.orbeKepi);
    f.set(M, { sym: 'SOLUSDT' });
    const ps = f.pairs(); f.positions(ps); f.homePositions(ps);
    const long = f.coinSheet()[1]; f.set(M, { sym: 'SOLUSDT', side: 'SHORT' });
    return { pos: out['app-pos'].html, home: out['app-home-pos'].html, long, short: f.coinSheet()[1], bar: exits.exitBar(live[key], 'SOLUSDT') };
}
const own = screen('martingale');
assert.deepStrictEqual(screen('ladder'), own, 'conta de worker e conta principal: mesma tela');
assert.ok(/Degrau <b>3<\/b> de 9/.test(own.pos) && /aguardando entrada/.test(own.pos) && !own.pos.includes('<X>'), 'degrau, lado sem posição e texto escapado');
assert.ok(/Short no degrau 9 de 9/.test(own.home) && !own.home.includes('&#60;X'), 'Início resume só o que está aberto, pelo degrau mais fundo');
// resultado no alvo: o mesmo tp_pnl_usd do computador; sem ele (Short) a coluna fica só com o preço
assert.deepStrictEqual([...own.pos.matchAll(/<em>Alvo<\/em>(.*?)<\/span>/g)].map(m => m[1]), ['<b>price:102</b><small>falta pct:4.08</small><small class=" pos">money:1.8</small>', '<b>price:93</b>']);
assert.ok(own.long.includes('data-swap="SOLUSDT"') && own.long.includes('data-drain="SOLUSDT" data-on="1"') && own.long.includes('data-close="ask"'), 'dono: Trocar, Drenar e Fechar');
assert.ok(own.long.includes('money:-42'), 'perda no stop sai do empate (legPnlAt), como na régua do computador');
assert.ok(/Degrau 4/.test(own.long) && !/robô reforça/.test(own.short) && /<b>Teto<\/b>/.test(own.pos), 'último degrau não promete outro');
assert.ok(screen('ladder', { draining: ['SOLUSDT'] }).long.includes('data-on="0"'), 'drenando: o botão vira Manter');
// o texto segue o motor: drenada continua os degraus até o limite, fecha no alvo e descansa algumas horas; bloqueada e pausado não fazem degrau
const hint = (h) => h.match(/<p class="hint">([^<]*)/)[1], drained = screen('ladder', { draining: ['SOLUSDT'] }), blk = screen('ladder', { blocked: true }), paused = screen('ladder', { paused: true });
assert.strictEqual(hint(own.short), 'Trocar e Drenar: continua os degraus até o limite da conta e fecha no alvo. Em Trocar você escolhe a próxima moeda; em Drenar, o ranking. Fechar: sai agora do Short, a mercado.');
assert.strictEqual(hint(drained.long), 'Drenando: continua os degraus até o limite da conta, fecha no alvo e fica de fora por algumas horas. Manter: volta a operar normalmente. Fechar: sai agora do Long, a mercado.');
assert.ok(/Degrau 4/.test(drained.long) && /robô reforça aqui/.test(drained.long), 'drenada mostra o próximo degrau');
assert.strictEqual(hint(blk.long), 'Moeda bloqueada: não faz novos degraus, fecha no alvo e não reabre. Fechar: sai agora do Long, a mercado.');
for (const [s, why] of [[blk, 'moeda bloqueada'], [paused, 'robô pausado']]) assert.ok(!/Degrau 4|robô reforça/.test(s.long) && s.pos.includes(`<b>—</b><small>${why}</small>`), why);
assert.ok(!/aos poucos/.test(js + tpl), 'drenar não é sair aos poucos');
for (const o of [{ observer: true }, { bot: false }]) for (const k of ['martingale', 'ladder']) { const s = screen(k, o); assert.ok(!/data-drain|data-swap|data-close/.test(s.long + s.short + s.pos + s.home + s.bar), 'sem ação para ' + JSON.stringify(o)); }
// Trocar: a folha e a faixa do computador dizem o destino; Drenar vira Cancelar. Bloqueada só deixa cancelar o que já foi pedido
const labels = (h) => [...h.matchAll(/data-(?:swap|drain)="[^>]*>(?:<svg[\s\S]*?<\/svg>)?([^<]+)<\/button>/g)].map(x => x[1]);
const to = [{ from: 'SOLUSDT', to: '<E>USDT', wait: '' }], sw = screen('ladder', { draining: ['SOLUSDT'], swaps: to });
assert.deepStrictEqual([own, drained, sw, blk, screen('ladder', { blocked: true, swaps: to })].map(s => labels(s.bar)), [['Trocar', 'Drenar'], ['Trocar', 'Manter'], ['Mudar', 'Cancelar'], [], ['Cancelar']]);
assert.deepStrictEqual(labels(sw.long), ['Mudar', 'Cancelar']);
assert.ok(sw.bar.includes('Trocando SOL por &#60;E&#62;') && sw.pos.includes('<span class="app-bd">→ &#60;E&#62;</span>') && !(sw.bar + sw.pos + sw.long).includes('<E>'), 'destino à vista e escapado');
assert.strictEqual(hint(sw.long), 'Trocando por &#60;E&#62;: continua os degraus até o limite da conta, fecha no alvo e só então &#60;E&#62; entra. Cancelar: desfaz a troca e volta a operar normalmente. Fechar: sai agora do Long, a mercado.');
// a antiga já fechou e a escolhida não pôde entrar: aviso no topo, com o motivo e os dois botões; enquanto a antiga está aberta, nada
const stuck = screen('ladder', { swaps: [{ from: 'ADAUSDT', to: 'ETHUSDT', wait: 'está bloqueada <na> página Moedas' }] });
assert.ok(/^<div class="swap-note"/.test(stuck.pos) && /ETH ainda não entrou:<\/b> está bloqueada &#60;na&#62; página Moedas\. ADA já fechou/.test(stuck.pos), 'aviso de vaga reservada');
assert.deepStrictEqual(labels(stuck.pos), ['Mudar', 'Cancelar']);
assert.ok(!sw.pos.includes('swap-note') && !own.pos.includes('swap-note'));
assert.ok(/if \(!own\) document\.querySelectorAll\('#app-robot button, #app-close-all'\)\.forEach\(b => b\.remove\(\)\)/.test(js), 'Pausar/Retomar/Fechar tudo saem do DOM para quem só observa');

// 4) Kepi (nome e imagem) por estado: [cartão do Início, Controle do robô, "Nenhuma posição aberta"]; '' = sem imagem
const stopTrade = [{ exit_time: '2026-12-24T10:00:00Z', close_reason: 'Stop de portfólio' }, { exit_time: '2026-12-23T10:00:00Z', close_reason: 'Take Profit' }];
function kepi({ sum = {}, live = {}, hist = { recent_trades: [] }, bot = true, body = {} } = {}) {
    const out = {}, el = (id) => (out[id] = out[id] || { classList: {}, querySelector: () => ({}) });
    const l = { summary: { running: true }, stop: { effective: true }, credits: { exhausted: false }, ...live };
    const M = { state: { live: l, hist, sum: { stale: false, robot: 'on', level: 'ok', lastClose: 0, ...sum } }, fmt: { ago: () => 'x' }, esc, accountHasBot: () => bot, observer: false, stopOf: (x) => x.stop || null };
    const f = new Function('$', 'draw', 'document', 'KEPI', block + '; return { set(m) { M = m; }, robot, empty };')(el, (e, h) => { e.html = h; }, { body: { dataset: body } }, kepiWin.orbeKepi);
    f.set(M); f.robot(); const empty = f.empty(), all = [out['app-robot-t'].html, out['app-kepi-b'].html, empty].join(' ');
    const name = (s) => (String(s || '').match(/img\/kepi-([a-z-]+)\.webp\?v=abc/) || [, ''])[1];
    assert.strictEqual(out['app-kepi-b'].hidden, !out['app-kepi-b'].html);
    for (const t of all.match(/<img[^>]*>/g) || []) assert.ok(/alt="" width="176" height="176"/.test(t), t);
    return { img: [out['app-kepi'].hidden ? '' : name(out['app-kepi'].src), name(out['app-kepi-b'].html), name(empty)], named: /Kepi/.test(all), empty, card: out['app-robot-t'].html };
}
const PAUSED = { sum: { robot: 'paused' }, live: { summary: { running: true, paused: true } } }, NONE = ['', '', ''];
assert.deepStrictEqual(kepi().img, ['trabalhando-cartao', 'trabalhando-folha', 'esperando-folha']);
assert.deepStrictEqual(kepi(PAUSED).img, ['pausado-cartao', 'pausado-folha', 'pausado-folha']);
assert.deepStrictEqual(kepi({ live: { blocked_all: true } }).img, ['trabalhando-cartao', 'trabalhando-folha', ''], 'tudo bloqueado: não está procurando entrada');
assert.deepStrictEqual(kepi({ sum: { level: 'warn' } }).img[0], 'trabalhando-cartao', 'atenção ainda não é risco alto');
assert.deepStrictEqual(kepi({ sum: { robot: 'defensive' }, live: { breaker: { active: true } } }).img, NONE, 'defensivo: sem imagem');
for (const [why, o] of Object.entries({
    'stop ausente': { live: { stop: null } }, 'stop sem efeito': { live: { stop: { effective: false } } }, 'risco alto ou margem apertada': { sum: { level: 'bad' } },
    'dado velho': { sum: { stale: true, level: 'off' } }, 'robô parado': { sum: { robot: 'stopped' }, live: { summary: { running: false } } }, 'sem créditos': { live: { credits: { exhausted: true, notice: 'blocked' } } },
    'créditos zerados pelo assistente': { live: { credits: { exhausted: true, notice: 'empty' } } }, 'só leitura': { sum: { robot: 'watch' }, bot: false }, 'resumo ainda não calculado': { sum: { robot: undefined } },
    'pausado por queda (motivo)': { ...PAUSED, live: { ...PAUSED.live, health: { paused_reason: 'drawdown ≥ 20% do pico' } } }, 'pausado pelo stop de portfólio': { ...PAUSED, live: { ...PAUSED.live, health: { paused_reason: 'pausa manual (dashboard ou Telegram)' } }, hist: { recent_trades: stopTrade } },
    'pausado, histórico não chegou': { ...PAUSED, hist: null }, 'pausado sem stop': { ...PAUSED, live: { ...PAUSED.live, stop: null } } })) {
    const k = kepi(o); assert.deepStrictEqual(k.img, NONE, why); assert.strictEqual(k.named, false, 'nome: ' + why);
}
assert.deepStrictEqual(kepi({ ...PAUSED, hist: { recent_trades: [{ exit_time: '2026-12-25T10:00:00Z', close_reason: 'Take Profit' }, ...stopTrade] } }).img[0], 'pausado-cartao', 'stop antigo, já superado');
assert.ok(/robô está parado/.test(kepi({ sum: { robot: 'stopped' }, live: { summary: { running: false } } }).empty) && /Sem dados novos/.test(kepi({ sum: { stale: true } }).empty));
// cliente no meio dos primeiros passos: nem "só leitura" nem "avise o operador"; conta de quem só acompanha e robô que parou de verdade seguem como eram
const DOWN = { sum: { robot: 'stopped' }, live: { summary: { running: false } } }, MINE = { bot: false, sum: { robot: 'watch' }, body: { accountId: '1' } };
let c1 = kepi(MINE); assert.ok(/Robô ainda não liberado/.test(c1.card) && /primeiros passos/.test(c1.card) && /ainda não foi ligado/.test(c1.empty) && !/acompanhamento/.test(c1.card + c1.empty));
c1 = kepi({ ...DOWN, live: { ...DOWN.live, start_coin: { needed: true } } }); assert.ok(/Robô ainda não liberado/.test(c1.card) && !/Avise/.test(c1.card + c1.empty));
assert.ok(/Avise o operador/.test(kepi(DOWN).card)); c1 = kepi({ ...MINE, body: { accountId: '1', role: 'admin' } }); assert.ok(/só para acompanhamento/.test(c1.card) && /só para acompanhamento/.test(c1.empty));
assert.ok(!/kepi/i.test(own.long + own.short + drained.long), 'nem na folha de Fechar e Drenar');
assert.ok(/body:has\(\.modal:not\(\[hidden\]\)\) #app-kepi-b \{ visibility:hidden/.test(css), 'nem atrás da confirmação de Fechar tudo');
const imgs = fs.readdirSync(path.join(web, 'static/img')).sort();
assert.deepStrictEqual(imgs, ['acenando-abertura', 'esperando-cartao', 'esperando-folha', 'explicando-passos', 'pausado-cartao', 'pausado-folha', 'trabalhando-cartao', 'trabalhando-folha'].map(n => `kepi-${n}.webp`), 'só os WebP usados');

// 5) Cartão de saldo: ganho verde, perda vermelha, zero e sem dado na cor do cartão; tons legíveis no âmbar (4,5:1)
const cls = new Function('fmt', ['sgn', 'clsN', 'cls'].map(n => main.match(new RegExp(`const ${n} = [^\\n]*\\n`))[0]).join('') + 'return cls;')({ cur: (v) => v });
function hero(daily_pnl, net) {
    const out = {}, M = { state: { live: { summary: { last_balance: 90, daily_pnl } }, sum: {} }, fmt: new Proxy({}, { get: (_, k) => (v) => isNum(v) ? `${k}:${v}` : '—' }), esc, isNum, cls, stopOf: () => null, stopSay: () => ({ kind: 'none', head: 'Ainda sem dados do stop' }), stopRoom: () => null, netOf: () => net };
    const f = new Function('$', 'draw', 'document', 'KEPI', block + '; return { set(m) { M = m; }, hero };')((id) => (out[id] = out[id] || {}), (e, h) => { e.html = h; }, {}, kepiWin.orbeKepi);
    f.set(M); f.hero(); return [...out['app-hero'].html.matchAll(/<\/span><b class="([^"]*)">([^<]*)<\/b><\/div>/g)].map(m => [m[1].trim(), m[2]]);
}
assert.deepStrictEqual(hero(2.15, -14.3), [['pos', 'money:2.15'], ['neg', 'money:-14.3']]);
assert.deepStrictEqual(hero(0, null), [['', 'money:0'], ['', '—']]);
const lum = (h) => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255).map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4).reduce((a, c, i) => a + c * [.2126, .7152, .0722][i], 0);
const amber = css.match(/\.app-hero \{[^}]*background:(#\w{6})/)[1];
for (const k of ['pos', 'neg']) assert.ok((lum(amber) + .05) / (lum(css.match(new RegExp(`\\.app-hero \\.two \\.${k} \\{ color:(#\\w{6})`))[1]) + .05) >= 4.5, 'contraste de ' + k);
// 6) Topo inteiro do Início: saldo colado no cabeçalho e fora do .wrap (avisos vêm depois), âmbar também no <body> (é a cor que o iPhone
//    usa atrás da barra de status e ao puxar a tela) e os estados do robô legíveis na pílula clara (4,5:1)
assert.ok(/main\.prepend\(el\('app-head'\), el\('app-hero'\)\)/.test(js) && /\$\('app-hero'\)\.addEventListener\('click'/.test(js), 'a faixa do stop segue abrindo a Saúde da banca');
const home = '\\[data-app\\] body\\[data-page-now="overview"\\]';
for (const s of [':not\\(.*\\)', ' \\.app-head']) assert.strictEqual(css.match(new RegExp(home + s + ' \\{ background:(#\\w{6})'))[1], amber, 'mesmo âmbar em' + s);
const pill = css.match(new RegExp(home + ' \\.app-pill \\{([^}]*)'))[1], bg = pill.match(/background:(#\w{6})/)[1];
for (const [k, c] of [...pill.matchAll(/--([\w-]+):(#\w{6})/g)].map(m => [m[1], m[2]])) assert.ok((lum(bg) + .05) / (lum(c) + .05) >= 4.5, 'contraste da pílula: ' + k);
console.log('mobile-app: ok');
