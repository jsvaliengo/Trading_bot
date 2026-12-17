// Moeda inicial (startCoinsFrom em main.js, sem DOM): node tests/js/test_start_coins.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = main.match(/const startCoinsFrom = [\s\S]+?\n {4}};\n/)[0];
const { startCoinsFrom } = new Function(`${src}return { startCoinsFrom };`)();

assert.deepStrictEqual(startCoinsFrom({ sc: 'ADA' }, 1), ['ADA']);                       // 1 vaga: rádio
assert.deepStrictEqual(startCoinsFrom({ 'sc-ADA': 'ADA', 'sc-TRX': 'TRX', code: '1' }, 2), ['ADA', 'TRX']);   // caixas
assert.throws(() => startCoinsFrom({}, 1), /Escolha uma moeda/);
assert.throws(() => startCoinsFrom({ 'sc-ADA': 'ADA', 'sc-TRX': 'TRX' }, 1), /1 vaga/);
console.log('ok test_start_coins');
