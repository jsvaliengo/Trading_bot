// Teste do renderer de markdown do assistente (sem DOM real): node tests/js/test_assistant_md.js
'use strict';
const assert = require('assert');
const render = require('../../trading_bot/web/static/js/assistant-md.js');

// Shim mínimo de DOM: só o que o renderer usa; serializa com escape, como um navegador faria.
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
function node(tag) {
    return { tag, children: [], text: null,
        appendChild(c) { this.children.push(c); },
        set textContent(v) { this.text = String(v); this.children = []; },
        get textContent() { return this.text || ''; },
        get html() {
            const inner = this.text !== null ? esc(this.text) : this.children.map(c => c.html).join('');
            return this.tag ? `<${this.tag}>${inner}</${this.tag}>` : inner;
        } };
}
const doc = { createDocumentFragment: () => node(''), createElement: (t) => node(t), createTextNode: (v) => { const n = node(''); n.text = String(v); return n; } };
const md = (t) => render(t, doc).html;

assert.strictEqual(md('oi **tudo** bem'), '<p>oi <strong>tudo</strong> bem</p>');
assert.strictEqual(md('use `pnl` aqui'), '<p>use <code>pnl</code> aqui</p>');
assert.strictEqual(md('- a\n- **b**\n\n1. um\n2. dois'), '<ul><li>a</li><li><strong>b</strong></li></ul><ol><li>um</li><li>dois</li></ol>');
assert.strictEqual(md('## Título\ntexto\nlinha 2'), '<h4>Título</h4><p>texto<br></br>linha 2</p>');
assert.strictEqual(md('```\nx < 1\n```\nfim'), '<pre>x &lt; 1</pre><p>fim</p>');
// Texto do modelo nunca vira HTML: tags saem como texto escapado, inclusive dentro de negrito/código.
assert.strictEqual(md('<script>alert(1)</script> **<b>x</b>** `<i>`'),
    '<p>&lt;script&gt;alert(1)&lt;/script&gt; <strong>&lt;b&gt;x&lt;/b&gt;</strong> <code>&lt;i&gt;</code></p>');
assert.strictEqual(md(''), '');
assert.strictEqual(md(null), '');
console.log('assistant-md: ok');
