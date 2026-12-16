// Página Moedas (sem DOM): node tests/js/test_coins.js
// coinMatch/coinsPending/listPt vivem no main.js; extrai o texto de cada um e avalia isolado.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['coinMatch', 'coinsPending', 'listPt', 'coinsList'].map(n => main.match(new RegExp(`const ${n} = [^\\n]+;\\n`))[0]).join('');
const { coinMatch, coinsPending, listPt, coinsList } = new Function(`${src}return { coinMatch, coinsPending, listPt, coinsList };`)();

// busca: ignora caixa, espaços e o sufixo USDT; vazio mostra tudo
assert.ok(coinMatch('ADA', '') && coinMatch('ADA', null) && coinMatch('ADA', '   '));
assert.ok(coinMatch('ADA', 'ada') && coinMatch('ADA', ' Ad ') && coinMatch('ADA', 'adausdt') && coinMatch('1INCH', '1in'));
assert.ok(!coinMatch('ADA', 'bnb') && !coinMatch('ADA', 'adax'));
assert.ok(coinMatch('AAVE', 'a') && coinMatch('AVAX', 'av') && !coinMatch('AAVE', 'avax'));

// pendências: o que muda ao salvar (saved = servidor, draft = tela), em ordem alfabética
const S = (...a) => new Set(a);
assert.deepStrictEqual(coinsPending(S(), S()), { block: [], allow: [] });
assert.deepStrictEqual(coinsPending(S('ADA'), S('ADA')), { block: [], allow: [] });
assert.deepStrictEqual(coinsPending(S('ADA', 'TRX'), S('TRX', 'XRP', 'BNB')), { block: ['BNB', 'XRP'], allow: ['ADA'] });
assert.deepStrictEqual(coinsPending(S('ADA'), S()), { block: [], allow: ['ADA'] });   // "Liberar todas"

// lista em português
assert.strictEqual(listPt([]), '');
assert.strictEqual(listPt(['ADA']), 'ADA');
assert.strictEqual(listPt(['ADA', 'BNB']), 'ADA e BNB');
assert.strictEqual(listPt(['ADA', 'BNB', 'TRX']), 'ADA, BNB e TRX');
// "Bloquear todas": lista longa vira contagem na barra de pendências
assert.deepStrictEqual(coinsPending(S(), S('ADA', 'BNB', 'TRX')), { block: ['ADA', 'BNB', 'TRX'], allow: [] });
assert.strictEqual(coinsList(['ADA', 'BNB']), 'ADA e BNB');
assert.strictEqual(coinsList('ABCDEFGHI'.split('')), '9 moedas');

console.log('ok');
