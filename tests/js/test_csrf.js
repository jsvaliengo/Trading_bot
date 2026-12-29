// Token da sessão nos POSTs do painel (sendApi/renewCsrf/apiPost e os botões, em main.js): node tests/js/test_csrf.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const dir = path.join(__dirname, '../../trading_bot/web/static/js/');
const main = fs.readFileSync(dir + 'main.js', 'utf8');
const fn = (name) => main.match(new RegExp(`(?:async )?function ${name}\\([\\s\\S]+?\\n {4}}\\n`))[0];

// servidor falso: recusa (antes de agir) quem não traz o token atual; conta o que executou
function page({ token = 'novo', server = 'novo', user = 1, live = 200, down = false } = {}) {
    const log = [], ran = [];
    const reply = (status, body, headers = {}) => ({ status, ok: status < 400, headers: { get: (h) => headers[h] || null }, json: async () => body, text: async () => JSON.stringify(body) });
    const rawFetch = async (url, o = {}) => {
        log.push([o.method || 'GET', url, (o.headers || {})['X-CSRF-Token'], (o.headers || {})['X-2FA-Code'], o.body]);
        if (url === '/api/me') return reply(200, { user: { id: user }, csrf: server });
        if ((o.method || 'GET') === 'GET') return reply(200, {});
        if ((o.headers || {})['X-CSRF-Token'] !== server) return reply(400, { ok: false, error: 'Recarregue a página e tente de novo.' }, { 'X-CSRF-Refused': '1' });
        ran.push(url);
        if (down) throw new TypeError('Failed to fetch');   // executou, mas a resposta se perdeu
        return reply(live, live < 400 ? { ok: true } : { ok: false, error: 'falhou' });
    };
    const document = { body: { dataset: { csrf: token, userId: '1' } } }, notices = [];
    const f = new Function('rawFetch', 'document', 'askCode', 'formModal', 'reqRefresh', 'esc', 'loadClients', 'withAccount',
        `${['sendApi', 'renewCsrf', 'apiPost', 'postControl', 'setDefensive'].map(fn).join('')}
        const fetch = sendApi; return { sendApi, postControl, setDefensive, apiPost };`)(
        rawFetch, document, async () => '123456', (o) => { notices.push(o); }, () => {}, String, () => {}, (u) => u);
    return { ...f, log, ran, notices, document };
}

(async () => {
    // token em dia: um pedido só, com token e código
    let p = page();
    await p.postControl('/api/control/pause');
    assert.deepStrictEqual(p.log, [['POST', '/api/control/pause', 'novo', '123456', '{}']]);
    assert.deepStrictEqual(p.notices, []);

    // token velho: recusado, renova e repete uma vez, com o mesmo corpo e código; a ação roda uma vez só
    p = page({ token: 'velho' });
    await p.postControl('/api/control/close_all', { reason: 'x' });
    assert.deepStrictEqual(p.log.map(l => l.slice(0, 3)), [['POST', '/api/control/close_all', 'velho'], ['GET', '/api/me', undefined], ['POST', '/api/control/close_all', 'novo']]);
    assert.deepStrictEqual(p.log[0].slice(3), p.log[2].slice(3));
    assert.deepStrictEqual(p.ran, ['/api/control/close_all']);
    assert.strictEqual(p.document.body.dataset.csrf, 'novo');
    assert.deepStrictEqual(p.notices, []);

    // outra pessoa entrou neste navegador: não repete e avisa
    p = page({ token: 'velho', user: 2 });
    await p.postControl('/api/control/close_all');
    assert.deepStrictEqual(p.ran, []); assert.strictEqual(p.log.length, 2);
    assert.match(p.notices[0].hint, /Recarregue a página e tente de novo/);

    // erro do servidor ou resposta perdida depois de executar: nunca repete, e avisa
    for (const o of [{ live: 500 }, { live: 502 }, { live: 400 }, { down: true }]) {
        p = page(o);
        await p.postControl('/api/control/close_all');
        assert.strictEqual(p.log.length, 1, JSON.stringify(o)); assert.strictEqual(p.ran.length, 1); assert.strictEqual(p.notices.length, 1);
    }

    // freio em várias contas: cada uma com token; a falha aparece
    p = page({ token: 'velho' });
    await p.setDefensive([1, 2], true);
    assert.deepStrictEqual(p.ran, ['/api/control/defensive?account=1', '/api/control/defensive?account=2']);
    p = page({ token: 'velho', user: 2 });
    await p.setDefensive([1], true);
    assert.deepStrictEqual(p.ran, []); assert.match(p.notices[0].hint, /conta #1: Recarregue/);

    // leitura e endereço de fora não levam o token
    p = page();
    await p.sendApi('/api/live'); await p.sendApi('https://exemplo.com/x', { method: 'POST' }).catch(() => {});
    assert.deepStrictEqual(p.log.map(l => l[2]), [undefined, undefined]);

    // cada botão de operação passa por postControl/apiPost, e todo fetch do painel pelo wrapper
    for (const a of ['pause', 'resume', 'defensive', 'close_all']) assert.match(main, new RegExp(`postControl\\('/api/control/${a}'`));
    assert.match(main, /apiPost\(`\/api\/positions\/\$\{encodeURIComponent\(sym\)\}\/close`, \{ confirm: sym, side \}, 'POST', code\)/);
    assert.match(main, /window\.fetch = async \(url, opts\) => \{\n\s+const r = await sendApi\(url, opts\);/);
    for (const f of fs.readdirSync(dir).filter(x => x.endsWith('.js'))) assert.doesNotMatch(fs.readFileSync(dir + f, 'utf8'), /XMLHttpRequest|sendBeacon/, f);
    console.log('ok test_csrf');
})().catch((e) => { console.error(e); process.exit(1); });
