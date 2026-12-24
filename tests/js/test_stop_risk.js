// Faixa e cartão de Risco (renderStatus em main.js, DOM falso): só o disparo real do stop, nunca um limite padrão. node tests/js/test_stop_risk.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['stopOf', 'stopLimit', 'stopLevel', 'noStopWhy', 'money0'].map(n => main.match(new RegExp(`const ${n} = [^\\n]+\\n`))[0]).join('')
    + main.slice(main.indexOf('    function renderStatus('), main.indexOf('        const w = state.hist && state.hist.max_drawdown;')) + '}\n';
const br = (v, d) => Number(v).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d });
const isNum = (v) => v !== null && v !== undefined && !isNaN(v);

function render(stop, ft, fx = 1) {
    const els = {}, meters = {};
    const $ = (id) => els[id] || (els[id] = { firstElementChild: { style: {} }, setAttribute() {} });
    const sym = fx === 1 ? '$' : 'R$ ';
    const fmt = { money: (v) => isNum(v) ? (v < 0 ? '−' : '') + sym + br(Math.abs(v * fx), 2) : '—', pct: (v, d) => isNum(v) ? br(v, d) + '%' : '—',
        flat: (v) => Number(v).toLocaleString('pt-BR'), num: br, cur: (v) => v * fx, curSym: () => fx === 1 ? 'US$' : 'R$' };
    new Function('$', 'fmt', 'isNum', 'state', 'setTile', 'riskMeter', `${src}return renderStatus;`)($, fmt, isNum, { live: { stop } },
        (id, v, foot, k) => { els[id] = { v, foot, k }; }, (id, pct, lv) => { meters[id] = [pct, lv]; })({}, ft, null, []);
    const t = (id) => els[id].textContent;
    return { nivel: t('kpi-risk-l'), cor: els['kpi-risk-l'].className, queda: t('kpi-risk-dd'), stop: t('kpi-risk-stop'), limite: t('kpi-risk-lim'),
        faltam: t('kpi-risk-room'), nota: els['kpi-risk-note'].hidden ? '' : t('kpi-risk-note'), foot: els['st-dd'].foot, of: t('st-dd-of'), meter: meters['rk-dd-m'] };
}

// o caso relatado: pico 116,27, saldo 115,03, stop $300. Nada de verde, de valor negativo nem de "Faltam"
const none = { effective: false, rule: 'usd', peak_usd: 116.27, limit_usd: 300, floor_usd: null, limit_pct: null, room_usd: null };
let r = render(none, { drawdown_pct: 1.0665, peak_equity: 116.27, dd_limit_pct: null });
const why = 'limite de $300 é maior que o saldo. O robô não corta a perda antes de o saldo acabar.';
assert.deepStrictEqual(r, { nivel: 'Sem stop efetivo', cor: 'neg', queda: '1,07%', stop: '—', limite: '$300', faltam: '—', nota: 'O ' + why,
    foot: 'Sem stop efetivo: o ' + why, of: '', meter: [100, 'hot'] });
assert.ok(render(none, { drawdown_pct: 0 }, 5).nota.includes('R$ 1.500'));   // moeda de exibição do painel
// stop em $ menor que o saldo: limite em $, faltam = saldo − disparo
r = render({ effective: true, rule: 'usd', peak_usd: 1000, limit_usd: 480, floor_usd: 520, limit_pct: 48, room_usd: 430 }, { drawdown_pct: 5, peak_equity: 1000 });
assert.deepStrictEqual([r.nivel, r.cor, r.stop, r.limite, r.faltam, r.nota], ['Dentro do esperado', 'pos', '$520,00', '$480 (48%)', '$430,00', '']);
// perfis em %
r = render({ effective: true, rule: 'pct', peak_usd: 100, limit_usd: 25, floor_usd: 75, limit_pct: 25, room_usd: 10 }, { drawdown_pct: 15, peak_equity: 100 });
assert.deepStrictEqual([r.nivel, r.cor, r.stop, r.limite, r.faltam, r.of], ['Atenção', 'warn', '$75,00', '25%', '$10,00', '/ 25% de limite']);
r = render({ effective: true, rule: 'pct', peak_usd: 100, limit_usd: 15, floor_usd: 85, limit_pct: 15, room_usd: 2 }, { drawdown_pct: 13, peak_equity: 100 });
assert.deepStrictEqual([r.nivel, r.cor, r.limite, r.faltam], ['Perto do limite', 'neg', '15%', '$2,00']);
// sem dado do stop: "—", sem veredito
r = render(null, { drawdown_pct: 1, peak_equity: 100, dd_limit_pct: null });
assert.deepStrictEqual([r.nivel, r.cor, r.queda, r.stop, r.limite, r.faltam, r.of, r.meter[1]], ['—', '', '1,00%', '—', '—', '—', '', '']);
r = render(undefined, {});
assert.deepStrictEqual([r.nivel, r.queda, r.limite, r.faltam, r.foot], ['—', '—', '—', '—', 'Sem pico registrado']);
// Donchian: a parada em 20% do teste é a regra ativa
r = render(null, { drawdown_pct: 1, peak_equity: 100, dd_limit_pct: 20, dd_floor_equity: 80, dd_room_usd: 19 });
assert.deepStrictEqual([r.nivel, r.stop, r.limite, r.faltam], ['Dentro do esperado', '$80,00', '20%', '$19,00']);
// nenhuma tela volta ao piso cru do snapshot nem a um limite padrão
assert.ok(!main.includes('portfolio_stop_equity') && !main.includes('dd_limit_pct || 20'));
console.log('ok test_stop_risk');
