// Anel "Saúde da banca" da Órbita (sem DOM): node tests/js/test_orbit_gauge.js
// orbFrac/orbLevel vivem no main.js; extrai o texto de cada um e avalia isolado.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['orbFrac', 'orbLevel', 'ORB_LABEL'].map(n => main.match(new RegExp(`const ${n} = [^\\n]+;[^\\n]*\\n`))[0]).join('');
const isNum = (v) => typeof v === 'number' && isFinite(v);   // eslint-disable-line no-unused-vars
const { orbFrac, orbLevel, ORB_LABEL } = new Function('isNum', `${src}return { orbFrac, orbLevel, ORB_LABEL };`)(isNum);

// caso de produção: pico 9295, stop ~15,5% abaixo, queda 0,04% → quase nada consumido, verde, "Dentro do esperado"
const peak = 9295.5, stop = 7854.71, near = (a, b) => Math.abs(a - b) < 1e-3;
const f0 = orbFrac(peak, stop, peak * (1 - 0.0004));
assert.ok(f0 > 0 && f0 < 0.01, `queda 0,04% deveria consumir <1% do caminho, deu ${f0}`);
assert.strictEqual(orbLevel(f0), '');
assert.strictEqual(ORB_LABEL[orbLevel(f0)], 'Dentro do esperado');
// no pico (ou acima): nada consumido
assert.strictEqual(orbFrac(peak, stop, peak), 0);
assert.strictEqual(orbFrac(peak, stop, peak + 50), 0);
// metade do caminho → atenção; 80% → perto do limite; no stop ou abaixo → 1
assert.ok(near(orbFrac(peak, stop, (peak + stop) / 2), 0.5));
assert.strictEqual(ORB_LABEL[orbLevel(0.5)], 'Atenção');
assert.strictEqual(orbLevel(0.49), '');
assert.strictEqual(ORB_LABEL[orbLevel(orbFrac(peak, stop, peak - 0.85 * (peak - stop)))], 'Perto do limite');
assert.strictEqual(orbFrac(peak, stop, stop - 10), 1);
// sem stop/pico ou stop acima do pico: anel vazio, sem alerta
assert.strictEqual(orbFrac(peak, null, peak), 0);
assert.strictEqual(orbFrac(undefined, stop, 9000), 0);
assert.strictEqual(orbFrac(stop, peak, 9000), 0);
console.log('ok test_orbit_gauge');
