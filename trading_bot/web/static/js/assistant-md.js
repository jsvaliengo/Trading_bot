/*
 * Markdown mínimo do assistente → DOM, sem innerHTML: o texto do modelo vira só nós de texto
 * (`<script>` sai como texto). Suporta **negrito**, `código`, ``` bloco ```, listas "- " / "1. ",
 * títulos "## " e parágrafos/quebras. `doc` é injetável para o teste rodar em node (tests/js/).
 */
(function (root) {
    'use strict';
    function renderMarkdown(text, doc) {
        doc = doc || document;
        const frag = doc.createDocumentFragment();
        function inline(parent, s) {
            const re = /(`[^`]+`)|(\*\*[^*]+\*\*)/g;
            let last = 0, m;
            while ((m = re.exec(s))) {
                if (m.index > last) parent.appendChild(doc.createTextNode(s.slice(last, m.index)));
                const el = doc.createElement(m[1] ? 'code' : 'strong');
                el.textContent = m[1] ? m[1].slice(1, -1) : m[2].slice(2, -2);
                parent.appendChild(el);
                last = re.lastIndex;
            }
            if (last < s.length) parent.appendChild(doc.createTextNode(s.slice(last)));
        }
        let para = [], list = null, listTag = '', pre = null;
        const flushP = () => {
            if (!para.length) return;
            const p = doc.createElement('p');
            para.forEach((l, i) => { if (i) p.appendChild(doc.createElement('br')); inline(p, l); });
            frag.appendChild(p); para = [];
        };
        const endList = () => { list = null; listTag = ''; };
        String(text || '').replace(/\r/g, '').split('\n').forEach((raw) => {
            if (pre) { if (raw.trim() === '```') { pre = null; } else { pre.textContent += (pre.textContent ? '\n' : '') + raw; } return; }
            const line = raw.trim();
            let m;
            if (line.startsWith('```')) { flushP(); endList(); pre = doc.createElement('pre'); frag.appendChild(pre); return; }
            if (!line) { flushP(); endList(); return; }
            if ((m = /^#{1,6}\s+(.*)$/.exec(line))) { flushP(); endList(); const h = doc.createElement('h4'); inline(h, m[1]); frag.appendChild(h); return; }
            if ((m = /^(?:[-*•]|\d+[.)])\s+(.*)$/.exec(line))) {
                flushP();
                const tag = /^\d/.test(line) ? 'ol' : 'ul';
                if (!list || listTag !== tag) { list = doc.createElement(tag); listTag = tag; frag.appendChild(list); }
                const li = doc.createElement('li'); inline(li, m[1]); list.appendChild(li); return;
            }
            endList(); para.push(line);
        });
        flushP();
        return frag;
    }
    if (typeof module !== 'undefined' && module.exports) module.exports = renderMarkdown;
    else root.renderAssistantMarkdown = renderMarkdown;
})(typeof window !== 'undefined' ? window : this);
