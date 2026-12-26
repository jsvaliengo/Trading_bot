/*
 * Assistente: painel lateral que conversa com POST /api/assistant (só leitura).
 * Carregado só com TRADING_BOT_ASSISTANT_ENABLED; visível para todo usuário. Escopos: "account" (conta com bot),
 * "operator" (admin) e "onboarding" (primeiros passos: só docs, qualquer usuário; padrão quando a conta exibida não tem bot).
 * `fetch` já vem patchado pelo main.js (anexa ?account=N e trata 401).
 */
(function () {
    'use strict';
    const $ = (id) => document.getElementById(id);
    const btn = $('assistant-btn'), panel = $('assistant'), msgs = $('assistant-messages'), form = $('assistant-form'),
        input = $('assistant-input'), send = $('assistant-send'), quota = $('assistant-quota');
    if (!btn || !panel) return;
    // Casca de celular (mobile.js): tela cheia. O foco no campo fica por conta do toque: focar sozinho abriria o teclado sobre a conversa.
    const app = 'app' in document.documentElement.dataset, vv = window.visualViewport, shell = document.querySelector('.shell');
    const focusInput = () => { if (!app) input.focus(); };
    let billing = null;
    function renderQuota() {
        const b = billing; if (!b) return;
        if (typeof b.free_remaining !== 'number') quota.textContent = '';
        else if (b.free_remaining > 0) quota.textContent = b.free_remaining + ' grátis restantes hoje';
        else quota.textContent = 'Cobrando dos créditos' + (b.charged_usdt > 0 ? ' (≈ ' + window.orbeMoney(b.charged_usdt) + ' por mensagem · Saldo ' + window.orbeMoney(b.balance) + ')' : '');
    }
    $('fx-toggle').addEventListener('click', renderQuota);   // o main.js já trocou a moeda (ouvinte registrado antes)
    const sel = document.getElementById('acct-sel');
    const hasBot = (sel ? sel.selectedOptions[0].dataset.hasBot : document.body.dataset.hasBot) === '1';

    // Card "Resumo de ontem": GET /api/report/daily (gravado ou gerado agora); 3 blocos pelos títulos; sem IA = fallback do código.
    const card = $('report-card');
    // "…esperando o preço voltar: ADAUSDT (aposta na alta, 4 entradas), BNBUSDT (…), …" com 3 pares ou mais vira lista:
    // devolve a introdução e os itens (par sem o USDT + o que está entre parênteses); qualquer outra frase segue como texto.
    const PAIR_ITEM = /([A-Z0-9]{2,15})\s*\(([^()]*)\)/g;
    function pairList(line) {
        const cut = line.indexOf(': '); if (cut < 0) return null;
        const tail = line.slice(cut + 2), items = [...tail.matchAll(PAIR_ITEM)];
        if (items.length < 3 || tail.replace(PAIR_ITEM, '').replace(/\s+e\s+|[,;.\s]/g, '') !== '') return null;
        return { intro: line.slice(0, cut) + '.', items: items.map(m => ({ sym: m[1].replace(/USDT$/, ''), note: m[2].replace(/^aposta\s+/i, '').replace(/,\s*/g, ' · ').trim() })) };
    }
    async function loadReport(force) {
        if (!card) return;
        try {
            const r = await fetch('/api/report/daily' + (force ? '?force=1' : ''), { credentials: 'include' });
            const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            const blocks = $('report-blocks'); blocks.innerHTML = '';
            // resumos gravados antes do padrão brasileiro trazem "263.13 USDT": só o decimal colado em USDT vira vírgula
            const br = (s) => s.replace(/(\d)\.(\d{2})(?=\s*USDT)/g, '$1,$2');
            const lines = br(String(d.content || '')).split('\n').map(s => s.trim()).filter(Boolean);
            let cur = null, p = null;
            const block = (title) => { cur = document.createElement('div'); cur.className = 'report-block'; cur.appendChild(document.createElement('h3')).textContent = title; blocks.appendChild(cur); p = null; };
            lines.forEach(line => {
                const title = line.replace(/[:：]$/, '');
                if (['ONTEM', 'ATENÇÃO', 'HOJE'].includes(title)) { block(title); return; }
                if (!cur) block('RESUMO');
                const list = pairList(line);
                if (list) {   // frase que enumera pares: introdução + um selo por par (textContent: nada de HTML vindo do servidor)
                    cur.appendChild(document.createElement('p')).textContent = list.intro;
                    const ul = cur.appendChild(document.createElement('ul')); ul.className = 'report-pairs';
                    list.items.forEach(it => { const li = ul.appendChild(document.createElement('li')); li.appendChild(document.createElement('b')).textContent = it.sym; li.append(' ' + it.note); });
                    p = null; return;
                }
                if (!p) p = cur.appendChild(document.createElement('p'));
                p.textContent += (p.textContent ? ' ' : '') + line;
            });
            // alertas reais (reinícios, dia no prejuízo) vêm prontos do servidor: selo visível acima do texto, não frase no parágrafo
            const al = $('report-alerts'), list = Array.isArray(d.alerts) ? d.alerts : [];
            al.innerHTML = '';
            list.forEach(a => {
                const el = document.createElement('div'); el.className = 'report-alert ' + (a.level === 'bad' ? 'bad' : 'warn');
                el.innerHTML = '<span class="ra-ic" aria-hidden="true">!</span><b class="ra-t"></b><span class="ra-d"></span>';
                el.querySelector('.ra-t').textContent = a.title || ''; el.querySelector('.ra-d').textContent = a.detail || '';
                al.appendChild(el);
            });
            al.hidden = !list.length; card.classList.toggle('has-alert', list.some(a => a.level === 'bad'));
            $('report-sub').textContent = 'dia ' + String(d.day).split('-').reverse().join('/');
            const at = d.generated_at ? new Date(d.generated_at) : null;
            $('report-foot').textContent = d.fallback ? 'resumo automático (sem IA)'
                : `gerado às ${at ? at.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : '—'} · ${d.model || 'modelo'}`;
            card.hidden = false;
        } catch (e) { console.warn('resumo de ontem falhou:', e); if (card) card.hidden = true; }
    }
    const regen = $('report-regen');
    if (regen) regen.addEventListener('click', (e) => { e.preventDefault(); regen.textContent = 'gerando…'; loadReport(true).then(() => { regen.textContent = 'regenerar'; }); });
    if (hasBot) loadReport(false);

    const CSRF = document.body.dataset.csrf || '';
    // Escopo: "account" (conta com bot), "operator" (admin: logs/workers/heartbeat) ou "onboarding" (só docs); conversa separada por escopo.
    let scope = hasBot ? 'account' : 'onboarding', conversationId = null, quotaHit = false;
    const HINT = { account: 'Só lê os dados desta conta e explica; não opera nem recomenda ordens.',
                  operator: 'Lê logs, reinícios, heartbeat e control.json só da conta exibida; não executa nada.',
                  onboarding: 'Explica o serviço, os riscos e os termos; não acessa dados da sua conta.' };
    const PLACEHOLDER = { account: 'Pergunte sobre a conta…', operator: 'Pergunte sobre logs, workers, reinícios, heartbeat…', onboarding: 'Pergunte como o serviço funciona…' };
    const key = () => 'tradingbot-assistant-conv:' + (scope === 'onboarding' ? scope : (scope === 'operator' ? 'operator:' : '') + (sel ? sel.value : '1'));   // operador: conversa por conta
    const qs = () => (scope === 'account' ? '' : '&scope=' + scope);
    function loadConversation() { conversationId = null; try { conversationId = parseInt(sessionStorage.getItem(key()), 10) || null; } catch (e) { /* storage bloqueado */ } }
    loadConversation();
    const scopeTabs = $('assistant-scope');
    function showScope() {
        scopeTabs.querySelectorAll('.chip').forEach(c => { const on = c.dataset.scope === scope; c.classList.toggle('on', on); c.setAttribute('aria-selected', on ? 'true' : 'false'); });
        panel.dataset.scope = scope; $('assistant-hint').textContent = HINT[scope]; input.placeholder = PLACEHOLDER[scope];
    }
    const acctChip = scopeTabs.querySelector('[data-scope="account"]');
    if (acctChip) acctChip.hidden = !hasBot;   // conta exibida sem robô: só primeiros passos (e operador para o admin)
    showScope();
    scopeTabs.addEventListener('click', (e) => {
        const b = e.target.closest('.chip'); if (!b || b.dataset.scope === scope) return;
        scope = b.dataset.scope; showScope();
        loadConversation(); loadHistory(); focusInput();
    });

    const SUGGEST = { account: ['Como está minha conta hoje?', 'Quanto já ganhei desde o início?', 'Por que tem posição aberta com prejuízo?'],
                      operator: ['Algum erro nas últimas 24 h?', 'O robô desta conta está rodando?', 'O que diz o heartbeat?'],
                      onboarding: ['Como funciona o robô?', 'Quais são os riscos?', 'Como funcionam os créditos?', 'O que preciso fazer para começar?'] };
    const WELCOME = { account: 'Olá. Eu leio os dados desta conta e explico em português simples o que o robô está fazendo. Pergunte à vontade.',
                      operator: 'Olá. Leio logs, reinícios, heartbeat e control.json da conta exibida. Pergunte à vontade.',
                      onboarding: 'Olá. Eu explico como o serviço funciona, os riscos, os créditos e os termos de uso. Pergunte à vontade.' };
    const fmtTime = (ts) => (ts ? new Date(ts) : new Date()).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
    const scrollDown = () => { msgs.scrollTop = msgs.scrollHeight; };

    // Computador: o rosto do Kepi por cima do selo "IA". Quem decide se ele aparece é o CSS: conta em ordem (body.kepi-ok, do kepi.js) e fora do Operador
    const KEPI = app ? null : window.orbeKepi;
    function kepiImg(name, size) { const i = document.createElement('img'); i.alt = ''; i.width = i.height = size; i.src = KEPI.art(name); return i; }
    function face(av) { if (KEPI) av.appendChild(kepiImg('esperando-cartao', 36)); }
    face(panel.querySelector('.assistant-head .ai-avatar'));

    // Bolha (estrutura da conversa de chamados do CRM): usuário à direita, IA à esquerda com avatar; rodapé "leu: …" + hora.
    function bubble(role, text, tools, ts) {
        const el = document.createElement('div');
        el.className = 'msg msg-' + role;   // prefixo: 'assistant' sozinho colidiria com .assistant (o painel)
        if (role === 'assistant') { const av = document.createElement('span'); av.className = 'ai-avatar'; av.setAttribute('aria-hidden', 'true'); av.textContent = 'IA'; face(av); el.appendChild(av); }
        const body = document.createElement('div'); body.className = 'msg-body';
        const b = document.createElement('div'); b.className = 'msg-bubble';
        if (role === 'assistant') b.appendChild(window.renderAssistantMarkdown(text)); else b.textContent = text;
        body.appendChild(b);
        if (role !== 'system') {
            const meta = document.createElement('div'); meta.className = 'msg-meta';
            meta.textContent = (tools && tools.length ? 'leu: ' + tools.join(', ') + ' · ' : '') + fmtTime(ts);
            body.appendChild(meta);
        }
        el.appendChild(body); msgs.appendChild(el); scrollDown();
        return el;
    }
    function typing() {
        const el = bubble('assistant', '');
        el.classList.add('msg-typing');
        const b = el.querySelector('.msg-bubble'); b.textContent = '';
        for (let i = 0; i < 3; i++) b.appendChild(document.createElement('i'));
        el.querySelector('.msg-meta').textContent = 'pensando…';
        scrollDown();
        return el;
    }
    const fail = (text) => bubble('system', text);
    function emptyState() {
        msgs.innerHTML = '';
        const kepi = KEPI && scope !== 'operator' && document.body.classList.contains('kepi-ok');
        if (kepi && scope === 'onboarding') { const i = kepiImg('explicando-passos', 150); i.className = 'kepi-hello'; msgs.appendChild(i); }
        const el = bubble('assistant', kepi ? WELCOME[scope].replace('Olá. Eu', 'Olá, eu sou o Kepi. Eu') : WELCOME[scope]);
        const wrap = document.createElement('div'); wrap.className = 'assistant-suggest';
        SUGGEST[scope].forEach((q) => {
            const c = document.createElement('button'); c.type = 'button'; c.className = 'suggest'; c.textContent = q;
            c.addEventListener('click', () => { input.value = q; form.requestSubmit(); });
            wrap.appendChild(c);
        });
        el.querySelector('.msg-body').appendChild(wrap);
    }

    async function loadHistory() {
        if (!conversationId) { emptyState(); return; }
        const r = await fetch('/api/assistant/history?conversation_id=' + conversationId + qs(), { credentials: 'include' });
        if (!r.ok) { conversationId = null; emptyState(); return; }
        const d = await r.json();
        const list = d.messages || [];
        if (!list.length) { emptyState(); return; }
        msgs.innerHTML = '';
        list.forEach(m => bubble(m.role, m.content, m.tool_calls, m.ts));
    }
    function newConversation() {
        conversationId = null;
        try { sessionStorage.removeItem(key()); } catch (e) { /* storage bloqueado */ }
        emptyState(); focusInput();
    }
    // Textarea cresce com o texto (até ~6 linhas); volta a 1 linha depois de enviar.
    const autoGrow = () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 160) + 'px'; };
    input.addEventListener('input', autoGrow);

    // O teclado do iPhone não encolhe a página, só o visualViewport: com ele aberto o painel ocupa a parte visível. Fechado, vale o CSS.
    function fitKeyboard() {
        const open = document.documentElement.clientHeight - vv.height * vv.scale > 120;
        if (open && vv.scale > 1.01) return;   // zoom feito pela pessoa: o painel não persegue os dedos
        panel.style.cssText = open ? `top:${vv.offsetTop}px;bottom:auto;height:${vv.height}px` : '';
        if (open !== panel.classList.contains('kb')) { panel.classList.toggle('kb', open); scrollDown(); }
    }
    let backY = 0;
    if (app && vv) { vv.addEventListener('resize', fitKeyboard); vv.addEventListener('scroll', fitKeyboard); }

    btn.addEventListener('click', () => {
        panel.hidden = !panel.hidden; if (panel.hidden) return;
        loadHistory(); focusInput();
        if (app) { backY = window.scrollY; shell.inert = true; panel.tabIndex = -1; panel.focus({ preventScroll: true }); }
    });
    const close = () => {
        panel.hidden = true;
        if (!app) { btn.focus(); return; }
        shell.inert = false; window.scrollTo(0, backY);
        document.querySelector('[data-app-click="assistant-btn"]').focus({ preventScroll: true });
    };
    $('assistant-close').addEventListener('click', close);
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !panel.hidden) close(); });
    $('assistant-new').addEventListener('click', newConversation);
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } });

    form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const message = input.value.trim();
        if (!message || send.disabled) return;
        const suggest = msgs.querySelector('.assistant-suggest'); if (suggest) suggest.remove();
        bubble('user', message);
        const pending = typing();
        input.value = ''; autoGrow(); send.disabled = true; input.disabled = true;
        try {
            const r = await fetch('/api/assistant', { method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF },
                body: JSON.stringify({ message, conversation_id: conversationId, scope }) });
            const d = await r.json().catch(() => ({}));
            pending.remove();
            if (!r.ok) {
                fail(d.error || ({ 429: 'Limite diário de mensagens atingido', 402: 'Sem crédito para o assistente; recarregue créditos', 409: 'Aguarde a resposta anterior', 502: 'Assistente indisponível agora' }[r.status] || ('HTTP ' + r.status)));
                if (r.status === 402 || (r.status === 429 && !r.headers.get('Retry-After'))) quotaHit = true;   // rate limit (Retry-After) é passageiro
                return;
            }
            conversationId = d.conversation_id;
            try { sessionStorage.setItem(key(), String(conversationId)); } catch (e2) { /* storage bloqueado */ }
            bubble('assistant', d.reply, d.tool_calls);
            billing = d.billing || {}; renderQuota();
        } catch (e3) {
            pending.remove();
            fail('Sem resposta do servidor');
        } finally {
            send.disabled = quotaHit;
            input.disabled = false; focusInput();
        }
    });
})();
