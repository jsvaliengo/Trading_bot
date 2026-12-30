// Cartão da troca automática (sem DOM): node tests/js/test_rotate_card.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const from = main.indexOf('    const ROT_WAIT = {'), to = main.indexOf('    const coinsSt = {');
assert.ok(from > 0 && to > from);
const listPt = main.match(/const listPt = [^\n]+;\n/)[0];
const { rotateInfo, rotateLog, rotateStuck } = new Function(`${listPt}${main.slice(from, to)}return { rotateInfo, rotateLog, rotateStuck };`)();

const view = { slots: 2, best: ['ETHUSDT', 'ADAUSDT'], leaves: 'HYPEUSDT', enters: 'ADAUSDT', wait: '', ranks: { ETHUSDT: 1, ADAUSDT: 2, HYPEUSDT: 4 } };
const X = { on: true, hasBot: true, paused: false, legs: 2 };
const info = (r, x) => rotateInfo(r, { ...X, ...x });

// desligada: mostra o que faria
let i = info({ coin: '', view }, { on: false });
assert.strictEqual(i.title, 'Se estivesse ligada agora: HYPE sairia');
assert.strictEqual(i.text, 'HYPE é a 4ª do ranking e ADA é a 2ª. HYPE terminaria no alvo e só depois ADA entraria.');
assert.ok(!i.keep && !i.run);
i = info({ coin: '', view: { ...view, wait: 'margin' } }, { on: false });
assert.ok(i.title.endsWith('nenhuma moeda sairia') && i.text.includes('por pouco'));

// trocando: 2, 1 ou nenhuma posição; pausado avisa que espera
i = info({ coin: 'HYPEUSDT', view });
assert.deepStrictEqual([i.title, i.keep, i.run], ['HYPE saindo → ADA entra quando fechar', 'HYPEUSDT', true]);
assert.ok(i.text.startsWith('HYPE tem 2 posições abertas: elas seguem com os degraus até o alvo') && i.text.endsWith('(agora é ADA).'));
assert.ok(info({ coin: 'HYPEUSDT', view }, { legs: 1 }).text.startsWith('HYPE tem 1 posição aberta: ela segue'));
assert.strictEqual(info({ coin: 'HYPEUSDT', view }, { legs: 0 }).text, 'HYPE já fechou: entra a melhor do ranking naquela hora (agora é ADA).');
assert.ok(info({ coin: 'HYPEUSDT', view: null }, { paused: true }).text.endsWith('a troca espera você retomar.'));
assert.strictEqual(info({ coin: 'HYPEUSDT', view: null }).title, 'HYPE saindo');

// à espera da nota da moeda que motivou a troca: não promete entrada de outra, com ou sem posição aberta
const unsure = { ...view, enters: 'LINKUSDT', unsure: ['ADAUSDT'] };
i = info({ coin: 'HYPEUSDT', view: unsure }, { legs: 0 });
assert.deepStrictEqual([i.title, i.text], ['HYPE saindo', 'HYPE já fechou. Aguardando a avaliação de ADA para confirmar a troca.']);
i = info({ coin: 'HYPEUSDT', view: unsure });
assert.ok(i.text.endsWith('e isso pode levar dias. Aguardando a avaliação de ADA para confirmar a troca.') && !i.text.includes('LINK'));

// em dia, e cada motivo de espera tem frase própria com as duas moedas no lugar certo
const calm = { ...view, leaves: '', enters: '' };
assert.strictEqual(info({ coin: '', view: calm }).text, 'ETH e ADA são as duas melhores do ranking agora, entre as liberadas. O Kepi confere de hora em hora.');
assert.ok(info({ coin: '', view: { ...calm, best: ['ETHUSDT'] } }).text.startsWith('ETH é a melhor do ranking agora'));
const waits = ['margin', 'age', 'paused', 'breaker', 'credit', 'leaving', 'slots'].map(wait => info({ coin: '', view: { ...view, wait } }));
assert.ok(waits.every(w => w.title === 'Nenhuma troca em andamento' && !/undefined|USDT/.test(w.text)));
assert.strictEqual(new Set(waits.map(w => w.text)).size, 7);
// os motivos que o robô manda são os mesmos que a tela sabe explicar
const py = fs.readFileSync(path.join(__dirname, '../../trading_bot/core/martingale_rotation.py'), 'utf8');
for (const why of py.match(/^WHY = \{[\s\S]*?\}$/m)[0].match(/"(\w+)":/g)) assert.ok(new RegExp(`\\b${why.slice(1, -2)}: '`).test(main), why);

// sem robô, sem ranking e state antigo (sem `rotation`)
assert.ok(info(undefined, { hasBot: false }).title.includes('não tem robô'));
assert.ok(info(undefined).title.includes('avaliando') && info({ coin: '', view: null }, { on: false, paused: true }).title.includes('pausado'));

// ligada mas sem efeito: diz o motivo em vez de "passa a seguir em até 30 segundos"
const m = { enabled: true, awaiting_start: false, rotation: { auto_pairs: true } };
assert.strictEqual(rotateStuck(m, true), '');
assert.strictEqual(rotateStuck({ ...m, rotation: undefined }, true), '');   // state antigo
const stuck = [rotateStuck(m, false), rotateStuck({ ...m, awaiting_start: true }, true), rotateStuck({ ...m, rotation: { auto_pairs: false } }, true)];
assert.ok(stuck[0].includes('parado') && stuck[1].includes('moeda inicial') && stuck[2].includes('desativada'));
assert.strictEqual(rotateStuck({ ...m, enabled: false }, true), stuck[0]);
i = info({ coin: '', view: null }, { stuck: stuck[2] });
assert.deepStrictEqual([i.title, i.text], ['Ligada, mas sem efeito agora', stuck[2]]);
assert.strictEqual(info({ coin: '', view: null }, { on: false, stuck: stuck[0] }).title, 'Sem comparação agora');

// histórico: a última linha e, se ela não for uma troca concluída, também a última troca
const w = (at) => `h${at}`, start = { at: 3, kind: 'start', coin: 'HYPEUSDT', to: 'ADAUSDT' }, enter = { at: 2, kind: 'enter', coin: 'BTCUSDT', to: 'HYPEUSDT' };
assert.deepStrictEqual(rotateLog([enter, start], w), ['h3 · HYPE começou a sair: ADA passou à frente no ranking.', 'Última troca: h2 · BTC saiu, HYPE entrou.']);
assert.deepStrictEqual(rotateLog([start, enter], w), ['Última troca: h2 · BTC saiu, HYPE entrou.']);
assert.deepStrictEqual(rotateLog([{ at: 1, kind: 'cancel', coin: 'HYPEUSDT', why: 'back' }], w), ['h1 · Troca de HYPE cancelada: ela voltou às melhores do ranking.']);
assert.ok(rotateLog([{ at: 1, kind: 'exit', coin: 'HYPEUSDT' }], w)[0].includes('pede menos moedas'));
assert.deepStrictEqual(rotateLog(undefined, w), []);
console.log('ok');
