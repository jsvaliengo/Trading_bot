// Status do robô em destaque (botStatus e renderBotStatus em main.js, DOM falso): node tests/js/test_bot_status.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = ['botStatus', 'renderBotStatus'].map(f => main.match(new RegExp(`function ${f}\\([\\s\\S]+?\\n {4}}\\n`))[0]).join('');
const fmt = { ago: (sec) => `${Math.round(sec / 60)} min`, time: () => '19:39' };

function make(APP = null) {
    const els = {}, writes = {};
    const $ = (id) => {
        if (els[id]) return els[id];
        let text = '';
        writes[id] = 0;
        return (els[id] = { title: '', className: '', dataset: {}, hidden: undefined,
            get textContent() { return text; }, set textContent(v) { writes[id]++; text = v; } });
    };
    const f = new Function('$', 'fmt', 'APP', `${src}return { botStatus, renderBotStatus };`)($, fmt, APP);
    return { $, writes, ...f };
}
const { botStatus } = make();
const RUN = { running: true, paused: false }, PAUSED = { running: true, paused: true }, DOWN = { running: false, paused: false };
const base = { h: {}, brk: {}, sc: { needed: false }, credits: { level: 'ok', exhausted: false, balance: 50 }, stale: false, staleSec: 0, npos: 21, mine: true };
const st = (s, over = {}) => botStatus(s, Object.assign({}, base, over));

// funcionando: verde, bolinha; a frase conta as posições (singular, plural, nenhuma). Pausar/Retomar/defensivo e a moeda
// inicial são do Controle rápido, no mesmo cartão: o Status só tem botão para comprar créditos
let r = st(RUN);
assert.deepStrictEqual([r.k, r.i, r.t, !!r.buy], ['ok', 'dot', 'Funcionando', false]);
assert.strictEqual(r.d, 'Abre rodadas novas sozinho e acompanha as 21 posições abertas.');
assert.strictEqual(st(RUN, { npos: 1 }).d, 'Abre rodadas novas sozinho e acompanha a posição aberta.');
assert.strictEqual(st(RUN, { npos: 0 }).d, 'Abre rodadas novas sozinho.');

// pausado: âmbar, motivo do servidor quando houver
r = st(PAUSED, { h: { paused_reason: 'o robô sempre liga pausado; dê play para operar' } });
assert.deepStrictEqual([r.k, r.i, r.t, !!r.buy], ['warn', 'pause', 'Pausado', false]);
assert.strictEqual(r.d, 'Não abre operações novas; as 21 posições abertas seguem monitoradas. Motivo: o robô sempre liga pausado; dê play para operar.');
assert.strictEqual(st(PAUSED, { npos: 1 }).d, 'Não abre operações novas; a posição aberta segue monitorada.');
assert.strictEqual(st(PAUSED, { npos: 0 }).d, 'Não abre operações novas.');
assert.strictEqual(st(PAUSED, { h: { paused_reason: 'drawdown ≥ 20% do pico (regra do forward test)' } }).k, 'bad');   // limite de queda: vermelho

// sem moeda inicial: o play está travado (vence o "pausado"); o botão é o "Escolher moeda inicial" do Controle
r = st(PAUSED, { sc: { needed: true } });
assert.deepStrictEqual([r.k, r.t, !!r.buy], ['warn', 'Aguardando a moeda inicial', false]);

// parado: vermelho (nada que o cliente resolva no painel)
r = st(DOWN);
assert.deepStrictEqual([r.k, r.i, r.t, !!r.buy], ['bad', 'stop', 'Parado', false]);

// defensivo: à mão ou automático (este diz o motivo e até quando)
r = st(RUN, { brk: { active: true, manual: true, reason: 'manual' } });
assert.deepStrictEqual([r.k, r.i, r.t], ['warn', 'shield', 'Modo defensivo']);
assert.match(r.d, /^Ligado por você: sem rodadas novas; as escadas abertas seguem/);
r = st(RUN, { brk: { active: true, manual: false, reason: 'BTC caiu 3.2% em 15 min', until: '2026-12-22T22:39:00Z' } });
assert.match(r.d, /^Freio automático \(BTC caiu 3\.2% em 15 min\) até 19:39: sem rodadas novas/);
assert.strictEqual(st(PAUSED, { brk: { active: true, manual: true } }).t, 'Pausado');   // pausado vence o defensivo (como no Resumo)

// sem crédito: vermelho, Comprar créditos; conta isenta nunca cai aqui
r = st(RUN, { credits: { level: 'bad', exhausted: true, balance: 0 } });
assert.deepStrictEqual([r.k, r.i, r.t, r.buy], ['bad', 'alert', 'Sem créditos', true]);
assert.strictEqual(st(RUN, { credits: { level: 'ok', exhausted: false, balance: -1 } }).buy, true);
assert.strictEqual(st(RUN, { credits: { level: 'exempt', exhausted: true, balance: 0 } }).t, 'Funcionando');
assert.strictEqual(st(RUN, { credits: null }).t, 'Funcionando');

// sem atualização: cinza, sem botão, vence qualquer estado (o dado pode estar velho)
r = st(RUN, { stale: true, staleSec: 300, credits: { level: 'bad', exhausted: true, balance: 0 } });
assert.deepStrictEqual([r.k, r.t, !!r.buy], ['off', 'Sem atualização', false]);
assert.match(r.d, /^Sem dados novos há 5 min/);

// observador: vê o estado, nunca o botão
r = st(RUN, { mine: false, credits: { level: 'bad', exhausted: true } });
assert.deepStrictEqual([r.t, r.buy], ['Sem créditos', false]);

// render: some sem robô; cor/ícone na caixa; moedas pelo nome (mais de 3 marcam a caixa para a lista quebrar em linhas);
// "Comprar créditos" só sem crédito
let d = make();
d.renderBotStatus(null, 0, [], 0);
assert.strictEqual(d.$('bot-st').hidden, true);
d.renderBotStatus(d.botStatus(RUN, base), Date.now() - 600e3, ['ADA', 'AVAX', 'BCH', 'BTC'], 21);
assert.strictEqual(d.$('bot-st').hidden, false);
assert.strictEqual(d.$('bot-st').className, 'bot-st ok'); assert.strictEqual(d.$('bot-st').dataset.i, 'dot');
assert.strictEqual(d.$('bot-st-t').textContent, 'Funcionando');
assert.strictEqual(d.$('bot-st-coins').textContent, 'ADA, AVAX, BCH, BTC'); assert.strictEqual(d.$('bot-st').dataset.coins, 'many');
assert.strictEqual(d.$('bot-st-pos').textContent, '21'); assert.strictEqual(d.$('bot-st-last').textContent, 'há 10 min');
assert.strictEqual(d.$('bot-st-act').hidden, true);
d.renderBotStatus(d.botStatus(RUN, base), Date.now() - 600e3, ['ADA', 'AVAX', 'BCH', 'BTC'], 21);
assert.strictEqual(d.writes['bot-st-t'], 1);   // aria-live: o mesmo estado não é reescrito (o leitor de tela não repete a cada poll)
d.$('bot-st').className += ' lt1180 lt1000';   // largura medida pelo ResizeObserver: o poll troca a cor sem apagar a largura
d.renderBotStatus(d.botStatus(PAUSED, base), 0, ['HYPE'], 0);
assert.strictEqual(d.$('bot-st').className, 'bot-st warn lt1180 lt1000'); assert.strictEqual(d.$('bot-st').dataset.i, 'pause');
assert.strictEqual(d.writes['bot-st-t'], 2);
assert.strictEqual(d.$('bot-st-coins').textContent, 'HYPE'); assert.strictEqual(d.$('bot-st').dataset.coins, 'few');
assert.strictEqual(d.$('bot-st-last').textContent, '—');
assert.strictEqual(d.$('bot-st-act').hidden, true);
d.renderBotStatus(d.botStatus(RUN, Object.assign({}, base, { credits: { level: 'bad', exhausted: true, balance: 0 } })), 0, ['HYPE'], 0);
assert.strictEqual(d.$('bot-st').className, 'bot-st bad lt1180 lt1000'); assert.strictEqual(d.$('bot-st-act').hidden, false);
d.renderBotStatus(d.botStatus(DOWN, base), 0, [], 0);
assert.strictEqual(d.$('bot-st-act').hidden, true); assert.strictEqual(d.$('bot-st-coins').textContent, '—');
// celular: o cartão some (o mobile.js já tem o do robô), senão repetiria o status e esconderia o aviso vermelho do topo
d = make({});
d.renderBotStatus(d.botStatus(DOWN, base), 0, [], 0);
assert.strictEqual(d.$('bot-st').hidden, true);
console.log('ok test_bot_status');
