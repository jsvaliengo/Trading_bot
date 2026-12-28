// Aviso de chave com permissão de saque: node tests/js/test_key_notice.js
// Extrai renderKeyNotice do main.js e avalia com um DOM mínimo.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const js = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = js.match(/ {4}function renderKeyNotice\(l\) \{[\s\S]*?\n {4}\}\n/)[0];
const els = { 'key-banner': { hidden: true }, 'key-banner-t': { textContent: '' }, 'key-banner-go': {} };
const run = (l, observer = false) => {
    new Function('$', 'observer', `${src}return renderKeyNotice;`)((id) => els[id], observer)(l);
    return { hidden: els['key-banner'].hidden, text: els['key-banner-t'].textContent, go: !els['key-banner-go'].hidden };
};

assert.strictEqual(run({ key_withdraw: false }).hidden, true);
assert.strictEqual(run({ key_withdraw: null }).hidden, true);
const own = run({ key_withdraw: true });
assert.strictEqual(own.hidden, false); assert.strictEqual(own.go, true);
assert.match(own.text, /^Sua chave da Bitget permite saque/); assert.match(own.text, /leitura e escrita \(ordens e posições\), sem saque/);
assert.strictEqual(run({}).hidden, false);   // snapshot do socket não traz o campo: o aviso fica
const obs = run({ key_withdraw: true }, true);
assert.strictEqual(obs.go, false); assert.match(obs.text, /^A chave da Bitget desta conta permite saque/);
assert.strictEqual(run({ key_withdraw: false }).hidden, true);
console.log('ok test_key_notice');
