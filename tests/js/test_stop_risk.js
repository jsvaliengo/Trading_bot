// Faixa e cartão de Risco (renderStatus em main.js, DOM falso): só o disparo real do stop, nunca um limite padrão. node tests/js/test_stop_risk.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['stopOf', 'stopLimit', 'stopLevel', 'ORB_LABEL', 'money0'].map(n => main.match(new RegExp(`const ${n} = [^\\n]+\\n`))[0]).join('')
    + main.match(/    function stopSay\([\s\S]+?\n    }\n/)[0] + main.slice(main.indexOf('    function renderStatus('), main.indexOf('        const w = state.hist && state.hist.max_drawdown;')) + '}\n';
const br = (v, d) => Number(v).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d });
const isNum = (v) => v !== null && v !== undefined && !isNaN(v);

const kepi = {}; require('vm').runInNewContext(fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/kepi.js'), 'utf8'), { window: kepi, document: { currentScript: {}, documentElement: { dataset: {} } } });
function render(stop, ft, fx = 1, { live = {}, hist = null, hasBot = true } = {}) {
    const els = {}, meters = {};
    const $ = (id) => els[id] || (els[id] = { firstElementChild: { style: {} }, setAttribute() {} });
    const sym = fx === 1 ? '$' : 'R$ ';
    const fmt = { money: (v) => isNum(v) ? (v < 0 ? '−' : '') + sym + br(Math.abs(v * fx), 2) : '—', pct: (v, d) => isNum(v) ? br(v, d) + '%' : '—',
        flat: (v) => Number(v).toLocaleString('pt-BR'), num: br, cur: (v) => v * fx, curSym: () => fx === 1 ? 'US$' : 'R$' };
    const l = { stop, forward_test: ft, ...live };
    const f = new Function('$', 'fmt', 'isNum', 'state', 'KEPI', 'accountHasBot', 'setTile', 'riskMeter', `${src}return { renderStatus, stopSay };`)($, fmt, isNum, { live: l, hist }, kepi.orbeKepi, () => hasBot,
        (id, v, foot, k) => { els[id] = { v, foot, k }; }, (id, pct, lv) => { meters[id] = [pct, lv]; });
    f.renderStatus({}, ft, null, []);
    const t = (id) => els[id].textContent;
    return { nivel: t('kpi-risk-l'), cor: els['kpi-risk-l'].className, stop: t('kpi-risk-stop'), say: f.stopSay(l),
        faltam: t('kpi-risk-room'), nota: els['kpi-risk-note'].hidden ? '' : t('kpi-risk-note'), foot: els['st-dd'].foot, of: t('st-dd-of'), meter: meters['rk-dd-m'] };
}

// o caso relatado: pico 116,27, saldo 115,03, stop $300. Nada de verde, de valor negativo nem de "Faltam"
const none = { effective: false, rule: 'usd', peak_usd: 116.27, limit_usd: 300, floor_usd: null, limit_pct: null, room_usd: null };
const why = 'O stop só dispararia com uma perda de $300, maior que o saldo: o saldo acabaria antes de o robô parar.';
let r = render(none, { drawdown_pct: 1.0665, peak_equity: 116.27, dd_limit_pct: null });
assert.deepStrictEqual([r.nivel, r.cor, r.stop, r.faltam, r.nota, r.foot, r.of, r.meter], ['Stop sem efeito', 'neg', '—', '—', why, 'Maior saldo: $116,27', '', [100, 'hot']]);
assert.deepStrictEqual(r.say, { kind: 'off', tag: 'Stop sem efeito', head: 'O stop não protege esta conta', at: '', act: '', how: why });   // sem promessa de parada
assert.ok(render(none, { drawdown_pct: 0 }, 5).nota.includes('R$\u00a01.500'));   // moeda de exibição do painel
// stop em $ menor que o saldo: faltam = saldo − disparo. A faixa muda com o recorde e o stop pode baixar: "é recalculado", nunca "sobe junto"
r = render({ effective: true, rule: 'usd', peak_usd: 1000, limit_usd: 480, floor_usd: 520, limit_pct: 48, room_usd: 430 }, { drawdown_pct: 5, peak_equity: 1000 });
assert.deepStrictEqual([r.nivel, r.cor, r.stop, r.of, r.faltam, r.nota], ['Dentro do esperado', 'pos', '$520,00', '/ stop aos $480 (48%)', '$430,00', '']);
assert.deepStrictEqual(r.say, { kind: 'ok', tag: '', head: 'Faltam $430,00 para o stop', at: 'O robô para se o saldo cair a $520,00',
    act: 'Nesse ponto, ele fecha todas as posições a preço de mercado e fica pausado. O saldo final é aproximado.',
    how: 'O stop fica $480 abaixo do maior saldo ($1.000,00) e é recalculado quando o saldo bate recorde.' });
// perfis em %
const pct = (limit, room) => ({ effective: true, rule: 'pct', peak_usd: 100, limit_usd: limit, floor_usd: 100 - limit, limit_pct: limit, room_usd: room });
r = render(pct(25, 10), { drawdown_pct: 15, peak_equity: 100 });
assert.deepStrictEqual([r.nivel, r.cor, r.stop, r.faltam, r.of], ['Atenção', 'warn', '$75,00', '$10,00', '/ stop aos 25%']);
assert.strictEqual(r.say.how, 'O stop fica 25% abaixo do maior saldo ($100,00) e sobe junto quando o saldo bate recorde.');
r = render(pct(15, 2), { drawdown_pct: 13, peak_equity: 100 });
assert.deepStrictEqual([r.nivel, r.cor, r.faltam], ['Perto do stop', 'neg', '$2,00']);
// saldo já no stop: não fala em "faltam"
r = render(pct(15, -0.5), { drawdown_pct: 15.5, peak_equity: 100 });
assert.deepStrictEqual([r.nivel, r.say.kind, r.say.head, r.say.at], ['No stop', 'hit', 'O saldo chegou ao stop', '']);
// stop disparado: robô pausado e último fechamento pelo stop; o pico recomeça, então o número novo não pode virar "Dentro do esperado"
const fell = (stop, extra = {}) => render(stop, { drawdown_pct: 0, peak_equity: 100 }, 1, { live: { summary: { paused: true }, ...extra }, hist: { recent_trades: [{ exit_time: '2026-12-24T10:00:00Z', close_reason: 'Stop de portfólio' }] } });
r = fell(pct(15, 15));
assert.deepStrictEqual([r.nivel, r.cor, r.say.head, r.say.how], ['Stop disparou', 'warn', 'O stop disparou', 'O stop foi recalculado com o saldo que sobrou: agora é $85,00.']);
assert.ok(/fechou as posições/.test(r.say.act) && /ainda há posição aberta/.test(fell(pct(15, 15), { positions: [{}] }).say.act), 'fechamento que falhou não é anunciado como feito');
assert.strictEqual(fell(none).say.how, why);   // o que sobrou ficou menor que o stop em $
assert.strictEqual(render(pct(15, 15), { drawdown_pct: 0 }, 1, { live: { summary: { paused: true } }, hist: { recent_trades: [] } }).say.kind, 'ok', 'pausa comum não é stop');
// sem dado do stop: "—", sem veredito
r = render(null, { drawdown_pct: 1, peak_equity: 100, dd_limit_pct: null });
assert.deepStrictEqual([r.nivel, r.cor, r.stop, r.faltam, r.of, r.meter[1], r.say.head], ['—', '', '—', '—', '', '', 'Ainda sem dados do stop']);
assert.strictEqual(render(null, {}, 1, { hasBot: false }).say.head, 'Sem stop: nenhum robô opera nesta conta');
r = render(undefined, {});
assert.deepStrictEqual([r.nivel, r.faltam, r.foot], ['—', '—', 'Sem maior saldo registrado']);
// Donchian: a parada em 20% do teste é a regra ativa e só pausa, não fecha
r = render(null, { drawdown_pct: 1, peak_equity: 100, dd_limit_pct: 20, dd_floor_equity: 80, dd_room_usd: 19 });
assert.deepStrictEqual([r.nivel, r.stop, r.faltam, r.say.act], ['Dentro do esperado', '$80,00', '$19,00', 'Nesse ponto, ele pausa e não abre operações novas.']);
// nenhuma tela volta ao piso cru do snapshot nem a um limite padrão
assert.ok(!main.includes('portfolio_stop_equity') && !main.includes('dd_limit_pct || 20'));
console.log('ok test_stop_risk');
