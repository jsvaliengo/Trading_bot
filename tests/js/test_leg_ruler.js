// Teste da régua da perna (mgRuler em main.js, sem DOM): node tests/js/test_leg_ruler.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

// mgRuler vive dentro de renderLegs; extrai o texto da função e avalia com os helpers mínimos que ela usa.
const src = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const body = src.match(/const mgRuler = \(l\) => \{[\s\S]*?\n {8}\};\n/)[0];
const isNum = (v) => v !== null && v !== undefined && !isNaN(v);   // eslint-disable-line no-unused-vars
const fmt = { money: (v) => v.toFixed(2), price: (v) => String(v), pct: (v) => String(v) };   // eslint-disable-line no-unused-vars
const legPnlAt = eval(src.match(/const legPnlAt = ([^\n]*?);   \/\//)[1]);   // eslint-disable-line no-unused-vars
const cls = (v) => (v < 0 ? 'neg' : 'pos');   // eslint-disable-line no-unused-vars
const mgRuler = eval('(' + body.replace('const mgRuler = ', '').trim().replace(/;$/, '') + ')');

const marks = (html) => { const o = {}; html.replace(/class="mk ([a-z]+)[^"]*" style="left:([\d.]+)%"/g, (_, c, p) => { o[c] = +p; }); return o; };

// Caso real (BCH SHORT, escada 9 de 9 → sem próximo degrau): preço e stop ficavam ambos presos em 100%, rótulos sobrepostos na borda.
const bch = { side: 'SHORT', avg_price: 180, breakeven_price: 174.61, tp_price: 173.07, stop_price: 194.45, next_add_price: null, mark_price: 183.26, quantity: 1, level: 9, max_levels: 9 };
let html = mgRuler(bch), p = marks(html);
assert.ok(p.tp < p.entry && p.entry < p.mark && p.mark < p.stop, JSON.stringify(p));
assert.ok(Object.values(p).every(v => v > 0 && v < 100), JSON.stringify(p));
assert.ok(!/class="edge/.test(html) && !/preço →/.test(html), 'stop dentro do eixo não ganha seta');
assert.ok(/class="now"/.test(html), 'rótulo do preço no meio fica centrado');
// Preço colado no stop (acima de 85% da largura): rótulo ancora à direita pra não vazar do card.
assert.ok(/class="now r"/.test(mgRuler({ ...bch, mark_price: 196 })));

// Stop de portfólio a 6× do preço continua preso na borda com seta (não esmaga alvo/empate/preço).
html = mgRuler({ ...bch, stop_price: 1200, mark_price: 176 }); p = marks(html);
assert.strictEqual(p.stop, 100);
assert.ok(p.mark < 90 && /class="edge r">Stop →/.test(html), JSON.stringify(p));
console.log('leg-ruler: ok');
