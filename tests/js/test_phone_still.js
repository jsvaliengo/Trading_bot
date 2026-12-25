// Celular: a tela só se move quando a pessoa a move (sem DOM): node tests/js/test_phone_still.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const web = path.join(__dirname, '../../trading_bot/web/static');
const main = fs.readFileSync(path.join(web, 'js/main.js'), 'utf8');
const cut = (re) => { const m = main.match(re); assert.ok(m, `trecho não encontrado no main.js: ${re}`); return m[0]; };

// ordem das listas: no celular a da 1ª leitura fica, mesmo com o mercado trocando quem é o pior; item novo entra no fim
const mkSteady = (phone) => new Function('PHONE', `const steadyIds = {};${cut(/ {4}function steady\([\s\S]*?\n {4}\}\n/)}return steady;`)({ matches: phone });
const id = (x) => x;
let steady = mkSteady(true);
assert.deepStrictEqual(steady('legs', ['BTC', 'ADA', 'SOL'], id), ['BTC', 'ADA', 'SOL']);
assert.deepStrictEqual(steady('legs', ['SOL', 'XRP', 'BTC', 'ADA'], id), ['BTC', 'ADA', 'SOL', 'XRP']);
assert.deepStrictEqual(steady('legs', ['XRP', 'SOL', 'BTC'], id), ['BTC', 'SOL', 'XRP']);   // fechou uma: o resto não troca de lugar
assert.deepStrictEqual(steady('ring', ['SOL', 'BTC'], id), ['SOL', 'BTC']);                    // cada lista com a sua ordem
steady = mkSteady(false); steady('legs', ['BTC', 'ADA'], id);
assert.deepStrictEqual(steady('legs', ['ADA', 'BTC'], id), ['ADA', 'BTC']);                    // desktop segue reordenando por risco
assert.ok(/const legs = steady\('legs', /.test(main) && /return steady\(key, rows/.test(main), 'pernas e tabelas usam a ordem estável');

// rotação do gráfico (30 s): no celular só liga por escolha da pessoa; no desktop continua ligada por padrão
const boot = cut(/ {4}\{ let saved = null;[^\n]+\n[^\n]+ovRotate\(false\); \}\n/);
const rotates = (phone, saved) => { let on = true; new Function('PHONE', 'localStorage', 'OV_ROTATE_KEY', 'ovRotate', boot)({ matches: phone }, { getItem: () => saved }, 'k', (v) => { on = v; }); return on; };
assert.deepStrictEqual([rotates(true, null), rotates(true, '0'), rotates(true, '1')], [false, false, true]);
assert.deepStrictEqual([rotates(false, null), rotates(false, '0'), rotates(false, '1')], [true, false, true]);

// WebKit (iPhone): bloco com container-type refeito a cada poll passa por altura 0 e a rolagem salta para outro cartão.
// Todo container-type novo precisa sair no celular/toque ou ter altura fixa (.mk-chart/#chart-box, os gráficos).
const FIXED = ['.mk-chart', '#chart-box'], on = new Set(), off = new Set();
for (const f of fs.readdirSync(path.join(web, 'css'))) {
    const css = fs.readFileSync(path.join(web, 'css', f), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
    for (const m of css.matchAll(/([^{};]+)\{([^{}]*container-type:\s*([\w-]+)[^{}]*)\}/g)) for (const s of m[1].split(',')) (m[3] === 'normal' ? off : on).add(s.trim());
}
assert.deepStrictEqual([...on].filter(s => !off.has(s) && !FIXED.includes(s)), []);
console.log('phone-still: ok');
