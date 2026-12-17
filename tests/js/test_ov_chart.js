// Card do gráfico da visão geral (sem DOM): node tests/js/test_ov_chart.js
// ovChartSyms (lista do seletor) e ovFetchChart (descarte de resposta velha) vivem no main.js; extrai e avalia isolado.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const isNum = (v) => typeof v === 'number' && isFinite(v);
const symsSrc = main.match(/const ovChartSyms = [^\n]+;\n/)[0];
const ovChartSyms = new Function('isNum', `${symsSrc}return ovChartSyms;`)(isNum);

// só as moedas em operação: pares ativos, pernas abertas (drenagem) e posições; sem BTC nem lista padrão
const live = {
    martingale: { pairs: { ADAUSDT: {}, TRXUSDT: {} }, legs: [{ symbol: 'ADAUSDT', quantity: 10 }, { symbol: 'BNBUSDT', quantity: 1 }, { symbol: 'XRPUSDT', quantity: 0 }] },
    positions: [{ symbol: 'ADAUSDT' }, { symbol: 'DOGEUSDT' }],
};
assert.deepStrictEqual(ovChartSyms(live), ['ADAUSDT', 'TRXUSDT', 'BNBUSDT', 'DOGEUSDT']);
assert.deepStrictEqual(ovChartSyms({ martingale: { pairs: {}, legs: [] }, positions: [] }), []);   // nada operando: vazio
assert.deepStrictEqual(ovChartSyms({}), []);
assert.deepStrictEqual(ovChartSyms({ positions: [{ symbol: 'ETHUSDT' }] }), ['ETHUSDT']);   // conta sem snapshot do martingale

// corrida: pede BTC (lenta), troca pra ADA (rápida); a resposta de BTC chega depois e não pode pintar o gráfico de ADA
const fnSrc = main.match(/ {4}async function ovFetchChart\(\) \{[\s\S]*?\n {4}\}\n/)[0];
const run = async () => {
    const el = () => ({ hidden: false, textContent: '', className: '' });
    const dom = { 'ov-chart-card': el(), 'ov-chart-error': el(), 'ov-price': el(), 'ov-chg': el(), 'ov-chart': el() };
    const ov = { sym: 'BTCUSDT', tf: '1m', g: { id: 1 }, shown: null, req: 0 };
    const pending = {}, drawn = [];
    const fetch = (url) => new Promise(res => { pending[url.split('/').pop().split('?')[0]] = (body) => res({ ok: true, json: async () => body }); });
    const deps = { $: (id) => dom[id], ov, fetch, fmt: { price: String, pct: String }, isNum, sgn: Math.sign, cls: () => '', window: {},
        buildChart: () => ({}), chartFill: (g, candles) => drawn.push(candles[0].c), chartLevels: () => {} };
    const ovFetchChart = new Function(...Object.keys(deps), `${fnSrc}return ovFetchChart;`)(...Object.values(deps));
    const btc = ovFetchChart();
    ov.sym = 'ADAUSDT'; ov.req++;   // o que o ovSet faz ao trocar de par
    const ada = ovFetchChart();
    pending.ADAUSDT({ symbol: 'ADAUSDT', interval: '1m', ticker: { last: 0.1198 }, candles: [{ c: 0.1198 }] }); await ada;
    pending.BTCUSDT({ symbol: 'BTCUSDT', interval: '1m', ticker: { last: 44931.5 }, candles: [{ c: 44931.5 }] }); await btc;
    assert.deepStrictEqual(drawn, [0.1198]);
    assert.strictEqual(dom['ov-price'].textContent, '0.1198');
    // erro de uma requisição já superada também não aparece
    const old = ovFetchChart(); const failOld = pending.ADAUSDT; const cur = ovFetchChart();
    failOld({ ok: false, error: 'velha' }); await old;
    assert.strictEqual(dom['ov-chart-error'].textContent, '');
    pending.ADAUSDT({ ok: false, error: 'atual' }); await cur;
    assert.strictEqual(dom['ov-chart-error'].textContent, 'Bitget não respondeu: atual');
};
run().then(() => console.log('ov-chart: ok'), (e) => { console.error(e); process.exit(1); });
