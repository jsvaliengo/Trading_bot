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

// WebKit (iPhone e Safari): bloco com container-type refeito a cada poll passa por altura 0 e a rolagem salta para outro
// cartão. Só os gráficos (.mk-chart/#chart-box, altura fixa) podem ser container; largura de bloco vem das classes .ltN.
const css = fs.readdirSync(path.join(web, 'css')).map(f => fs.readFileSync(path.join(web, 'css', f), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')).join('\n');
const boxes = [...css.matchAll(/([^{};]+)\{[^{}]*container(?:-type)?:/g)].flatMap(m => m[1].split(',').map(s => s.trim()));
assert.deepStrictEqual(boxes, ['.mk-chart', '#chart-box']);
// as classes .ltN que o CSS usa são as que o script do dashboard.html liga, pela largura do bloco
const html = fs.readFileSync(path.join(web, '../templates/dashboard.html'), 'utf8'), sizer = html.match(/<script>(\[\['\.top', [^\n]+)<\/script>/)[1];
const widths = (w) => { const on = {}; const el = (s) => ({ classList: { toggle: (c, v) => { if (v) (on[s] = on[s] || []).push(c); } } });
    class RO { constructor(cb) { this.cb = cb; } observe() { this.cb([{ contentRect: { width: w } }]); } }
    new Function('document', 'window', 'ResizeObserver', sizer)({ querySelector: el }, { ResizeObserver: RO }, RO); return on; };
assert.deepStrictEqual(widths(1240), {});
assert.deepStrictEqual(widths(1179.5), { '.top': ['lt1180'], '.orb-hero': ['lt1240'] });
assert.deepStrictEqual(widths(390), { '.top': ['lt1180', 'lt1100', 'lt1000'], '.orb-hero': ['lt1240'] });
assert.deepStrictEqual([...new Set(css.match(/\.(?:top|orb-hero):where\(\.lt\d+\)|\.top\.lt\d+/g).map(s => s.match(/lt\d+/)[0]))].sort(), ['lt1000', 'lt1100', 'lt1180', 'lt1240']);
// cartão do robô (#bot-st, refeito a cada poll): as .ltN que o CSS usa nele e no Controle de dentro são as que o main.js liga
const botNs = cut(/\[[\d, ]+\]\.forEach\(n => e\.target\.classList\.toggle\('lt' \+ n, [^\n]+\.observe\(\$\('bot-st'\)\)/).match(/\[([\d, ]+)\]/)[1].split(', ').map(n => 'lt' + n);
const botCss = [...new Set([...css.matchAll(/\.bot-st(?:\[[^\]]+\])?(?::where\()?\.(lt\d+)/g)].map(m => m[1]))];
assert.deepStrictEqual(botCss.sort(), botNs.sort());
// blocos do Resumo de agora (#sum-facts): idem
const sumNs = cut(/\[[\d, ]+\]\.forEach\(n => e\.target\.classList\.toggle\('lt' \+ n, [^\n]+\.observe\(\$\('sum-facts'\)\)/).match(/\[([\d, ]+)\]/)[1].split(', ').map(n => 'lt' + n);
const sumCss = [...new Set([...css.matchAll(/\.sum-facts\.(lt\d+)/g)].map(m => m[1]))];
assert.deepStrictEqual(sumCss.sort(), sumNs.sort());
console.log('phone-still: ok');
