/*
 * Assistente da conta: painel lateral que conversa com POST /api/assistant (só leitura).
 * Carregado só com TRADING_BOT_ASSISTANT_ENABLED; o botão aparece só quando a conta exibida tem bot.
 * `fetch` já vem patchado pelo main.js (anexa ?account=N e trata 401).
 */
(function () {
    'use strict';
    const $ = (id) => document.getElementById(id);
    const btn = $('assistant-btn'), panel = $('assistant'), msgs = $('assistant-msgs'), form = $('assistant-form'),
        input = $('assistant-input'), send = $('assistant-send'), err = $('assistant-error'), quota = $('assistant-quota');
    if (!btn || !panel) return;
    const sel = document.getElementById('acct-sel');
    const hasBot = (sel ? sel.selectedOptions[0].dataset.hasBot : document.body.dataset.hasBot) === '1';
    if (!hasBot) return;
    btn.hidden = false;

    // Card "Resumo de ontem": GET /api/report/daily (gravado ou gerado agora); 3 blocos pelos títulos; sem IA = fallback do código.
    const card = $('report-card');
    async function loadReport(force) {
        if (!card) return;
        try {
            const r = await fetch('/api/report/daily' + (force ? '?force=1' : ''), { credentials: 'include' });
            const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            const blocks = $('report-blocks'); blocks.innerHTML = '';
            const lines = String(d.content || '').split('\n').map(s => s.trim()).filter(Boolean);
            let cur = null;
            lines.forEach(line => {
                const title = line.replace(/[:：]$/, '');
                if (['ONTEM', 'ATENÇÃO', 'HOJE'].includes(title)) { cur = document.createElement('div'); cur.className = 'report-block'; cur.innerHTML = '<h3></h3><p></p>'; cur.querySelector('h3').textContent = title; blocks.appendChild(cur); return; }
                if (!cur) { cur = document.createElement('div'); cur.className = 'report-block'; cur.innerHTML = '<h3>RESUMO</h3><p></p>'; blocks.appendChild(cur); }
                const p = cur.querySelector('p'); p.textContent += (p.textContent ? ' ' : '') + line;
            });
            $('report-sub').textContent = 'dia ' + String(d.day).split('-').reverse().join('/');
            const at = d.generated_at ? new Date(d.generated_at) : null;
            $('report-foot').textContent = d.fallback ? 'resumo automático (sem IA)'
                : `gerado às ${at ? at.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : '—'} · ${d.model || 'modelo'}`;
            card.hidden = false;
        } catch (e) { console.warn('resumo de ontem falhou:', e); if (card) card.hidden = true; }
    }
    const regen = $('report-regen');
    if (regen) regen.addEventListener('click', (e) => { e.preventDefault(); regen.textContent = 'gerando…'; loadReport(true).then(() => { regen.textContent = 'regenerar'; }); });
    loadReport(false);

    const CSRF = document.body.dataset.csrf || '';
    // Escopo: "account" (padrão) ou "operador" (só admin: toggle Conta|Operador, lê logs/workers/heartbeat); conversa separada por escopo.
    let scope = 'account', conversationId = null, quotaHit = false;
    const HINT = { account: 'Só lê os dados desta conta e explica; não opera nem recomenda ordens.',
                  operator: 'Lê logs, reinícios, heartbeat e control.json de todas as contas; não executa nada.' };
    const PLACEHOLDER = { account: 'Pergunte sobre a conta…', operator: 'pergunte sobre logs, workers, reinícios, heartbeat…' };
    const key = () => 'tradingbot-assistant-conv:' + (scope === 'operator' ? 'operator' : (sel ? sel.value : '1'));
    const qs = () => (scope === 'operator' ? '&scope=operator' : '');
    function loadConversation() { conversationId = null; try { conversationId = parseInt(sessionStorage.getItem(key()), 10) || null; } catch (e) { /* storage bloqueado */ } }
    loadConversation();
    const scopeTabs = $('assistant-scope');
    if (scopeTabs) scopeTabs.addEventListener('click', (e) => {
        const b = e.target.closest('.chip'); if (!b || b.dataset.scope === scope) return;
        scope = b.dataset.scope;
        scopeTabs.querySelectorAll('.chip').forEach(c => { const on = c === b; c.classList.toggle('on', on); c.setAttribute('aria-selected', on ? 'true' : 'false'); });
        $('assistant-hint').textContent = HINT[scope]; input.placeholder = PLACEHOLDER[scope];
        msgs.innerHTML = ''; err.hidden = true; loadConversation(); loadHistory(); input.focus();
    });

    function bubble(role, text, tools) {
        const el = document.createElement('div');
        el.className = 'assistant-msg ' + role;
        el.textContent = text;
        msgs.appendChild(el);
        if (tools && tools.length) {
            const t = document.createElement('div');
            t.className = 'assistant-tools';
            t.textContent = 'leu: ' + tools.join(', ');
            msgs.appendChild(t);
        }
        msgs.scrollTop = msgs.scrollHeight;
        return el;
    }
    function fail(text) { err.textContent = text; err.hidden = false; }

    async function loadHistory() {
        if (!conversationId) return;
        const r = await fetch('/api/assistant/history?conversation_id=' + conversationId + qs(), { credentials: 'include' });
        if (!r.ok) { conversationId = null; return; }
        const d = await r.json();
        msgs.innerHTML = '';
        (d.messages || []).forEach(m => bubble(m.role, m.content, m.tool_calls));
    }

    btn.addEventListener('click', () => { panel.hidden = !panel.hidden; if (!panel.hidden) { loadHistory(); input.focus(); } });
    $('assistant-close').addEventListener('click', () => { panel.hidden = true; });
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } });

    form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const message = input.value.trim();
        if (!message || send.disabled) return;
        err.hidden = true;
        bubble('user', message);
        const pending = bubble('assistant pending', 'pensando…');
        input.value = ''; send.disabled = true; input.disabled = true;
        try {
            const r = await fetch('/api/assistant', { method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF },
                body: JSON.stringify({ message, conversation_id: conversationId, scope }) });
            const d = await r.json().catch(() => ({}));
            pending.remove();
            if (!r.ok) {
                fail(d.error || ({ 429: 'limite diário de mensagens atingido', 402: 'sem crédito para o assistente; recarregue créditos', 409: 'aguarde a resposta anterior', 502: 'assistente indisponível agora' }[r.status] || ('HTTP ' + r.status)));
                if (r.status === 402 || (r.status === 429 && !r.headers.get('Retry-After'))) quotaHit = true;   // rate limit (Retry-After) é passageiro
                return;
            }
            conversationId = d.conversation_id;
            try { sessionStorage.setItem(key(), String(conversationId)); } catch (e2) { /* storage bloqueado */ }
            bubble('assistant', d.reply, d.tool_calls);
            const b = d.billing || {};
            if (typeof b.free_remaining !== 'number') quota.textContent = '';
            else if (b.free_remaining > 0) quota.textContent = b.free_remaining + ' grátis restantes hoje';
            else quota.textContent = 'cobrando dos créditos' + (b.charged_usdt > 0 ? ' (≈ $' + b.charged_usdt.toFixed(2) + ' por mensagem · saldo ' + Number(b.balance).toFixed(2) + ')' : '');
        } catch (e3) {
            pending.remove();
            fail('sem resposta do servidor');
        } finally {
            send.disabled = quotaHit;
            input.disabled = false; input.focus();
        }
    });
})();
