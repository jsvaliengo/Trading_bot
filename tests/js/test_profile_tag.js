// Selo do perfil no topo (renderProfileTag em main.js, DOM falso): node tests/js/test_profile_tag.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const main = fs.readFileSync(path.join(__dirname, '../../trading_bot/web/static/js/main.js'), 'utf8');
const src = main.match(/function renderProfileTag\([\s\S]+?\n {4}}\n/)[0];
const profiles = [['conservative', 'Conservador'], ['moderate', 'Moderado'], ['aggressive', 'Agressivo']].map(([key, name]) => ({ key, name }));
const RUN = { running: true, paused: false };

const cls = new Set(), tag = { textContent: '', classList: { toggle(c, on) { on ? cls.add(c) : cls.delete(c); } } };
function render(summary, { key = 'aggressive', bot = true, breaker = null, stale = false } = {}) {
    new Function('$', 'state', 'profileKey', 'accountHasBot', `${src}renderProfileTag();`)(
        () => tag, { stale, live: summary && { summary, breaker, sheet: { profiles } } }, () => key, () => bot);
    return cls.has('active');
}

for (const { key, name } of profiles) {   // mesmo elemento o tempo todo: o verde tem que sair quando o estado muda
    assert.strictEqual(render(RUN, { key }), true);
    assert.strictEqual(tag.textContent, name); assert.strictEqual(tag.title, `Estratégia ativa: ${name}`); assert.strictEqual(tag.ariaLabel, tag.title);
    for (const [why, s, o] of [['pausado', { running: true, paused: true }], ['parado', { running: false, paused: false }], ['sem robô', RUN, { bot: false }],
        ['defensivo', RUN, { breaker: { active: true } }], ['leitura falhou', RUN, { stale: true }], ['sem dados', null]]) {
        render(RUN, { key });
        assert.strictEqual(render(s, { key, ...o }), false, why);
        assert.strictEqual(tag.textContent, name); assert.doesNotMatch(tag.title, /ativa/); assert.strictEqual(tag.ariaLabel, null);
    }
}
console.log('ok test_profile_tag');
