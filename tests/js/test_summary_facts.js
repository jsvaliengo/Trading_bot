// Quadros do Resumo de agora (sem DOM): node tests/js/test_summary_facts.js
// sumFacts vive no main.js; extrai e avalia isolado. Cada quadro: valor, uma linha curta (sub) e linhas de rótulo e valor (rows). coin = o que a(s) moeda(s) em operação já deram ou tiraram, best = a 1ª
// do ranking da estratégia e onde estão as da conta, week = últimos 7 dias do histórico por dia.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const konst = (n) => { const m = main.match(new RegExp(`    const ${n} = [^\\n]+\\n`)); assert.ok(m, n); return m[0]; };
const fn = (n) => { const m = main.match(new RegExp(`    function ${n}\\([\\s\\S]+?\\n    }\\n`)); assert.ok(m, n); return m[0]; };
const src = ['esc', 'sgn', 'clsN', 'cls', 'pl', 'sum', 'coinBase', 'mgOf', 'activePairs', 'SUM_COLOR'].map(konst).join('') + fn('sumFacts');
const isNum = (v) => typeof v === 'number' && isFinite(v);
const fmt = {   // US$ com sinal, como o fmt.money do painel (sem a troca para R$)
    cur: (v) => v,
    money: (v, o = {}) => (v < 0 ? '−' : o.signed && v > 0 ? '+' : '') + '$' + Math.abs(v).toFixed(2),
    pct: (v, d = 2, signed = true) => (v < 0 ? '−' : signed && v > 0 ? '+' : '') + Math.abs(v).toFixed(d).replace('.', ',') + '%',
};
const sumFacts = new Function('isNum', 'fmt', 'state', `${src}return sumFacts;`)(isNum, fmt, { live: {} });
const text = (html) => html.replace(/<[^>]+>/g, '');
const rows = (f) => f.rows.map(([k, v]) => [k, text(v)]);
const NOW = Date.parse('2026-12-28T15:00:00Z');

const leg = (symbol, side, pnl) => ({ symbol, side, quantity: 10, unrealized_pnl_usd: pnl });
const ranking = [
    { symbol: 'TRXUSDT', rank: 1, score: 1.1, sheet_red: true },    // vermelha da planilha: nunca é a "melhor"
    { symbol: 'ETHUSDT', rank: 2, score: 1.4 },
    { symbol: 'XRPUSDT', rank: 3, score: 1.6 },
    { symbol: 'BTCUSDT', rank: 4, score: 1.9 },
    { symbol: 'DOGEUSDT', rank: 5, score: 2.5 },
    { symbol: 'PEPEUSDT', rank: 6, score: null },                   // sem dado: fora do ranking
];
const scores = { ETHUSDT: { color: 'green', reasons: [] }, XRPUSDT: { color: 'yellow', reasons: ['tendência forte'] }, BTCUSDT: { color: 'green' }, DOGEUSDT: { color: 'red', reasons: ['volátil'] } };
const live = (pairs, extra = {}) => ({ summary: { initial_capital: 10000 }, martingale: { pairs: Object.fromEntries(pairs.map(p => [p, {}])), legs: extra.legs || [] },
    sheet: { ranking, scores }, positions: [], ...extra });
const hist = (extra = {}) => ({ pnl_by_symbol: [{ symbol: 'BTCUSDT', net: 45.2, trades: 32, wins: 28 }, { symbol: 'BCHUSDT', net: 80, trades: 10, wins: 10 },
    { symbol: 'DOGEUSDT', net: -12, trades: 6, wins: 2 }, { symbol: 'OLDUSDT', net: 999, trades: 3, wins: 3 }], daily_history: [], ...extra });

// ── 1. uma moeda: quanto deu, com quantas no lucro, o que está aberto e quanto é do capital inicial (rótulo e valor)
let f = sumFacts(live(['BTCUSDT'], { legs: [leg('BTCUSDT', 'LONG', -7), leg('BTCUSDT', 'SHORT', 1.86)] }), hist(), NOW);
assert.strictEqual(f.coin.h, 'Sua moeda');
assert.strictEqual(text(f.coin.v), 'BTC +$45.20');
assert.ok(f.coin.v.includes('class="pos"'));
assert.strictEqual(f.coin.sub, 'lucro desde o início');
assert.deepStrictEqual(rows(f.coin), [['Operações com lucro', '28 de 32'], ['Em aberto agora', '−$5.14'], ['Sobre o capital inicial', '+0,45%']]);
// moeda no prejuízo: as palavras e a cor acompanham o sinal
f = sumFacts(live(['DOGEUSDT']), hist(), NOW);
assert.strictEqual(text(f.coin.v), 'DOGE −$12.00'); assert.ok(f.coin.v.includes('class="neg"'));
assert.strictEqual(f.coin.sub, 'prejuízo desde o início');
assert.deepStrictEqual(rows(f.coin), [['Operações com lucro', '2 de 6'], ['Sobre o capital inicial', '−0,12%']]);
// moeda nova, sem operação fechada; backend antigo sem `wins` conta só as operações
f = sumFacts(live(['SOLUSDT']), hist(), NOW);
assert.strictEqual(text(f.coin.v), 'SOL'); assert.strictEqual(f.coin.sub, 'nenhuma operação fechada ainda'); assert.deepStrictEqual(f.coin.rows, []);
f = sumFacts(live(['BTCUSDT']), hist({ pnl_by_symbol: [{ symbol: 'BTCUSDT', net: 3, trades: 2 }] }), NOW);
assert.deepStrictEqual(rows(f.coin)[0], ['Operações fechadas', '2']);
// histórico ainda não chegou: sem frase inventada e sem quadro da semana
f = sumFacts(live(['BTCUSDT'], { legs: [leg('BTCUSDT', 'LONG', 2)] }), null, NOW);
assert.strictEqual(f.coin.sub, ''); assert.deepStrictEqual(rows(f.coin), [['Em aberto agora', '+$2.00']]); assert.strictEqual(f.week, null);

// ── 2. várias moedas: o total só das que estão em operação (OLD já saiu), quantas no lucro e a que mais e a que menos rendeu
f = sumFacts(live(['BTCUSDT', 'BCHUSDT', 'DOGEUSDT', 'SOLUSDT'], { legs: [leg('BTCUSDT', 'LONG', -1), leg('DOGEUSDT', 'SHORT', -2)] }), hist(), NOW);
assert.strictEqual(f.coin.h, 'Suas moedas (4)');
assert.strictEqual(text(f.coin.v), '+$113.20'); assert.strictEqual(f.coin.sub, 'lucro desde o início');
assert.deepStrictEqual(rows(f.coin), [['Moedas no lucro', '2 de 3'], ['Mais rendeu', 'BCH +$80.00'], ['Menos rendeu', 'DOGE −$12.00'],
    ['Em aberto agora', '−$3.00'], ['Sobre o capital inicial', '+1,13%']]);
// conta sem escada (só leitura): o aberto vem das posições; sem moeda nenhuma, sem quadro
f = sumFacts({ summary: {}, positions: [{ symbol: 'ETHUSDT', side: 'LONG', unrealized_pnl_usd: 4 }], sheet: {} }, hist(), NOW);
assert.strictEqual(f.coin.sub, 'nenhuma operação fechada ainda');
assert.deepStrictEqual(rows(f.coin), [['Em aberto agora', '+$4.00']]);   // sem capital inicial: sem a linha
assert.strictEqual(sumFacts({ summary: {}, positions: [], sheet: {} }, hist(), NOW).coin, null);

// ── 3. melhor moeda agora: a 1ª do ranking sem as vermelhas da planilha, as sem dado e as bloqueadas
f = sumFacts(live(['BTCUSDT']), hist(), NOW);
assert.strictEqual(text(f.best.v), 'ETH verde'); assert.ok(f.best.v.includes('sum-tag green'));
assert.strictEqual(f.best.sub, 'Oscila pouco, sem tendência forte e com volume.');
assert.deepStrictEqual(rows(f.best), [['No ranking', '1º, à frente de XRP'], ['Sua moeda', 'BTC em 3º']]);
f = sumFacts(live(['ETHUSDT']), hist(), NOW);   // a da conta é a melhor
assert.deepStrictEqual(rows(f.best)[1], ['Sua moeda', 'é esta']);
f = sumFacts(live(['BTCUSDT'], { blocked_coins: ['ETH'] }), hist(), NOW);   // bloqueada pela pessoa: passa para a próxima, com a ressalva dela
assert.strictEqual(text(f.best.v), 'XRP amarela'); assert.strictEqual(f.best.sub, 'Com ressalvas: tendência forte.');
assert.deepStrictEqual(rows(f.best)[1], ['Sua moeda', 'BTC em 2º']);
f = sumFacts(live(['PEPEUSDT']), hist(), NOW);
assert.deepStrictEqual(rows(f.best)[1], ['Sua moeda', 'PEPE fora do ranking']);
// várias moedas: cores das da conta e as vermelhas, que a estratégia evita
f = sumFacts(live(['ETHUSDT', 'BTCUSDT', 'DOGEUSDT']), hist(), NOW);
assert.strictEqual(f.best.sub, 'Oscila pouco, sem tendência forte e com volume. O robô já opera nela.');
assert.deepStrictEqual(rows(f.best), [['No ranking', '1º, à frente de XRP'], ['Suas moedas', '2 verdes, 1 vermelha'], ['A estratégia evita', 'DOGE']]);
assert.strictEqual(sumFacts(live(['BTCUSDT'], { sheet: { ranking: [], scores: {} } }), hist(), NOW).best, null);   // sem score ainda: sem quadro
assert.strictEqual(sumFacts(live(['BTCUSDT'], { blocked_all: true }), hist(), NOW).best, null);

// ── 4. últimos 7 dias: hoje e os 6 anteriores (dia UTC), melhor e pior dia
const days = [{ day: '2026-12-20', trades: 9, wins: 9, net: 500 }, { day: '2026-12-22', trades: 4, wins: 4, net: 12.4 },
    { day: '2026-12-24', trades: 3, wins: 1, net: -36.65 }, { day: '2026-12-27', trades: 5, wins: 5, net: 35.21 }, { day: '2026-12-28', trades: 0, wins: 0, net: 0 }];
f = sumFacts(live(['BTCUSDT']), hist({ daily_history: days }), NOW);
assert.strictEqual(text(f.week.v), '+$10.96'); assert.strictEqual(f.week.trades, 12);
assert.strictEqual(f.week.sub, '12 operações fechadas, 10 com lucro');
assert.deepStrictEqual(rows(f.week), [['Melhor dia', '27/12 +$35.21'], ['Pior dia', '24/12 −$36.65']]);
f = sumFacts(live(['BTCUSDT']), hist({ daily_history: [{ day: '2026-12-27', trades: 1, wins: 1, net: 2 }] }), NOW);
assert.strictEqual(f.week.sub, '1 operação fechada, 1 com lucro'); assert.deepStrictEqual(rows(f.week), [['Melhor dia', '27/12 +$2.00']]);   // um dia só: sem "pior"
f = sumFacts(live(['BTCUSDT']), hist({ daily_history: [days[0]] }), NOW);
assert.strictEqual(text(f.week.v), '—'); assert.strictEqual(f.week.sub, 'nenhuma operação fechada'); assert.deepStrictEqual(f.week.rows, []);

// ── 5. nome vindo do servidor nunca vira HTML
f = sumFacts(live(['<img src=x>USDT']), hist(), NOW);
assert.ok(!f.coin.v.includes('<img') && f.coin.v.includes('&lt;img'));

console.log('summary-facts: ok');
