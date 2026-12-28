// Consumo da Bitget na página Clientes: node tests/js/test_api_usage.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const js = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = js.match(/ {4}function renderApiUsage\(u\) \{[\s\S]*?\n {4}\}\n/)[0];
const els = { 'api-usage': { hidden: true }, 'api-usage-tiles': {}, 'api-usage-msg': {} };
const fmt = { num: (v, d) => Number(v).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d }), time: () => '14:32' };
const run = (u) => { new Function('$', 'fmt', `${src}return renderApiUsage;`)((id) => els[id], fmt)(u); return { hidden: els['api-usage'].hidden, tiles: els['api-usage-tiles'].innerHTML, msg: els['api-usage-msg'].textContent, cls: els['api-usage-msg'].className }; };
const base = { rpm: 760, limit: 6000, pct: 12.7, accounts: 4, missing: 0, refused: 0, refused_at: null, blocked: false, level: 'ok', message: 'Consumo normal.' };

assert.strictEqual(run(undefined).hidden, true);
const ok = run(base);
assert.strictEqual(ok.hidden, false); assert.strictEqual(ok.cls, 'cs'); assert.strictEqual(ok.msg, 'Consumo normal.');
assert.match(ok.tiles, /760/); assert.match(ok.tiles, /13%/); assert.match(ok.tiles, /6\.000/);
assert.strictEqual(run({ ...base, level: 'warn' }).cls, 'banner warn');
const bad = run({ ...base, level: 'bad', blocked: true, refused: 40, refused_at: 1, missing: 1 });
assert.strictEqual(bad.cls, 'banner bad'); assert.match(bad.msg, /1 robô ligado ainda não informou/); assert.match(bad.msg, /Última recusa da Bitget: 14:32/);
console.log('ok test_api_usage');
