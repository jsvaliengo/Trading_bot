// Página Moedas (sem DOM): node tests/js/test_coins.js
// coinMatch/coinsPending/listPt vivem no main.js; extrai o texto de cada um e avalia isolado.
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const names = ['coinMatch', 'coinsPending', 'listPt', 'coinsList', 'COINS_ALL_MSG', 'coinsPayload', 'coinsSaved', 'coinsOrder'];
const src = names.map(n => main.match(new RegExp(`const ${n} = [^\\n]+;\\n`))[0]).join('');
const { coinMatch, coinsPending, listPt, coinsList, COINS_ALL_MSG, coinsPayload, coinsSaved, coinsOrder } = new Function(`${src}return { ${names.join(', ')} };`)();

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


// marca "bloquear todas, inclusive as novas": vai no payload; a tela mostra bloqueada até a moeda que entrou depois
assert.deepStrictEqual(coinsPayload(S('TRX', 'ADA'), true), { blocked: ['ADA', 'TRX'], all: true });
assert.deepStrictEqual(coinsPayload(S('ADA'), false), { blocked: ['ADA'], all: false });
assert.deepStrictEqual(coinsPayload(S(), undefined), { blocked: [], all: false });                 // dados antigos: desligada
const coins = [{ coin: 'ADA' }, { coin: 'BNB' }, { coin: 'NEW' }];                                   // NEW entrou após salvar
assert.deepStrictEqual([...coinsSaved({ blocked: ['ADA', 'BNB'], all: true, coins })].sort(), ['ADA', 'BNB', 'NEW']);
assert.deepStrictEqual([...coinsSaved({ blocked: ['ADA'], coins })], ['ADA']);                       // sem a chave: só a lista
assert.ok(/inclusive moedas que entrarem depois/.test(COINS_ALL_MSG) && /não abre ciclos novos/.test(COINS_ALL_MSG));
// aviso e liberar: com a marca ligada o aviso aparece; liberar uma moeda desliga a marca (o handler zera draftAll)
assert.ok(main.includes('coinsSt.draftAll ? COINS_ALL_MSG'));
assert.ok(/if \(cb\.checked\) \{ coinsSt\.draft\.delete\(cb\.dataset\.coin\); coinsSt\.draftAll = false; \}/.test(main));
assert.ok(main.includes('coinsPayload(coinsSt.draft, coinsSt.draftAll)'));

console.log('ok');

// ordem = prioridade do robô: em uso primeiro, depois o ranking; sem nota no fim; empate de rank em ordem alfabética
const C = (coin, rank) => ({ coin, rank });
const ranked = [C('ZEC', null), C('ADA', 3), C('XRP', 1), C('BNB', undefined), C('TRX', 2), C('LTC', 2), C('SOL', 5), C('AAVE', null)];
assert.deepStrictEqual(ranked.slice().sort(coinsOrder(S('SOL'))).map(c => c.coin), ['SOL', 'XRP', 'LTC', 'TRX', 'ADA', 'AAVE', 'BNB', 'ZEC']);
assert.deepStrictEqual(ranked.slice().sort(coinsOrder(S())).map(c => c.coin), ['XRP', 'LTC', 'TRX', 'ADA', 'SOL', 'AAVE', 'BNB', 'ZEC']);
// duas em uso: entre elas também vale o ranking
assert.deepStrictEqual(ranked.slice().sort(coinsOrder(S('ZEC', 'ADA'))).map(c => c.coin).slice(0, 2), ['ADA', 'ZEC']);
