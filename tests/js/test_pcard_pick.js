// Cartões de perfil (sem DOM): node tests/js/test_pcard_pick.js
// pcardPick vive no main.js; extrai o texto e avalia isolado com nós falsos (só closest/dataset).
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const pcardPick = new Function(`${main.match(/const pcardPick = [^\n]+;\n/)[0]}return pcardPick;`)();

const card = (key) => ({ dataset: { pcard: key }, closest: (s) => (s === '[data-pcard]' ? card(key) : null) });
const inCard = (key) => ({ closest: (s) => (s === '[data-pcard]' ? card(key) : null) });          // texto/lista dentro do cartão
const useBtn = (key) => ({ closest: (s) => (s === 'button' ? {} : s === '[data-pcard]' ? card(key) : null) });
const outside = { closest: () => null };

// clique (sem tecla) no cartão ou em algo dentro dele escolhe o perfil da tabela
assert.strictEqual(pcardPick(card('conservative'), undefined), 'conservative');
assert.strictEqual(pcardPick(inCard('aggressive'), undefined), 'aggressive');
// o botão "Usar este perfil" nunca troca a tabela (nem por clique nem por Enter/Espaço nele)
assert.strictEqual(pcardPick(useBtn('moderate'), undefined), null);
assert.strictEqual(pcardPick(useBtn('moderate'), 'Enter'), null);
assert.strictEqual(pcardPick(useBtn('moderate'), ' '), null);
// teclado no cartão: só Enter e Espaço
assert.strictEqual(pcardPick(card('moderate'), 'Enter'), 'moderate');
assert.strictEqual(pcardPick(card('moderate'), ' '), 'moderate');
assert.strictEqual(pcardPick(card('moderate'), 'Tab'), null);
assert.strictEqual(pcardPick(card('moderate'), 'a'), null);
// fora de qualquer cartão
assert.strictEqual(pcardPick(outside, undefined), null);

console.log('ok');
