// Toda conta do martingale mostra os mesmos cartões: o runner do processo entrega `martingale`, worker e só leitura entregam
// `ladder`. Roda o renderLive de verdade com os ids do template (DOM falso). node tests/js/test_account_cards.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const web = path.join(__dirname, '../../trading_bot/web');
const main = fs.readFileSync(path.join(web, 'static/js/main.js'), 'utf8');
const html = fs.readFileSync(path.join(web, 'templates/dashboard.html'), 'utf8');
const fn = (n) => main.match(new RegExp(`    function ${n}\\([\\s\\S]+?\\n    }\\n`))[0];
const konst = (n) => main.match(new RegExp(`    const ${n} = [^\\n]+\\n`))[0];
const src = ['renderLive', 'renderMartingale', 'renderRing', 'renderOverview', 'renderOvSyms', 'renderCtl', 'renderGauge', 'orbitGauge', 'stopSay', 'renderSummary', 'botStatus', 'renderBotStatus'].map(fn).join('')
    + ['mgOf', 'activePairs', 'ovChartSyms', 'SUM_LEVELS', 'stopOf', 'stopLimit', 'orbPt', 'orbFrac', 'orbLevel', 'ORB_LABEL'].map(konst).join('')
    + (main.includes('const stopRoom = ') ? konst('stopRoom') : '') + 'const ORB_C = 170, ORB_R = 150;';
const isNum = (v) => typeof v === 'number' && isFinite(v);

// Cartões antigos (Donchian) que a conta do processo troca pela página P&L: os únicos que podem diferir, e só sobrando
const LEGACY = ['ft-card', 'rdist-row', 'trades-card'];

function screen(live, { orbita = true, hasBot = true, over = {} } = {}) {
    const els = {};
    for (const [tag, id] of html.matchAll(/<[a-z][^>]*\sid="([\w-]+)"[^>]*>/g)) {
        els[id] = { id, hidden: /\shidden[\s>]/.test(tag), mg: /class="[^"]*\bmg-only\b/.test(tag), textContent: '', innerHTML: '', className: { baseVal: '' }, style: { setProperty() {} },
            options: [], classList: { toggle() {} }, dataset: {}, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, appendChild() {}, querySelectorAll: () => [] };
    }
    const money = (v) => isNum(v) ? '$' + v.toFixed(2) : '—';
    const known = {
        $: (id) => els[id] || assert.fail(`#${id} não existe no template`), $$: (sel) => sel === '.mg-only' ? Object.values(els).filter(e => e.mg) : [],
        state: { live, hist: null }, ov: { sym: null }, ORBITA: orbita, observer: false, isNum, accountHasBot: () => hasBot,
        fmt: { money, pct: (v, d) => isNum(v) ? v.toFixed(d) + '%' : '—', flat: String, num: (v, d) => v.toFixed(d) },
        money0: (v) => '$' + Math.round(v), esc: String, coinBase: (s) => String(s).replace(/USDT$/, ''), coinColor: () => '', sum: (a) => a.reduce((x, y) => x + y, 0),
        blockedCoins: () => new Set(), closing: new Set(), watchSyms: () => [], miniSyms: () => [], steady: (_, rows) => rows, APP: null, KEPI: null, legsLast: null, ringSel: null, ringHover: null, ringData: null,
        RING_GAP: 4, RING_CR: 4, RING_RO: 147, RING_RI: 121, RING_COLORS: 5,
        setTile: (id, v, foot) => { els[id].textContent = v; els[id].foot = foot; }, pl: (n, one) => `${n} ${one}`, ...over,
    };
    // o resto do main.js (gráficos, tabelas, KPIs) vira função vazia: aqui só interessam os cartões
    const scope = new Proxy(known, { has: (t, k) => k in t || (typeof k === 'string' && !(k in globalThis) && k !== 'live'), get: (t, k) => k in t ? t[k] : k === Symbol.unscopables ? undefined : () => '' });
    new Function('scope', 'live', `with (scope) { ${src} renderLive(live); renderSummary(); }`)(scope, live);
    const text = (id) => els[id].innerHTML || els[id].textContent;
    return { visible: Object.values(els).filter(e => !e.hidden).map(e => e.id), text, els };
}

const legs = [{ symbol: 'ADAUSDT', side: 'LONG', quantity: 100, mark_price: 0.5, level: 3, max_levels: 9, unrealized_pnl_usd: -1 }];
const escada = { pairs: { ADAUSDT: {} }, legs, draining: [], peak_equity: 110, portfolio_stops: 0, params: { leverage: 20, first_order_usdt: 5, double_first: true } };
const ok25 = { effective: true, rule: 'pct', peak_usd: 110, limit_usd: 27.5, floor_usd: 82.5, limit_pct: 25, room_usd: 17.5 };
const none = { effective: false, rule: 'usd', peak_usd: 110, limit_usd: 300, floor_usd: null, limit_pct: null, room_usd: null };
const live = (extra) => ({ summary: { last_balance: 100, running: true, paused: false }, positions: [{ symbol: 'ADAUSDT', side: 'LONG' }],
    forward_test: { drawdown_pct: 9.09 }, sheet: { rows: [['1', 90]], current: 0 }, stop: ok25, breaker: {}, martingale: null, ladder: null, ...extra });
const cards = ['gauge-v', 'gauge-l', 'gauge-legend', 'st-stop', 'ctl-lev', 'ctl-first', 'ctl-stop', 'ctl-band', 'bot-st-coins', 'ring-list'];   // moedas: nos fatos do cartão do robô

for (const orbita of [true, false]) {
    for (const stop of [ok25, none, null]) {
        const own = screen(live({ stop, martingale: escada }), { orbita });
        const worker = screen(live({ stop, ladder: escada }), { orbita });
        assert.deepStrictEqual(worker.visible.filter(id => !LEGACY.includes(id)), own.visible, 'conta com `ladder` tem os mesmos cartões da conta com `martingale`');
        for (const id of ['gauge-card', 'ctl-card', 'watch-card', 'legs-card', 'pulse-card', 'ov-chart-card', 'ring-card', 'tile-stop']) assert.ok(worker.visible.includes(id), id);
        for (const id of cards) assert.strictEqual(worker.text(id), own.text(id), id);
        assert.strictEqual(worker.els['st-stop'].foot, own.els['st-stop'].foot);
    }
}
// números da própria conta: quanto o saldo pode cair até o stop = (saldo − piso) ÷ saldo; na Órbita o stop está na ponta do anel, na Mesa na legenda
let t = screen(live({ ladder: escada }));
assert.strictEqual(t.text('gauge-v'), '17.5%');
assert.ok(t.text('gauge-legend').includes('$110.00') && !t.text('gauge-legend').includes('$82.50') && t.text('orb-stop') === 'Stop $82.50');
assert.ok(screen(live({ ladder: escada }), { orbita: false }).text('gauge-legend').includes('$82.50'));
t = screen(live({ stop: none, ladder: escada }));
assert.deepStrictEqual([t.text('gauge-v'), t.text('gauge-l'), t.text('orb-stop')], ['—', 'Stop sem efeito', 'Stop sem efeito']);
// só leitura, sem robô nem dado do stop: o cartão fica, com "—" e sem o ponto no pico; Controle rápido não faz sentido sem robô
t = screen(live({ stop: null, forward_test: {}, ladder: { pairs: {}, legs: [] } }), { hasBot: false });
assert.ok(t.visible.includes('gauge-card') && !t.visible.includes('ctl-card'));
assert.deepStrictEqual([t.text('gauge-v'), t.text('gauge-l'), t.text('orb-stop'), t.els['orb-sat'].style.display], ['—', '—', 'Stop —', 'none']);
// estado do robô no anel: texto e bolinha na mesma cor (aviso pausado, erro parado, neutro sem robô), só o robô rodando fica verde
const css = fs.readFileSync(path.join(web, 'static/css/orbita.css'), 'utf8');
for (const [summary, hasBot, tone, label, color] of [[{ running: true, paused: true }, true, 'warn', 'Robô pausado', '--warn'], [{ running: false, paused: false }, true, 'bad', 'Robô parado', '--bad'],
    [{ running: true, paused: false }, true, 'ok', 'Robô funcionando', null], [{}, false, 'off', 'Conta só para acompanhamento', '--text-muted']]) {
    t = screen(live({ ladder: escada, summary: { last_balance: 100, ...summary } }), { hasBot });
    assert.deepStrictEqual([t.els['orb-robot-p'].className, t.text('orb-robot')], ['orb-robot ' + tone, label]);
    if (color) assert.ok(css.includes(`.orb-robot.${tone} span { color:var(${color}); }`), tone);
}
// Resumo de agora: o quadro de risco diz o stop com os textos do stopSay (sem efeito, disparado); quando outro item está pior, o disparo não some
const fell = { KEPI: { byStop: () => true, ctx: () => ({}), web() {} }, riskLv: { 'rk-margin-m': 'hot' } }, paused = { last_balance: 100, running: true, paused: true };
t = screen(live({ stop: none, ladder: escada }));
assert.ok(/O stop não protege esta conta\. O stop só dispararia com uma perda de \$300, maior que o saldo/.test(t.text('sum-lines').replace(/\u00a0/g, ' ')) && t.text('sum-verdict-t') === 'Risco alto');
t = screen(live({ ladder: escada, summary: paused }), { over: fell });
assert.ok(/O stop disparou\. O robô está pausado, mas ainda há posição aberta: confira em Posições\. O stop foi recalculado com o saldo que sobrou: agora é \$82\.50\./.test(t.text('sum-lines')), t.text('sum-lines'));
// fora do martingale nada disso aparece
t = screen(live({}));
assert.ok(!t.visible.includes('gauge-card') && !t.visible.includes('legs-card') && t.visible.includes('hold-card'));
// nenhum cartão novo volta a perguntar "é a conta do processo?": só mgOf/renderLive leem live.martingale (e a guarda da âncora de posições)
assert.strictEqual((main.match(/\.martingale\b/g) || []).length, 4);
console.log('ok test_account_cards');
