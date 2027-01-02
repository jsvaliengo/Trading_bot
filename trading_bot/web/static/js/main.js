/*
 * Dashboard v3: painel do forward test Donchian 4h.
 * Dois payloads: `live` (/api/live ou evento socket `snapshot`, a cada poll: KPIs,
 * posições, motor, saúde, forward test) e `history` (/api/history, só quando um
 * trade fecha ou a cada 2 min: trades, curva de equity). Os gráficos são
 * atualizados no lugar, nunca recriados a cada poll.
 */
(function () {
    'use strict';
    // Layout do usuário (o servidor grava em <html data-layout>): os dados e handlers são os mesmos; só a Órbita troca os
    // renderizadores onde a estrutura muda (anéis das posições, órbita do herói) e dispensa a grade em pilhas da Mesa.
    const ORBITA = document.documentElement.dataset.layout === 'orbita';
    // Casca de celular (mobile.js, que já moveu os cartões): só existe com <html data-app>; null no computador, no tablet e na versão completa
    const APP = 'app' in document.documentElement.dataset && window.orbeApp || null;
    if (!APP) delete document.documentElement.dataset.app;   // mobile.js não chegou (rede, troca de versão): sem isto o CSS esconderia o menu antigo sem pôr outro

    const KEPI = window.orbeKepi;   // kepi.js; sem ele (troca de versão) o painel segue, só sem o mascote

    // Conta exibida: o seletor do topo (só com >1 conta) define o ?account=N de toda rota de dados.
    // Lembrada em localStorage; sem seletor, o servidor usa a 1ª conta do usuário.
    const ACCT_KEY = 'tradingbot-account', acctSel = document.getElementById('acct-sel');
    if (acctSel) { try { const v = localStorage.getItem(ACCT_KEY); if (v && acctSel.querySelector(`option[value="${v}"]`)) acctSel.value = v; } catch (e) { /* storage bloqueado */ } }
    const accountId = () => acctSel ? acctSel.value : null;
    const accountHasBot = () => (acctSel ? acctSel.selectedOptions[0].dataset.hasBot : document.body.dataset.hasBot) === '1';
    // conta do bot deste processo: a única cujos eventos do socket (snapshot broadcast) valem pra esta aba
    const accountIsProc = () => (acctSel ? acctSel.selectedOptions[0].dataset.proc : document.body.dataset.proc) === '1';
    // observador: admin olhando conta de outro usuário — tudo visível, nenhum controle (o servidor também recusa com 403)
    const observer = !!acctSel && acctSel.selectedOptions[0].dataset.owner !== document.body.dataset.userId;
    // perfil de estratégia da conta exibida (template; o POST da página Planilha atualiza o dataset)
    const profileEl = () => acctSel ? acctSel.selectedOptions[0] : document.body;
    const profileKey = () => profileEl().dataset.profile || 'aggressive';
    const ACCT_FREE = /^\/api\/(me|users|accounts|market|klines|healthz)\b/;
    const withAccount = (url) => { const u = String(url); if (!acctSel || !u.startsWith('/api/') || ACCT_FREE.test(u) || /[?&]account=/.test(u)) return u; return u + (u.includes('?') ? '&' : '?') + 'account=' + encodeURIComponent(accountId()); };
    const envName = (env) => env === 'prod' ? 'PROD' : 'DEMO', envTag = (env) => `<span class="tag env-${envName(env).toLowerCase()}">${envName(env)}</span>`;
    if (acctSel) { const env = acctSel.selectedOptions[0].dataset.env, t = document.getElementById('acct-env'); t.className = `tag env-${envName(env).toLowerCase()}`; t.textContent = envName(env); }
    if (acctSel) acctSel.addEventListener('change', () => { try { localStorage.setItem(ACCT_KEY, acctSel.value); } catch (e) { /* storage bloqueado */ } location.reload(); });
    // Sessão expirou: qualquer /api/* com 401 manda pro login e volta pra cá depois (código errado ao ativar o 2FA também é 401, com mensagem na tela).
    const rawFetch = window.fetch.bind(window);
    window.fetch = async (url, opts) => {
        const r = await sendApi(url, opts);
        if (r.status === 401 && String(url).startsWith('/api/') && !/^\/api\/2fa\/enable/.test(url)) location.href = '/login?next=' + encodeURIComponent(location.pathname);
        const v = r.headers.get('X-App-Version');
        // 502/503/504 sem X-App-Version vem do Caddy (painel reiniciando no deploy), não do app: aviso até ele voltar
        if (String(url).startsWith('/')) deployToast(!v && r.status >= 502 && r.status <= 504);
        checkAppVersion(v);
        return r;
    };
    // Toda escrita leva o token da sessão. Página antiga (outro login neste navegador) tem token velho: o servidor recusa ANTES
    // de executar, com X-CSRF-Refused; só aí renova o token e repete, uma vez. Erro de rede ou da ação nunca repete.
    async function sendApi(url, opts) {
        const to = withAccount(url), body = document.body.dataset;
        if (!to.startsWith('/') || !opts || !opts.method || opts.method === 'GET') return rawFetch(to, opts);
        const send = () => rawFetch(to, { ...opts, headers: { ...opts.headers, 'X-CSRF-Token': body.csrf || '' } });
        const r = await send();
        return r.headers.get('X-CSRF-Refused') === '1' && await renewCsrf(body) ? send() : r;
    }
    // só para a mesma pessoa: se outra entrou neste navegador, a página ainda mostra a conta anterior e precisa recarregar
    async function renewCsrf(body) {
        try {
            const me = await (await rawFetch('/api/me', { credentials: 'include' })).json();
            if (!me.csrf || String(me.user.id) !== body.userId) return false;
            body.csrf = me.csrf; return true;
        } catch (e) { return false; }
    }
    function deployToast(on) {
        const t = document.getElementById('deploy-toast');
        if (!on) { if (t) t.remove(); return; }
        if (t || document.getElementById('update-toast')) return;
        const n = document.createElement('div');
        n.id = 'deploy-toast'; n.className = 'update-toast'; n.setAttribute('role', 'status');
        n.textContent = 'Atualizando o Orbe, volta em instantes…';
        document.body.appendChild(n);
    }

    // Deploy novo: toda resposta traz X-App-Version; diferente da página → recarrega sozinho. 502/rede do deploy não trazem
    // o header (ignorados). Espera modal/assistente fechar e o usuário parar de digitar; não repete o reload pra mesma
    // versão por 5 min (evita loop se o HTML ainda vier velho).
    const PAGE_VERSION = document.body.dataset.appVersion, RELOAD_KEY = 'tradingbot-reload';
    let lastTyped = 0, updateTimer = null;
    document.addEventListener('input', () => { lastTyped = Date.now(); }, true);
    const userBusy = () => {
        const a = document.activeElement;
        return !!document.querySelector('[aria-modal="true"]:not([hidden]), #assistant:not([hidden])')
            || !!(a && (a.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)))
            || 'busy' in document.body.dataset   // tela do celular com algo em andamento (PIX na tela, formulário)
            || Date.now() - lastTyped < 30000;
    };
    function checkAppVersion(v) {
        if (!v || !PAGE_VERSION || v === PAGE_VERSION || updateTimer) return;
        try { const p = JSON.parse(sessionStorage.getItem(RELOAD_KEY) || 'null'); if (p && p.v === v && Date.now() - p.at < 5 * 60000) return; } catch (e) { /* storage bloqueado */ }
        updateTimer = setInterval(() => {
            if (userBusy() || document.getElementById('update-toast')) return;
            const t = document.createElement('div');
            t.id = 'update-toast'; t.className = 'update-toast'; t.setAttribute('role', 'status'); t.textContent = 'Nova versão disponível, atualizando…';
            document.body.appendChild(t);
            setTimeout(() => {
                if (userBusy()) { t.remove(); return; }   // abriu um modal nos 2 s do aviso: volta a esperar
                try { sessionStorage.setItem(RELOAD_KEY, JSON.stringify({ v, at: Date.now() })); } catch (e) { /* storage bloqueado */ }
                location.reload();
            }, 2000);
        }, 1000);
    }

    const $ = (id) => document.getElementById(id);
    // Conta demo: faixa fina em largura total no topo (ambiente vem do seletor de contas ou, com uma conta só, do body)
    if ((acctSel ? acctSel.selectedOptions[0].dataset.env : document.body.dataset.acctEnv) === 'demo' && $('demo-strip')) $('demo-strip').hidden = false;
    const $$ = (sel) => Array.from(document.querySelectorAll(sel));
    // Celular/toque: a tela só se move quando a pessoa a move. As listas ordenadas por risco/valor trocavam de lugar a cada
    // poll (5 s) com o mercado andando; aqui a ordem da 1ª leitura fica até recarregar (item novo entra no fim).
    const PHONE = matchMedia('(max-width: 760px), (pointer: coarse)'), steadyIds = {};
    function steady(name, rows, id) {
        const prev = steadyIds[name];
        if (PHONE.matches && prev) { const at = (x) => { const i = prev.indexOf(id(x)); return i < 0 ? prev.length : i; }; rows = rows.slice().sort((a, b) => at(a) - at(b)); }
        steadyIds[name] = rows.map(id); return rows;
    }
    // Número que muda pisca de leve (só visual): a classe .tick reinicia uma transição curta no CSS; a 1ª carga não pisca.
    const tickObs = new MutationObserver((ms) => new Set(ms.map(m => (m.target.nodeType === 1 ? m.target : m.target.parentElement).closest('[data-tick]'))).forEach(t => {
        if (!t) return; const v = t.textContent; if (t._last !== undefined && t._last !== v) { t.classList.toggle('tick', false); void t.offsetWidth; t.classList.add('tick'); } t._last = v; }));
    $$('.kpis-top .kpi-v, #ov-price, .risk-v .tv').forEach(el => { el.dataset.tick = ''; tickObs.observe(el, { childList: true, characterData: true, subtree: true }); });
    const cssv = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
    const isNum = (v) => v !== null && v !== undefined && !isNaN(v);
    const exchangeName = () => (state.live && state.live.summary && state.live.summary.exchange) || 'exchange';
    const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    // "N palavra" com o plural certo ("1 operação", "2 operações"), em vez do plural entre parênteses
    const pl = (n, one, many) => `${n} ${Number(n) === 1 ? one : many}`;
    // prazo em dias dito como gente fala: até 2 meses em dias, até 1 ano em meses, depois em anos e meses ("cerca de 5 anos e 2 meses")
    const span = (days) => {
        const d = Math.round(Number(days)); if (!isFinite(d)) return '—'; if (d < 60) return pl(d, 'dia', 'dias');
        const m = Math.round(d / 30.44); if (m < 12) return `cerca de ${m} meses`;
        const y = Math.floor(m / 12), r = m % 12; return `cerca de ${pl(y, 'ano', 'anos')}` + (r ? ` e ${pl(r, 'mês', 'meses')}` : '');
    };
    // motivo de saída gravado pelo robô em inglês: só a exibição é traduzida (o dado gravado não muda)
    const reasonText = (r) => String(r || '—').replace(/^Donchian:\s*/i, '').replace(/Take Profit/gi, 'Alvo de lucro').replace(/Stop Loss/gi, 'Stop de perda').replace(/Stop de portfólio/gi, 'Stop da conta');

    // sinal após arredondar a d casas: o que vira "0,00" na tela é zero (sem sinal, sem cor)
    const sgn = (v, d = 2) => Math.abs(v) < 0.5 * 10 ** -d ? 0 : Math.sign(v);
    // Moeda principal dos valores monetários (USD ou BRL pelo botão do topo); sem cotação cai em USD.
    const CUR_KEY = 'tradingbot-currency';
    let currency = 'USD';
    try { if (localStorage.getItem(CUR_KEY) === 'BRL') currency = 'BRL'; } catch (e) { /* storage bloqueado */ }
    const fxRate = () => { const r = state.fx && state.fx.usd_brl; return isNum(r) ? r : null; };
    const inBrl = () => currency === 'BRL' && fxRate() !== null;
    const fmt = {
        _usd(v, signed) { const s = sgn(v), sign = s < 0 ? '−' : (signed && s > 0 ? '+' : ''); return sign + '$' + Math.abs(Number(v)).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); },
        _brl(usd, signed) { const b = usd * fxRate(), s = sgn(b), sign = s < 0 ? '−' : (signed && s > 0 ? '+' : ''); return sign + Math.abs(b).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' }); },
        // valor em USD formatado na moeda principal escolhida
        money(v, o = {}) { if (!isNum(v)) return '—'; return inBrl() ? fmt._brl(v, o.signed) : fmt._usd(v, o.signed); },
        // valor em USD convertido p/ a moeda principal, sem símbolo (células compactas, eixos)
        cur(v) { return inBrl() ? v * fxRate() : v; },
        curSym() { return inBrl() ? 'R$' : 'US$'; },
        // o mesmo valor na outra moeda ("≈ ..."); '' sem cotação, aí o texto some
        moneyAlt(v) { if (!isNum(v) || fxRate() === null) return ''; return '≈ ' + (inBrl() ? fmt._usd(v) : fmt._brl(v)); },
        pct(v, d = 2, signed = true) { if (!isNum(v)) return '—'; const z = sgn(v, d), s = z < 0 ? '−' : (signed && z > 0 ? '+' : ''); return s + Math.abs(Number(v)).toFixed(d).replace('.', ',') + '%'; },
        num(v, d = 2) { if (!isNum(v)) return '—'; return Number(v).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d }); },
        flat(v) { const n = Number(v); return v !== null && v !== undefined && v !== '' && isFinite(n) ? n.toLocaleString('pt-BR', { maximumFractionDigits: 2 }) : String(v ?? '—'); },   // número "solto" (planilha, eixo): só o separador brasileiro
        price(v) { if (!isNum(v)) return '—'; const a = Math.abs(v); const d = a >= 1000 ? 1 : a >= 10 ? 2 : a >= 1 ? 3 : a >= 0.01 ? 5 : 7; return Number(v).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d }); },
        r(v) { if (!isNum(v)) return '—'; const z = sgn(v); return (z < 0 ? '−' : z > 0 ? '+' : '') + Math.abs(v).toFixed(2).replace('.', ',') + 'R'; },
        // _tz: instante deslocado p/ o fuso do dia de trading (snapshot.tz_offset_hours) — só p/ agrupar por dia
        // (dayKey/lastDays). Horários EXIBIDOS (time/dateTime/date) ficam no fuso do navegador, como o relógio.
        _tz(iso) { const d = new Date(iso); return isNaN(d) ? null : new Date(d.getTime() + (fmt.tzOffset || 0) * 3600e3); },
        _d(iso) { const d = new Date(iso); return isNaN(d) ? null : d; },
        tzLabel() { return (new Intl.DateTimeFormat('pt-BR', { timeZoneName: 'short' }).formatToParts(new Date()).find(p => p.type === 'timeZoneName') || {}).value || ''; },
        time(iso) { if (!iso) return '—'; const d = fmt._d(iso); return d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', hour12: false }) : iso; },
        dateTime(iso) { if (!iso) return '—'; const d = fmt._d(iso); return d ? d.toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }) : iso; },
        date(iso) { if (!iso) return '—'; const d = fmt._d(iso); return d ? d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit', year: 'numeric' }) : iso; },
        day(ymd) { return /^\d{4}-\d{2}-\d{2}$/.test(ymd || '') ? `${ymd.slice(8, 10)}/${ymd.slice(5, 7)}/${ymd.slice(0, 4)}` : '—'; },   // data pura (dia de trading), sem deslocar fuso
        dur(h) {
            if (!isNum(h)) return '—';
            if (h < 1) return Math.round(h * 60) + ' min';
            if (h < 48) return h.toFixed(1).replace('.', ',') + ' h';
            return (h / 24).toFixed(1).replace('.', ',') + ' d';
        },
        ago(sec) {
            if (!isNum(sec)) return '—';
            if (sec < 90) return Math.round(sec) + ' s';
            if (sec < 5400) return Math.round(sec / 60) + ' min';
            if (sec < 172800) return (sec / 3600).toFixed(1).replace('.', ',') + ' h';
            return Math.round(sec / 86400) + ' d';
        },
        clock(sec) { sec = Math.max(0, Math.round(sec)); const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60; return h ? `${h}h ${String(m).padStart(2, '0')}min` : `${m}:${String(s).padStart(2, '0')}`; },
    };
    window.orbeMoney = (v) => fmt.money(v);   // assistant.js: custo e saldo na moeda principal
    // cor pelo valor MOSTRADO: cls = dinheiro em USD (converte para a moeda escolhida, como fmt.money); clsN = número já na unidade da tela (%, R, valor em R$)
    const clsN = (v) => { const z = sgn(v); return z > 0 ? 'pos' : z < 0 ? 'neg' : ''; };
    const cls = (v) => clsN(fmt.cur(v));
    const costCell = (v) => `<td class="r ${cls(v) || 'dim'}">${fmt.money(v, { signed: true })}</td>`;   // taxa/financiamento nas tabelas
    // avatar redondo da moeda: inicial sobre uma cor fixa por par (mesma paleta do anel)
    const COIN_C = ['#9a8cf0', '#5bb98c', '#4fb3a0', '#d47a8f', '#cf9f55', '#6f97d6'];
    // Perna em atenção (amarelo) / em risco (vermelho): perda não realizada em % da equity OU degrau da escada.
    const LEG_FLAG = { warnPct: 1, warnLevel: 4, badPct: 3, badLevel: 6 };
    function legFlag(l, equity) {
        const loss = isNum(l.unrealized_pnl_usd) && isNum(equity) && equity > 0 ? -l.unrealized_pnl_usd / equity * 100 : 0;
        if (l.level >= LEG_FLAG.badLevel || loss >= LEG_FLAG.badPct) return 'bad';
        if (l.level >= LEG_FLAG.warnLevel || loss >= LEG_FLAG.warnPct) return 'warn';
        return '';
    }
    const legPnlAt = (l, price) => (price - l.breakeven_price) * l.quantity * (l.side === 'LONG' ? 1 : -1);   // líquido: do empate (fees já descontadas)
    // par fora de operação: "bloqueada" = o dono tirou na página Moedas; "drenando" = o operador tirou (Drenar): o aberto segue a escada até o alvo
    const legOut = (m, sym) => blockedCoins().has(coinBase(sym)) ? 'bloqueada' : (m.draining || []).includes(sym) ? 'drenando' : '';
    // Sair de uma moeda (dono da conta). Trocar = drenar com destino escolhido (data-swap abre a lista); Drenar = o ranking escolhe a
    // próxima. Moeda bloqueada na página Moedas não tem (desfaz-se lá), a não ser para cancelar uma troca já pedida.
    const swapOf = (m, sym) => (m.swaps || []).find(x => x.from === sym);
    const SWAP_IC = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4"/></svg>';
    const DRAIN_IC = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v11M7 10l5 5 5-5M5 20h14"/></svg>';
    function exitButtons(m, sym) {
        const sw = swapOf(m, sym), out = legOut(m, sym), off = !!sw || out === 'drenando', c = esc(coinBase(sym));
        if (!accountHasBot() || observer || (out === 'bloqueada' && !sw) || !(sw || sym in (m.pairs || {}))) return '';
        const swap = out === 'bloqueada' ? '' : `<button type="button" class="btn leg-swap" data-swap="${esc(sym)}" title="${sw ? `Escolher outra moeda para entrar no lugar de ${c}` : `Escolher a moeda que entra quando ${c} fechar no alvo`}">${SWAP_IC}${sw ? 'Mudar' : 'Trocar'}</button>`;
        return `${swap}<button type="button" class="btn leg-drain" data-drain="${esc(sym)}" data-on="${off ? 0 : 1}" title="${sw ? `Cancelar a troca por ${esc(coinBase(sw.to))}` : off ? `Voltar a operar ${c} normalmente` : `Encerrar ${c} aos poucos: o que está aberto continua até o último degrau e fecha no alvo. A próxima moeda é a melhor do ranking quando ela fechar`}">${off ? '' : DRAIN_IC}${sw ? 'Cancelar' : off ? 'Manter' : 'Drenar'}</button>`;
    }
    // Órbita: faixa com os dois botões e o que cada um faz, no topo do detalhe da moeda
    function exitBar(m, sym) {
        const btns = exitButtons(m, sym); if (!btns) return '';
        const sw = swapOf(m, sym), c = esc(coinBase(sym)), to = sw && esc(coinBase(sw.to));
        const [t, d] = sw ? [`Trocando ${c} por ${to}`, `${to} entra quando ${c} fechar no alvo.`] : legOut(m, sym) ? [`Saindo de ${c}`, 'Quando fechar no alvo, entra a melhor do ranking.']
            : [`Sair de ${c}`, 'Trocar: você escolhe a próxima moeda.<br>Drenar: o ranking escolhe.'];
        return `<div class="leg-exit${sw || legOut(m, sym) ? ' on' : ''}" role="group" aria-label="${t}"><p><b>${t}</b><small>${d}</small></p><div class="le-b">${btns}</div></div>`;
    }
    // Trocas em que a moeda antiga já fechou e a escolhida não pôde entrar: a vaga fica parada até o dono decidir
    const swapNotes = (m) => (m.swaps || []).filter(x => x.wait && !(x.from in (m.pairs || {}))).map(x => `<div class="swap-note" role="status"><p><b>${esc(coinBase(x.to))} ainda não entrou:</b> ${esc(x.wait)}. ${esc(coinBase(x.from))} já fechou e a vaga está reservada.</p><div class="le-b">${exitButtons(m, x.from)}</div></div>`).join('');
    // Liquidação só informa quando está perto: em cross com conta grande ela vem 0 ou a centenas de % da marca → "—".
    function liqCell(liq, mark) {
        if (!isNum(liq) || liq <= 0 || !isNum(mark) || mark <= 0) return '—';
        const dist = Math.abs(liq - mark) / mark * 100;
        return dist > 100 ? '—' : `<b class="neg">${fmt.price(liq)}</b> <small>(${fmt.pct(dist, 1, false)})</small>`;
    }
    const coinBase = (sym) => String(sym || '').replace(/USDT$/, '');
    const coinColor = (sym) => COIN_C[[...coinBase(sym)].reduce((h, c) => h + c.charCodeAt(0), 0) % COIN_C.length];
    const coinAvatar = (sym) => `<span class="coin" style="--c:${coinColor(sym)}" aria-hidden="true">${esc(coinBase(sym).slice(0, 1))}</span>`;
    const coinCell = (sym, sub) => `<span class="cell-coin">${coinAvatar(sym)}<span><b>${esc(coinBase(sym))}</b><small>${esc(sub || sym || '')}</small></span></span>`;
    const sum = (a) => a.reduce((s, v) => s + v, 0);
    // moedas que o dono tirou do robô nesta conta (página Moedas; vem no /api/live): bases, ex. "ADA"
    const blockedCoins = () => (state.live || {}).blocked_all ? { has: () => true } : new Set(((state.live || {}).blocked_coins) || []);   // marca: todas, inclusive as novas

    const state = { live: null, fx: null, hist: null, pnl: null, chartRange: 'all', page: 1, sortKey: 'exit_time', sortDir: -1, agg: 'week',
        filter: { strategy: document.body.dataset.strategy === 'donchian_4h' ? 'donchian_4h' : 'all', side: 'all', reason: 'all' } };
    const PAGE = 15;
    const POS_PAGE_SIZE = 12;   // tabela Posições da visão geral: pares por página (cada par abre as suas pernas)
    const charts = {};

    // ───────── Relógio (America/Sao_Paulo) ─────────
    const clockFmt = new Intl.DateTimeFormat('pt-BR', { timeZone: 'America/Sao_Paulo', hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const tickClock = () => { $('clock').textContent = clockFmt.format(new Date()); };
    tickClock(); setInterval(tickClock, 1000);

    // ───────── Chart helpers ─────────
    function palette() {
        // ref = linha de referência ao lado de uma série em --warn: na Mesa o --accent é neutro (quase branco); na Órbita o
        // --accent é ouro e some ao lado do laranja do --warn, então a referência vai no cinza do texto
        return { ac: cssv('--accent'), good: cssv('--good'), bad: cssv('--bad'), warn: cssv('--warn'), eq: cssv('--line-equity'), ref: cssv(ORBITA ? '--text-dim' : '--accent'),
            dim: cssv('--text-dim'), mut: cssv('--text-muted'), grid: cssv('--grid'), el: cssv('--bg-elevated'), card: cssv('--bg-card') };
    }
    // legenda de séries [rótulo, dados, cor]: amostra e rótulo no mesmo <span> (soltos, o gap do flex separava a amostra do próprio rótulo)
    const legendHtml = (series) => series.map(([label, , color]) => `<span><i class="sw" style="background:${color}"></i>${esc(label)}</span>`).join('');
    // fontes do canvas = as que o site carrega (style.css). Uma família que não existe cai na serifada do navegador.
    // (a Órbita só carrega Hanken Grotesk: números tabulares da mesma família, sem mono)
    const MONO = ORBITA ? "'Hanken Grotesk', system-ui, sans-serif" : "'IBM Plex Mono', ui-monospace, monospace", SANS = ORBITA ? MONO : "'IBM Plex Sans Condensed', system-ui, sans-serif";
    const tickFont = { family: MONO, size: 12 };
    // gráfico desenhado antes de a fonte chegar fica com a de reserva: redesenha quando ela carregar
    if (document.fonts && document.fonts.load) document.fonts.load(`12px ${MONO.split(',')[0]}`).then(() => Object.values(charts).forEach(c => { try { c.update('none'); } catch (_) { /* gráfico ainda não criado */ } })).catch(() => {});
    const hexa = (hex, a) => hex.length === 7 ? hex + Math.round(a * 255).toString(16).padStart(2, '0') : hex;
    // área sob a linha em gradiente vertical (cor → transparente); scriptable: o Chart.js chama a cada desenho
    const areaFill = (hex, a = 0.35) => (ctx) => {
        const { ctx: c, chartArea } = ctx.chart; if (!chartArea) return hexa(hex, a / 3);
        const g = c.createLinearGradient(0, chartArea.top, 0, chartArea.bottom); g.addColorStop(0, hexa(hex, a)); g.addColorStop(1, hexa(hex, 0)); return g;
    };
    const baseTooltip = (p) => ({ backgroundColor: p.el, titleColor: p.dim, bodyColor: cssv('--text'), borderColor: cssv('--border-strong'), borderWidth: 1, padding: 8, displayColors: false, titleFont: { family: SANS, size: 11 }, bodyFont: { family: MONO, size: 11 } });
    // canvas dentro de <details> fechado nasce com 0px: ao abrir, o Chart.js precisa remedir
    $$('details').forEach(d => d.addEventListener('toggle', () => { if (d.open) Object.values(charts).forEach(c => c.resize()); }));
    // aberto/fechado de cada card recolhível sobrevive ao reload (padrão: todos fechados)
    $$('details.card[id]').forEach(d => {
        try { const v = localStorage.getItem('tradingbot-open:' + d.id); if (v !== null) d.open = v === '1'; } catch (e) { /* storage bloqueado */ }
        d.addEventListener('toggle', () => { try { localStorage.setItem('tradingbot-open:' + d.id, d.open ? '1' : '0'); } catch (e) { /* idem */ } });
    });

    // --top-h é a altura do topo fixo (scroll-margin-top dos cards).
    if (window.ResizeObserver) new ResizeObserver(([e]) => document.documentElement.style.setProperty('--top-h', e.target.offsetHeight + 'px')).observe(document.querySelector('.top'));
    if (window.ResizeObserver) new ResizeObserver(([e]) => e.target.classList.toggle('lt860', e.contentRect.width < 860)).observe($('legs-card'));   // colunas do "Detalhado" (shell.css)
    if (window.ResizeObserver) new ResizeObserver(([e]) => [1180, 1000, 760, 560].forEach(n => e.target.classList.toggle('lt' + n, e.contentRect.width < n))).observe($('bot-st'));   // cartão do robô e Controle (shell/mesa/orbita.css)
    if (window.ResizeObserver) new ResizeObserver(([e]) => [1120, 520].forEach(n => e.target.classList.toggle('lt' + n, e.contentRect.width < n))).observe($('sum-facts'));   // blocos do Resumo de agora (shell.css)

    // ───────── Topo + status ─────────
    // Créditos pré-pagos (conta com worker e credit_pct > 0): verde ok, amarelo baixo, vermelho esgotado (ciclos novos não abrem)
    function renderCredits(c) {
        renderCreditNotice(c);
        renderCreditsTile(c); renderPixPending(c);
        const el = $('credits-tag'); if (!el) return;
        // conta demo isenta de créditos: o aviso entra na faixa DEMO do topo (uma vez só), não num selo espremido no título
        const dx = $('demo-strip-x'); if (dx) dx.hidden = !(c && c.demo && !(c.credit_pct > 0));
        if (!c || !(c.credit_pct > 0)) { el.hidden = true; return; }
        el.hidden = false;
        const bal = fmt.money(c.balance) + (inBrl() ? ` (${fmt.moneyAlt(c.balance)})` : '');   // moeda principal; em R$, o valor guardado (US$) vai ao lado
        const pix = !observer && pixNote(c);   // PIX a caminho: o selo avisa e, zerado, fica âmbar (o crédito já vem)
        el.textContent = pix ? `créditos ${bal} · PIX a caminho` : c.notice === 'blocked' ? `sem crédito — ciclos novos não abrem · ${bal}` : `créditos ${bal} · ${c.credit_pct}%`;
        el.className = 'tag ' + (c.exhausted ? (pix ? 'warn' : 'off') : c.low ? 'warn' : 'on');
        el.style.cursor = observer ? '' : 'pointer'; el.title = observer ? 'Saldo de créditos do cliente' : 'Comprar créditos: chave PIX, QR code e copia-e-cola';
    }
    // Saldo ≤ US$ 2 (credits.notice do backend): texto do aviso fixo do topo; o Resumo de agora repete só o título.
    // `empty`: o assistente de IA gastou o resto, mas a trava do robô só conta as rodadas, então ele ainda abre operações.
    function creditNote(c, observer) {
        if (!c || !c.notice) return null;
        const bal = fmt.money(c.balance);
        if (c.balance <= 0 && c.last_topup_usd === null) return { k: '', head: observer ? 'Esta conta ainda não tem créditos' : 'Você ainda não tem créditos', body: '. Sem eles, o robô não abre operações.' };   // nunca teve crédito: nada acabou nem parou
        if (c.notice === 'low') return { k: '', head: observer ? 'Os créditos desta conta estão acabando' : 'Seus créditos estão acabando', body: `: restam ${bal}. Sem créditos, o robô para de abrir novas operações.` };
        return { k: ' bad', head: observer ? 'Os créditos desta conta acabaram' : 'Seus créditos acabaram', body: ` (saldo: ${bal}). ` + (c.notice === 'empty' ? 'O robô ainda abre novas operações, mas vai parar sem recarga.'
            : 'O robô parou de abrir novas operações. As que já estão abertas continuam até fechar.') };
    }
    function renderCreditNotice(c) {
        const el = $('credit-banner'), t = $('credit-banner-t'), n = creditNote(c, observer);
        el.hidden = !n; if (!n) return;
        el.className = 'banner credit-banner' + n.k;
        const txt = n.head + n.body; if (t.textContent !== txt) t.textContent = txt;   // só na mudança: o leitor de tela não repete a cada poll
        $('credit-banner-buy').hidden = observer || !!pixNote(c);   // com PIX em andamento, não convida a pagar de novo
    }
    // Chave da Bitget com permissão de saque: só o /api/live traz o campo; sem ele (snapshot do socket) o aviso fica como está
    function renderKeyNotice(l) {
        if (!('key_withdraw' in l)) return;
        const el = $('key-banner'), t = $('key-banner-t'); el.hidden = l.key_withdraw !== true; if (el.hidden) return;
        const txt = (observer ? 'A chave da Bitget desta conta permite saque' : 'Sua chave da Bitget permite saque') + ': se ela vazar, alguém pode tirar o dinheiro da conta. Crie uma nova chave só com Futuros: leitura e escrita (ordens e posições), sem saque, e troque em Contas. Este aviso não para o robô nem mexe nas posições.';
        if (t.textContent !== txt) t.textContent = txt;
        $('key-banner-go').hidden = observer;
    }
    // Card "Créditos" na linha de KPIs: saldo, rodadas restantes (saldo ÷ média das últimas rodadas cobradas) e semáforo
    // pela fração da última recarga (level do backend: ok | warn ≤15% | bad ≤10% ou saldo ≤ 0; exempt = pct 0 / demo → oculto)
    function renderCreditsTile(c) {
        const t = $('tile-credits'); if (!t) return;
        // Conta isenta (demo/admin pct 0) não vê o card: o acompanhamento fica na página admin Créditos
        t.hidden = !c || c.level === 'exempt'; if (t.hidden) return;
        const bar = $('st-credits-bar'), r = $('st-credits-r');
        bar.hidden = false;
        const k = c.level === 'bad' ? 'neg' : c.level === 'warn' ? 'warn' : '';
        t.classList.toggle('is-link', !observer); t.classList.toggle('hot', c.level === 'bad'); $('st-credits-cta').hidden = observer;   // observador só vê o saldo
        setTile('st-credits', fmt.money(c.balance), isNum(c.avg_cycle_cost) ? `consumo médio ${fmt.money(c.avg_cycle_cost)}/rodada`
            : (isNum(c.last_topup_usd) ? `última recarga ${fmt.money(c.last_topup_usd)}` : '—'), k, c.balance);
        r.className = 'tf ' + k; r.title = isNum(c.cycles_left) ? '' : 'sem rodadas cobradas ainda';
        r.textContent = c.notice === 'blocked' ? 'Sem crédito: o robô não abre rodada nova' : isNum(c.cycles_left) ? `≈ ${c.cycles_left} rodadas` : '—';
        bar.className = 'kpi-bar ' + (c.level === 'bad' ? 'hot' : c.level === 'warn' ? 'warn' : 'ok');
        const p = Math.max(0, Math.min(100, Number(c.pct_of_topup) || 0));
        bar.firstElementChild.style.width = p + '%'; bar.setAttribute('aria-valuenow', String(Math.round(p)));
    }
    const MIN_TOPUP_BRL = 50, MAX_TOPUP_BRL = 5000, QUICK_BRL = [50, 100, 200, 500];
    const fmtBrl = (v) => Number(v).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
    // PIX a caminho: cobrança Asaas em aberto (credits.pending_charges: `pending` dentro da validade ou `paid_pending_fx`).
    // Aviso no topo da página (#pix-banner), no topo do card Créditos (#st-credits-pend) e no modal de compra até o
    // crédito cair; quando a cobrança sai da lista com recarga `asaas:` no extrato, vira "Crédito lançado" por 12 s.
    // Observador (admin vendo conta de cliente) não vê: o texto fala com quem pagou.
    function pixNote(c) {
        const open = (c && c.pending_charges) || [];
        const paid = open.find(p => p.status === 'paid_pending_fx'), p = paid || open[open.length - 1];
        if (!p) return null;
        const brl = esc(fmtBrl(p.amount_brl || 0)), more = open.length > 1 ? ` <span class="pix-more">+${open.length - 1} PIX em aberto</span>` : '';
        if (paid) return { k: 'paid', head: `Pagamento de ${brl} recebido.`, body: 'O crédito entra na sua conta em alguns minutos.', short: 'O crédito entra em alguns minutos.', more };
        const until = p.expires_at ? ` A cobrança vale até ${esc(fmt.time(p.expires_at))}.` : '';
        return { k: 'wait', head: `PIX de ${brl} em andamento.`, body: `Se você já pagou, o crédito entra em alguns minutos, assim que o banco confirmar.${until}`, short: 'Se já pagou, o crédito entra em alguns minutos.', more };
    }
    const pixHtml = (n, short) => `<span class="pix-dot" aria-hidden="true"></span><span class="pix-t"><b>${n.head}</b> ${short ? n.short : n.body}${n.more || ''}</span>`;
    let pixSeen = new Map(), pixDone = null, pixDoneTimer = null;
    function renderPixPending(c) {
        const open = (c && c.pending_charges) || [], ids = new Set(open.map(p => p.id));
        for (const [id, p] of pixSeen) {   // saiu da lista: lançada se há recarga do Asaas no extrato depois da cobrança (vencida some calada)
            if (ids.has(id)) continue;
            const top = ((c && c.ledger) || []).find(e => e.kind === 'topup' && String(e.ref || '').startsWith('asaas:') && new Date(e.ts) >= new Date(p.ts));
            if (top) {
                pixDone = { k: 'done', head: 'Crédito lançado!', body: `${esc(fmt.num(top.amount, 2))} USDT do seu PIX já estão no saldo.`, short: `+${esc(fmt.num(top.amount, 2))} USDT no saldo.`, until: Date.now() + 12000 };
                clearTimeout(pixDoneTimer); pixDoneTimer = setTimeout(() => renderPixPending(state.live && state.live.credits), 12100);
            }
        }
        pixSeen = new Map(open.map(p => [p.id, p]));
        if (pixDone && Date.now() > pixDone.until) pixDone = null;
        const n = observer ? null : (pixNote(c) || pixDone);
        for (const [id, short] of [['pix-banner', false], ['st-credits-pend', true]]) {
            const el = $(id); if (!el) continue;
            el.hidden = !n; if (!n) continue;
            el.dataset.k = n.k; el.innerHTML = pixHtml(n, short);
        }
    }
    // Valor digitado: vírgula ou ponto decimal, vazio = 0. NaN no que não dá para ler sem adivinhar ("1.234,56", "1.234", "-5", "abc").
    const moneyIn = (s) => {
        const t = String(s).trim(); if (!t) return 0;
        return /^\d+([.,]\d+)?$/.test(t) && !/^[1-9]\d{0,2}[.,]\d{3}$/.test(t) ? Number(t.replace(',', '.')) : NaN;
    };
    const brlIn = (s) => moneyIn(s) || 0;
    // "Comprar créditos" (modal .buy-modal, visual próprio no orbita.css e no mesa.css): valor em R$ com atalhos e o
    // equivalente em USDT, o aviso do que o crédito é (TERMOS §4 e §8: paga o serviço, não é saldo da Bitget, sem
    // reembolso) e o pagamento (QR ao lado do copia-e-cola).
    const creditPct = () => { const c = state.live && state.live.credits; return c && c.credit_pct > 0 ? Number(c.credit_pct).toLocaleString('pt-BR') : '20'; };
    function buyWarn() {
        const pct = creditPct();
        return '<div class="buy-warn" role="note"><svg class="buy-warn-i" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>'
            + '<div class="buy-warn-t"><p class="buy-warn-h">Atenção antes de comprar</p><ul>'
            + `<li><b>Para que serve:</b> pagar o serviço. A cada rodada que fecha no lucro, ${pct}% do lucro líquido sai daqui. Sem crédito, o robô não abre rodadas novas.</li>`
            + '<li><b>Não é saldo para operar:</b> o crédito não vai para a Bitget e não soma ao seu saldo de lá.</li>'
            + '<li><b>Sem reembolso:</b> créditos comprados não são devolvidos, nem se você encerrar o serviço.</li></ul></div></div>';
    }
    // Confirmação antes de gerar o PIX (#buy-confirm, por cima do "Comprar créditos"): valor + os 3 pontos do aviso em 1ª
    // pessoa, cada um com caixa a marcar; "Confirmar e gerar PIX" só libera com as 3 marcadas. Resolve true (confirmou)
    // ou false (Voltar, Esc ou clique no fundo). Esc aqui não chega ao document: não fecha o "Comprar créditos" de baixo.
    const bc = $('buy-confirm'), bcOk = $('buy-confirm-ok'), bcAcks = $('buy-confirm-acks');
    let bcResolve = null, bcFocus = null;
    function buyConfirm(v, net = v) {   // net: valor já sem a tarifa do PIX, quando a tela o conhece
        const rate = fxRate(), usdt = rate ? ` (≈ ${esc(fmt.num(net / rate, 2))} USDT)` : '';
        $('buy-confirm-sum').innerHTML = `Você vai gerar um PIX de <b>${esc(fmtBrl(v))}</b>${usdt} em créditos. Leia e marque os três pontos para continuar.`;
        bcAcks.innerHTML = [
            ['O crédito paga o serviço.', `A cada rodada que fecha no lucro, ${creditPct()}% do lucro líquido sai dele. Sem crédito, o robô não abre rodadas novas.`],
            ['O crédito não é saldo para operar.', 'Ele não vai para a Bitget e não soma ao meu saldo de lá.'],
            ['Não há reembolso.', 'Créditos comprados não são devolvidos, nem se eu encerrar o serviço.'],
        ].map(([h, t]) => `<label class="buy-ack"><input type="checkbox"><span><b>${esc(h)}</b> ${esc(t)}</span></label>`).join('');
        bcOk.disabled = true; bcFocus = document.activeElement; bc.hidden = false;
        bcAcks.querySelector('input').focus();
        return new Promise(res => { bcResolve = res; });
    }
    function closeBuyConfirm(ok) { bc.hidden = true; const r = bcResolve; bcResolve = null; if (bcFocus && document.contains(bcFocus)) bcFocus.focus(); if (r) r(ok); }
    if (bc) {
        bcAcks.addEventListener('change', () => { bcOk.disabled = [...bcAcks.querySelectorAll('input')].some(i => !i.checked); });
        $('buy-confirm-back').addEventListener('click', () => closeBuyConfirm(false));
        bc.addEventListener('click', (e) => { if (e.target === bc) closeBuyConfirm(false); });
        bc.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); closeBuyConfirm(false); } });
        $('buy-confirm-form').addEventListener('submit', (e) => { e.preventDefault(); if (!bcOk.disabled) closeBuyConfirm(true); });
    }
    // Modal de compra aberto com PIX já em andamento: aviso no topo para a pessoa não pagar duas vezes
    function buyPending() {
        const n = pixNote(state.live && state.live.credits); if (!n) return '';
        const body = n.k === 'paid' ? 'O crédito entra em alguns minutos. Só compre de novo se quiser mais créditos.'
            : 'Se você já pagou, não pague de novo: o crédito entra em alguns minutos, assim que o banco confirmar.';
        return `<p class="pix-note buy-pend" data-k="${n.k}">${pixHtml({ ...n, body, more: '' }, false)}</p>`;
    }
    function buyPick(max) {
        const quick = QUICK_BRL.filter(v => !max || v <= max).map(v => `<button type="button" class="chip" data-brl="${v}" aria-pressed="false">${esc(fmtBrl(v).replace(',00', ''))}</button>`).join('');
        return `<div class="buy-pick" id="buy-pick"><label class="buy-amt">Valor em reais<span class="buy-in"><span class="buy-cur" aria-hidden="true">R$</span><input id="ff-amount_brl" name="amount_brl" value="${MIN_TOPUP_BRL}" inputmode="decimal" autocomplete="off" spellcheck="false"></span></label>`
            + `<div class="chips buy-quick" role="group" aria-label="Valores rápidos">${quick}</div>`
            + '<p class="buy-conv"><span class="buy-conv-v" id="pix-usdt-v">—</span><small id="pix-usdt"></small></p></div>';
    }
    // Liga atalhos e equivalente em USDT. Devolve o campo do valor.
    function wireBuyPick(max, note) {
        const f = $('ff-amount_brl'), quick = fmFields.querySelectorAll('.buy-quick .chip');
        const upd = () => {
            const v = brlIn(f.value), rate = fxRate(), ok = v >= MIN_TOPUP_BRL && (!max || v <= max), out = $('pix-usdt-v');
            quick.forEach(b => b.setAttribute('aria-pressed', String(Number(b.dataset.brl) === v)));
            out.textContent = !ok ? (max ? `De ${fmtBrl(MIN_TOPUP_BRL)} a ${fmtBrl(max)}` : `Mínimo de ${fmtBrl(MIN_TOPUP_BRL)}`) : rate ? `≈ ${fmt.num(v / rate, 2)} USDT` : 'Cotação indisponível agora';
            out.classList.toggle('warn', !ok);
            $('pix-usdt').textContent = ok && rate ? `pela cotação de agora (${fmt.num(rate)}). ${note}` : '';
        };
        f.addEventListener('input', upd);
        quick.forEach(b => b.addEventListener('click', () => { f.value = b.dataset.brl; upd(); }));
        upd();
        return f;
    }
    const buyPay = (who, hint) => `<div class="buy-qr" id="pix-qr"></div><div class="buy-pay-d"><p class="buy-who" id="${who}"></p>`
        + '<label>PIX copia e cola<span class="buy-code"><input id="pix-code" readonly aria-label="Código PIX copia e cola"><button type="button" class="btn btn-quiet btn-xs" id="pix-copy">Copiar</button></span></label>'
        + `<p class="buy-hint">${hint}</p></div>`;
    // escolher o valor ⇄ pagar: no pagamento somem o valor e o botão de gerar, e Cancelar vira Fechar
    const buyStep = (pay, out) => { $('buy-pick').hidden = pay; $(out).hidden = !pay; $('form-submit').hidden = pay; $('form-cancel').textContent = pay ? 'Fechar' : 'Cancelar'; };
    async function copyPix() { const b = $('pix-copy'); try { await navigator.clipboard.writeText($('pix-code').value); b.textContent = 'Copiado'; } catch (e) { $('pix-code').select(); b.textContent = 'Selecione e copie'; } }
    // Cliente: como pagar. Valor em R$ → BR Code com valor gerado no servidor (QR em SVG + copia-e-cola); sem chave PIX no env só a instrução.
    let asaasOn = null;   // /api/me.asaas: PIX automático (cobrança dinâmica + webhook) ligado no servidor
    async function buyCredits() {
        if (APP && APP.flow) { location.hash = '#comprar'; return; }
        if (asaasOn === null) { try { const r = await fetch('/api/me', { credentials: 'include' }); asaasOn = !!(await r.json()).asaas; } catch (e) { asaasOn = false; } }
        return asaasOn ? buyCreditsAsaas() : buyCreditsStatic();
    }
    // Asaas: valor → POST /api/pix/charges (QR + copia-e-cola válidos 30 min) → polling do status a cada 5 s até paid/expired.
    // "Gerar cobrança PIX" é o botão principal do rodapé (stay: o modal segue aberto com o QR); Enter no valor também gera.
    // Nada é cobrado antes da confirmação (buyConfirm): Voltar deixa o modal como estava.
    async function buyCreditsAsaas() {
        let timer = null, closed = false;
        const body = buyPending() + buyPick(MAX_TOPUP_BRL) + buyWarn()
            + `<div class="buy-pay" id="pix-out" hidden>${buyPay('pix-until', 'No app do banco, pague com PIX lendo o QR code ou colando o código. O crédito entra sozinho assim que o banco confirmar.')}</div>`
            + '<p class="buy-status" id="pix-msg" role="status" hidden></p>';
        const msg = (t, s) => { const m = $('pix-msg'); m.textContent = t; m.dataset.s = s || ''; m.hidden = !t; };
        const step = (pay) => buyStep(pay, 'pix-out');
        const poll = async (id) => {
            if (closed) return;
            try {
                const r = await fetch(`/api/pix/charges/${id}`, { credentials: 'include' }); const d = await r.json();
                if (closed) return;
                if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
                if (d.status === 'paid') { $('pix-out').hidden = true; msg(`Pagamento recebido! Crédito de ${fmt.num(d.credited_usdt, 2)} USDT lançado.`, 'ok'); pollOnce(); return; }
                if (d.status === 'paid_pending_fx') msg('Pagamento recebido; aguardando a cotação para lançar o crédito (automático em alguns minutos).', 'wait');
                else if (d.status === 'expired') { step(false); msg('Cobrança expirada. Gere uma nova para pagar.', 'bad'); return; }
            } catch (err) { if (closed) return; msg(err.message || String(err), 'bad'); }
            timer = setTimeout(() => poll(id), 5000);
        };
        let f = null;
        const gen = async () => {
            const v = brlIn(f.value);
            if (v < MIN_TOPUP_BRL || v > MAX_TOPUP_BRL) throw new Error(`Valor entre ${fmtBrl(MIN_TOPUP_BRL)} e ${fmtBrl(MAX_TOPUP_BRL)}.`);
            if (!(await buyConfirm(v))) return;
            msg(''); $('form-submit').textContent = 'Gerando…';
            try {
                const d = await apiPost('/api/pix/charges', { amount_brl: v });   // o wrapper do fetch põe ?account=N quando há seletor
                $('pix-qr').innerHTML = `<img alt="QR code PIX de ${esc(fmtBrl(d.amount_brl))}" src="${esc(d.qr_image)}">`; $('pix-code').value = d.payload;
                $('pix-until').innerHTML = `<b>${esc(fmtBrl(d.amount_brl))}</b> · válido até ${esc(fmt.time(d.expires_at))}`;
                step(true); msg('Aguardando o pagamento…', 'wait');
                timer = setTimeout(() => poll(d.charge_id), 5000);
            } catch (err) {
                throw /cadastre o CPF/.test(err.message) ? new Error('Peça ao operador para cadastrar seu CPF (necessário para o PIX) pelo WhatsApp (11) 98590-9902.') : err;
            } finally { $('form-submit').textContent = 'Gerar cobrança PIX'; }
        };
        const pending = formModal({ title: 'Comprar créditos', cls: 'buy-modal', body, submit: 'Gerar cobrança PIX', stay: true, onSubmit: gen,
            hint: `Pague por PIX, de ${esc(fmtBrl(MIN_TOPUP_BRL))} a ${esc(fmtBrl(MAX_TOPUP_BRL))}. O crédito entra em USDT sozinho, assim que o banco confirma.` });
        f = wireBuyPick(MAX_TOPUP_BRL, 'O crédito usa a cotação do pagamento, sobre o valor líquido (já sem a tarifa do Asaas).');
        $('pix-copy').addEventListener('click', copyPix);
        await pending; closed = true; clearTimeout(timer);
    }
    // Sem Asaas: BR Code estático do operador + comprovante pelo WhatsApp (recarga lançada à mão). O QR só aparece depois
    // de "Gerar PIX" e da confirmação (buyConfirm), como no Asaas.
    async function buyCreditsStatic() {
        const body = buyPending() + buyPick(0) + buyWarn()
            + `<div class="buy-pay" id="pix-box" hidden>${buyPay('pix-who', 'Depois do PIX, mande o comprovante ao operador pelo WhatsApp (11) 98590-9902. A recarga é lançada à mão e aparece no painel.')}</div>`;
        let f = null;
        const gen = async () => {
            const v = brlIn(f.value);
            if (v < MIN_TOPUP_BRL) throw new Error(`Valor mínimo de ${fmtBrl(MIN_TOPUP_BRL)}.`);
            if (!(await buyConfirm(v))) return;
            const r = await fetch(`/api/pix/credits?amount_brl=${encodeURIComponent(v)}`, { credentials: 'include' }); const d = await r.json().catch(() => ({}));
            if (r.status === 404) { $('pix-box').innerHTML = '<p class="buy-hint">Chave PIX ainda não configurada: combine a recarga com o operador pelo WhatsApp (11) 98590-9902.</p>'; buyStep(true, 'pix-box'); return; }
            if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
            $('pix-qr').innerHTML = d.qr_svg; $('pix-code').value = d.code;   // SVG gerado no servidor
            $('pix-who').innerHTML = `<b>${esc(fmtBrl(d.amount_brl))}</b> · Chave: ${esc(d.key)} · Recebedor: ${esc(d.name)}`;
            buyStep(true, 'pix-box');
        };
        const pending = formModal({ title: 'Comprar créditos', cls: 'buy-modal', body, submit: 'Gerar PIX', stay: true, onSubmit: gen,
            hint: `Pague por PIX (mínimo de ${esc(fmtBrl(MIN_TOPUP_BRL))}) e avise o operador. O crédito entra em USDT.` });
        f = wireBuyPick(0, 'O crédito usa a cotação do momento em que o operador lança a recarga.');
        $('pix-copy').addEventListener('click', copyPix);
        await pending;
    }
    { const el = $('credits-tag'); if (el && !observer) el.addEventListener('click', buyCredits); }
    { const el = $('buy-credits-btn'); if (el) el.addEventListener('click', buyCredits); }
    $('credit-banner-buy').addEventListener('click', buyCredits);
    { const el = $('tile-credits'); if (el && !observer) {
        // o card inteiro é o botão "Comprar créditos": clique, Enter ou espaço
        el.setAttribute('role', 'button'); el.tabIndex = 0;   // sem aria-label: o leitor lê o saldo e o "Comprar créditos" do selo
        const open = () => { const c = state.live && state.live.credits; if (c && c.level !== 'exempt') buyCredits(); };
        el.addEventListener('click', open);
        el.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
    } }
    const BAR_MS = 4 * 3600e3;
    // Pausar/Retomar do Controle rápido. `now` = estado real do robô (destaque da Órbita): o `disabled` não serve, sem moeda
    // inicial os dois botões ficam travados. Na Órbita o Retomar vira "Funcionando" enquanto o robô roda.
    function renderCtlSeg(s, run, brk) {
        const pause = $('ctl-pause'), resume = $('ctl-resume');
        pause.disabled = !!s.paused; resume.disabled = !s.paused; pause.classList.toggle('on', !s.paused); resume.classList.toggle('on', !!s.paused);
        pause.classList.toggle('now', !!s.paused); resume.classList.toggle('now', run && !brk.active);
        $('ctl-def-tag').hidden = !brk.active;   // só na visão Simples, que não tem o botão do modo defensivo
        resume.textContent = ORBITA && run ? 'Funcionando' : 'Retomar';
        resume.title = !ORBITA ? '' : run ? 'O robô está funcionando' : 'Retomar: volta a abrir operações';
    }
    // Selo do perfil no topo: verde só quando o selo ao lado diz "rodando"; última leitura falhou (state.stale) = neutro
    function renderProfileTag() {
        const l = state.live || {}, s = l.summary || {}, profiles = (l.sheet || {}).profiles || [], tag = $('profile-tag');
        if (profiles.length) { tag.hidden = false; tag.textContent = (profiles.find(p => p.key === profileKey()) || {}).name || profileKey(); }
        const on = !state.stale && accountHasBot() && !!s.running && !s.paused && !(l.breaker || {}).active;
        tag.classList.toggle('active', on);
        tag.title = on ? `Estratégia ativa: ${tag.textContent}` : 'Perfil de estratégia desta conta (trocar na página Estratégia)';
        tag.ariaLabel = on ? tag.title : null;
    }
    function renderTop(s, h, e) {
        const pill = $('state-pill');
        const run = s.running && !s.paused, ro = !accountHasBot(), brk = (state.live && state.live.breaker) || {};
        pill.textContent = ro ? 'conta' : s.paused ? 'pausado' : brk.active ? '● defensivo' : (run ? 'rodando' : 'parado');
        pill.className = 'state ' + (ro ? 'ok' : s.paused || brk.active ? 'warn' : (run ? 'ok' : 'bad'));
        pill.title = brk.active ? `Freio de mercado: ${brk.reason === 'manual' ? 'ligado à mão' : brk.reason}${brk.until ? ' · Até ' + fmt.time(brk.until) : ''}` : '';
        $('ctl-defensive').classList.toggle('on', !!brk.active); $('ctl-defensive').disabled = state.live && state.live.breaker === null;
        $('ctl-defensive').title = brk.active ? pill.title + (brk.manual ? '' : ' · Automático: o botão não solta o hold') : `Freio de mercado: sem rodadas novas; escadas abertas seguem · BTC 15 min ${fmt.num(brk.drop_15m || 0, 1)}% · 1 h ${fmt.num(brk.drop_1h || 0, 1)}%`;
        $('top-title').textContent = 'Orbe';
        const fx = state.fx || {}; $('fx-badge').hidden = !isNum(fx.usd_brl);
        if (isNum(fx.usd_brl)) {
            // fonte intradiária congela fora do horário de mercado: > 15 min sem cotação nova vira "atrasado" (amarelo)
            const stale = Date.now() - new Date(fx.fetched_at).getTime() > 15 * 60e3;
            $('fx-rate').textContent = `${fx.pair === 'USDT/BRL' ? 'USDT' : 'US$'} ${fmt.num(fx.usd_brl)}`;
            $('fx-badge').title = stale ? `câmbio atrasado · ${fmt.dateTime(fx.fetched_at)}` : `câmbio ao vivo · ${fmt.time(fx.fetched_at)}`;
            $('fx-badge').classList.toggle('warn', stale);
        }
        $('fx-toggle').textContent = currency === 'BRL' ? 'US$' : 'R$';
        $('fx-toggle').title = $('fx-toggle').ariaLabel = currency === 'BRL' ? 'Ver valores em US$' : 'Ver valores em R$';
        $('btn-pause').disabled = !!s.paused; $('btn-resume').disabled = !s.paused;
        renderCtlSeg(s, run, brk); renderProfileTag();
        const banner = $('pause-banner');
        if (s.paused) {
            const why = (h && h.paused_reason) || 'Motivo não registrado';
            banner.textContent = `Bot pausado: ${why}. Posições abertas seguem monitoradas; nenhuma entrada nova.`;
            banner.className = 'banner bot-dup' + (/drawdown/.test(why) ? ' bad' : '');   // bot-dup: no Início o Status do robô já diz isso (CSS esconde)
            banner.hidden = false;
        } else if (!s.running) {
            banner.textContent = 'Loop principal parado. O dashboard responde, mas o bot não está ciclando.';
            banner.className = 'banner bad bot-dup'; banner.hidden = false;
        } else if (e && e.last_bar_processed_at && Date.now() - new Date(e.last_bar_processed_at).getTime() > BAR_MS + 45 * 60e3) {
            banner.textContent = `A última barra processada foi às ${fmt.dateTime(e.last_bar_processed_at)}: o motor deveria ter processado uma barra nova. Verifique o log.`;
            banner.className = 'banner bad'; banner.hidden = false;
        } else banner.hidden = true;
    }
    const brlTag = (usd) => { const t = fmt.moneyAlt(usd); return t ? `<small class="brl">${t}</small>` : ''; };
    function setTile(id, value, foot, k, usd) {
        const v = $(id); v.innerHTML = esc(value) + brlTag(usd); v.className = 'tv ' + (k || '');
        $(id + '-f').textContent = foot;
        const hd = $('hd-' + id.slice(3)); // espelho no topo fixo do celular (hero)
        if (hd) { hd.textContent = value; hd.className = 'tv ' + (k || ''); }
    }
    // Barra de um item do painel de risco: enche conforme o risco sobe; a cor diz o nível ('' normal, 'warn', 'hot').
    const riskLv = {};   // nível de cada barra do painel de risco: o semáforo do Resumo é o pior deles (mesmos números e limites)
    function riskMeter(id, pct, level) {
        riskLv[id] = level || '';
        const m = $(id), v = isNum(pct) ? Math.max(0, Math.min(100, pct)) : 0;
        m.firstElementChild.style.width = (v > 0 ? Math.max(1.5, v) : 0) + '%';   // risco pequeno ainda deixa um traço visível
        m.className = 'meter ' + (level || ''); m.setAttribute('aria-valuenow', String(Math.round(v)));
    }
    // Stop da conta em TODAS as telas: o disparo real que o servidor calcula com a função do robô (live.stop) ou, no Donchian, a parada
    // por queda do teste. null = sem dado: "—", nunca um limite padrão nem veredito verde. effective false = stop em $ ≥ pico.
    const stopOf = (l, ft) => (l && l.stop) || (isNum(ft.dd_limit_pct) ? { effective: true, rule: 'pct', limit_pct: ft.dd_limit_pct, floor_usd: ft.dd_floor_equity, room_usd: ft.dd_room_usd } : null);
    const kepiM = { state, stopOf, accountHasBot, observer };
    const stopLimit = (st) => !st ? '—' : st.rule === 'usd' ? money0(st.limit_usd) + (st.effective ? ` (${fmt.flat(st.limit_pct)}%)` : '') : fmt.flat(st.limit_pct) + '%';
    const stopRoom = (st, eq) => st && st.effective && isNum(st.room_usd) && eq > 0 ? Math.max(0, st.room_usd / eq * 100) : null;   // folga em % do saldo
    const stopLevel = (st, dd) => !st ? '' : !st.effective ? 'hot' : dd >= st.limit_pct * 0.8 ? 'hot' : dd >= st.limit_pct * 0.5 ? 'warn' : '';
    const netOf = (s, ft) => s.since_start ? s.since_start.net : ft.net_usd;   // resultado desde o início (fonte: ver renderStatus)
    // Textos do stop para o celular e a web, um lugar só: "stop" é sempre o SALDO em que o robô para, medido a partir do "maior saldo".
    // tag = rótulo curto (vazio = vale o nível de risco), head = quanto falta, at = em que saldo, act = o que acontece lá, how = de onde sai o valor
    function stopSay(l) {
        const s = l.summary || {}, ft = l.forward_test || {}, st = stopOf(l, ft), drop = st && (st.rule === 'usd' ? money0(st.limit_usd).replace(' ', '\u00a0') : fmt.flat(st.limit_pct) + '%');
        const off = st && !st.effective ? `O stop só dispararia com uma perda de ${drop}, maior que o saldo: o saldo acabaria antes de o robô parar.` : '';
        const say = (kind, tag, head, at, act, how) => ({ kind, tag, head, at, act, how });
        if (s.paused && KEPI && KEPI.byStop({ live: l, hist: state.hist })) return say('fell', 'Stop disparou', 'O stop disparou', '', (l.positions || []).length
            ? 'O robô está pausado, mas ainda há posição aberta: confira em Posições.' : 'O robô fechou as posições a preço de mercado e está pausado até ser retomado.',
            off || (st ? `O stop foi recalculado com o saldo que sobrou: agora é ${fmt.money(st.floor_usd)}.` : ''));
        if (!st) return say('none', '—', accountHasBot() ? 'Ainda sem dados do stop' : 'Sem stop: nenhum robô opera nesta conta', '', '', '');
        if (off) return say('off', 'Stop sem efeito', 'O stop não protege esta conta', '', '', off);
        const peak = isNum(st.peak_usd) ? st.peak_usd : ft.peak_equity;   // stop em $ muda com a faixa da banca e pode até baixar num recorde: não prometer que sobe
        const how = `O stop fica ${drop} abaixo do maior saldo (${fmt.money(peak)}) e ${st.rule === 'usd' ? 'é recalculado' : 'sobe junto'} quando o saldo bate recorde.`;
        if (st.room_usd <= 0) return say('hit', 'No stop', 'O saldo chegou ao stop', '', l.stop ? 'O robô fecha todas as posições a preço de mercado e fica pausado.' : 'O robô pausa e não abre operações novas.', how);
        return say('ok', '', `Faltam ${fmt.money(st.room_usd)} para o stop`, `O robô para se o saldo cair a ${fmt.money(st.floor_usd)}`,
            l.stop ? 'Nesse ponto, ele fecha todas as posições a preço de mercado e fica pausado. O saldo final é aproximado.' : 'Nesse ponto, ele pausa e não abre operações novas.', how);
    }
    function renderStatus(s, ft, e, positions) {
        const eq = s.last_balance;
        setTile('st-equity', fmt.money(eq), `maior saldo ${fmt.money(ft.peak_equity)} · Capital ${fmt.money(s.initial_capital)}`, '', eq);
        const st = stopOf(state.live, ft), noStop = !!st && !st.effective, room = st && isNum(st.room_usd) ? Math.max(0, st.room_usd) : null, say = stopSay(state.live || {});
        const dd = ft.drawdown_pct, lv = stopLevel(st, dd), k = noStop ? 100 : st && isNum(dd) ? dd / st.limit_pct * 100 : null, tone = lv === 'hot' ? 'neg' : lv;
        setTile('st-dd', fmt.pct(dd, 2, false), ft.peak_equity > 0 ? `Maior saldo: ${fmt.money(ft.peak_equity)}` : 'Sem maior saldo registrado', tone);
        $('st-dd-of').textContent = st && !noStop ? `/ stop aos ${stopLimit(st)}` : '';
        { const l = $('kpi-risk-l'), bar = $('kpi-risk-bar'), known = st && (noStop || isNum(dd)), w = Math.min(100, k || 0);   // célula de risco da faixa de KPIs
          l.textContent = say.kind === 'fell' ? say.tag : !known ? '—' : say.tag || ORB_LABEL[lv === 'hot' ? 'bad' : lv]; l.className = say.kind === 'fell' ? 'warn' : !known ? '' : tone || 'pos';
          bar.className = 'rk-bar ' + lv; bar.firstElementChild.style.width = (w > 0 ? Math.max(1, w) : 0) + '%'; bar.setAttribute('aria-valuenow', String(Math.round(w)));
          $('kpi-risk-stop').textContent = st ? fmt.money(st.floor_usd) : '—'; $('kpi-risk-room').textContent = fmt.money(room);
          const n = $('kpi-risk-note'); n.hidden = !noStop; n.textContent = noStop ? say.how : ''; }
        riskMeter('rk-dd-m', k, lv);
        const w = state.hist && state.hist.max_drawdown;   // pior drawdown flutuante desde o reset (histórico, 1×/min)
        $('st-dd-w').textContent = w ? `Pior queda: ${fmt.money(-w.usd, { signed: true })} (${fmt.pct(w.pct, 1, false)}) · ${fmt.dateTime(w.at)}` : 'Pior queda: —';
        const max = e && e.params ? e.params.max_positions : null;
        const cap = e && e.params && isNum(eq) ? eq * (e.params.max_gross_mult || 3) : null;
        const nPairs = new Set(positions.map(p => p.symbol)).size, nLong = positions.filter(p => p.side === 'LONG').length;
        $('tile-pos').hidden = !max;
        setTile('st-pos', max ? `${positions.length} / ${max}` : String(positions.length),
            isNum(e && e.gross_notional) && cap ? `exposição ${fmt.money(e.gross_notional)} de ${fmt.money(cap)} (${e.params.max_gross_mult}× o saldo)`
                : positions.length ? `${nPairs} ${nPairs === 1 ? 'par' : 'pares'} · ${nLong} LONG · ${positions.length - nLong} SHORT` : 'Nenhuma aberta');
        // Distância até a liquidação da CONTA (margem cruzada): quanto o saldo total pode cair até encostar na margem de
        // manutenção. O preço de liquidação por posição não informa nada com hedge (a corretora calcula cada perna sozinha
        // e devolve valores negativos ou a milhares de % do preço), então o painel mostra só o número da conta inteira.
        const lq = s.liquidation, tl = $('tile-liq'); tl.hidden = !lq || !positions.length;
        if (!tl.hidden) setTile('st-liq', fmt.pct(lq.cushion_pct, 1, false), `O saldo total pode cair ${fmt.money(lq.cushion_usd)} antes de a corretora liquidar a conta`,
            lq.cushion_pct < 15 ? 'neg' : lq.cushion_pct < 30 ? 'warn' : '');
        // a barra é o inverso da distância: margem de manutenção ÷ saldo total (enche quando a liquidação se aproxima)
        if (!tl.hidden) riskMeter('rk-liq-m', 100 - lq.cushion_pct, lq.cushion_pct < 15 ? 'hot' : lq.cushion_pct < 30 ? 'warn' : '');
        setTile('st-bar', e && e.bar_close ? fmt.time(e.bar_close) : '—',
            e && e.last_bar_processed_at ? `processada ${fmt.dateTime(e.last_bar_processed_at)} ${fmt.tzLabel()}` : (e && e.bar_close ? 'Ainda não processada' : 'Motor Donchian inativo'));
        renderNext();
        // uma linha por perna (4 maiores em módulo, "+N" pro resto): "BNB LONG +$0,00 · BNB SHORT −$0,04"
        const legs = [...positions].sort((a, b) => Math.abs(b.unrealized_pnl_usd || 0) - Math.abs(a.unrealized_pnl_usd || 0));
        const legTxt = legs.slice(0, 4).map(p => `${String(p.symbol || '').replace(/USDT$/, '')} ${p.side} ${fmt.money(p.unrealized_pnl_usd, { signed: true })}`).concat(legs.length > 4 ? [`+${legs.length - 4}`] : []).join(' · ');
        setTile('st-unreal', fmt.money(s.unrealized_pnl, { signed: true }), legTxt || 'nenhuma posição aberta', cls(s.unrealized_pnl), s.unrealized_pnl);
        const bd = s.daily_pnl_breakdown || {};
        setTile('st-today', fmt.money(s.daily_pnl, { signed: true }), `operações ${fmt.money(bd.trades, { signed: true })} · Financiamento ${fmt.money(bd.funding, { signed: true })} · Taxas ${fmt.money(bd.commission, { signed: true })} · ${pl(s.closed_trades_today ?? 0, 'fechada', 'fechadas')}`, cls(s.daily_pnl), s.daily_pnl);
        // extrato da corretora (summary.since_start) quando disponível; senão o banco de trades (ft)
        const ss = s.since_start, net = netOf(s, ft);
        const netEl = $('kpi-net'); netEl.innerHTML = esc(fmt.money(net, { signed: true })) + brlTag(net); netEl.className = 'kpi-v ' + cls(net);
        $('kpi-net-s').textContent = (ss
            ? `taxas ${fmt.money(ss.commission, { signed: true })} · Financiamento ${fmt.money(ss.funding, { signed: true })} · Extrato desde ${fmt.day(String(ss.from || '').slice(0, 10))}`
            : `taxas ${fmt.money(-(ft.fees_usd || 0), { signed: true })} · Financiamento ${fmt.money(s.funding_fee_total, { signed: true })}`);
    }
    function renderNext() {
        const e = state.live && state.live.engine;
        if (!e || !e.next_bar_close) { setTile('st-next', '—', 'Barras 4h UTC: 00/04/08/12/16/20'); return; }
        const left = (new Date(e.next_bar_close).getTime() - Date.now()) / 1000;
        if (left > 0) setTile('st-next', fmt.clock(left), `fecha às ${fmt.time(e.next_bar_close)} ${fmt.tzLabel()}`);
        else setTile('st-next', 'processando', `barra fechou há ${fmt.ago(-left)}` + (e.pending_count ? ` · ${e.pending_count} pares pendentes` : ''), 'warn');
    }

    // ───────── Forward test ─────────
    function renderForwardTest(ft) {
        const v = $('verdict');
        if (!ft || !ft.strategy) { v.textContent = 'Sem dados do teste ao vivo'; v.className = 'verdict'; return; }
        const donch = !!(state.live && state.live.engine && state.live.engine.params);   // "Universo de 30 pares" só existe no Donchian
        $('ft-universe').hidden = !donch;
        v.textContent = ft.verdict_label; v.className = 'verdict ' + ft.verdict;
        const tr = ft.trades || 0, tt = ft.target_trades || 150;
        $('tr-trades').textContent = `${tr} / ${tt}`;
        setMeter('m-trades', tr / tt * 100, tt, tr);
        $('tr-trades-f').textContent = (donch ? `${ft.trades_before_change ?? 0} com universo de 30 · ${ft.trades_after_change ?? 0} com universo completo` : ft.trades_remaining > 0 ? '' : 'Meta de operações atingida') +
            (ft.trades_remaining > 0 ? `${donch ? ' · ' : ''}faltam ${ft.trades_remaining}` + (ft.trades_per_week > 0 ? `, ~${Math.ceil(ft.trades_remaining / ft.trades_per_week)} semanas no ritmo atual` : '') : '');
        const d = ft.elapsed_days || 0, td = ft.target_days || 182;
        $('tr-days').textContent = `${Math.floor(d)} / ${td} dias`;
        setMeter('m-days', d / td * 100, td, Math.floor(d));
        $('tr-days-f').textContent = `início ${fmt.dateTime(ft.start)} ${fmt.tzLabel()} · Prazo mínimo ${fmt.date(ft.end_by_time)}` +
            (ft.restart ? ` · Reinício (trailing R): ${ft.trades_before_restart ?? 0} operações anteriores fora do critério` : '');
        const ex = $('tr-exp'); ex.textContent = fmt.money(ft.expectancy_usd, { signed: true }) + (isNum(ft.avg_r) ? ` · ${fmt.r(ft.avg_r)}` : ''); ex.className = cls(ft.expectancy_usd || 0);
        const ci = ft.expectancy_ci95;
        $('tr-exp-f').textContent = ci ? `com 95% de confiança, entre ${fmt.money(ci[0], { signed: true })} e ${fmt.money(ci[1], { signed: true })}` : `o intervalo de confiança aparece a partir de 5 operações (${tr} até agora)`;
        const mdd = ft.max_drawdown_pct || 0, lim = ft.dd_limit_pct, limTxt = isNum(lim) ? fmt.flat(lim) + '%' : '—', of = (v) => isNum(lim) ? v / lim * 100 : 0;   // limite = stop real da conta quando o servidor informa (live.stop); sem stop efetivo, "—"
        $('tr-dd').textContent = `${fmt.pct(mdd, 2, false)} / ${limTxt}`; $('ft-lim').textContent = limTxt;
        setMeter('m-dd', of(ft.drawdown_pct || 0), isNum(lim) ? lim : 100, ft.drawdown_pct || 0);
        const m = $('m-dd'); m.classList.toggle('hot', of(mdd) >= 80);
        const mx = $('m-dd-max'); mx.style.left = Math.min(100, of(mdd)) + '%'; mx.title = `máximo até agora: ${fmt.pct(mdd, 2, false)}`;
        $('tr-dd-f').textContent = isNum(lim) ? 'barra: queda de agora · Marca: a maior até aqui' : 'stop sem efeito ou sem dado do stop: não há limite para comparar';
    }
    function setMeter(id, pct, max, val) {
        const m = $(id); m.querySelector('i').style.width = Math.max(0, Math.min(100, pct || 0)) + '%';
        m.setAttribute('aria-valuemax', max); m.setAttribute('aria-valuenow', Math.round(val * 100) / 100);
    }

    // ───────── Performance e risco ─────────
    function renderPerf(ft) {
        if (!ft || !ft.strategy) return;
        const costs = -(ft.fees_usd || 0) + (ft.funding_usd || 0);
        const vals = {
            expectancy: fmt.money(ft.expectancy_usd, { signed: true }) + (isNum(ft.expectancy_pct) ? ` (${fmt.pct(ft.expectancy_pct)} do valor)` : ''),
            avg_r: fmt.r(ft.avg_r), profit_factor: isNum(ft.profit_factor) ? fmt.num(ft.profit_factor) : '—',
            sharpe: isNum(ft.sharpe) ? fmt.num(ft.sharpe) : `— (${ft.sharpe_days || 0}/20 dias)`,
            win_rate: fmt.pct(ft.win_rate, 0, false),
            avg_win: isNum(ft.avg_win_usd) ? `${fmt.money(ft.avg_win_usd, { signed: true })} (${fmt.pct(ft.avg_win_pct, 1)})` : '—',
            avg_loss: isNum(ft.avg_loss_usd) ? `${fmt.money(ft.avg_loss_usd, { signed: true })} (${fmt.pct(ft.avg_loss_pct, 1)})` : '—',
            trades_per_week: fmt.num(ft.trades_per_week, 1), max_drawdown_pct: fmt.pct(ft.max_drawdown_pct, 2, false),
            costs: fmt.money(costs, { signed: true }),
        };
        const color = { expectancy: cls(ft.expectancy_usd), avg_r: clsN(ft.avg_r), avg_win: cls(ft.avg_win_usd), avg_loss: cls(ft.avg_loss_usd), costs: cls(costs) };
        $$('#perf td[data-k]').forEach(td => { td.textContent = vals[td.dataset.k]; td.className = 'r ' + (color[td.dataset.k] || ''); });
        $('perf-sub').textContent = (mgOf(state.live).legs ? `${ft.trades} operações ` : '') + `desde ${fmt.date(ft.start)}`;
        const ci = ft.expectancy_ci95;
        // veredito em palavras (a cor da faixa nunca é a única pista)
        const verdict = !ci ? '' : ci[0] > 0 ? 'A faixa inteira está acima de zero: a estratégia passa. ' : ci[1] < 0 ? 'A faixa inteira está abaixo de zero: a estratégia não passa. ' : 'A faixa ainda cruza o zero: resultado inconclusivo. ';
        $('ci-cap').textContent = ci ? `${verdict}Resultado esperado por operação, com 95% de confiança; a estratégia passa quando a faixa inteira fica acima de zero.` : 'O intervalo de confiança aparece a partir de 5 operações.';
        ciFt = ft; drawCI(ft);
    }
    // Intervalo de confiança do resultado por operação: desenhado na largura real do SVG (nada de viewBox esticado, que
    // achatava texto e virava o ponto em elipse). Linha de cima: zero e pesquisa; meio: faixa de 95% com os limites
    // escritos nas pontas e a média em cima do ponto. A faixa é verde/vermelha só quando inteira acima/abaixo de zero.
    let ciFt = null;
    function drawCI(ft) {
        const svg = $('ci-plot'); const W = Math.round(svg.clientWidth); if (!W) return;   // card fechado: desenha ao abrir
        const H = 96, yLab = 15, yB = 60, bh = 20, money = (v) => fmt.money(v, { signed: true });
        svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
        const mean = ft.expectancy_usd, ci = ft.expectancy_ci95;
        if (!isNum(mean)) { svg.innerHTML = ''; return; }
        const avgNotional = isNum(ft.expectancy_pct) && ft.expectancy_pct !== 0 ? mean / (ft.expectancy_pct / 100) : null;
        const research = avgNotional && ft.research && isNum(ft.research.expectancy_pct) ? ft.research.expectancy_pct / 100 * avgNotional : null;
        const vals = [0, mean, ...(ci || []), ...(research != null ? [research] : [])];
        let lo = Math.min(...vals), hi = Math.max(...vals);
        const pad = (hi - lo) * 0.06 || Math.abs(mean) || 1; lo -= pad; hi += pad;
        const L = ci ? 84 : 16, R = ci ? 84 : 16;   // espaço dos limites escritos ao lado das pontas da faixa
        const x = (v) => L + (v - lo) / (hi - lo) * (W - L - R);
        const tone = !ci ? '' : ci[0] > 0 ? ' good' : ci[1] < 0 ? ' bad' : '';
        let out = `<line class="axis" x1="${L}" x2="${W - R}" y1="${yB}" y2="${yB}"/>`;
        // zero e pesquisa: linha vertical atravessando a faixa, rótulo em cima; ficam de lados opostos para não se encostarem
        const zRight = research == null || research >= 0;
        out += `<g><title>Zero: abaixo disso, a operação média perde dinheiro</title><line class="zero" x1="${x(0)}" x2="${x(0)}" y1="${yLab + 7}" y2="${yB + bh / 2 + 6}"/>`
            + `<text class="strong" x="${x(0) + (zRight ? -6 : 6)}" y="${yLab}" text-anchor="${zRight ? 'end' : 'start'}">Zero</text></g>`;
        if (research != null) out += `<g><title>Pesquisa (backtest): ${esc(money(research))} por operação no valor médio de hoje</title>`
            + `<line class="research" x1="${x(research)}" x2="${x(research)}" y1="${yLab + 7}" y2="${yB + bh / 2 + 6}"/>`
            + `<text x="${x(research) + (zRight ? 6 : -6)}" y="${yLab}" text-anchor="${zRight ? 'start' : 'end'}">Pesquisa ${esc(money(research))}</text></g>`;
        if (ci) {
            const x0 = x(ci[0]), x1 = Math.max(x0 + 2, x(ci[1]));
            out += `<g><title>95% de confiança: entre ${esc(money(ci[0]))} e ${esc(money(ci[1]))} por operação</title>`
                + `<rect class="band${tone}" x="${x0}" y="${yB - bh / 2}" width="${x1 - x0}" height="${bh}" rx="4"/>`
                + `<text class="end" x="${x0 - 8}" y="${yB + 4}" text-anchor="end">${esc(money(ci[0]))}</text>`
                + `<text class="end" x="${x1 + 8}" y="${yB + 4}" text-anchor="start">${esc(money(ci[1]))}</text></g>`;
        }
        out += `<g><title>Média ao vivo: ${esc(money(mean))} por operação</title><circle class="mean${tone}" cx="${x(mean)}" cy="${yB}" r="7"/>`
            + `<text class="val" x="${x(mean)}" y="${yB + bh / 2 + 22}" text-anchor="middle">Média ${esc(money(mean))}</text></g>`;
        svg.innerHTML = out;
        // rótulos que passariam da borda entram no SVG
        svg.querySelectorAll('text').forEach(t => { const b = t.getBBox(); const dx = b.x < 2 ? 2 - b.x : b.x + b.width > W - 2 ? W - 2 - b.x - b.width : 0; if (dx) t.setAttribute('x', Number(t.getAttribute('x')) + dx); });
    }
    if (window.ResizeObserver) new ResizeObserver(() => { if (ciFt) drawCI(ciFt); }).observe($('ci-plot'));

    // ───────── Equity + drawdown ─────────
    const RANGE_MS = { '24h': 864e5, '7d': 7 * 864e5, '30d': 30 * 864e5, '90d': 90 * 864e5, '365d': 365 * 864e5 };
    // filtro que alcança o histórico inteiro desenharia a mesma curva do "Tudo" (conta nova): fica desligado
    const rangeIdle = (range, spanMs) => range in RANGE_MS && RANGE_MS[range] >= spanMs;
    function filterRange(hist, range) {
        if (!hist.length || range === 'all') return hist;
        const cut = Date.now() - (RANGE_MS[range] || 0);
        const f = hist.filter(s => { const t = new Date(s.timestamp).getTime(); return !isNaN(t) && t >= cut; });
        return f.length >= 2 ? f : hist.slice(-2);
    }
    function timeScale(p, show) {
        return { type: 'linear', display: show, ticks: { color: p.mut, font: tickFont, maxTicksLimit: 6, callback: v => fmt.dateTime(v) }, grid: { color: p.grid } };
    }
    // Entradas e saídas das operações sobre a curva do saldo: entrada = bolinha vazada pequena; saída = bolinha cheia
    // verde/vermelha + rótulo curto "PAR ±$". Os rótulos vão do maior resultado para o menor e pulam quem encostaria num já
    // desenhado: dezenas de saídas num dia mostram só as maiores; o tooltip dá par, lado e resultado de cada bolinha.
    const tradeLabels = { id: 'tradeLabels', afterDatasetsDraw(chart) {
        const ds = chart.data.datasets.find(d => d.exits), a = chart.chartArea; if (!ds || !a) return;
        const meta = chart.getDatasetMeta(chart.data.datasets.indexOf(ds)), c = chart.ctx, done = [];
        c.save(); c.font = `600 11px ${MONO}`; c.textAlign = 'center'; c.textBaseline = 'bottom'; c.lineJoin = 'round';
        c.lineWidth = 3; c.strokeStyle = palette().card;   // contorno da cor do card: o texto não some sobre a linha e as bolinhas
        ds.data.map((m, i) => i).sort((i, j) => Math.abs(ds.data[j].t.pnl_net) - Math.abs(ds.data[i].t.pnl_net)).forEach(i => {
            const pt = meta.data[i], m = ds.data[i], txt = `${coinBase(m.t.symbol)} ${fmt.money(m.t.pnl_net, { signed: true })}`;
            const w = c.measureText(txt).width + 8, x = pt.x, y = pt.y - 7;
            if (x - w / 2 < a.left || x + w / 2 > a.right || y - 12 < a.top || done.some(d => Math.abs(d.x - x) < (d.w + w) / 2 && Math.abs(d.y - y) < 15)) return;
            c.strokeText(txt, x, y); c.fillStyle = ds.pointBackgroundColor[i]; c.fillText(txt, x, y); done.push({ x, y, w });
        });
        c.restore();
    } };
    // tooltip do saldo: a bolinha de operação a até 10 px do cursor ganha da linha (no "nearest" por x a linha sempre vencia)
    if (typeof Chart !== 'undefined') Chart.Interaction.modes.eqMark = (chart, e, o, useFinal) => {
        let best = null, bd = 10;
        chart.data.datasets.forEach((d, di) => { if (d.type === 'scatter') chart.getDatasetMeta(di).data.forEach((el, index) => {
            const dist = Math.hypot(el.x - e.x, el.y - e.y); if (dist <= bd) { bd = dist; best = { element: el, datasetIndex: di, index }; } }); });
        return best ? [best] : Chart.Interaction.modes.nearest(chart, e, { axis: 'x', intersect: false }, useFinal).filter(it => chart.data.datasets[it.datasetIndex].type !== 'scatter');
    };
    // saldo na curva no instante x (interpolado entre os dois pontos vizinhos)
    function yAt(pts, x) {
        let i = 1; while (i < pts.length - 1 && pts[i].x < x) i++; const a = pts[i - 1], b = pts[i];
        return b.x > a.x ? a.y + (b.y - a.y) * Math.max(0, Math.min(1, (x - a.x) / (b.x - a.x))) : b.y;
    }
    function tradeMarks(trades, pts, key) {
        if (pts.length < 2) return [];
        const t0 = pts[0].x, t1 = pts[pts.length - 1].x;
        return (trades || []).map(t => { const x = new Date(t[key]).getTime(); return t[key] && x >= t0 && x <= t1 ? { x, y: yAt(pts, x), t } : null; })
            .filter(Boolean).sort((m, n) => m.x - n.x);
    }
    const tradeLabel = (m, exit) => `${coinBase(m.t.symbol)} ${m.t.side} · ${exit ? `saída · ${fmt.money(m.t.pnl_net, { signed: true })}` : 'entrada'}`;
    // eixo do tempo do gráfico da queda: rótulos das pontas alinhados para dentro, sem empurrar a área de plotagem
    const eqTimeScale = (p) => { const s = timeScale(p, true); return { ...s, ticks: { ...s.ticks, align: 'inner' } }; };
    function renderEquity(hist, trades) {
        const el = $('equity-chart'), elD = $('drawdown-chart');
        if (!el || typeof Chart === 'undefined') return;
        const p = palette();
        const f = filterRange(hist || [], state.chartRange);
        const span = hist && hist.length ? Date.now() - new Date(hist[0].timestamp).getTime() : 0;
        $$('#eq-card .chip[data-range]').forEach(b => { b.disabled = rangeIdle(b.dataset.range, span); b.title = b.disabled ? `histórico tem só ${fmt.dur(span / 36e5)}` : ''; });
        const pts = f.map(s => ({ x: new Date(s.timestamp).getTime(), y: s.equity ?? s.balance })).filter(d => !isNaN(d.x) && d.y != null);
        // Último ponto = saldo total AO VIVO (o mesmo número do card "Saldo total"): o histórico é gravado em intervalos e a
        // ponta da curva ficava com um valor mais antigo que o card, parecendo dois saldos diferentes.
        const liveEq = state.live && state.live.summary && state.live.summary.last_balance;
        const live = pts.length > 0 && isNum(liveEq) && Date.now() > pts[pts.length - 1].x; if (live) pts.push({ x: Date.now(), y: liveEq });
        // O destaque é a VARIAÇÃO no período escolhido; o saldo em si tem lugar próprio no card do topo.
        { const first = pts[0], last = pts[pts.length - 1], ch = pts.length > 1 ? last.y - first.y : null, chp = isNum(ch) && first.y > 0 ? ch / first.y * 100 : null;
          $('eq-sub').textContent = pts.length > 1 ? `Partindo de ${fmt.money(first.y)} em ${fmt.dateTime(first.x)}${live ? '' : `, até ${fmt.dateTime(last.x)}`}` : 'Sem pontos neste período';
          const b = $('eq-big'); b.textContent = isNum(ch) ? fmt.money(ch, { signed: true }) : '—'; b.className = cls(ch);
          const d = $('eq-delta'); d.className = 'big-d ' + clsN(chp);
          d.textContent = isNum(ch) ? `${sgn(chp) > 0 ? '↗' : sgn(chp) < 0 ? '↘' : '→'} ${fmt.pct(chp)} no período` : '—'; }
        const t0 = pts.length ? pts[0].x : 0, t1 = pts.length ? pts[pts.length - 1].x : 0;
        const exits = tradeMarks(trades, pts, 'exit_time'), entries = tradeMarks(trades, pts, 'timestamp');
        const lineC = p.eq;   // azul fixo: verde/vermelho fica só nas bolinhas de saída (ganho/perda) e no valor do período
        { const sw = document.querySelector('#eq-card .sw-line'); if (sw) sw.style.background = lineC; }
        const dsLine = { data: pts, borderColor: lineC, backgroundColor: areaFill(lineC), fill: true, borderWidth: 1.5, pointRadius: 0, tension: 0, order: 2 };
        const dsExits = { type: 'scatter', data: exits, exits: true, showLine: false, fill: false, pointRadius: 4, pointHoverRadius: 6,
            pointBackgroundColor: exits.map(m => m.t.pnl_net >= 0 ? p.good : p.bad), pointBorderColor: p.card, pointBorderWidth: 1.5, order: 0 };
        const dsEntries = { type: 'scatter', data: entries, showLine: false, fill: false, pointRadius: 2.5, pointHoverRadius: 5,
            pointBackgroundColor: p.card, pointBorderColor: p.dim, pointBorderWidth: 1.5, order: 1 };
        // legenda: cada marca só aparece quando existe no período mostrado
        $('lg-entry').hidden = !entries.length; $('lg-win').hidden = !exits.some(m => m.t.pnl_net >= 0); $('lg-loss').hidden = !exits.some(m => m.t.pnl_net < 0);
        let peak = -Infinity;
        const dd = pts.map(q => { peak = Math.max(peak, q.y); return { x: q.x, y: peak > 0 ? -((peak - q.y) / peak) * 100 : 0 }; });
        // piso do eixo em 2 degraus redondos (0 | −s | −2s): um piso quebrado (−7,4) virava um tick a mais colado no "5%"
        const ddNeed = Math.max(2, -Math.min(...dd.map(q => q.y), 0) * 1.3), ddStep = [1, 2, 5, 10, 20, 50].find(s => 2 * s >= ddNeed) || 50;
        const ddMin = -Math.min(100, 2 * ddStep);
        const dsDD = { data: dd, borderColor: p.bad, backgroundColor: hexa(p.bad, 0.18), fill: 'origin', borderWidth: 1.5, pointRadius: 0, tension: 0.15 };
        const tt = baseTooltip(p);
        const xb = pts.length > 1 ? { min: t0, max: t1 } : {};
        if (charts.eq) {
            Object.assign(charts.eq.options.scales.x, { min: xb.min, max: xb.max }); Object.assign(charts.dd.options.scales.x, { min: xb.min, max: xb.max });
            charts.eq.data.datasets = [dsExits, dsEntries, dsLine]; charts.eq.update('none');
            charts.dd.data.datasets = [dsDD]; charts.dd.options.scales.y.min = ddMin; charts.dd.update('none');
            return;
        }
        charts.eq = new Chart(el, {
            type: 'line', data: { datasets: [dsExits, dsEntries, dsLine] }, plugins: [tradeLabels],
            options: { responsive: true, maintainAspectRatio: false, parsing: false, animation: false, interaction: { mode: 'eqMark' },
                plugins: { legend: { display: false }, tooltip: { ...tt, callbacks: {
                    title: (items) => fmt.dateTime(items[0].parsed.x),
                    label: (it) => it.raw.t ? tradeLabel(it.raw, it.dataset.exits) : `saldo total ${fmt.money(it.parsed.y)}`,
                } } },
                scales: { x: { ...timeScale(p, false), ...xb }, y: { position: 'right', ticks: { color: p.mut, font: tickFont, maxTicksLimit: 5, callback: v => (inBrl() ? 'R$ ' : '$') + fmt.num(fmt.cur(v), 0) }, grid: { color: p.grid } } } },
        });
        charts.dd = new Chart(elD, {
            type: 'line', data: { datasets: [dsDD] },
            // mesma área de plotagem do gráfico do saldo (borda esquerda e largura do eixo Y): o mesmo instante cai no mesmo
            // ponto nos dois gráficos
            options: { responsive: true, maintainAspectRatio: false, parsing: false, animation: false, interaction: { mode: 'nearest', intersect: false, axis: 'x' },
                layout: { autoPadding: false, padding: { left: () => (charts.eq && charts.eq.chartArea ? charts.eq.chartArea.left : 0) } },
                plugins: { legend: { display: false }, tooltip: { ...tt, callbacks: { title: (items) => fmt.dateTime(items[0].parsed.x), label: (it) => `${fmt.pct(-it.parsed.y, 2, false)} abaixo do pico` } } },
                scales: { x: { ...eqTimeScale(p), ...xb }, y: { position: 'right', min: ddMin, max: 0, afterFit: (sc) => { const w = charts.eq && charts.eq.scales.y ? charts.eq.scales.y.width : 0; if (w > sc.width) sc.width = w; }, ticks: { color: p.mut, font: tickFont, maxTicksLimit: 3, callback: v => Number(-v).toFixed(0) + '%' }, grid: { color: p.grid } } } },
        });
    }

    // ───────── Posições ─────────
    function ruler(p) {
        const en = p.entry_price, st = p.custom_stop_loss, mk = p.mark_price, ex = p.exit_level, tf = p.trail_floor_price, long = p.side === 'LONG';
        if (!en || !st) return '';
        const vals = [en, st, mk, ex, tf].filter(isNum);
        let lo = Math.min(...vals), hi = Math.max(...vals); const pad = (hi - lo) * 0.08 || en * 0.01; lo -= pad; hi += pad;
        const at = (v) => ((v - lo) / (hi - lo) * 100).toFixed(2) + '%';
        const zone = long ? `left:${at(en)};right:0` : `left:0;right:calc(100% - ${at(en)})`;
        return `<div class="ruler" aria-hidden="true">
            <div class="line"></div><div class="zone" style="${zone}"></div>
            <span class="mk stop" style="left:${at(st)}" title="stop ${fmt.price(st)}"></span>
            <span class="mk entry" style="left:${at(en)}" title="entrada ${fmt.price(en)}"></span>
            ${isNum(ex) ? `<span class="mk exit" style="left:${at(ex)}" title="canal de saída ${fmt.price(ex)}"></span>` : ''}
            ${isNum(tf) ? `<span class="mk trail" style="left:${at(tf)}" title="piso trailing ${fmt.r(p.trail_floor_r)} ${fmt.price(tf)}"></span>` : ''}
            ${isNum(mk) ? `<span class="mk mark" style="left:${at(mk)}" title="preço ${fmt.price(mk)}"></span>` : ''}
        </div>
        <div class="ruler-l">
            <span>stop <b>${fmt.price(st)}</b>${isNum(p.stop_distance_pct) ? ` <small>(${fmt.pct(-p.stop_distance_pct, 2)})</small>` : ''}</span>
            <span>entrada <b>${fmt.price(en)}</b></span>
            <span>preço <b>${fmt.price(mk)}</b></span>
            <span>canal 20 <b>${isNum(ex) ? fmt.price(ex) : 'n/d'}</b></span>
        </div>`;
    }
    // Fechar posição: o botão vira Confirmar/Cancelar inline; o próximo poll remove o card.
    // perna → hora do servidor em que ela fechou (Infinity até a rota responder); renderLive solta o botão
    const closing = new Map();
    const unread = (p) => p.unconfirmed ? '<small class="dim" title="A corretora não mostra esta posição e não há registro de fechamento. O robô não mexe nela até a corretora responder.">sem confirmação da corretora</small> ' : '';
    const closeCell = (p) => !accountHasBot() ? '' : `${unread(p)}<span class="pr-close" data-symbol="${esc(p.symbol)}" data-side="${esc(p.side)}" data-pnl="${esc(fmt.money(p.unrealized_pnl_usd, { signed: true }))}">${
        closing.has(legKey(p)) ? '<small class="dim">fechando…</small>' : '<button type="button" class="btn btn-quiet btn-xs" data-close="ask">Fechar</button>'
    }</span>`;
    const onClose = async (e) => {
        const btn = e.target.closest('[data-close]'); if (!btn) return;
        const cell = btn.closest('.pr-close'), sym = cell.dataset.symbol, side = cell.dataset.side, key = legKey(cell.dataset);
        if (btn.dataset.close === 'ask') {
            cell.innerHTML = `<small>fechar ${esc(side)} ${esc(sym)} a mercado (${esc(cell.dataset.pnl)})?</small>
                <button type="button" class="btn btn-danger btn-xs" data-close="yes">Confirmar</button>
                <button type="button" class="btn btn-quiet btn-xs" data-close="no">Cancelar</button>`;
        } else if (btn.dataset.close === 'no') {
            cell.innerHTML = '<button type="button" class="btn btn-quiet btn-xs" data-close="ask">Fechar</button>';
        } else {
            const code = await askCode(); if (code === null) return;
            closing.set(key, Infinity); cell.innerHTML = '<small class="dim">fechando…</small>';
            try {
                const r = await apiPost(`/api/positions/${encodeURIComponent(sym)}/close`, { confirm: sym, side }, 'POST', code);
                closing.set(key, Date.parse(r.server_time));
                if (r.note) failModal(`${sym}: ordem de fechamento enviada`, esc(r.note));
            } catch (err) {
                closing.delete(key);
                cell.innerHTML = '<button type="button" class="btn btn-quiet btn-xs" data-close="ask">Fechar</button>';
                failModal(`${sym} não foi fechada`, esc(err.message), err.stale);   // na linha, a leitura seguinte (5 s) apagava o motivo
                return;
            }
            reqRefresh();
        }
    };
    $('hold-table').addEventListener('click', onClose); $('mg-list').addEventListener('click', onClose);

    // ───────── Motor Donchian ─────────
    function renderEngine(e, positions) {
        const has = e && e.params;
        $('eng-params').textContent = has ? `Entrada ${e.params.entry_bars} barras · Saída ${e.params.exit_bars} · Stop ${e.params.stop_atr_mult}×ATR(${e.params.atr_bars}) · Risco ${String(e.params.risk_percent).replace('.', ',')}% por operação · Máx. ${e.params.max_positions} posições, exposição de até ${e.params.max_gross_mult}× o saldo` : 'Estratégia Donchian não ativa neste processo';
        $('eng-card').hidden = $('tile-last-bar').hidden = $('tile-next-bar').hidden = $('rdist-card').hidden = !has;
        const tz = fmt.tzOffset || 0;   // fuso do dia de trading (DAILY_PNL_TZ_OFFSET_HOURS): 0 = UTC, igual à análise do P&L acima
        // este card conta só as operações que o robô fechou; o "P&L diário" do topo é o extrato da conta (inclui taxas e financiamento)
        $('cal-sub').textContent = 'operações fechadas pelo robô, um quadrado por dia (o extrato da conta fica em "P&L diário") · ' + (!tz ? 'dia UTC (como na corretora)' : tz === -3 ? 'dia no horário de Brasília (UTC−3)' : `dia em UTC${tz > 0 ? '+' : '−'}${fmt.flat(Math.abs(tz))}`) + (has ? ', só trades Donchian' : '');
        if (!has) { $('eng-sub').textContent = '—'; $('eng-list').innerHTML = ''; return; }
        const c = e.counters || {};
        const skips = e.skips || {}; const nSkip = sum(Object.values(skips));
        $('eng-sub').textContent = `universo ${e.universe_size} pares` + (e.universe_week ? ` (semana de ${fmt.date(e.universe_week)})` : ' (parcial)');
        const rows = [
            ['Última barra', e.bar_close ? `${fmt.dateTime(e.bar_close)} ${fmt.tzLabel()}` : '—'],
            ['Processada em', e.last_bar_processed_at ? `${fmt.dateTime(e.last_bar_processed_at)} ${fmt.tzLabel()}` : 'Ainda não'],
            ['Pares analisados', c.total != null ? `${c.ok ?? 0} de ${c.total}` + (c.stale ? ` · ${c.stale} com dados parados` : '') + (e.pending_count ? ` · ${e.pending_count} pendentes` : '') : '—'],
            ['Rompimentos', c.total != null ? `${(c.LONG || 0) + (c.SHORT || 0)} (${c.LONG || 0} LONG / ${c.SHORT || 0} SHORT)` : '—'],
            ['Entradas / saídas', c.total != null ? `${c.entries || 0} / ${c.exits || 0}` : '—'],
            ['Pulados', String(nSkip)],
            ['Posições', `${c.open ?? positions.length} de ${e.params.max_positions}`],
        ];
        $('eng-list').innerHTML = rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('');
        $('eng-skip-list').innerHTML = Object.entries(skips).map(([k, v]) => `<li>${esc(k)} <b>×${v}</b></li>`).join('') + (c.deferred ? `<li>barra adiada ${c.deferred}× (${esc(c.defer_reason)})</li>` : '');
    }

    // ───────── Escada martingale ─────────
    // `m` = escada da conta exibida (mgOf), venha do runner deste processo ou de worker / só leitura: todo cartão do martingale
    // aparece em toda conta e dado que falta vira "—". `inProc` só tira os cartões antigos que o P&L da conta do processo substitui
    function renderMartingale(m, s, positions, sheet, inProc) {
        // Equity × Performance ficam em qualquer estratégia (abaixo do anel/pernas no martingale)
        // posições têm um lugar só: escadas (#legs-card) em qualquer conta do martingale, tabela agrupada (#hold-card) nas outras estratégias
        $('ft-card').hidden = $('rdist-row').hidden = $('trades-card').hidden = inProc; $('tile-stop').hidden = !m;
        $('hold-card').hidden = !!m; $('legs-card').hidden = !m; $('legs-card').classList.toggle('no-bot', !accountHasBot());
        $('tile-equity').hidden = $('tile-unreal').hidden = $('tile-today').hidden = true;   // equity/não realizado/realizado hoje já são KPIs do topo
        $$('.mg-only').forEach(el => { el.hidden = !m; });
        $('ctl-card').hidden = !accountHasBot();   // observador vê os parâmetros; os botões somem no CSS (body.observer) e o servidor recusa
        // a planilha é estática: renderiza sempre, com a faixa da equity atual (a escada só acrescenta os pares ativos)
        $('sheet-card').hidden = !sheet; renderSheet(sheet, Object.keys((m && m.pairs) || {}));
        // linha de KPIs (drawdown, posições, desde o início, créditos) abaixo dos cards de saldo em QUALQUER conta
        const rc = $('ring-stats'), st = $('status'); if (st.parentElement !== rc) rc.appendChild(st);
        renderRing(m, s, positions);   // alocação por par em qualquer conta (sem `m`, das posições abertas)
        pageEmpties();
        if (!m) return;
        legsLast = [m, s, positions]; renderLegs(m, s, positions);
    }

    // Pernas: Compacto (padrão) = uma linha por par com LONG | SHORT, toque abre o card detalhado de UMA perna;
    // Detalhado = todos os cards abertos (comportamento antigo). Modo lembrado em localStorage.
    const LEGS_MODE_KEY = 'tradingbot-legs-mode';
    let legsMode = 'compact', legOpen = null, legsLast = null, orbSel = null;   // orbSel: par aberto no detalhe da Órbita
    const legKey = (l) => `${l.symbol}_${l.side}`;
    function setLegsMode(mode) {
        legsMode = mode; legOpen = null;
        $$('[data-legs-mode]').forEach(b => { const on = b.dataset.legsMode === mode; b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); });
        try { localStorage.setItem(LEGS_MODE_KEY, mode); } catch (e) { /* storage bloqueado */ }
        if (legsLast) renderLegs(...legsLast);
    }
    $$('[data-legs-mode]').forEach(b => b.addEventListener('click', () => setLegsMode(b.dataset.legsMode)));
    try { if (localStorage.getItem(LEGS_MODE_KEY) === 'detailed') legsMode = 'detailed'; } catch (e) { /* storage bloqueado */ }
    setLegsMode(legsMode);
    const legToggle = (e) => {   // acordeão: uma perna aberta por vez; botões internos (gráfico, Fechar) não alternam
        const row = e.target.closest('.leg-row, td[data-leg]');
        if (!row || !row.dataset.leg || !legsLast || e.target.closest('button, .pr-close')) return;
        if (e.type === 'keydown') { if (e.key !== 'Enter' && e.key !== ' ') return; e.preventDefault(); }
        const k = row.dataset.leg; legOpen = legOpen === k ? null : k;
        renderLegs(...legsLast);
        const el = $('mg-list').querySelector(`.leg-row[data-leg="${k}"]`); if (el) el.focus();
    };
    $('mg-list').addEventListener('click', legToggle); $('mg-list').addEventListener('keydown', legToggle);
    $('mg-list').addEventListener('click', (e) => {   // Órbita: tocar num anel abre aquele par no painel de detalhe
        const b = e.target.closest('[data-orb]'); if (!b || !legsLast || e.target.closest('[data-drain], [data-swap], .pr-close, [data-chart]')) return;
        orbSel = b.dataset.orb; renderLegs(...legsLast);
        const again = $('mg-list').querySelector(`[data-orb="${CSS.escape(orbSel)}"]`); if (again) again.focus();
    });

    function renderLegs(m, s, positions) {
        const away = (px, pct) => isNum(px) ? `<b>${fmt.price(px)}</b>${isNum(pct) ? ` <small>(${fmt.pct(pct)})</small>` : ''}` : '<b>—</b>';
        // Barra de saída: stop ─ degrau N+1 ─ empate ─ alvo, ponteiro no preço atual (anda a cada poll);
        // vermelho do stop ao empate, verde do empate ao alvo; rótulo = preço + P&L da perna naquele preço.
        const mgRuler = (l) => {
            const long = l.side === 'LONG', avg = l.avg_price, be = l.breakeven_price, tp = l.tp_price, st = l.stop_price, nx = l.next_add_price, mk = l.mark_price;
            if (![avg, be, tp].every(isNum)) return '';
            const pnlNum = (p) => legPnlAt(l, p), pnlAt = (p) => fmt.money(pnlNum(p), { signed: true });
            const marks = [[st, 'stop', 'Stop'], [nx, 'add', `Degrau ${l.level + 1}`], [be, 'entry', 'Empate'], [tp, 'tp', 'Alvo']].filter(m => isNum(m[0])).sort((a, b) => a[0] - b[0]);
            // Eixo: alvo → marco mais distante entre empate, degrau seguinte e preço, + margem (maior de alvo→empate, 1 passo da escada).
            // Stop entra no eixo se couber em até 3× esse trecho; mais longe que isso (stop de portfólio a 6× do preço) prende
            // na borda com seta em vez de esticar a escala.
            const pts = [be, nx, mk].filter(isNum), margin = Math.max(Math.abs(tp - be), isNum(nx) ? Math.abs(avg - nx) : 0);
            let lo = Math.min(tp, ...pts), hi = Math.max(tp, ...pts);
            if (isNum(st) && Math.abs(st - tp) <= 3 * (hi - lo)) { lo = Math.min(lo, st); hi = Math.max(hi, st); }
            if (long) lo -= margin; else hi += margin;
            const pad = (hi - lo) * 0.08 || avg * 0.01; lo -= pad; hi += pad;
            const clamp = (v) => Math.min(hi, Math.max(lo, v)), out = (v) => isNum(v) && (v < lo || v > hi) ? (v > hi ? 'r' : 'l') : '';
            const pct = (v) => (clamp(v) - lo) / (hi - lo) * 100, at = (v) => pct(v).toFixed(2) + '%';
            const zone = (a, b, c) => `<div class="zone ${c}" style="left:${at(Math.min(a, b))};width:${(Math.abs(clamp(a) - clamp(b)) / (hi - lo) * 100).toFixed(2)}%"></div>`;
            const worst = isNum(st) ? st : (long ? lo : hi);   // sem stop (hedge cobre): vermelho até a borda
            const arrow = (v, txt) => out(v) === 'r' ? `${txt} →` : out(v) === 'l' ? `← ${txt}` : txt;
            // Marcadores a menos de 3% da largura um do outro alternam altura pra não virar um traço só.
            const tall = []; marks.forEach(([v], i) => tall.push(i > 0 && pct(v) - pct(marks[i - 1][0]) < 3 && !tall[i - 1]));
            const legend = marks.map(([v, c, n]) => `<span class="rl ${c}"><em>${arrow(v, n)}</em> <b>${fmt.price(v)}</b> <small class="${cls(pnlNum(v))}">(${pnlAt(v)})</small></span>`).join('');
            return `<div class="ruler" aria-hidden="true">
                <div class="line"></div>${zone(worst, be, 'neg')}${zone(be, tp, '')}
                ${marks.map(([v, c, n], i) => `<span class="mk ${c}${tall[i] ? ' hi' : ''}" style="left:${at(v)}" title="${n} ${fmt.price(v)} (${pnlAt(v)})"></span>`).join('')}
                ${isNum(mk) ? `<span class="mk mark" style="left:${at(mk)}" title="preço ${fmt.price(mk)}"></span><span class="now${pct(mk) > 85 ? ' r' : pct(mk) < 15 ? ' l' : ''}" style="left:${at(mk)}">${arrow(mk, 'preço')} ${fmt.price(mk)}</span>` : ''}
                ${isNum(st) && out(st) ? `<span class="edge ${out(st)}">${arrow(st, 'Stop')}</span>` : ''}
            </div>
            <div class="ruler-legend" title="P&L da perna em cada ponto · Máx ${pnlAt(tp)} no alvo">${legend}</div>`;
        };
        const unreal = (positions || []).map(p => p.unrealized_pnl_usd).filter(isNum);
        // worker parado: os degraus são os do último registro dele (preço e resultado seguem ao vivo)
        $('legs-sum').textContent = [accountHasBot() && !s.running ? 'robô parado, degraus do último registro' : '', unreal.length ? `não realizado ${fmt.money(sum(unreal), { signed: true })}` : ''].filter(Boolean).join(' · ');
        // conta sem robô ou perna que andou desde o último registro: degrau/teto desconhecidos aparecem como "—"
        const atTop = (l) => l.max_levels > 0 && l.level >= l.max_levels, n0 = (v) => isNum(v) ? v : '—';
        const fill = (l) => l.max_levels > 0 && isNum(l.level) ? (l.level / l.max_levels * 100).toFixed(1) : 0;
        const outBadge = (sym) => { const o = legOut(m, sym); const sw = swapOf(m, sym); return o === 'bloqueada' ? '<span class="badge warn">bloqueada</span>' : sw ? `<span class="badge warn" title="Trocando por ${esc(coinBase(sw.to))}: entra quando esta fechar">→ ${esc(coinBase(sw.to))}</span>` : o ? '<span class="badge warn">drenando</span>' : ''; };
        const waitTxt = (sym) => legOut(m, sym) ? 'não abre mais' : 'aguardando entrada';   // lado zerado
        const flagged = (m.legs || []).filter(l => isNum(l.quantity) && l.quantity > 0 && legFlag(l, s.last_balance));
        $('legs-flag').hidden = !flagged.length;
        $('legs-flag').className = 'legs-flag ' + (flagged.some(l => legFlag(l, s.last_balance) === 'bad') ? 'bad' : 'warn');
        $('legs-flag').textContent = `${flagged.length} ${flagged.length === 1 ? 'perna' : 'pernas'} em atenção: ${flagged.map(l => `${coinBase(l.symbol)} ${l.side}`).join(', ')}`;
        // Card detalhado por perna (cabeçalho par/lado/alavancagem, P&L + ROE, escada N de 9, régua de saída, grade);
        // linha compacta = cabeçalho + escada numa linha; perna sem posição = uma linha "aguardando entrada".
        const kv = (k, v) => isNum(v) || typeof v === 'string' ? `<div><dt>${k}</dt><dd>${v}</dd></div>` : '';
        const posOf = (l) => (positions || []).find(p => p.symbol === l.symbol && p.side === l.side);
        const rank = (l) => { const f = posOf(l) ? legFlag(l, s.last_balance) : ''; return f === 'bad' ? 0 : f === 'warn' ? 1 : posOf(l) ? 2 : 3; };
        const pnl = (l) => isNum(l.unrealized_pnl_usd) ? l.unrealized_pnl_usd : 0;
        const byRisk = (a, b) => rank(a) - rank(b) || pnl(a) - pnl(b);   // atenção (vermelho, amarelo) → mais negativo → aguardando
        const head = (l, pos, flag, toggle) => {
            const long = l.side === 'LONG', lev = pos && isNum(pos.leverage) ? `<span class="leg-lev">${pos.leverage}×</span>` : '';
            const flagBadge = flag ? `<span class="badge leg-flag ${flag}">${flag === 'bad' ? 'risco' : 'atenção'}: ${isNum(l.level) ? `${l.level}ª entrada, ` : ''}${fmt.money(l.unrealized_pnl_usd, { signed: true })}</span>` : '';
            return `<header class="leg-h${toggle ? ' leg-row' : ''}"${toggle ? ` role="button" tabindex="0" aria-expanded="true" data-leg="${esc(legKey(l))}" title="Toque para recolher"` : ''}>
                <div class="leg-id"><button type="button" class="sym-btn leg-sym" data-chart="${esc(l.symbol)}">${esc(coinBase(l.symbol))}<small>USDT perp</small></button><span class="side ${long ? 'l' : 's'}">${esc(l.side)}</span>${lev}${outBadge(l.symbol)}${flagBadge}</div>
                ${pos ? `<div class="leg-pnl ${cls(l.unrealized_pnl_usd)}"><b>${fmt.money(l.unrealized_pnl_usd, { signed: true })}</b><small>${isNum(pos.roe_percent) ? `retorno ${fmt.pct(pos.roe_percent, 1)}` : fmt.pct(pos.unrealized_pnl_percent)}</small></div>` : ''}
                ${pos ? closeCell(pos) : ''}
            </header>`;
        };
        const card = (l, toggle) => {
            const pos = posOf(l), long = l.side === 'LONG';
            if (!pos) return `<article class="leg wait">${head(l, null, '', false)}
                <p class="leg-wait">${waitTxt(l.symbol).replace(/^./, (c) => c.toUpperCase())}<small>${atTop(l) ? 'teto da escada' : `Próx. Adição @ ${away(l.next_add_price, l.next_add_pct)}`} · Alvo @ ${away(l.tp_price, l.tp_pct)}</small></p>
            </article>`;
            const age = pos.entry_time ? (Date.now() - new Date(pos.entry_time).getTime()) / 36e5 : null, flag = legFlag(l, s.last_balance);
            const ladder = `<div class="leg-ladder"><span>Escada <b>${n0(l.level)} de ${n0(l.max_levels)}</b> ordens</span><div class="meter"><i style="width:${fill(l)}%"></i></div><span>${atTop(l) ? 'teto' : `Próx. Degrau @ ${away(l.next_add_price, l.next_add_pct)}`}</span></div>`;
            const grid = `<dl class="leg-grid">
                ${kv('Contratos', fmt.price(l.quantity))}${kv('Valor', fmt.money(l.notional))}${kv('Margem', fmt.money(pos.margin_usd))}
                ${kv('Média', fmt.price(l.avg_price))}${kv('Marca', fmt.price(l.mark_price))}${kv('Liquidação', liqCell(pos.liquidation_price, pos.mark_price))}
                ${kv('Alvo', away(l.tp_price, l.tp_pct))}${kv('Idade', fmt.dur(age))}
            </dl>`;
            return `<article class="leg ${long ? 'long' : 'short'}${flag ? ` flag-${flag}` : ''}${toggle ? ' open' : ''}">${head(l, pos, flag, toggle)}${ladder}
                <div class="leg-ruler">${mgRuler(l) || `<div class="ruler-l"><span>Próx. Adição @ ${away(l.next_add_price, l.next_add_pct)}</span><span>TP @ ${away(l.tp_price, l.tp_pct)}</span></div>`}</div>
                ${grid}
            </article>`;
        };
        // Livro espelhado (Mesa): uma linha por par, LONG à esquerda e SHORT à direita do par (espelhados a partir do centro):
        // ações | próx. degrau | alvo | escada | P&L || par, preço, líquido || P&L | escada | alvo | próx. degrau | ações.
        // Tocar no lado (ou na escada, que é o botão de teclado) abre embaixo o card detalhado daquela perna (régua + grade);
        // Detalhado = todas as pernas abertas. Fechar fica na ponta de cada lado; Trocar/Drenar valem para o par e ficam no centro.
        const pctS = (v) => isNum(v) ? `<small>${fmt.pct(v)}</small>` : '';
        // Órbita: grade de anéis (um por par; metade esquerda enche com a escada LONG de baixo para cima, a direita com a
        // SHORT; degrau 3+ em dourado) + painel do par escolhido com Trocar/Drenar, as duas pernas e Fechar. Compacto = resumo de
        // cada perna; Detalhado = o card completo (régua de saída e grade) das duas. Mesmos botões/handlers da Mesa.
        function orbitLegs(groups) {
            if (!groups.some(ls => ls[0].symbol === orbSel)) orbSel = groups[0][0].symbol;   // padrão: o par mais crítico (ordem byRisk)
            const pt = (a, r) => `${(60 + r * Math.sin(a * Math.PI / 180)).toFixed(2)} ${(60 - r * Math.cos(a * Math.PI / 180)).toFixed(2)}`;
            const seg = (a0, a1) => `M${pt(a0, 48)}A48 48 0 0 1 ${pt(a1, 48)}`;
            const ring = (L, S) => {
                let h = '';
                for (const [l, side, dir] of [[L, 'long', 1], [S, 'short', -1]]) {
                    const n = l ? l.max_levels || 9 : 9, step = 180 / n, lvl = l && posOf(l) ? l.level : 0;
                    for (let i = 0; i < n; i++) {
                        const a = 180 + dir * (i * step + 2), b = 180 + dir * ((i + 1) * step - 2);
                        h += `<path d="${dir > 0 ? seg(a, b) : seg(b, a)}" class="ms ${i < lvl ? (lvl >= 3 ? 'hot' : side) : 'off'}"/>`;
                    }
                }
                return `<svg viewBox="0 0 120 120" class="orb-mini" aria-hidden="true">${h}</svg>`;
            };
            const tot = { LONG: 0, SHORT: 0 };
            const pnlOf = (l) => l && posOf(l) ? `<i class="${cls(pnl(l))}">${fmt.money(pnl(l), { signed: true })}</i>` : '<i class="dim">—</i>';
            const orbs = groups.map(ls => {
                const L = ls.find(l => l.side === 'LONG'), S = ls.find(l => l.side === 'SHORT'), sym = ls[0].symbol;
                const live = ls.filter(l => posOf(l)); live.forEach(l => { tot[l.side] += pnl(l); });
                const net = live.length ? sum(live.map(pnl)) : null, flags = live.map(l => legFlag(l, s.last_balance));
                const worst = flags.includes('bad') ? 'bad' : flags.includes('warn') ? 'warn' : '', on = sym === orbSel;
                const say = `${coinBase(sym)}: ${isNum(net) ? fmt.money(net, { signed: true }) : waitTxt(sym)}; LONG degrau ${L ? n0(L.level) : 0}, SHORT degrau ${S ? n0(S.level) : 0}${worst ? `; ${worst === 'bad' ? 'risco' : 'atenção'}` : ''}`;
                return `<button type="button" class="orb${on ? ' sel' : ''}${worst ? ` flag-${worst}` : ''}" data-orb="${esc(sym)}" aria-pressed="${on}" aria-label="${esc(say)}">${ring(L, S)}
                    <span class="oc"><b>${esc(coinBase(sym))}</b><span class="${cls(net)}">${isNum(net) ? fmt.money(net, { signed: true }) : '—'}</span></span>
                    <span class="ol"><span>L ${pnlOf(L)}</span><span>S ${pnlOf(S)}</span></span>${worst ? `<span class="badge leg-flag ${worst}">${worst === 'bad' ? 'risco' : 'atenção'}</span>` : ''}${outBadge(sym)}</button>`;
            }).join('');
            const ls = groups.find(g => g[0].symbol === orbSel), sym = orbSel, live = ls.filter(l => posOf(l));
            const net = live.length ? sum(live.map(pnl)) : null, mark = (ls.find(l => isNum(l.mark_price)) || {}).mark_price;
            const legBox = (l) => {
                if (legsMode === 'detailed' && posOf(l)) return card(l, false);
                const pos = posOf(l), flag = pos ? legFlag(l, s.last_balance) : '', long = l.side === 'LONG';
                // P&L líquido (taker de ida e volta, calculado no /api/live) se o preço chegar no degrau / no alvo
                const pa = (v, txt) => pos && isNum(v) ? `<span class="pa ${cls(v)}">${fmt.money(v, { signed: true })} ${txt}</span>` : '';
                const nx = atTop(l) ? '<span class="dim">teto da escada</span>' : `${fmt.price(l.next_add_price)} ${pctS(l.next_add_pct)}${pa(l.next_add_pnl_usd, 'se chegar')}`;
                return `<div class="orb-leg ${long ? 'long' : 'short'}${flag ? ` flag-${flag}` : ''}">
                    <div class="lh"><span class="tag">${long ? 'Long' : 'Short'}</span>${pos ? `<b class="${cls(pnl(l))}">${fmt.money(pnl(l), { signed: true })}</b>` : `<small class="dim">${waitTxt(l.symbol)}</small>`}${flag ? `<span class="badge leg-flag ${flag}">${flag === 'bad' ? 'risco' : 'atenção'}${isNum(l.level) ? `: ${l.level}ª entrada` : ''}</span>` : ''}<span class="stp">Degrau ${n0(l.level)} de ${n0(l.max_levels)}</span></div>
                    <div class="lb" role="img" aria-label="Escada ${n0(l.level)} de ${n0(l.max_levels)}"><i style="width:${fill(l)}%"></i></div>
                    <dl><div><dt>Próx. degrau</dt><dd>${nx}</dd></div><div><dt>Alvo</dt><dd>${fmt.price(l.tp_price)} ${pctS(l.tp_pct)}${pa(l.tp_pnl_usd, 'no alvo')}</dd></div>${pos && isNum(pos.leverage) ? `<div><dt>Alavancagem</dt><dd>${pos.leverage}×</dd></div>` : ''}</dl>
                    ${pos && accountHasBot() ? `<div class="la">${closeCell(pos)}</div>` : ''}</div>`;
            };
            const det = `<aside class="orb-det" aria-label="Detalhe de ${esc(coinBase(sym))}">
                <div class="dh"><h3><button type="button" class="sym-btn" data-chart="${esc(sym)}" title="Abrir o gráfico de ${esc(coinBase(sym))}">${esc(coinBase(sym))}</button></h3><span class="dim">${fmt.price(mark)}</span>${outBadge(sym)}<span class="sp"></span><b class="${cls(net)}">${isNum(net) ? fmt.money(net, { signed: true }) : '—'}</b></div>${exitBar(m, sym)}
                ${['LONG', 'SHORT'].map(sd => ls.find(l => l.side === sd)).filter(Boolean).map(legBox).join('')}</aside>`;
            return `<div class="orb-pos"><div class="orb-grid-w"><div class="orbs">${orbs}</div>
                <p class="orb-key"><span><i class="k-long"></i>Degraus Long</span><span><i class="k-short"></i>Degraus Short</span><span><i class="k-hot"></i>3 degraus ou mais</span><span class="sp"></span><span>LONG <b class="${cls(tot.LONG)}">${fmt.money(tot.LONG, { signed: true })}</b></span><span>SHORT <b class="${cls(tot.SHORT)}">${fmt.money(tot.SHORT, { signed: true })}</b></span></p></div>${det}</div>`;
        }
        const lad = (l, flag) => { let h = ''; for (let i = 1; i <= l.max_levels; i++) h += `<i${i <= l.level ? ` class="on${flag ? ' ' + flag : ''}"` : ''}></i>`; return `<span class="bk-lad" aria-hidden="true">${h}</span><em>${n0(l.level)}/${n0(l.max_levels)}</em>`; };
        const half = (l, long) => {
            const cells = (act, nx, tp, ld, pn, leg) => { const d = leg ? ` data-leg="${esc(leg)}"` : '', c = [`<td class="bk-act">${act}</td>`, `<td class="r bk-nx"${d}>${nx}</td>`, `<td class="r bk-tp"${d}>${tp}</td>`, `<td class="bk-ld"${d}>${ld}</td>`, `<td class="r bk-pnl"${d}>${pn}</td>`]; return (long ? c : c.reverse()).join(''); };
            if (!l) return cells('', '', '', '<span class="dim">—</span>', '', '');
            const pos = posOf(l), flag = pos ? legFlag(l, s.last_balance) : '', k = legKey(l), open = legsMode === 'detailed' || legOpen === k;
            const nx = atTop(l) ? '<span class="dim">teto</span>' : `${fmt.price(l.next_add_price)}${pctS(l.next_add_pct)}`, tp = `${fmt.price(l.tp_price)}${pctS(l.tp_pct)}`;
            const fl = flag ? `<span class="badge leg-flag ${flag}">${flag === 'bad' ? 'risco' : 'atenção'}</span>` : '';
            if (!pos) return cells('', nx, tp, `<span class="bk-wait">${lad(l, '')}</span>`, `<small class="dim">${waitTxt(l.symbol)}</small>`, '');
            return cells(closeCell(pos), nx, tp,
                `<div class="leg-row" role="button" tabindex="0" aria-expanded="${open}" data-leg="${esc(k)}" title="${open ? 'Recolher' : 'Ver régua e detalhes de'} ${esc(coinBase(l.symbol))} ${esc(l.side)}" aria-label="${esc(coinBase(l.symbol))} ${esc(l.side)}: escada ${n0(l.level)} de ${n0(l.max_levels)}">${lad(l, flag)}</div>`,
                `<b class="${cls(l.unrealized_pnl_usd)}">${fmt.money(l.unrealized_pnl_usd, { signed: true })}</b>${fl}`, k);
        };
        const legs = steady('legs', (m.legs || []).slice().sort(byRisk), legKey), list = $('mg-list');
        list.classList.toggle('compact', legsMode !== 'detailed');
        const notes = swapNotes(m); $('legs-swap').innerHTML = notes; $('legs-swap').hidden = !notes;
        const pairs = new Map();   // ordem dos pares = ordem da perna mais crítica (legs já vem ordenado)
        for (const l of legs) (pairs.get(l.symbol) || pairs.set(l.symbol, []).get(l.symbol)).push(l);
        if (!pairs.size) { if (KEPI && !APP) KEPI.empty(list, KEPI.ctx(kepiM)); else list.innerHTML = '<p class="empty">Nenhuma posição aberta</p>'; return; }
        if (ORBITA) { list.innerHTML = orbitLegs([...pairs.values()]); return; }
        const tot = { LONG: 0, SHORT: 0 };
        const rows = [...pairs.values()].map(ls => {
            const L = ls.find(l => l.side === 'LONG'), S = ls.find(l => l.side === 'SHORT'), sym = ls[0].symbol;
            const live = ls.filter(l => posOf(l)); live.forEach(l => { tot[l.side] += pnl(l); });
            const net = live.length ? sum(live.map(pnl)) : null, mark = (ls.find(l => isNum(l.mark_price)) || {}).mark_price;
            const flags = live.map(l => legFlag(l, s.last_balance)), worst = flags.includes('bad') ? 'bad' : flags.includes('warn') ? 'warn' : '';
            const open = live.filter(l => legsMode === 'detailed' || legOpen === legKey(l));
            return `<tr class="bk-row${worst ? ` flag-${worst}` : ''}${open.length ? ' open' : ''}">${half(L, true)}
                <td class="bk-pair"><button type="button" class="sym-btn" data-chart="${esc(sym)}">${esc(coinBase(sym))}</button><small>${fmt.price(mark)}${isNum(net) ? ` <span class="${cls(net)}">${fmt.money(net, { signed: true })}</span>` : ''}</small>${outBadge(sym)}<div class="le-b">${exitButtons(m, sym)}</div></td>
                ${half(S, false)}</tr>`
                + (open.length ? `<tr class="bk-det"><td colspan="11"><div class="leg-pair">${open.map(l => card(l, legsMode !== 'detailed')).join('')}</div></td></tr>` : '');
        });
        list.innerHTML = `<table class="book"><caption class="sr-only">Posições abertas: LONG à esquerda, SHORT à direita de cada par</caption>
            <colgroup><col class="c-act"><col><col><col class="c-ld"><col class="c-pnl"><col class="c-pair"><col class="c-pnl"><col class="c-ld"><col><col><col class="c-act"></colgroup>
            <thead><tr class="bk-side"><th colspan="5" class="l">LONG</th><th class="bk-pair">Par</th><th colspan="5" class="s">SHORT</th></tr>
            <tr><th><span class="sr-only">Ações</span></th><th class="r">Próx. degrau</th><th class="r">Alvo</th><th>Escada</th><th class="r">P&amp;L</th><th class="bk-pair">Preço</th><th class="r">P&amp;L</th><th>Escada</th><th class="r">Alvo</th><th class="r">Próx. degrau</th><th><span class="sr-only">Ações</span></th></tr></thead>
            <tbody>${rows.join('')}</tbody>
            <tfoot><tr><td colspan="5" class="r">LONG <b class="${cls(tot.LONG)}">${fmt.money(tot.LONG, { signed: true })}</b></td><td class="bk-pair"></td><td colspan="5">SHORT <b class="${cls(tot.SHORT)}">${fmt.money(tot.SHORT, { signed: true })}</b></td></tr></tfoot></table>`;
    }

    // ───────── Anel da carteira ─────────
    // Um arco por par com perna aberta, comprimento ∝ valor da posição (qty×marca das duas pernas); toque seleciona o par.
    // Pernas da escada (com o degrau) ou, fora do martingale, as posições abertas: o card ocupa a coluna ao lado do
    // gráfico de desempenho.
    let ringSel = null, ringHover = null, ringOut = 0, ringData = { pairs: {}, n: 0 };
    // Geometria no viewBox de 320: raio externo/interno, canto arredondado e vão entre fatias. Cores: 5 matizes em ordem fixa
    // (--ring-1..5, validadas para daltonismo entre vizinhas e no fechamento do anel); do 6º par em diante, cinza neutro.
    const RING_RO = 147, RING_RI = 121, RING_CR = 4, RING_GAP = 4, RING_COLORS = 5;
    const ringPt = (a, r) => { const t = (a - 90) * Math.PI / 180; return `${(160 + r * Math.cos(t)).toFixed(2)} ${(160 + r * Math.sin(t)).toFixed(2)}`; };
    // Fatia com cantos arredondados: a forma encolhe RING_CR em cada borda e o traço (2×RING_CR, junta redonda) devolve o tamanho.
    function ringSlice(a0, a1) {
        const ro = RING_RO - RING_CR, ri = RING_RI + RING_CR, big = a1 - a0 > 180 ? 1 : 0;
        return `M${ringPt(a0, ro)}A${ro} ${ro} 0 ${big} 1 ${ringPt(a1, ro)}L${ringPt(a1, ri)}A${ri} ${ri} 0 ${big} 0 ${ringPt(a0, ri)}Z`;
    }
    const ringColor = (i) => `var(--ring-${i < RING_COLORS ? i + 1 : 'rest'})`;
    function renderRing(m, s, positions) {
        const pairs = {}, legs = m ? (m.legs || []) : (positions || []);
        const side = { LONG: 0, SHORT: 0 };
        for (const l of legs) {
            if (!isNum(l.quantity) || l.quantity <= 0) continue;
            const p = pairs[l.symbol] || (pairs[l.symbol] = { symbol: l.symbol, notional: 0, upnl: 0, legs: [] });
            const n = isNum(l.mark_price) ? l.quantity * l.mark_price : (l.notional || 0);
            p.notional += n; p.upnl += l.unrealized_pnl_usd || 0; p.legs.push(l); if (l.side in side) side[l.side] += n;
        }
        const list = steady('ring', Object.values(pairs).sort((a, b) => b.notional - a.notional), p => p.symbol), total = sum(list.map(p => p.notional)) || 1, draining = new Set((m && m.draining) || []), blk = blockedCoins();
        $('ring-card').hidden = !m && !list.length;   // sem posição não há o que alocar: o gráfico ao lado ocupa a linha (CSS)
        if (ringSel && !pairs[ringSel]) ringSel = null;
        if (ringHover && !pairs[ringHover]) ringHover = null;
        list.forEach((p, i) => { p.i = i; p.share = p.notional / total * 100; });
        ringData = { pairs, n: list.length };
        // fatia mínima visível: par pequeno não some do anel (os grandes cedem o espaço)
        const MIN = Math.min(7, 216 / (list.length || 1)), raw = list.map(p => p.share * 3.6), small = raw.filter(v => v < MIN).length, bigSum = sum(raw.filter(v => v >= MIN)) || 1;
        const pad = (RING_GAP / 2 + RING_CR) / ((RING_RO + RING_RI) / 2) * 180 / Math.PI;
        let a = 0, segs = '';
        list.forEach((p, i) => {
            const sweep = raw[i] < MIN ? MIN : raw[i] * (360 - small * MIN) / bigSum, a0 = a + pad, a1 = Math.max(a0 + 0.4, a + sweep - pad); a += sweep;
            segs += list.length === 1
                ? `<circle class="ring-seg full" cx="160" cy="160" r="${(RING_RO + RING_RI) / 2}" style="--c:${ringColor(i)}" data-symbol="${esc(p.symbol)}"/>`
                : `<path class="ring-seg" d="${ringSlice(a0, a1)}" style="--c:${ringColor(i)}" data-symbol="${esc(p.symbol)}"/>`;
        });
        $('ring-segs').innerHTML = segs;
        // legenda clicável: os 5 maiores pares com a cor da fatia; o resto fica neutro ("outros N pares"; se for 1 só, o próprio par)
        const top = Math.min(list.length, RING_COLORS), rest = list.slice(top);
        const legTxt = (l) => isNum(l.level) ? `${l.side[0]}${l.level}` : l.side;
        const row = (p) => `<li><button type="button" class="ring-row" data-symbol="${esc(p.symbol)}" aria-pressed="false"><i style="--c:${ringColor(p.i)}"></i>${esc(coinBase(p.symbol))} <small>${p.legs.map(legTxt).join(' · ')}</small>${blk.has(coinBase(p.symbol)) ? '<small class="ring-drain">bloqueada</small>' : draining.has(p.symbol) ? '<small class="ring-drain">drenando</small>' : ''}<b>${fmt.pct(p.share, 0, false)}</b></button></li>`;
        $('ring-list').innerHTML = (list.slice(0, top).map(row).join('')
            + (rest.length === 1 ? row(rest[0]) : rest.length ? `<li class="rest"><i></i>outros ${rest.length} pares<b>${fmt.pct(sum(rest.map(p => p.share)), 0, false)}</b></li>` : '')) || '<li><small>Sem posições</small></li>';
        // comprado × vendido (pelo valor das posições): num hedge as duas pontas ficam perto de 50/50
        const sp2 = $('ring-split'), tot2 = side.LONG + side.SHORT; sp2.hidden = !(tot2 > 0);
        if (tot2 > 0) { const lp = side.LONG / tot2 * 100;
            sp2.innerHTML = `<div class="split-bar" role="img" aria-label="LONG ${fmt.pct(lp, 0, false)}, SHORT ${fmt.pct(100 - lp, 0, false)}"><i style="width:${lp.toFixed(1)}%"></i></div><div class="split-l"><span>LONG <b>${fmt.pct(lp, 0, false)}</b></span><span>SHORT <b>${fmt.pct(100 - lp, 0, false)}</b></span></div>`; }

        $('ring-state').textContent = s.paused ? 'Pausado' : (s.running ? 'Rodando' : 'Parado');
        $('ring-state').className = 'ring-state ' + (s.paused ? 'warn' : (s.running ? 'ok' : 'bad'));
        // o stop de portfólio já tem tile e medidor próprios: aqui só vira alerta quando falta pouco (< 5%)
        const st = state.live && state.live.stop, noStop = !!st && !st.effective, roomPct = stopRoom(st, s.last_balance), near = noStop || (isNum(roomPct) && roomPct < 5), say = stopSay(state.live || {});
        $('ring-stop').hidden = !m || !near;
        if (m) {
            $('ring-stop').textContent = say.head;
            $('ring-stop').className = 'cs ' + (near ? 'warn' : '');
            $('tile-stop').hidden = false;
            setTile('st-stop', noStop ? 'Sem efeito' : st ? fmt.money(st.floor_usd) : '—', (noStop ? say.how : say.head) + (m.portfolio_stops ? ` · ${pl(m.portfolio_stops, 'stop disparado', 'stops disparados')}` : ''),
                near ? 'neg' : '', st ? st.floor_usd : null);
            riskMeter('rk-stop-m', noStop ? 100 : st && isNum(s.last_balance) ? (st.peak_usd - s.last_balance) / st.limit_usd * 100 : null,
                near ? 'hot' : isNum(roomPct) && roomPct < 10 ? 'warn' : '');
        }
        ringFocus();
    }
    // Destaque: o par sob o mouse (ou o escolhido no clique/toque) cresce, os outros apagam e o centro mostra a fatia dele.
    function ringFocus() {
        const act = ringHover || ringSel, sp = ringData.pairs[act], segs = $('ring-segs'), lst = $('ring-list');
        for (const el of [...segs.children, ...lst.querySelectorAll('[data-symbol]')]) {
            el.classList.toggle('on', !!sp && el.dataset.symbol === act);
            if (el.tagName === 'BUTTON') el.setAttribute('aria-pressed', String(el.dataset.symbol === ringSel));
        }
        segs.classList.toggle('focus', !!sp); lst.classList.toggle('focus', !!sp);
        const c = $('ring-center');
        c.classList.toggle('sel', !!ringSel);
        if (sp) {
            c.innerHTML = `<span class="rc-l"><i style="--c:${ringColor(sp.i)}"></i>${esc(coinBase(sp.symbol))}</span><b class="rc-v">${fmt.pct(sp.share, 0, false)}</b>` +
                `<span class="rc-t">P&amp;L <b class="${cls(sp.upnl)}">${fmt.money(sp.upnl, { signed: true })}</b></span>` +
                `<small class="rc-s">${sp.legs.map(l => isNum(l.level) ? `${esc(l.side)} L${l.level}` : esc(l.side)).join(' · ')}</small>`;
        } else {
            c.innerHTML = `<b class="rc-v">${ringData.n ? '100%' : '0%'}</b><span class="rc-l">Carteira</span><span class="rc-s">${ringData.n ? 'dividida por par' : 'sem posições'}</span>`;
        }
    }
    $('ring-card').addEventListener('click', (e) => {
        const t = e.target.closest('[data-symbol]');
        if (t) ringSel = ringSel === t.dataset.symbol ? null : t.dataset.symbol;
        else if (e.target.closest('.ring-center')) ringSel = null;
        else return;
        ringFocus();
    });
    // Prévia ao passar o mouse (só mouse: no toque o destaque ficaria preso). Sair de uma fatia espera 90 ms antes de
    // voltar ao total, para o centro não piscar ao cruzar o vão entre duas fatias.
    $('ring-card').addEventListener('pointerover', (e) => {
        if (e.pointerType !== 'mouse') return;
        const t = e.target.closest('[data-symbol]'), h = t ? t.dataset.symbol : null;
        clearTimeout(ringOut);
        if (h) { if (h !== ringHover) { ringHover = h; ringFocus(); } }
        else if (ringHover) ringOut = setTimeout(() => { ringHover = null; ringFocus(); }, 90);
    });
    $('ring-card').addEventListener('pointerleave', () => { clearTimeout(ringOut); if (ringHover) { ringHover = null; ringFocus(); } });

    // Planilha de banca: linha da equity atual destacada, moedas da planilha com as do bot marcadas.
    let sheetTab = null;   // aba escolhida na página Planilha; null = perfil da conta
    // cartão de perfil clicado (ou Enter/Espaço nele) → perfil da tabela abaixo; o botão "Usar este perfil" não conta
    const pcardPick = (t, key) => (key === undefined || key === 'Enter' || key === ' ') && !t.closest('button') ? ((t.closest('[data-pcard]') || {}).dataset || {}).pcard || null : null;
    function renderSheet(sh, botPairs) {
        if (!sh) return;
        const eq = state.live && state.live.summary && state.live.summary.last_balance;
        const cur = sh.current, rows = sh.rows || [], nxt = rows[cur == null ? 0 : cur + 1];
        // 3 perfis (servidor: sh.profiles): abas trocam as colunas 1ª ordem/stop; o seletor troca o perfil da conta
        const profiles = sh.profiles || [], mine = profileKey(), tab = profiles.find(p => p.key === (sheetTab || mine)) || profiles[0] || { rows: [] };
        renderProfileTag();
        $('sheet-tabs').innerHTML = profiles.map(p => `<button type="button" role="tab" aria-selected="${p.key === tab.key}" class="chip${p.key === tab.key ? ' on' : ''}" data-ptab="${p.key}">${esc(p.name)}</button>`).join('');
        // cartões: 1ª ordem/stop da faixa atual (ou da 1ª faixa, abaixo dela); alavancagem da planilha, 9 níveis
        const row = rows[cur == null ? 0 : cur] || [], ri = cur == null ? 0 : cur;
        const stopTxt = (p) => { const r = p.rows[ri] || {}; return `${r.stop_pct ? `${r.stop_pct}%` : `$${Number(r.stop_usdt || 0).toLocaleString('pt-BR')}`} abaixo do maior saldo`; };
        $('profile-cards').innerHTML = profiles.map(p => `<article class="pcard${p.key === mine ? ' on' : ''}${p.key === tab.key ? ' view' : ''}" data-pcard="${p.key}" role="button" tabindex="0" aria-pressed="${p.key === tab.key}" aria-label="Ver a tabela do perfil ${esc(p.name)}">
            <h3>${esc(p.name)}${p.key === mine ? ' <span class="tag admin">Em uso nesta conta</span>' : ''}</h3>
            <p class="pcard-sub">${esc(p.description || '')}</p>
            <ul><li>1ª ordem na sua faixa: <b>${fmt.money((p.rows[ri] || {}).first_order)}</b></li><li>Stop: <b>${stopTxt(p)}</b></li><li>Níveis: <b>9</b> · Alavancagem: <b>${esc(String(row[5] ?? 20))}x</b></li></ul>
            ${p.key === mine ? '' : `<button type="button" class="btn btn-primary" data-use-profile="${p.key}"${observer ? ' disabled title="somente visualização"' : ''}>Usar este perfil</button>`}
        </article>`).join('');
        $('profile-auto').textContent = profileEl().dataset.profileAuto === '1'
            ? 'Perfil definido automaticamente pela banca (menos de 2.000 USDT = Moderado; 2.000 ou mais = Agressivo). Você pode trocar quando quiser.'
            : 'Perfil escolhido por você.';
        const dbl = (i) => (tab.rows[i] || {}).double_first ?? rows[i][7];   // double first do perfil (agressivo: ON em tudo)
        const pcell = (i) => { const r = tab.rows[i] || {}; return [r.first_order, r.stop_pct ? `${r.stop_pct}%` : Number(r.stop_usdt).toLocaleString('pt-BR')]; };
        // linha: [rótulo, banca mín., estratégia, 1ª long, 1ª short, alavancagem, stop, double first, moedas]
        $('sheet-sub').textContent = `Banca ${fmt.money(eq)} → ` + (cur == null ? 'abaixo da 1ª faixa (90 USDT)' : `faixa ${fmt.flat(rows[cur][1])} USDT · ${pl(rows[cur][8], 'moeda', 'moedas')}`)
            + (nxt ? ` · Próxima faixa $${fmt.flat(nxt[1])} (${nxt[8]} moedas)` : '');
        const pj = sh.projection, pace = $('sheet-pace');
        pace.hidden = !pj;
        if (pj) {
            const dias = `${pj.days_elapsed} dia${pj.days_elapsed === 1 ? '' : 's'}`;
            pace.textContent = `Ritmo: ${fmt.money(pj.avg_daily, { signed: true })}/dia (${pj.trades} operações em ${dias})`
                + (pj.next_bank == null ? '' : pj.eta_days == null ? ' · Próxima faixa não alcançável neste ritmo'
                    : ` · Faltam ${fmt.money(pj.gap)} para $${fmt.flat(pj.next_bank)} → ~${pj.eta_days} dias (≈ ${pj.eta_date.split('-').reverse().join('/')})`);
        }
        const maxCoins = Math.max(1, ...rows.map(r => Number(r[8]) || 0));
        $('sheet-table').querySelector('tbody').innerHTML = rows.map((r, i) => `<tr class="${i === cur ? 'cur' : ''}">
            <td class="idx">${i + 1}</td><td>${esc(r[0])}</td><td class="sans">${esc(tab.name || r[2])}</td><td class="r">${pcell(i)[0] ?? r[3]}</td><td class="r">${pcell(i)[0] ?? r[4]}</td><td class="r">${r[5]}</td><td class="r">${tab.rows.length ? pcell(i)[1] : Number(r[6]).toLocaleString('pt-BR')}</td><td class="sans"><span class="spill ${dbl(i) ? 'ok' : ''}">${dbl(i) ? 'ON' : 'OFF'}</span></td><td class="r"><span class="abar"><i style="width:${(Number(r[8]) / maxCoins * 100).toFixed(0)}%"></i></span>${r[8]}</td></tr>`).join('');
        const bases = new Set((botPairs || []).map(p => String(p).replace(/USDT$/, '')));
        // Score por regras (verde/amarelo/vermelho/cinza=sem dado) com os números no tooltip.
        const scores = sh.scores || {}, cls = { green: 'l', yellow: 'w', red: 's' };
        const num = (v, nd = 1) => isNum(v) ? Number(v).toFixed(nd).replace('.', ',') : '—';
        const tip = (c, sc) => sc && sc.color !== 'unknown'
            ? `${c}: vol ${num(sc.vol_pct)}% · adx ${num(sc.adx, 0)} · Mov. 30d ${num(sc.max_move_pct)}% · Vol. ${num((sc.volume_usd || 0) / 1e6, 0)}M` + ((sc.reasons || []).length ? ` — ${sc.reasons.join('; ')}` : ' — tudo verde')
            : `${c}: sem dado ainda`;
        const blk = blockedCoins();
        const pill = (c) => { const sc = scores[c + 'USDT']; return `<span class="side ${cls[(sc || {}).color] || 'u'}${bases.has(c) ? ' on' : ''}${blk.has(c) ? ' blk-pill' : ''}" title="${esc(tip(c, sc) + (blk.has(c) ? ' · Bloqueada por você' : ''))}">${esc(c)}</span>`; };
        const at = sh.scores_updated_at ? Date.parse(sh.scores_updated_at) : NaN;
        $('sheet-coins').innerHTML = 'Moedas da estratégia: ' + (sh.green || []).map(pill).join('') + ' <span>estratégia: evitar (voláteis/memecoins):</span> ' + (sh.red || []).map(pill).join('')
            + ` <small>· Score ${isNum(at) ? 'atualizado há ' + fmt.ago((Date.now() - at) / 1000) : 'Ainda sem dado'}</small>`
            + ((sh.unavailable || []).length ? `<br><small>não negociáveis nesta conta/ambiente: ${esc(sh.unavailable.join(', '))}</small>` : '')
            + ' <a href="#coins">Escolher em quais moedas o robô opera</a>';
        // Ranking pelo score: top N (N = moedas da faixa atual) + onde ficaram os pares ativos fora do top.
        const ord = (i) => `${i}º`, slots = (rows[cur == null ? 0 : cur] || [])[8] || 0;
        const ranking = (sh.ranking || []).filter(r => !r.sheet_red), ranked = ranking.filter(r => isNum(r.score));
        const rpill = (r) => `<span class="side ${cls[r.color] || 'u'}${r.active ? ' on' : ''}" title="${esc(tip(r.symbol.replace(/USDT$/, ''), scores[r.symbol]))}">${ord(r.rank)} ${esc(r.symbol.replace(/USDT$/, ''))}</span>`;
        const top = ranked.slice(0, slots), outside = ranking.filter(r => r.active && !top.includes(r));
        $('sheet-rank').innerHTML = ranked.length
            ? `Melhores agora (${slots} vaga${slots === 1 ? '' : 's'} na faixa): ` + top.map(rpill).join('')
              + (outside.length ? ` <span>ativos fora do top: ${outside.map(r => `${esc(r.symbol.replace(/USDT$/, ''))} está em ${isNum(r.score) ? ord(r.rank) : 'Sem dado'}`).join(', ')}</span>` : '')
            : 'Melhores agora: ainda sem dado';
        const bad = [...bases].filter(c => (scores[c + 'USDT'] || {}).color === 'red');
        $('sheet-warn').hidden = !bad.length;
        $('sheet-warn').textContent = bad.map(c => `${c} está vermelho: ${(scores[c + 'USDT'].reasons || []).join('; ')}`).join(' · ');
    }

    // ───────── Saúde ─────────
    function renderHealth(h, s) {
        const items = [];
        const dot = (st) => `<i class="dotc ${st}"></i>`;
        if (!h) { $('health-list').innerHTML = '<li class="empty">sem dados</li>'; return; }
        let worst = 'ok';
        const bump = (st) => { if (st === 'bad' || (st === 'warn' && worst === 'ok')) worst = st; };
        const us = h.user_stream;
        if (us) { const st = !us.started ? 'bad' : (us.error_count > 0 ? 'warn' : 'ok'); bump(st);
            items.push([dot(st) + 'User stream (fills)', `${us.started ? 'ativo' : 'parado'}<small>${us.error_count || 0} erros · ${us.restart_attempts || 0} restarts · Última msg há ${fmt.ago(us.last_message_age_seconds)}</small>`]); }
        const rt = h.runtime || {};
        if (!isNum(rt.loop_errors)) items.push(['Loop principal', '—<small>o painel não recebe este dado do robô desta conta</small>']);   // worker: "0 erros" seria inventado
        else { const st = rt.loop_errors > 0 ? 'warn' : 'ok'; bump(st);
            items.push([dot(st) + 'Loop principal', `${rt.loop_errors || 0} erro${rt.loop_errors === 1 ? '' : 's'} desde o último relatório<small>${rt.last_error ? esc(rt.last_error) : 'Sem erro registrado'} · ${rt.monitor_cycles || 0} ciclos</small>`]); }
        { const st = s.running ? 'ok' : 'bad'; bump(st);
            items.push([dot(st) + 'Processo', `${s.running ? 'rodando' : 'parado'} há ${fmt.ago(h.uptime_seconds)}<small>deploy ${h.deploy_sha || 'n/d'}${h.deploy_at ? ' · ' + fmt.dateTime(h.deploy_at) : ''}</small>`]); }
        items.push([dot(conn === 'connected' ? 'ok' : conn === 'polling' ? 'warn' : 'bad') + 'Painel', `${connLabel()}<small>estado a cada ${REFRESH}s · Histórico quando uma operação fecha · P&L conferido com as execuções da ${esc(s.exchange || 'corretora')}</small>`]);
        $('health-list').innerHTML = items.map(([l, v]) => `<li><span class="hl">${l}</span><span class="hv">${v}</span></li>`).join('');
        const b = $('hl-badge'); b.textContent = worst === 'ok' ? 'tudo ok' : worst === 'warn' ? 'atenção' : 'problema'; b.className = 'badge ' + worst;
    }

    // ───────── Trades ─────────
    const reasonKind = (r) => /stop/i.test(r || '') ? 'stop' : /canal|channel|donchian: sa/i.test(r || '') ? 'channel' : 'other';
    function filteredTrades(all) {
        const f = state.filter;
        return (all || []).filter(t => t.exit_time || t.exit_price > 0).filter(t =>
            (f.strategy === 'all' || (f.strategy === 'other' ? t.strategy_type !== 'donchian_4h' : t.strategy_type === f.strategy)) &&
            (f.side === 'all' || t.side === f.side) &&
            (f.reason === 'all' || reasonKind(t.close_reason) === f.reason));
    }
    const TEXT_KEYS = ['symbol', 'side', 'close_reason', 'type'];
    // comparador das tabelas de trades: data por timestamp, texto por string, resto numérico; nulos sempre no fim
    const byKey = (k, dir) => (a, b) => { let x = a[k], y = b[k]; if (k === 'exit_time' || k === 'exit_at' || k === 'time') { x = new Date(x).getTime(); y = new Date(y).getTime(); } if (x == null) return 1; if (y == null) return -1; return (x > y ? 1 : x < y ? -1 : 0) * dir; };
    function renderTrades(all) {
        const rows = filteredTrades(all);
        rows.sort(byKey(state.sortKey, state.sortDir));
        const n = rows.length, net = sum(rows.map(t => t.pnl_net || 0)), wins = rows.filter(t => t.pnl_net > 0).length;
        const rs = rows.map(t => t.r_multiple).filter(isNum), costs = sum(rows.map(t => (t.fees || 0) + (t.funding || 0)));
        $('tr-sub').textContent = `${n} ${n === 1 ? 'operação' : 'operações'} no filtro`;
        // R, MFE e MAE só existem na estratégia que mede o risco de cada operação (Donchian): sem nenhum dado na lista,
        // as colunas e os totais em R saem em vez de mostrar "—" em todas as linhas
        const hasR = (all || []).some(t => isNum(t.r_multiple)), hasExc = (all || []).some(t => isNum(t.mfe_pct) || isNum(t.mae_pct));
        $('trades-table').classList.toggle('no-r', !hasR); $('trades-table').classList.toggle('no-exc', !hasExc);
        const rStats = hasR ? `<span>R médio <b>${rs.length ? fmt.r(sum(rs) / rs.length) : '—'}</b></span><span>Σ R <b>${rs.length ? fmt.r(sum(rs)) : '—'}</b></span>` : '';
        $('tr-stats').innerHTML = n ? `<span>líquido <b class="${cls(net)}">${fmt.money(net, { signed: true })}</b></span><span>taxa de acerto <b>${fmt.pct(wins / n * 100, 0, false)}</b></span>${rStats}<span>custos <b>${fmt.money(costs, { signed: true })}</b></span>` : '';
        const tb = $('trades-table').querySelector('tbody'), pager = $('trades-pager');
        if (!n) { tb.innerHTML = '<tr><td colspan="13" class="empty sans">Nenhuma operação fechada neste filtro.</td></tr>'; pager.hidden = true; return; }
        const pages = Math.ceil(n / PAGE); state.page = Math.max(1, Math.min(state.page, pages));
        pager.hidden = pages <= 1;
        $('trades-page').textContent = `${state.page} / ${pages}`; $('trades-prev').disabled = state.page <= 1; $('trades-next').disabled = state.page >= pages;
        const start = (state.page - 1) * PAGE;
        const multiStrat = new Set(rows.map(t => t.strategy_type)).size > 1;   // a estratégia só entra na linha quando há mais de uma na lista
        tb.innerHTML = rows.slice(start, start + PAGE).map((t, i) => {
            const r = t.r_multiple, w = isNum(r) ? Math.min(50, Math.abs(r) / 4 * 50) : 0;
            const rbar = isNum(r) ? `<span class="rbar"><i class="${r >= 0 ? 'pos' : 'neg'}" style="width:${w}%"></i></span>` : '';
            return `<tr>
                <td class="idx">${start + i + 1}</td>
                <td><small>${fmt.dateTime(t.exit_time || t.timestamp)}</small></td>
                <td class="sans">${coinCell(t.symbol, multiStrat && t.strategy_type !== 'donchian_4h' ? t.strategy_type : t.symbol)}</td>
                <td class="sans"><span class="side ${t.side === 'LONG' ? 'l' : 's'}">${esc(t.side)}</span></td>
                <td class="r">${fmt.price(t.entry_price)}</td>
                <td class="r">${fmt.price(t.exit_price)}</td>
                <td class="r ${clsN(r)}">${rbar}${fmt.r(r)}</td>
                <td class="r ${cls(t.pnl_net)}">${fmt.money(t.pnl_net, { signed: true })}</td>
                ${costCell(-(t.fees || 0) + (t.funding || 0))}
                <td class="r">${fmt.dur(t.duration_hours)}</td>
                <td class="r">${isNum(t.mfe_pct) ? fmt.pct(t.mfe_pct, 2, false) : '—'}</td>
                <td class="r">${isNum(t.mae_pct) ? fmt.pct(t.mae_pct, 2, false) : '—'}</td>
                <td class="sans"><span class="spill ${cls(t.pnl_net) === 'pos' ? 'ok' : cls(t.pnl_net) === 'neg' ? 'bad' : ''}" title="${esc(reasonText(t.close_reason))}">${esc(reasonText(t.close_reason))}</span></td>
            </tr>`;
        }).join('');
    }
    function initTrades() {
        $$('#trades-table th[data-sort]').forEach(th => th.querySelector('button').addEventListener('click', () => {
            const k = th.dataset.sort;
            if (state.sortKey === k) state.sortDir *= -1; else { state.sortKey = k; state.sortDir = TEXT_KEYS.includes(k) ? 1 : -1; }
            $$('#trades-table th[data-sort]').forEach(x => x.removeAttribute('aria-sort'));
            th.setAttribute('aria-sort', state.sortDir > 0 ? 'ascending' : 'descending');
            state.page = 1; if (state.hist) renderTrades(state.hist.recent_trades);
        }));
        [['f-strategy', 'strategy'], ['f-side', 'side'], ['f-reason', 'reason']].forEach(([id, key]) => {
            const el = $(id); el.value = state.filter[key];
            el.addEventListener('change', () => { state.filter[key] = el.value; state.page = 1; if (state.hist) renderTrades(state.hist.recent_trades); });
        });
        $('trades-prev').addEventListener('click', () => { state.page--; renderTrades(state.hist.recent_trades); });
        $('trades-next').addEventListener('click', () => { state.page++; renderTrades(state.hist.recent_trades); });
    }

    // ───────── Distribuição de R + MFE × R ─────────
    function renderRHist(h) {
        const el = $('r-chart'); if (!el || typeof Chart === 'undefined' || !h) return;
        const p = palette();
        $('rh-n').textContent = `${h.n || 0} operações com stop registrado`;
        const colors = (h.labels || []).map((_, i) => (i < (h.edges || []).indexOf(0) + 1 ? p.bad : p.good));
        if (charts.r) { charts.r.data.labels = h.labels; charts.r.data.datasets[0].data = h.counts; charts.r.data.datasets[0].backgroundColor = colors; charts.r.update('none'); return; }
        charts.r = new Chart(el, {
            type: 'bar',
            data: { labels: h.labels, datasets: [{ data: h.counts, backgroundColor: colors, borderRadius: { topLeft: 4, topRight: 4 }, borderSkipped: 'bottom', maxBarThickness: 24, categoryPercentage: 0.9, barPercentage: 0.9 }] },
            options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false }, tooltip: { ...baseTooltip(p), callbacks: { label: (it) => pl(it.parsed.y, 'operação', 'operações') } } },
                scales: { x: { ticks: { color: p.mut, font: tickFont, maxRotation: 60, autoSkip: true }, grid: { display: false } }, y: { beginAtZero: true, ticks: { color: p.mut, font: tickFont, precision: 0 }, grid: { color: p.grid } } } },
        });
    }
    function renderExcursions(list) {
        const el = $('mfe-chart'); if (!el || typeof Chart === 'undefined') return;
        const p = palette();
        const pts = (list || []).filter(e => isNum(e.mfe) && isNum(e.r)).map(e => ({ x: e.mfe, y: e.r, e }));
        const ds = { data: pts, pointRadius: 5, pointHoverRadius: 8, pointBackgroundColor: pts.map(q => q.y >= 0 ? p.good : p.bad), pointBorderColor: p.card, pointBorderWidth: 1.5 };
        if (charts.mfe) { charts.mfe.data.datasets = [ds]; charts.mfe.update('none'); return; }
        charts.mfe = new Chart(el, {
            type: 'scatter', data: { datasets: [ds] },
            options: { responsive: true, maintainAspectRatio: false, animation: false,
                plugins: { legend: { display: false }, tooltip: { ...baseTooltip(p), callbacks: { title: (it) => it[0].raw.e.symbol, label: (it) => `MFE ${fmt.pct(it.raw.e.mfe, 2, false)} · MAE ${isNum(it.raw.e.mae) ? fmt.pct(it.raw.e.mae, 2, false) : 'n/d'} · ${fmt.r(it.raw.y)} (${fmt.money(it.raw.e.pnl, { signed: true })})` } } },
                scales: { x: { title: { display: true, text: 'MFE (% a favor)', color: p.mut, font: tickFont }, beginAtZero: true, ticks: { color: p.mut, font: tickFont, callback: v => fmt.flat(v) + '%' }, grid: { color: p.grid } },
                    y: { title: { display: true, text: 'R realizado', color: p.mut, font: tickFont }, ticks: { color: p.mut, font: tickFont, callback: v => fmt.flat(v) + 'R' }, grid: { color: p.grid } } } },
        });
    }

    // ───────── Calendário + agregados ─────────
    const CAL_MIN_WEEKS = 14;
    function renderCalendar(days, ft) {
        const root = $('calendar'); if (!root) return;
        const byDay = new Map((days || []).map(d => [d.day, d]));
        const startIso = ft && ft.start ? ft.start.slice(0, 10) : (days && days[0] && days[0].day);
        if (!startIso) { root.innerHTML = '<span class="empty">sem operações fechadas</span>'; $('cal-sum').textContent = '—'; $('cal-table').querySelector('tbody').innerHTML = ''; return; }
        const start = new Date(startIso + 'T00:00:00Z'); start.setUTCDate(start.getUTCDate() - start.getUTCDay());
        const today = new Date(); const end = new Date(Date.UTC(today.getFullYear(), today.getMonth(), today.getDate()));
        const last = new Date(end); last.setUTCDate(last.getUTCDate() + (6 - last.getUTCDay()));
        // sempre pelo menos CAL_MIN_WEEKS semanas: conta nova não vira um quadradinho perdido num card largo (dias antes do início ficam apagados)
        const minStart = new Date(last); minStart.setUTCDate(minStart.getUTCDate() - (CAL_MIN_WEEKS * 7 - 1)); if (minStart < start) start.setTime(minStart.getTime());
        const maxAbs = Math.max(0.01, ...(days || []).map(d => Math.abs(d.net)));
        let html = ['', 'seg', '', 'qua', '', 'sex', ''].map(w => `<span class="cal-wd">${w}</span>`).join('');   // 1ª coluna: dias da semana (linhas dom→sáb)
        for (let d = new Date(start); d <= last; d.setUTCDate(d.getUTCDate() + 1)) {
            const key = d.toISOString().slice(0, 10), v = byDay.get(key);
            const future = d > end, before = key < startIso;
            const c = v ? cls(v.net) : '';
            const op = v ? (0.35 + 0.65 * Math.min(1, Math.abs(v.net) / maxAbs)).toFixed(2) : '';
            html += `<i class="${c}${future || before ? ' future' : ''}" style="${op ? `opacity:${op}` : ''}" title="${fmt.day(key)}${v ? `: ${fmt.money(v.net, { signed: true })} em ${pl(v.trades, 'operação', 'operações')}` : ''}"></i>`;
        }
        const seen = PHONE.matches && root.dataset.seen, left = root.scrollLeft;
        root.innerHTML = html; root.scrollLeft = seen ? left : root.scrollWidth;   // histórico longo rola de lado: abre no dia mais recente e, no celular, fica onde a pessoa deixou
        if (root.clientWidth) root.dataset.seen = '1';
        const n = (days || []).length, pos = (days || []).filter(d => d.net > 0).length;
        $('cal-sum').textContent = n ? `${pos} dias positivos / ${n - pos} negativos` : 'Nenhum dia com trade';
        // agregado semanal (segunda) / mensal
        const key = (day) => {
            if (state.agg === 'month') return day.slice(0, 7);
            const d = new Date(day + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7)); return d.toISOString().slice(0, 10);
        };
        const groups = new Map();
        (days || []).forEach(d => { const k = key(d.day); const g = groups.get(k) || { net: 0, trades: 0, wins: 0 }; g.net += d.net; g.trades += d.trades; g.wins += d.wins; groups.set(k, g); });
        const label = (k) => state.agg === 'month' ? new Date(k + '-01T00:00:00Z').toLocaleDateString('pt-BR', { month: 'short', year: 'numeric', timeZone: 'UTC' }) : `semana de ${fmt.day(k)}`;
        $('cal-table').querySelector('tbody').innerHTML = [...groups.keys()].sort().reverse().map(k => { const g = groups.get(k);
            return `<tr><th scope="row">${label(k)}</th><td class="r">${g.trades}</td><td class="r">${fmt.pct(g.wins / g.trades * 100, 0, false)}</td><td class="r ${cls(g.net)}">${fmt.money(g.net, { signed: true })}</td></tr>`; }).join('')
            || '<tr><td colspan="4" class="empty">sem operações fechadas</td></tr>';
    }

    // ───────── Análise do P&L de futuros, réplica da tela da Bitget (/api/pnl_report) ─────────
    const PNL_PAGE = 10;
    const dayStr = (d) => d.toISOString().slice(0, 10);
    const addDays = (iso, n) => { const d = new Date(iso + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return dayStr(d); };
    const dayRange = (from, to) => { const out = []; for (let d = from; d <= to; d = addDays(d, 1)) out.push(d); return out; };
    const pnlState = { days: 30, from: null, to: null, tab: 'account', month: null, page: {}, len: {}, symDir: -1, trKey: 'exit_at', trDir: -1, inKey: 'time', inDir: -1, inType: 'all', inSym: 'all' };
    // presets mandam só `days`: o servidor ancora no dia UTC dele (como a Bitget), não na data do navegador
    const pnlQuery = () => pnlState.days === 'custom' ? (pnlState.from && pnlState.to ? `?from=${pnlState.from}&to=${pnlState.to}` : '') : `?days=${pnlState.days}`;
    async function fetchPnl() {
        try {
            const r = await fetch('/api/pnl_report' + pnlQuery(), { credentials: 'include' }); if (!r.ok) throw new Error('HTTP ' + r.status);
            state.pnl = await r.json();
            const hadFx = fxRate() !== null; if (state.pnl.fx) state.fx = state.pnl.fx;
            if (!hadFx) histOnFx();
            try { renderPnl(state.pnl); } catch (err) { console.error('render do P&L falhou', err); }
            if (!accountHasBot()) renderRoPnl(state.pnl);
        } catch (err) { console.warn('P&L falhou:', err); $('pnl-sub').textContent = 'sem resposta do servidor'; }
    }
    // Conta sem bot: card "P&L da conta" na visão geral (hoje/7d/30d + por símbolo), pelo extrato da corretora (últimos 30 dias)
    function renderRoPnl(p) {
        const w = p.windows || {};
        [['today', p.today_pnl], ['7d', w.d7], ['30d', w.d30]].forEach(([k, v]) => {
            const usd = v && v.usd, b = $(`ro-pnl-${k}`); b.innerHTML = fmt.money(usd, { signed: true }) + brlTag(usd); b.className = cls(usd);
            const sm = $(`ro-pnl-${k}-pct`); sm.textContent = pctTxt(v); sm.className = clsN(v && v.pct);
        });
        $('ro-pnl-sub').firstChild.textContent = p.income_ok ? `extrato da ${exchangeName()}: realizado + taxas + financiamento · ${fmt.day(p.from)} → ${fmt.day(p.to)} · Dia UTC · ` : `extrato da ${exchangeName()} indisponível no momento · `;
        const rows = p.by_symbol || [], tb = $('ro-pnl-symbols').querySelector('tbody');
        if (!rows.length) { tb.innerHTML = `<tr><td colspan="6" class="empty">${p.income_ok ? 'Nenhum fechamento no período.' : 'Sem dados.'}</td></tr>`; return; }
        tb.innerHTML = rows.map(r => `<tr><td class="sans"><b>${esc(r.symbol)}</b></td><td class="r">${r.trades}</td><td class="r">${fmt.pct(r.win_rate, 0, false)}</td>
            <td class="r ${cls(r.net)}">${fmt.money(r.net, { signed: true })}${brlTag(r.net)}</td>
            ${costCell(-(r.fees || 0))}${costCell(r.funding)}</tr>`).join('');
    }
    function pctTxt(w) { return isNum(w && w.pct) ? fmt.pct(w.pct) : '—'; }
    function renderPnl(p) {
        const t = p.totals || {}, w = p.windows || {}, a = p.account || {};
        $('pnl-sub').textContent = `${fmt.day(p.from)} → ${fmt.day(p.to)} · ${pl(t.trades || 0, 'operação', 'operações')} · Dia UTC (como na Bitget)`;
        // Análise da conta: saldo + hoje/7d/30d
        $('pnl-equity').textContent = a.ok ? fmt.money(a.equity) : '—';
        $('pnl-equity-alt').textContent = a.ok ? fmt.moneyAlt(a.equity) : `saldo indisponível (${exchangeName()} não respondeu)`;
        [['today', p.today_pnl], ['7d', w.d7], ['30d', w.d30]].forEach(([k, v]) => {
            const usd = v && v.usd, b = $(`pnl-${k}-usd`); b.innerHTML = fmt.money(usd, { signed: true }) + brlTag(usd); b.className = cls(usd);
            const sm = $(`pnl-${k}-pct`); sm.textContent = pctTxt(v); sm.className = clsN(v && v.pct);
        });
        // Análise de trading: realizado + taxa de ganho + extremos + lista
        const real = $('pnl-real-usd'); real.textContent = fmt.money(t.net, { signed: true }); real.className = 'tv ' + cls(t.net);
        $('pnl-real-alt').textContent = fmt.moneyAlt(t.net);
        $('pnl-win-rate').textContent = fmt.pct(t.win_rate, 2, false);
        $('pnl-best').textContent = fmt.money(t.best, { signed: true }); $('pnl-worst').textContent = fmt.money(t.worst, { signed: true });
        const it = p.income_totals || {}, fees = p.income_ok ? it.COMMISSION : -(t.fees || 0), funding = p.income_ok ? it.FUNDING_FEE : t.funding;
        $('pnl-stats').innerHTML = [
            ['Número de trades encerrados', `${t.trades || 0} <small class="dim">(<span class="pos">${t.wins || 0} lucro</span> / <span class="neg">${t.losses || 0} perda</span>)</small>`],
            ['Índice long/short', `${t.long || 0} : ${t.short || 0}`],
            ['Índice de P&L', isNum(t.profit_factor) ? fmt.num(t.profit_factor) : '—'],
            ['Taxa de transação', `<span class="${cls(fees)}">${fmt.money(fees, { signed: true })}</span>`],
            ['Taxa de financiamento', `<span class="${cls(funding)}">${fmt.money(funding, { signed: true })}</span>`],
        ].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('');
        if (pnlState.days === 'custom') { $('pnl-from').value = p.from; $('pnl-to').value = p.to; }
        if (!pnlState.month || pnlState.month < p.from.slice(0, 7) || pnlState.month > p.to.slice(0, 7)) pnlState.month = p.to.slice(0, 7);
        renderPnlCalendar(p); renderPnlTotal(p); renderPnlRoi(p); renderPnlEquity(p);
        renderPnlBars(p); renderPnlFunding(p);
        renderPnlTrades(p); renderPnlSymbols(p); renderPnlIncome(p); renderFees();
    }
    function renderPnlCalendar(p) {
        // extrato da conta por dia UTC (p.calendar: realizado + taxas + funding); o nº de trades do dia vem da aba de trading
        const byDay = new Map((p.calendar || []).map(d => [d.day, d])), tradesOf = new Map((p.daily || []).map(d => [d.day, d.trades]));
        const [y, m] = pnlState.month.split('-').map(Number);
        $('pnl-cal-month').textContent = new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString('pt-BR', { month: 'long', year: 'numeric', timeZone: 'UTC' });
        $('pnl-cal-prev').disabled = pnlState.month <= p.from.slice(0, 7); $('pnl-cal-next').disabled = pnlState.month >= p.to.slice(0, 7);
        $('pnl-cal-sub').textContent = 'extrato da conta: realizado + taxas + financiamento · Dia UTC (como na Bitget)';
        const first = new Date(Date.UTC(y, m - 1, 1)), nDays = new Date(Date.UTC(y, m, 0)).getUTCDate();
        // a partir de 100 leva também a forma sem centavos: no celular a célula tem ~46px e "−$411,67" virava "−$411,…" (o valor cheio fica na dica)
        const calVal = (n) => { const full = fmt.money(n, { signed: true }), x = fmt.cur(n); if (!isNum(x) || Math.abs(x) < 100) return `<b>${full}</b>`;
            const r = Math.round(x), short = (r < 0 ? '−' : '+') + (inBrl() ? 'R$\u00a0' : '$') + Math.abs(r).toLocaleString('pt-BR');
            return `<b><span class="cal-full">${full}</span><span class="cal-short">${short}</span></b>`; };
        let html = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'].map(d => `<span class="wd">${d}</span>`).join('') + '<i></i>'.repeat(first.getUTCDay());
        for (let d = 1; d <= nDays; d++) {
            const key = `${pnlState.month}-${String(d).padStart(2, '0')}`, v = byDay.get(key);
            const out = key < p.from || key > p.to, future = key > p.today, today = key === p.today;
            const c = v ? (cls(v.net) || 'zero') : (out || future ? 'off' : 'zero');
            html += `<span class="day ${c}${today ? ' today' : ''}" role="gridcell" title="${fmt.day(key)}${v ? `: ${fmt.money(v.net, { signed: true })} · ${pl(tradesOf.get(key) || 0, 'operação', 'operações')}` : ''}"><small>${today ? 'Hoje' : d}</small>${v ? calVal(v.net) : (out || future ? '' : '<b>0,00</b>')}</span>`;
        }
        // completa a última semana com células "off" pra grade não terminar com buraco
        html += '<span class="day off" aria-hidden="true"></span>'.repeat((7 - (first.getUTCDay() + nDays) % 7) % 7);
        $('pnl-cal').innerHTML = html;
    }
    function pnlBase(p, id) { const pal = palette(); return { pal, el: $(id), ok: !!$(id) && typeof Chart !== 'undefined', days: dayRange(p.from, p.to) }; }
    // barras por dia (verde ≥ 0, vermelha < 0), reaproveitadas pelo realizado diário e pelo funding diário
    function pnlBars(p, key, id, byDay) {
        const { pal, el, ok, days } = pnlBase(p, id); if (!ok) return;
        const data = days.map(d => byDay.get(d) ?? 0), colors = data.map(v => v < 0 ? pal.bad : pal.good);
        if (charts[key]) { charts[key].data.labels = days; charts[key].data.datasets[0].data = data; charts[key].data.datasets[0].backgroundColor = colors; charts[key].update('none'); return; }
        charts[key] = new Chart(el, { type: 'bar', data: { labels: days, datasets: [{ data, backgroundColor: colors, borderRadius: 3, maxBarThickness: 28 }] },
            options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false }, tooltip: { ...baseTooltip(pal), callbacks: { title: (it) => fmt.day(it[0].label), label: (it) => fmt.money(it.parsed.y, { signed: true }) } } },
                scales: { x: { ticks: { color: pal.mut, font: tickFont, maxTicksLimit: 8, callback: mmdd }, grid: { display: false } }, y: { ticks: { color: pal.mut, font: tickFont, maxTicksLimit: 5, callback: v => fmt.money(v, { signed: true }) }, grid: { color: pal.grid } } } } });
    }
    function renderPnlBars(p) { pnlBars(p, 'pnlBars', 'pnl-bars-chart', new Map((p.daily || []).map(d => [d.day, d.net]))); }
    function renderPnlFunding(p) {
        // income da exchange por dia; sem income, o funding atribuído a cada trade fechado (pelo dia da saída)
        const src = p.income_ok ? p.funding_daily : (p.daily || []).map(d => ({ day: d.day, amount: d.funding }));
        $('pnl-funding-sub').textContent = p.income_ok ? `income da ${exchangeName()}` : 'funding dos trades fechados (income indisponível)';
        pnlBars(p, 'pnlFunding', 'pnl-funding-chart', new Map((src || []).map(d => [d.day, d.amount])));
    }
    // rótulo do eixo x lido da escala (não de um array fechado na criação: o período muda e os labels crescem)
    function mmdd(v) { const s = String(this.getLabelForValue(v)); return /^\d{4}-\d{2}-\d{2}/.test(s) ? `${s.slice(8, 10)}/${s.slice(5, 7)}` : s.slice(5); }   // dia/mês, como no resto do painel
    function lineOpts(pal, fmtY) {
        return { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false },
            plugins: { legend: { display: false }, tooltip: { ...baseTooltip(pal), displayColors: true, callbacks: { title: (it) => fmt.day(it[0].label), label: (it) => `${it.dataset.label || ''} ${fmtY(it.parsed.y)}`.trim() } } },
            scales: { x: { ticks: { color: pal.mut, font: tickFont, maxTicksLimit: 6, callback: mmdd }, grid: { display: false } }, y: { position: 'right', ticks: { color: pal.mut, font: tickFont, maxTicksLimit: 5, callback: fmtY }, grid: { color: pal.grid } } } };
    }
    // série por dia com o último valor carregado pra frente (dia sem trade/snapshot repete o anterior)
    const carry = (days, map, init = null) => { let last = init; return days.map(d => { if (map.has(d)) last = map.get(d); return last; }); };
    const lastOf = (a) => { for (let i = a.length - 1; i >= 0; i--) if (isNum(a[i])) return a[i]; return null; };
    const lineDs = (label, data, color, w = 1.5) => ({ label, data, borderColor: color, borderWidth: w, pointRadius: 0, tension: 0.2, spanGaps: true });
    function pnlLines(p, key, id, dss, fmtY) {
        const { pal, el, ok, days } = pnlBase(p, id); if (!ok) return;
        if (charts[key]) { charts[key].data.labels = days; charts[key].data.datasets = dss; charts[key].update('none'); return; }
        charts[key] = new Chart(el, { type: 'line', data: { labels: days, datasets: dss }, options: lineOpts(pal, fmtY) });
    }
    function renderPnlTotal(p) {
        const pal = palette(), days = dayRange(p.from, p.to);
        // total = extrato da conta acumulado (p.cumulative); como na Bitget, realizado = o mesmo acumulado
        const total = carry(days, new Map((p.cumulative || []).map(c => [c.day, c.value])), 0), realized = total;
        const unreal = carry(days, new Map((p.series || []).map(s => [s.day, s.unrealized])));
        const liveUnreal = p.account && p.account.ok ? p.account.unrealized : lastOf(unreal);
        const series = [['P&L total', total, pal.warn, 2], ['P&L realizado', realized, pal.good], ['P&L não realizado', unreal, pal.ref]];
        [['pnl-tot-total', lastOf(total)], ['pnl-tot-real', lastOf(realized)], ['pnl-tot-unreal', liveUnreal]].forEach(([id, v]) => { const el = $(id); el.textContent = fmt.money(v, { signed: true }); el.className = cls(v); });
        $('pnl-total-legend').innerHTML = legendHtml(series);
        pnlLines(p, 'pnlTotal', 'pnl-total-chart', series.map(([l, d, c, w]) => lineDs(l, d, c, w)), v => fmt.money(v, { signed: true }));
    }
    function renderPnlRoi(p) {
        const pal = palette(), days = dayRange(p.from, p.to), eq = p.period && p.period.start_equity;
        const roi = carry(days, new Map((p.cumulative || []).map(c => [c.day, c.value])), 0).map(v => eq > 0 ? v / eq * 100 : null);
        const btc = carry(days, new Map(((p.reference || {}).BTCUSDT || []).map(r => [r.day, r.pct])));
        [['pnl-roi', lastOf(roi)], ['pnl-roi-btc', lastOf(btc)]].forEach(([id, v]) => { const el = $(id); el.textContent = fmt.pct(v); el.className = clsN(v); });
        const series = [['Retorno total', roi, pal.warn, 2], ['Variação do BTC', btc, pal.ref]];
        $('pnl-roi-legend').innerHTML = legendHtml(series);
        pnlLines(p, 'pnlRoi', 'pnl-roi-chart', series.map(([l, d, c, w]) => lineDs(l, d, c, w)), v => fmt.pct(v));
    }
    function renderPnlEquity(p) {
        const pal = palette(), days = dayRange(p.from, p.to);
        const eq = carry(days, new Map((p.series || []).map(s => [s.day, s.equity])));
        const n = (p.series || []).length;
        $('pnl-equity-sub').textContent = n ? `${pl(n, 'dia', 'dias')} com registro` : 'Sem registros de saldo no período';
        const ds = { ...lineDs('Saldo total', eq, pal.ac, 2), fill: true, backgroundColor: areaFill(pal.ac) };
        pnlLines(p, 'pnlEquity', 'pnl-equity-chart', [ds], v => fmt.money(v));
    }
    // fatia da página atual de `rows` e atualiza o pager da aba; volta à página 1 quando a lista muda de tamanho (refresh/período)
    function pnlPaginate(tab, rows) {
        if (pnlState.len[tab] !== rows.length) { pnlState.len[tab] = rows.length; pnlState.page[tab] = 1; }
        const pages = Math.max(1, Math.ceil(rows.length / PNL_PAGE)), page = pnlState.page[tab] = Math.max(1, Math.min(pnlState.page[tab] || 1, pages));
        $(`pnl-${tab}-pager`).hidden = pages <= 1; $(`pnl-${tab}-page`).textContent = `página ${page} de ${pages}`;
        $(`pnl-${tab}-prev`).disabled = page <= 1; $(`pnl-${tab}-next`).disabled = page >= pages;
        return rows.slice((page - 1) * PNL_PAGE, page * PNL_PAGE);
    }
    function renderPnlTrades(p) {
        const rows = pnlPaginate('details', [...(p.trades || [])].sort(byKey(pnlState.trKey, pnlState.trDir))), tb = $('pnl-trades').querySelector('tbody');
        if (!rows.length) { tb.innerHTML = '<tr><td colspan="9" class="empty sans">Nenhuma operação fechada no período.</td></tr>'; return; }
        tb.innerHTML = rows.map(t => `<tr>
            <td><small>${fmt.dateTime(t.exit_at)}</small></td>
            <td class="sans"><b>${esc(t.symbol)}</b></td>
            <td class="sans"><span class="side ${t.side === 'LONG' ? 'l' : 's'}">${esc(t.side)}</span></td>
            <td class="r">${fmt.price(t.qty)}</td><td class="r">${fmt.price(t.entry_price)}</td><td class="r">${fmt.price(t.exit_price)}</td>
            <td class="r ${cls(t.pnl_net)}">${fmt.money(t.pnl_net, { signed: true })}${brlTag(t.pnl_net)}</td>
            ${costCell(-(t.fees || 0))}
            <td class="sans"><small title="${esc(t.close_reason)}">${esc(t.close_reason || '—')}</small></td></tr>`).join('');
    }
    function renderPnlSymbols(p) {
        const rows = [...(p.by_symbol || [])].sort((a, b) => (a.net - b.net) * pnlState.symDir), tb = $('pnl-symbols').querySelector('tbody');
        if (!rows.length) { tb.innerHTML = '<tr><td colspan="6" class="empty sans">Nenhuma operação fechada no período.</td></tr>'; return; }
        const max = Math.max(0.01, ...rows.map(r => Math.abs(r.net)));
        tb.innerHTML = rows.map(r => `<tr><td class="sans"><b>${esc(r.symbol)}</b></td><td class="r">${r.trades}</td><td class="r">${fmt.pct(r.win_rate, 0, false)}</td>
            <td class="r ${cls(r.net)}"><span class="rbar"><i class="${r.net >= 0 ? 'pos' : 'neg'}" style="width:${(Math.abs(r.net) / max * 50).toFixed(1)}%"></i></span>${fmt.money(r.net, { signed: true })}${brlTag(r.net)}</td>
            ${costCell(-(r.fees || 0))}${costCell(r.funding)}</tr>`).join('');
    }
    const INCOME_LABEL = { REALIZED_PNL: 'P&L realizado', COMMISSION: 'Comissão', FUNDING_FEE: 'Funding', TRANSFER: 'Transferência' };
    // tag do tipo: P&L verde/vermelho pelo sinal, comissão vermelha, funding/transferência neutros
    const incomeTag = (i) => `<span class="side ${i.type === 'REALIZED_PNL' ? (i.amount >= 0 ? 'l' : 's') : i.type === 'COMMISSION' ? 's' : 'u'}">${esc(INCOME_LABEL[i.type] || i.type)}</span>`;
    function renderPnlIncome(p) {
        const tb = $('pnl-income').querySelector('tbody'), all = p.income || [], sel = $('pnl-income-sym');
        const syms = [...new Set(all.map(i => i.symbol).filter(Boolean))].sort();
        if (!syms.includes(pnlState.inSym)) pnlState.inSym = 'all';
        sel.innerHTML = ['<option value="all">todos</option>', ...syms.map(s => `<option value="${esc(s)}">${esc(s)}</option>`)].join(''); sel.value = pnlState.inSym;
        const list = all.filter(i => (pnlState.inType === 'all' || i.type === pnlState.inType) && (pnlState.inSym === 'all' || i.symbol === pnlState.inSym));
        // totais seguem o filtro; com um tipo escolhido só ele aparece
        const keys = pnlState.inType === 'all' ? Object.keys(INCOME_LABEL) : [pnlState.inType];
        $('pnl-income-totals').innerHTML = p.income_ok
            ? [`<span>${pl(list.length, 'lançamento', 'lançamentos')}</span>`, ...keys.map(k => { const v = sum(list.filter(i => i.type === k).map(i => i.amount || 0)); return `<span>${INCOME_LABEL[k]} <b class="${cls(v)}">${fmt.money(v, { signed: true })}</b></span>`; })].join('')
            : `<span class="warn">Income da ${esc(exchangeName())} indisponível no momento; o restante da aba usa o banco local.</span>`;
        const rows = pnlPaginate('income', list.sort(byKey(pnlState.inKey, pnlState.inDir)));
        if (!rows.length) { tb.innerHTML = `<tr><td colspan="4" class="empty sans">${p.income_ok ? 'Nenhum lançamento no filtro.' : 'Sem dados.'}</td></tr>`; return; }
        tb.innerHTML = rows.map(i => `<tr><td class="dim">${fmt.dateTime(i.time)}</td><td class="sans">${incomeTag(i)}<small class="in-sym">${esc(i.symbol || '')}</small></td><td>${esc(i.symbol || '—')}</td><td class="r ${cls(i.amount)}">${fmt.money(i.amount, { signed: true })}</td></tr>`).join('');
    }
    // ───────── Taxas (/api/fees): maker/taker da conta + funding por par; busca ao abrir a aba e a cada 5 min enquanto ela estiver visível ─────────
    const FEES_MS = 300000;
    async function fetchFees() {
        try {
            const r = await fetch('/api/fees', { credentials: 'include' }); if (!r.ok) throw new Error('HTTP ' + r.status);
            state.fees = await r.json();
        } catch (err) { console.warn('Taxas falharam:', err); state.fees = { ...(state.fees || { rows: [] }), ok: false, warning: 'sem resposta do servidor' }; }
        renderFees();
    }
    setInterval(() => { if (pnlState.tab === 'fees' && !document.hidden) fetchFees(); }, FEES_MS);
    const FEE_SOURCE = { conta: ['l', 'Efetiva da conta'], contrato: ['u', 'Padrão do contrato'] };
    function renderFees() {
        const f = state.fees, p = state.pnl;
        if (f) {
            const tb = $('pnl-fees').querySelector('tbody'), rows = f.rows || [];
            $('pnl-fees-sub').innerHTML = `${esc(exchangeName())} · Atualizado ${fmt.time(f.updated_at)} ${fmt.tzLabel()} · Cache 5 min` + (f.warning ? ` · <span class="warn">${esc(f.warning)}</span>` : '');
            tb.innerHTML = rows.map(r => { const src = FEE_SOURCE[r.fee_source] || ['u', '—'];
                return `<tr${r.stale ? ' class="stale"' : ''}><td class="sans"><b>${esc(r.symbol)}</b></td><td class="r">${fmt.pct(r.maker_pct, 4, false)}</td><td class="r">${fmt.pct(r.taker_pct, 4, false)}</td>
                <td class="sans"><span class="side ${src[0]}">${src[1]}</span></td><td class="r ${clsN(r.funding_pct)}">${fmt.pct(r.funding_pct, 4)}</td><td class="dim">${fmt.dateTime(r.next_funding)}${r.next_funding ? ' ' + fmt.tzLabel() : ''}</td></tr>`; }).join('')
                || '<tr><td colspan="6" class="empty sans">Nenhum par operado ou com posição aberta.</td></tr>';
        }
        if (!p) return;
        // realizado: taxas pagas (income da exchange, senão fees do banco) ÷ volume negociado (entrada + saída de cada trade)
        const t = p.totals || {}, it = p.income_totals || {}, paid = p.income_ok ? -(it.COMMISSION || 0) : (t.fees || 0);
        const vol = sum((p.trades || []).map(tr => isNum(tr.qty) ? tr.qty * ((tr.entry_price || 0) + (tr.exit_price || 0)) : 0));
        $('pnl-fees-real-sub').textContent = `${fmt.day(p.from)} → ${fmt.day(p.to)} · ${pl(t.trades || 0, 'operação', 'operações')}`;
        $('pnl-fees-paid').textContent = fmt.money(-paid, { signed: true }); $('pnl-fees-paid').className = cls(-paid);
        $('pnl-fees-vol').textContent = vol > 0 ? fmt.money(vol) : '—';
        const eff = vol > 0 ? paid / vol * 100 : null, taker = f && f.rows && f.rows.length ? Math.max(...f.rows.map(r => r.taker_pct || 0)) : null;
        $('pnl-fees-eff').textContent = fmt.pct(eff, 4, false);
        $('pnl-fees-eff-note').textContent = isNum(eff) && isNum(taker) && taker > 0 ? `${eff <= taker ? 'dentro' : 'acima'} do taker atual (${fmt.pct(taker, 4, false)}); funding fora` : (vol > 0 ? '' : 'sem volume (trades sem quantidade)');
    }
    function initPnl() {
        $$('#pnl-ranges .chip').forEach(b => b.addEventListener('click', () => {
            const custom = b.dataset.days === 'custom'; $('pnl-custom').hidden = !custom;
            pnlState.days = custom ? 'custom' : Number(b.dataset.days); pnlState.page = {}; pnlState.month = null;
            if (!custom || (pnlState.from && pnlState.to)) fetchPnl();
        }));
        $('pnl-custom').addEventListener('submit', (e) => { e.preventDefault(); pnlState.from = $('pnl-from').value; pnlState.to = $('pnl-to').value; pnlState.page = {}; pnlState.month = null; fetchPnl(); });
        $$('#pnl-tabs .chip').forEach(b => b.addEventListener('click', () => {
            pnlState.tab = b.dataset.tab; pnlState.page = {}; $$('.pnl-tab').forEach(t => { t.hidden = t.dataset.tab !== pnlState.tab; }); Object.values(charts).forEach(c => c.resize());
            if (state.pnl) { renderPnlTrades(state.pnl); renderPnlIncome(state.pnl); }
            if (pnlState.tab === 'fees') fetchFees();
        }));
        const shiftMonth = (n) => { const [y, m] = pnlState.month.split('-').map(Number); pnlState.month = dayStr(new Date(Date.UTC(y, m - 1 + n, 1))).slice(0, 7); renderPnlCalendar(state.pnl); };
        $('pnl-cal-prev').addEventListener('click', () => shiftMonth(-1)); $('pnl-cal-next').addEventListener('click', () => shiftMonth(1));
        [['details', renderPnlTrades], ['income', renderPnlIncome]].forEach(([tab, render]) => {
            $(`pnl-${tab}-prev`).addEventListener('click', () => { pnlState.page[tab]--; render(state.pnl); });
            $(`pnl-${tab}-next`).addEventListener('click', () => { pnlState.page[tab]++; render(state.pnl); });
        });
        $$('#pnl-trades th[data-sort]').forEach(th => th.querySelector('button').addEventListener('click', () => {
            const k = th.dataset.sort;
            if (pnlState.trKey === k) pnlState.trDir *= -1; else { pnlState.trKey = k; pnlState.trDir = TEXT_KEYS.includes(k) ? 1 : -1; }
            $$('#pnl-trades th[data-sort]').forEach(x => x.removeAttribute('aria-sort'));
            th.setAttribute('aria-sort', pnlState.trDir > 0 ? 'ascending' : 'descending');
            pnlState.page.details = 1; if (state.pnl) renderPnlTrades(state.pnl);
        }));
        $$('#pnl-income th[data-sort]').forEach(th => th.querySelector('button').addEventListener('click', () => {
            const k = th.dataset.sort;
            if (pnlState.inKey === k) pnlState.inDir *= -1; else { pnlState.inKey = k; pnlState.inDir = TEXT_KEYS.includes(k) ? 1 : -1; }
            $$('#pnl-income th[data-sort]').forEach(x => x.removeAttribute('aria-sort'));
            th.setAttribute('aria-sort', pnlState.inDir > 0 ? 'ascending' : 'descending');
            pnlState.page.income = 1; if (state.pnl) renderPnlIncome(state.pnl);
        }));
        $$('#pnl-income-types .chip').forEach(b => b.addEventListener('click', () => { pnlState.inType = b.dataset.type; pnlState.page.income = 1; if (state.pnl) renderPnlIncome(state.pnl); }));
        $('pnl-income-sym').addEventListener('change', (e) => { pnlState.inSym = e.target.value; pnlState.page.income = 1; if (state.pnl) renderPnlIncome(state.pnl); });
        $('pnl-symbols').querySelector('th[data-sort] button').addEventListener('click', (e) => { pnlState.symDir *= -1; e.target.closest('th').setAttribute('aria-sort', pnlState.symDir > 0 ? 'ascending' : 'descending'); renderPnlSymbols(state.pnl); });
    }

    // ───────── Aplicar payloads ─────────
    function renderLive(l) {
        const s = l.summary || {}, ft = l.forward_test || {}, h = l.health, e = l.engine, pos = l.positions || [];
        fmt.tzOffset = Number(l.tz_offset_hours) || 0;   // antes dos renders: o Calendário e as datas usam o fuso do dia de trading
        renderTop(s, h, e);
        renderStatus(s, ft, e, pos);
        renderForwardTest(ft);
        renderPerf(ft);
        // a perna saiu, ou a leitura começou depois do fechamento (o que aparece nela é reentrada): libera o botão
        for (const [key, at] of closing) if (!pos.some(p => legKey(p) === key) || Date.parse(l.server_time) > at) closing.delete(key);
        renderMartingale(l.martingale || l.ladder, s, pos, l.sheet, !!l.martingale);
        renderMarketPairs(l);
        renderEngine(e, pos);
        renderHealth(h, s);
        renderRHist(ft.r_histogram);
        renderExcursions(ft.excursions);
        renderCalendar(ft.calendar, ft);
        if (state.hist) renderEquity(state.hist.portfolio_history, state.hist.recent_trades);
        renderKpis();
        renderOverview(l);
    }
    function renderHistory(hs) {
        renderTrades(hs.recent_trades || []);
        renderEquity(hs.portfolio_history || [], hs.recent_trades || []);
        renderKpis();
        renderOverviewHist(hs.recent_trades || []);
    }
    let lastClosed = null;
    function applyLive(l) {
        document.body.classList.add('loaded');   // qualquer resposta (com ou sem snapshot) tira o esqueleto
        if (APP) APP.opened();
        state.stale = !l || !l.summary;
        if (state.stale) { renderProfileTag(); return; }
        state.live = l;
        const hadFx = isNum(state.fx && state.fx.usd_brl); if (l.fx) state.fx = l.fx;
        if (!hadFx && isNum(state.fx && state.fx.usd_brl) && state.pnl) try { renderPnl(state.pnl); } catch (err) { console.error('render do P&L falhou', err); }
        if (!hadFx) histOnFx();
        try { renderLive(l); } catch (err) { console.error('render falhou', err); }
        try { renderKeyNotice(l); } catch (err) { console.error('render do aviso da chave falhou', err); }
        try { renderCredits(l.credits); } catch (err) { console.error('render dos créditos falhou', err); }
        try { coinsLive(); } catch (err) { console.error('render das moedas falhou', err); }
        try { renderStartCoin(l.start_coin); } catch (err) { console.error('render da moeda inicial falhou', err); }
        liveAt = Date.now();
        try { renderSummary(); } catch (err) { console.error('render do resumo falhou', err); }
        try { chartSync(); } catch (err) { console.error('linhas do gráfico falharam', err); }
        resetCountdown();
        // trade fechou desde o último poll: o histórico mudou
        const closed = l.summary.closed_trades;
        if (lastClosed !== null && closed !== lastClosed) fetchHistory();
        lastClosed = closed;
    }
    // 1ª cotação chegou depois do histórico (Pulso, Atividade, Desempenho) ou da página Créditos: redesenha na moeda escolhida
    function histOnFx() {
        if (!inBrl()) return;
        if (state.hist) try { renderHistory(state.hist); } catch (err) { console.error('render do histórico falhou', err); }
        if (state.credits) renderCreditsAdmin();
    }
    async function fetchHistory() {
        try {
            const r = await fetch('/api/history', { credentials: 'include' }); if (!r.ok) throw new Error('HTTP ' + r.status);
            state.hist = await r.json();
            try { renderHistory(state.hist); } catch (err) { console.error('render do histórico falhou', err); }
            // pausado: só o histórico conta se foi o stop, então os cartões de risco também são refeitos (stopSay)
            try { if (state.live && state.live.summary.paused) renderLive(state.live); renderSummary(); } catch (err) { console.error('render do resumo falhou', err); }
        } catch (err) { console.warn('histórico falhou:', err); }
        fetchPnl();   // trade fechou (ou passaram 2 min): a aba de P&L acompanha
        fetchPlan();
    }
    $('fx-toggle').addEventListener('click', () => {
        currency = currency === 'BRL' ? 'USD' : 'BRL';
        try { localStorage.setItem(CUR_KEY, currency); } catch (e) { /* storage bloqueado */ }
        if (state.live) { renderLive(state.live); renderCredits(state.live.credits); }
        if (state.hist) renderHistory(state.hist);
        if (state.pnl) renderPnl(state.pnl);
        if (state.sim) renderSim(state.sim);
        if (state.plan) renderPlan(state.plan);
        if (state.credits) renderCreditsAdmin();
        if (clientsRows.length) loadClients();
        chartSync();   // legenda das pernas no gráfico do par
    });
    function initChips() {
        $$('.chips .chip').forEach(b => b.addEventListener('click', () => {
            const group = b.parentElement;
            Array.from(group.children).forEach(x => { x.classList.remove('on'); x.setAttribute('aria-selected', 'false'); });
            b.classList.add('on'); b.setAttribute('aria-selected', 'true');
            if (b.dataset.range) { state.chartRange = b.dataset.range; if (state.hist) renderEquity(state.hist.portfolio_history || [], state.hist.recent_trades || []); }
            if (b.dataset.agg) { state.agg = b.dataset.agg; if (state.live) renderCalendar(state.live.forward_test.calendar, state.live.forward_test); }
        }));
    }

    // ───────── Controles + modal ─────────
    const modal = $('confirm-modal');
    let pending = null, lastFocus = null;
    function ask(title, msg, action, danger = false) { $('confirm-title').textContent = title; $('confirm-message').textContent = msg; $('confirm-message').style.color = danger ? 'var(--bad)' : ''; pending = action; lastFocus = document.activeElement; modal.hidden = false; $('confirm-cancel').focus(); }
    function closeModal() { modal.hidden = true; pending = null; if (lastFocus) lastFocus.focus(); }
    $('confirm-cancel').addEventListener('click', closeModal);
    $('confirm-ok').addEventListener('click', () => { const a = pending; closeModal(); if (a) a(); });
    modal.addEventListener('click', (e) => { if (e.target === modal) closeModal(); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !modal.hidden) closeModal(); });

    // Gráfico 1m do par (Lightweight Charts) como no app da Bitget: velas + volume + EMAs 5/10/20/50,
    // linha da média de cada perna (qtd · P&L) e etiquetas no eixo pra alvo/degrau/stop (cores da régua).
    // Velas via /api/klines (exchange do bot) a cada 5s; as linhas acompanham o snapshot (chartSync em applyLive).
    const chart = $('chart-modal');
    const EMAS = [5, 10, 20, 50], EMA_COLORS = ['#cf9f55', '#c47f5e', '#9a8cf0'];   // EMA 50 usa --accent
    let cg = null;   // { sym, api, candles, vol, emas: [series], lines: [priceLine], timer }
    const ema = (closes, n) => { const k = 2 / (n + 1); let v = null; return closes.map(c => (v = v === null ? c : c * k + v * (1 - k))); };
    // Um gráfico (modal 1m, aba Mercado e Visão geral usam o mesmo): velas + volume + EMAs. A escala segue só as velas
    // (linhas de preço não entram no autoscale); o detalhe das pernas e níveis fica na legenda HTML do canto.
    function buildChart(box) {
        const g = { lines: [], loaded: false, dec: 5 };
        g.legend = box.appendChild(document.createElement('div')); g.legend.className = 'ch-legend'; g.legend.hidden = true;
        const api = g.api = LightweightCharts.createChart(box, {
            autoSize: true, handleScroll: { vertTouchDrag: false },   // dedo na vertical sobre o gráfico rola a página
            localization: { locale: 'pt-BR', priceFormatter: (v) => fmt.num(v, g.dec) },
            layout: { background: { type: 'solid', color: cssv('--bg-card') }, textColor: cssv('--text-muted'), fontSize: 12, fontFamily: MONO },
            grid: { vertLines: { visible: false }, horzLines: { color: cssv('--grid') } },
            rightPriceScale: { borderColor: cssv('--border'), scaleMargins: { top: 0.05, bottom: 0.22 } },
            timeScale: { borderColor: cssv('--border'), timeVisible: true, secondsVisible: false },
            crosshair: { mode: LightweightCharts.CrosshairMode.Normal,
                vertLine: { color: cssv('--text-muted'), width: 1, style: 3, labelBackgroundColor: cssv('--bg-elevated') },
                horzLine: { color: cssv('--text-muted'), width: 1, style: 3, labelBackgroundColor: cssv('--bg-elevated') } },
        });
        g.candles = api.addCandlestickSeries({ upColor: cssv('--good'), downColor: cssv('--bad'), borderVisible: false, wickUpColor: cssv('--good'), wickDownColor: cssv('--bad'), priceFormat: { type: 'price', precision: 5, minMove: 0.00001 } });
        g.vol = api.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false });
        api.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 }, visible: false });
        g.emas = EMAS.map((n, i) => api.addLineSeries({ color: EMA_COLORS[i] || cssv('--accent'), lineWidth: 1, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false }));
        return g;
    }
    // casas do eixo de preço pelo nível de preço (ADA 5, BNB 2, BTC 1) — como o fmt.price
    const priceDecimals = (p) => p >= 1000 ? 1 : p >= 10 ? 2 : p >= 1 ? 3 : p >= 0.01 ? 5 : 7;
    function chartFill(g, candles, firstView) {
        const last = candles.length ? candles[candles.length - 1].c : 1, dec = priceDecimals(last);
        g.dec = dec; g.candles.applyOptions({ priceFormat: { type: 'price', precision: dec, minMove: 10 ** -dec } });
        g.candles.setData(candles.map(k => ({ time: k.t, open: k.o, high: k.h, low: k.l, close: k.c })));
        g.vol.setData(candles.map(k => ({ time: k.t, value: k.v, color: hexa(k.c >= k.o ? cssv('--good') : cssv('--bad'), .28) })));
        const closes = candles.map(k => k.c);
        g.emas.forEach((s, i) => s.setData(ema(closes, EMAS[i]).map((v, j) => ({ time: candles[j].t, value: v })).slice(EMAS[i])));
        g.loaded = true;
        if (firstView) g.api.timeScale().setVisibleLogicalRange({ from: candles.length - 90, to: candles.length + 6 });
    }
    // Legenda do gráfico: uma linha por perna (lado, qtd, P&L, entrada) e depois alvo/degrau/stop do maior preço pro menor.
    const chartLegendRows = (legs, positions) => {
        const sg = (v) => (v >= 0 ? '+' : '−'), rows = [], lv = [];
        for (const l of legs) {
            const long = l.side === 'LONG', pos = positions.find(p => p.symbol === l.symbol && p.side === l.side) || {};
            const pnl = isNum(l.unrealized_pnl_usd) ? ` · ${inBrl() ? fmt._brl(l.unrealized_pnl_usd, true) : `${sg(l.unrealized_pnl_usd)}${fmt.num(Math.abs(l.unrealized_pnl_usd), 4)} USDT`}${isNum(pos.unrealized_pnl_percent) ? ` (${sg(pos.unrealized_pnl_percent)}${fmt.num(Math.abs(pos.unrealized_pnl_percent), 2)}%)` : ''}` : '';
            rows.push({ cls: long ? 'pos' : 'neg', text: `${l.side} ${fmt.price(l.quantity)}${pnl} @ ${fmt.price(l.avg_price)}` });
            if (isNum(l.tp_price)) lv.push({ cls: 'pos lvl', price: l.tp_price, text: `Alvo ${l.side}` });
            if (isNum(l.next_add_price)) lv.push({ cls: 'warn lvl', price: l.next_add_price, text: `Degrau ${l.level + 1} ${l.side}` });
            if (isNum(l.stop_price)) lv.push({ cls: 'neg lvl', price: l.stop_price, text: `Stop ${l.side}` });
        }
        return rows.concat(lv.sort((a, b) => b.price - a.price).map(x => ({ cls: x.cls, text: `${x.text} ${fmt.price(x.price)}` })));
    };
    // Linhas das pernas do par (média, alvo, degrau seguinte e stop; cores da régua) só com a etiqueta de preço no eixo.
    function chartLevels(g, sym) {
        if (!g || !g.loaded) return;
        g.lines.forEach(l => g.candles.removePriceLine(l)); g.lines = [];
        const legs = (mgOf(state.live).legs || []).filter(l => l.symbol === sym && isNum(l.avg_price));
        const LS = LightweightCharts.LineStyle, add = (price, color, style) => {
            if (isNum(price)) g.lines.push(g.candles.createPriceLine({ price, color, title: '', lineWidth: 1, lineStyle: style, axisLabelVisible: true }));
        };
        for (const l of legs) {
            add(l.avg_price, l.side === 'LONG' ? cssv('--good') : cssv('--bad'), LS.Solid);
            add(l.tp_price, cssv('--good'), LS.Dashed);
            add(l.next_add_price, cssv('--warn'), LS.Dashed);
            add(l.stop_price, cssv('--bad'), LS.LargeDashed);
        }
        const rows = chartLegendRows(legs, (state.live && state.live.positions) || []);
        g.legend.innerHTML = rows.map(r => `<div class="${r.cls}">${esc(r.text)}</div>`).join(''); g.legend.hidden = !rows.length;
    }
    async function chartLoad() {
        if (!cg) return;
        try {
            const r = await fetch(`/api/klines?symbol=${encodeURIComponent(cg.sym)}&interval=1m&limit=300`, { credentials: 'include' });
            if (!r.ok) throw new Error('HTTP ' + r.status);
            const { candles } = await r.json(); if (!cg || !candles) return;
            const first = !cg.loaded; chartFill(cg, candles, first);
            if (first) chartSync();
        } catch (err) { console.error('klines falharam', err); }
    }
    // snapshot novo: as linhas do modal e da aba Mercado acompanham
    function chartSync() { if (cg) chartLevels(cg, cg.sym); if (mk.g) chartLevels(mk.g, mk.sym); if (ov.g) chartLevels(ov.g, ov.sym); }
    // tira o gráfico da caixa (timer e instância): ao fechar e antes de abrir outro par no mesmo modal
    function dropChart() {
        if (cg) { clearInterval(cg.timer); cg.api.remove(); cg = null; }
        $('chart-box').textContent = '';
    }
    function openChart(sym) {
        dropChart();
        $('chart-title').textContent = sym;
        lastFocus = document.activeElement; chart.hidden = false; $('chart-close').focus();
        if (!window.LightweightCharts) { $('chart-box').textContent = 'Biblioteca do gráfico não carregou.'; return; }
        cg = buildChart($('chart-box')); cg.sym = sym; cg.timer = setInterval(chartLoad, 5000);
        chartLoad();
    }
    // sem parâmetro de propósito: é ouvinte de clique direto, e o evento chegava como `keepOpen` (o X esvaziava o gráfico e
    // deixava o modal aberto; no celular o voltar, que clica no X, também não fechava)
    function closeChart() { dropChart(); chart.hidden = true; if (lastFocus) lastFocus.focus(); }
    document.addEventListener('click', (e) => { const b = e.target.closest('[data-chart]'); if (b) openChart(b.dataset.chart); });
    $('chart-close').addEventListener('click', closeChart);
    chart.addEventListener('click', (e) => { if (e.target === chart) closeChart(); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !chart.hidden) closeChart(); });
    async function postControl(path, body) {
        const code = await askCode(); if (code === null) return;
        try {
            await apiPost(path, body, 'POST', code);
            reqRefresh();
        } catch (e) { failModal('O comando falhou', esc(e.message), e.stale); }   // modal: a faixa de aviso some na leitura seguinte (5 s)
    }
    $$('[data-action]').forEach(btn => btn.addEventListener('click', () => {
        const a = btn.dataset.action;
        if (a === 'pause') ask('Pausar o bot', 'O bot para de abrir posições novas. As abertas seguem com stop na exchange e saída pelo canal. Todo restart (deploy) também liga o robô pausado.', () => postControl('/api/control/pause'));
        else if (a === 'resume') ask('Retomar o bot', 'O bot volta a abrir posições no próximo fechamento de barra 4h com sinal.', () => postControl('/api/control/resume'));
        else if (a === 'defensive') { const on = !((state.live && state.live.breaker) || {}).manual; ask(on ? 'Ligar modo defensivo' : 'Desligar modo defensivo', on ? 'Sem rodadas novas (base e par novo) até você desligar. Escadas abertas seguem com adições, alvo e stop da conta.' : 'Volta a abrir rodadas novas. Um freio automático em curso (queda do BTC) continua até o fim do hold.', () => postControl('/api/control/defensive', { on })); }
        else if (a === 'close_all') ask('Fechar todas as posições', 'Envia ordens a mercado fechando todas as posições agora. Isso encerra trades fora da regra do teste e entra na amostra. Confirma?', () => postControl('/api/control/close_all', { reason: 'Dashboard: fechar tudo' }));
    }));

    // Planilha: abas por perfil e troca do perfil da conta (confirmação; o servidor recusa observador com 403)
    $('sheet-tabs').addEventListener('click', (e) => { const b = e.target.closest('[data-ptab]'); if (!b) return; sheetTab = b.dataset.ptab; renderSheet(state.live && state.live.sheet, activePairs()); });
    for (const ev of ['click', 'keydown']) $('profile-cards').addEventListener(ev, (e) => {
        const k = pcardPick(e.target, e.key); if (!k) return;
        if (e.key === ' ') e.preventDefault();
        sheetTab = k; renderSheet(state.live && state.live.sheet, activePairs());
        if (e.type === 'keydown') $('profile-cards').querySelector(`[data-pcard="${k}"]`).focus();   // o render troca o nó focado
    });
    $('profile-cards').addEventListener('click', async (e) => {
        const b = e.target.closest('[data-use-profile]'); if (!b || b.disabled) return;
        e.stopPropagation();
        const key = b.dataset.useProfile, p = ((state.live && state.live.sheet && state.live.sheet.profiles) || []).find(x => x.key === key) || { name: key, description: '' };
        const id = accountId() || document.body.dataset.accountId;
        // piso do stop do perfil novo com o pico atual vs equity de agora: acima da equity = fecha tudo no próximo tick
        const pv = await fetch(`/api/accounts/${encodeURIComponent(id)}/profile/preview?profile=${encodeURIComponent(key)}`, { credentials: 'include' }).then(r => r.ok ? r.json() : {}).catch(() => ({}));
        if (pv.refused) { formModal({ title: `${p.name}: stop sem efeito`, hint: esc(pv.refused) }); return; }   // o servidor recusa a troca pelo mesmo motivo
        const msg = pv.would_stop === true
            ? `ATENÇÃO: com o perfil ${p.name} o stop ficaria em ${fmt.money(pv.stop_floor_usd)} e sua banca está em ${fmt.money(pv.equity_usd)}. Trocar agora FECHA TODAS as posições no próximo ciclo. Trocar mesmo assim?`
            : `${p.description} Vale para as próximas entradas; o stop muda agora.` + (pv.would_stop === false ? ` O robô passa a parar se o saldo cair a ${fmt.money(pv.stop_floor_usd)} (faltam ${fmt.money(pv.room_usd)}).` : '');
        ask(`Trocar para ${p.name}?`, msg, async () => {
            try {
                const r = await fetch(`/api/accounts/${encodeURIComponent(id)}/profile`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ profile: key }), credentials: 'include' });
                const d = await r.json().catch(() => ({}));
                if (!r.ok || !d.ok) throw new Error(d.error || ('HTTP ' + r.status));
                profileEl().dataset.profile = d.profile; profileEl().dataset.profileAuto = d.auto ? '1' : '0'; sheetTab = null;
                renderSheet(state.live && state.live.sheet, activePairs()); reqRefresh();
            } catch (e) { const b = $('pause-banner'); b.textContent = 'Falha ao trocar o perfil: ' + e.message; b.className = 'banner bad'; b.hidden = false; }
        }, pv.would_stop === true);
    });

    // ───────── Conexão ─────────
    const pollInterval = (parseInt(document.body.dataset.pollInterval, 10) || 5) * 1000;
    const HISTORY_INTERVAL = 120 * 1000;
    let polling = false, socket = null, conn = 'connecting';
    // 1 poll por vez, com timeout e nada com a aba escondida: o celular acordando despejava ~50 /api/live presos (22/12/26)
    async function pollOnce() {
        if (polling || document.hidden) return;
        polling = true;
        const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), 10000);
        try { const r = await fetch('/api/live', { credentials: 'include', signal: ctl.signal }); if (!r.ok) throw new Error('HTTP ' + r.status); applyLive(await r.json()); } catch (e) { console.warn('Poll falhou:', e); if (APP) APP.opened(); setConn('down'); state.stale = true; renderProfileTag(); } finally { clearTimeout(t); polling = false; }
    }
    setTimeout(() => document.body.classList.add('loaded'), 6000);   // sem resposta nenhuma: volta ao "—" em vez de brilhar para sempre
    function startPolling() { pollOnce(); }   // a repetição é o contador de 1 s abaixo (reqRefresh): um poller só
    const connLabel = () => conn === 'connected' ? 'Ao vivo' : conn === 'polling' ? 'polling' : conn === 'down' ? 'Sem resposta' : 'conectando';
    function setConn(st) { conn = st; }

    const REFRESH = Math.max(1, Math.round(pollInterval / 1000));
    let left = REFRESH;
    function resetCountdown() { left = REFRESH; }
    function reqRefresh() { if (document.hidden) return; if (socket && socket.connected) socket.emit('request_snapshot'); else pollOnce(); }
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { reqRefresh(); resetCountdown(); } });
    setInterval(() => { left -= 1; if (left <= 0) { reqRefresh(); left = REFRESH; } if (state.live) renderNext(); }, 1000);
    setInterval(fetchHistory, HISTORY_INTERVAL);

    // ───────── Botão "i" de informação ─────────
    // Um balão só (#info-pop, role=tooltip) para todos os botões .info: abre ao passar o mouse, ao focar pelo teclado e
    // ao tocar/clicar (o clique fixa aberto, para o celular). Fecha com Esc, clique fora, Tab ou ao sair com o mouse.
    // Fica sempre dentro da tela: embaixo do botão quando cabe, senão em cima; a setinha aponta para o botão. Na rolagem
    // o balão acompanha o botão e some quando o botão sai da tela.
    const infoPop = document.createElement('div');
    infoPop.id = 'info-pop'; infoPop.className = 'info-pop'; infoPop.setAttribute('role', 'tooltip'); infoPop.hidden = true;
    document.body.appendChild(infoPop);
    let infoBtn = null, infoPinned = false, infoTimer = 0, infoMute = false;
    function infoPlace() {
        const r = infoBtn.getBoundingClientRect(), vw = document.documentElement.clientWidth, vh = window.innerHeight;
        if (!infoBtn.offsetParent || r.bottom < 0 || r.top > vh) { infoHide(); return; }   // botão escondido ou fora da tela
        const w = infoPop.offsetWidth, h = infoPop.offsetHeight;
        const left = Math.max(8, Math.min(vw - w - 8, r.left + r.width / 2 - w / 2)), up = r.bottom + 10 + h > vh - 8 && r.top - 10 - h > 8;
        infoPop.style.left = left + 'px'; infoPop.style.top = (up ? r.top - 10 - h : r.bottom + 10) + 'px';
        infoPop.classList.toggle('up', up); infoPop.style.setProperty('--ax', Math.max(14, Math.min(w - 14, r.left + r.width / 2 - left)) + 'px');
    }
    function infoShow(btn, pin) {
        clearTimeout(infoTimer);
        if (infoBtn && infoBtn !== btn) infoHide();
        infoBtn = btn; infoPinned = !!pin;
        infoPop.textContent = btn.dataset.info || ''; infoPop.hidden = false;
        btn.setAttribute('aria-describedby', 'info-pop'); btn.setAttribute('aria-expanded', String(infoPinned));
        infoPlace();
    }
    function infoHide() {
        clearTimeout(infoTimer);
        if (infoBtn) { infoBtn.removeAttribute('aria-describedby'); infoBtn.setAttribute('aria-expanded', 'false'); }
        infoBtn = null; infoPinned = false; infoPop.hidden = true;
    }
    const infoLater = () => { clearTimeout(infoTimer); infoTimer = setTimeout(() => { if (!infoPinned) infoHide(); }, 140); };
    $$('.info').forEach(b => {   // rótulo acessível com o nome do card: "Mais informações: Saldo total"
        const name = (b.parentElement.firstChild && b.parentElement.firstChild.textContent || '').trim();
        if (name) b.setAttribute('aria-label', 'Mais informações: ' + name);
    });
    document.addEventListener('click', (e) => {
        const b = e.target.closest('.info');
        if (b) { e.preventDefault(); e.stopPropagation(); if (infoBtn === b && infoPinned) infoHide(); else infoShow(b, true); }   // preventDefault: dentro de <summary> não abre/fecha o card
        else if (infoBtn && !e.target.closest('#info-pop')) infoHide();
    }, true);
    document.addEventListener('pointerover', (e) => {
        if (e.pointerType !== 'mouse') return;
        const b = e.target.closest('.info');
        if (b) { if (!(infoBtn === b && infoPinned)) infoShow(b, infoBtn === b && infoPinned); }
        else if (e.target.closest('#info-pop')) clearTimeout(infoTimer);   // dá para levar o mouse até o balão sem ele sumir
        else if (infoBtn && !infoPinned) infoLater();
    });
    document.addEventListener('focusin', (e) => { const b = e.target.closest && e.target.closest('.info'); if (b && !infoMute && b.matches(':focus-visible') && infoBtn !== b) infoShow(b, false); });
    document.addEventListener('focusout', (e) => { if (e.target === infoBtn && !infoPinned) infoHide(); });
    document.addEventListener('keydown', (e) => {
        if (!infoBtn) return;
        if (e.key === 'Tab') infoHide();
        else if (e.key === 'Escape') {   // fecha só o balão (não o modal por baixo) e devolve o foco ao botão sem reabrir
            const b = infoBtn; e.stopPropagation(); infoHide();
            infoMute = true; b.focus(); infoMute = false;
        }
    }, true);
    window.addEventListener('scroll', () => { if (infoBtn) infoPlace(); }, { passive: true, capture: true });
    window.addEventListener('resize', () => { if (infoBtn) infoPlace(); });

    // ───────── Resumo (linguagem simples) + seletor Simples | Completo ─────────
    // Regras do semáforo de risco:
    //  1. mesma fonte: o nível vem das barras do painel de risco (riskLv), sem conta nova;
    //  2. vale o pior: um item crítico deixa o resumo crítico, mesmo com os outros normais;
    //  3. cor nunca sozinha: sempre a frase com o valor;
    //  4. verde não é "seguro": o texto é "dentro do esperado" e a frase do que acontece no stop aparece em qualquer cor;
    //  5. sem dado novo há mais de STALE_MS: cinza ("sem atualização"), nunca verde.
    let liveAt = 0;
    const STALE_MS = Math.max(60e3, 6 * pollInterval);
    const SUM_LEVELS = [['ok', 'Dentro do esperado', '✓'], ['warn', 'atenção', '!'], ['bad', 'alto', '!']];
    // Status do robô em destaque (#bot-st, logo abaixo do saldo): a mesma ordem do Resumo (pausado > parado > defensivo), mais a
    // moeda inicial e o crédito, que também travam rodadas novas. k = cor, i = ícone, t = estado em letra grande, d = o que
    // ele faz agora; buy = mostra "Comprar créditos" (nunca para observador). Pausar/Retomar/defensivo e a moeda inicial são
    // os botões do Controle rápido, no mesmo cartão. Pausa pelo limite de queda (drawdown) fica vermelha, como o aviso de cima.
    function botStatus(s, { h, brk, sc, credits, stale, staleSec, npos, mine }) {
        const seguem = npos === 1 ? 'a posição aberta segue monitorada' : npos ? `as ${npos} posições abertas seguem monitoradas` : '';
        const noCredit = !!credits && credits.level !== 'exempt' && (!!credits.exhausted || credits.balance <= 0);
        const st = stale ? { k: 'off', i: 'dot', t: 'Sem atualização', d: `Sem dados novos há ${fmt.ago(staleSec)}: o robô pode ter mudado de estado. Verifique a conexão e recarregue a página.` }
            : s.paused && sc && sc.needed ? { k: 'warn', i: 'pause', t: 'Aguardando a moeda inicial', d: 'O robô está pausado e não opera nenhuma moeda até você escolher. Depois é só retomar.' }
            : s.paused ? { k: /drawdown/.test((h && h.paused_reason) || '') ? 'bad' : 'warn', i: 'pause', t: 'Pausado', d: `Não abre operações novas${seguem ? '; ' + seguem : ''}.${h && h.paused_reason ? ` Motivo: ${h.paused_reason}.` : ''}` }
            : !s.running ? { k: 'bad', i: 'stop', t: 'Parado', d: 'O robô não está ciclando: não abre operações nem acompanha as posições. Avise o operador.' }
            : brk && brk.active ? { k: 'warn', i: 'shield', t: 'Modo defensivo',
                d: (brk.manual ? 'Ligado por você' : `Freio automático${brk.reason ? ` (${brk.reason})` : ''}${brk.until ? ` até ${fmt.time(brk.until)}` : ''}`) + `: sem rodadas novas${npos ? '; as escadas abertas seguem com entradas, alvo e stop' : ''}.` }
            : noCredit ? { k: 'bad', i: 'alert', t: 'Sem créditos', d: `Não abre rodadas novas até você recarregar${seguem ? '; ' + seguem : ''}.`, buy: true }
            : { k: 'ok', i: 'dot', t: 'Funcionando', d: `Abre rodadas novas sozinho${npos ? ` e acompanha ${npos === 1 ? 'a posição aberta' : `as ${npos} posições abertas`}` : ''}.` };
        if (!mine) st.buy = false;
        return st;
    }
    function renderBotStatus(st, lastClose, pairs, npos) {
        // no celular (APP) o cartão do robô do mobile.js já diz isso; hidden, e não CSS, para o aviso vermelho do topo (shell.css) voltar
        const box = $('bot-st'); box.hidden = !st || !!APP; if (box.hidden) return;
        box.className = ['bot-st', st.k, ...String(box.className).split(' ').filter(c => /^lt\d+$/.test(c))].join(' '); box.dataset.i = st.i;   // as .ltN da largura (ResizeObserver) ficam
        const set = (id, v) => { const el = $(id); if (el.textContent !== v) el.textContent = v; };   // aria-live: só fala quando o estado muda
        set('bot-st-t', st.t); set('bot-st-d', st.d);
        set('bot-st-coins', pairs.join(', ') || '—'); box.dataset.coins = pairs.length > 3 ? 'many' : 'few';   // muitas: a lista quebra em linhas
        set('bot-st-pos', String(npos));
        set('bot-st-last', lastClose ? `há ${fmt.ago((Date.now() - lastClose) / 1000)}` : '—');
        $('bot-st-act').hidden = !st.buy;
    }
    // Quadros do Resumo de agora, sem DOM (tests/js/test_summary_facts.js). `l` = /api/live, `hist` = /api/history (null até
    // chegar). Cada quadro: h (título), v (valor, HTML), sub (uma linha curta) e rows ([rótulo, valor HTML]), ou null quando não
    // há o que dizer. Rótulo e número em vez de frase: quem só quer ver bate o olho na coluna da direita.
    //  · coin: as moedas em operação com o que já fecharam desde o início (pnl_by_symbol: líquido, operações e quantas no
    //    lucro), o que está em aberto agora (pernas da escada; sem escada, as posições) e quanto isso é do capital inicial;
    //  · best: a 1ª do ranking da estratégia (o mesmo "Melhores agora" da página Estratégia, sem as vermelhas da planilha e as
    //    bloqueadas pela pessoa) e onde estão as moedas da conta;
    //  · week: os últimos 7 dias do histórico por dia (dia UTC, como o "Resultado de hoje").
    const SUM_COLOR = { green: ['verde', 'verdes'], yellow: ['amarela', 'amarelas'], red: ['vermelha', 'vermelhas'] };
    function sumFacts(l, hist, now = Date.now()) {
        const money = (v) => `<span class="${cls(v)}">${esc(fmt.money(v, { signed: true }))}</span>`, coin = (sym) => `<b>${esc(coinBase(sym))}</b>`;
        const since = (v) => (v > 0 ? 'lucro' : v < 0 ? 'prejuízo' : 'zero a zero') + ' desde o início', s = l.summary || {};
        const out = { coin: null, best: null, week: null };
        // 1. as moedas da conta (uma: "Sua moeda"; várias: "Suas moedas")
        const syms = activePairs(l), by = {}, open = {};
        ((hist && hist.pnl_by_symbol) || []).forEach(r => { by[r.symbol] = r; });
        const legs = (mgOf(l).legs || []).filter(x => isNum(x.quantity) && x.quantity > 0 && isNum(x.unrealized_pnl_usd));
        (legs.length ? legs : (l.positions || []).filter(p => isNum(p.unrealized_pnl_usd))).forEach(x => { open[x.symbol] = (open[x.symbol] || 0) + x.unrealized_pnl_usd; });
        const openRow = syms.some(x => x in open) ? ['Em aberto agora', money(sum(syms.map(x => open[x] || 0)))] : null;
        const cap = isNum(s.initial_capital) && s.initial_capital > 0 ? s.initial_capital : null;
        const capRow = (v) => cap && v ? ['Sobre o capital inicial', `<span class="${clsN(v / cap * 100)}">${esc(fmt.pct(v / cap * 100, 2))}</span>`] : null;
        const none = hist ? 'nenhuma operação fechada ainda' : '';
        if (syms.length === 1) {
            const sym = syms[0], r = by[sym], done = !!(r && r.trades);
            out.coin = { h: 'Sua moeda', v: coin(sym) + (done ? ' ' + money(r.net) : ''), sub: done ? since(r.net) : none,
                rows: [done && (isNum(r.wins) ? ['Operações com lucro', `${r.wins} de ${r.trades}`] : ['Operações fechadas', String(r.trades)]), openRow, done && capRow(r.net)] };
        } else if (syms.length > 1) {
            const done = syms.map(x => by[x]).filter(r => r && r.trades).sort((a, b) => b.net - a.net), total = sum(done.map(r => r.net));
            const top = done[0], low = done.length > 1 ? done[done.length - 1] : null;
            out.coin = { h: `Suas moedas (${syms.length})`, v: done.length ? money(total) : '<span>—</span>', sub: done.length ? since(total) : none,
                rows: [done.length > 1 && ['Moedas no lucro', `${done.filter(r => r.net > 0).length} de ${done.length}`],
                    top && ['Mais rendeu', `${coin(top.symbol)} ${money(top.net)}`], low && low.net < top.net && ['Menos rendeu', `${coin(low.symbol)} ${money(low.net)}`],
                    openRow, done.length && capRow(total)] };
        }
        // 2. melhor moeda agora, pelo ranking da estratégia (o mesmo score: pouca oscilação, sem tendência forte e com volume)
        const sh = l.sheet || {}, scores = sh.scores || {}, blk = l.blocked_all ? { has: () => true } : new Set(l.blocked_coins || []);
        const ranked = (sh.ranking || []).filter(r => !r.sheet_red && isNum(r.score) && !blk.has(coinBase(r.symbol))).sort((a, b) => a.rank - b.rank);
        if (ranked.length) {
            const top = ranked[0], sc = scores[top.symbol] || {}, color = SUM_COLOR[sc.color], place = (sym) => ranked.findIndex(r => r.symbol === sym) + 1;
            const why = sc.color === 'green' ? 'Oscila pouco, sem tendência forte e com volume.' : (sc.reasons || []).length ? `Com ressalvas: ${esc(sc.reasons.join('; '))}.` : '';
            const count = {};
            syms.forEach(x => { const c = (scores[x] || {}).color; if (SUM_COLOR[c]) count[c] = (count[c] || 0) + 1; });
            const reds = syms.filter(x => x !== top.symbol && (scores[x] || {}).color === 'red');
            const mine = syms.length !== 1 ? null : syms[0] === top.symbol ? 'é esta' : place(syms[0]) ? `${coin(syms[0])} em ${place(syms[0])}º` : `${coin(syms[0])} fora do ranking`;
            out.best = { h: 'Melhor moeda agora', v: coin(top.symbol) + (color ? ` <span class="sum-tag ${esc(sc.color)}">${color[0]}</span>` : ''),
                sub: why + (syms.length > 1 && syms.includes(top.symbol) ? ' O robô já opera nela.' : ''),
                rows: [['No ranking', `1º${ranked.length > 1 ? `, à frente de ${coin(ranked[1].symbol)}` : ''}`], mine && ['Sua moeda', mine],
                    syms.length > 1 && ['Suas moedas', Object.keys(SUM_COLOR).filter(c => count[c]).map(c => `${count[c]} ${SUM_COLOR[c][count[c] === 1 ? 0 : 1]}`).join(', ') || 'sem score ainda'],
                    reds.length && ['A estratégia evita', reds.map(coin).join(', ')]] };
        }
        // 3. últimos 7 dias (hoje e os 6 anteriores)
        if (hist) {
            const from = new Date(now - 6 * 864e5).toISOString().slice(0, 10), days = (hist.daily_history || []).filter(d => d.day >= from && d.trades > 0);
            const dm = (d) => `${d.day.slice(8, 10)}/${d.day.slice(5, 7)}`, byNet = [...days].sort((a, b) => b.net - a.net);
            const net = sum(days.map(d => d.net)), trades = sum(days.map(d => d.trades)), wins = sum(days.map(d => d.wins || 0)), worst = byNet[byNet.length - 1];
            out.week = days.length
                ? { h: 'Últimos 7 dias', v: money(net), net, trades, sub: `${pl(trades, 'operação fechada', 'operações fechadas')}, ${wins} com lucro`,
                    rows: [['Melhor dia', `${dm(byNet[0])} ${money(byNet[0].net)}`], worst.net < 0 && worst !== byNet[0] && ['Pior dia', `${dm(worst)} ${money(worst.net)}`]] }
                : { h: 'Últimos 7 dias', v: '<span>—</span>', net: 0, trades: 0, sub: 'nenhuma operação fechada', rows: [] };
        }
        for (const f of Object.values(out)) if (f) f.rows = f.rows.filter(Boolean);
        return out;
    }
    const sumRows = (rows) => rows.length ? `<dl class="sum-kv">${rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl>` : '';
    function renderSumFacts(f) {
        for (const k of ['coin', 'best', 'week']) {
            const box = $('sum-' + k), x = f[k]; box.hidden = !x; if (!x) continue;
            $(`sum-${k}-h`).textContent = x.h; $(`sum-${k}-v`).innerHTML = x.v;
            $(`sum-${k}-d`).innerHTML = (x.sub ? `<p class="sum-sub">${x.sub}</p>` : '') + sumRows(x.rows);
        }
    }
    function renderSummary() {
        const l = state.live; if (!l || !$('sum-card')) return;
        const s = l.summary || {}, ft = l.forward_test || {}, pos = l.positions || [], stop = stopOf(l, ft), say = stopSay(l), c = l.credits, h = l.health || {};
        const stale = Date.now() - liveAt > STALE_MS, hasBot = accountHasBot();   // da conta exibida: o <body> traz a 1ª conta do usuário
        // 1. o robô está funcionando?
        const trades = (state.hist && state.hist.recent_trades) || [];
        const lastClose = Math.max(0, ...trades.map(t => t.exit_time ? new Date(t.exit_time).getTime() : 0).filter(isNum));
        const brk = l.breaker && l.breaker.active;
        const robot = !hasBot ? ['off', 'Conta só para acompanhamento: não há robô operando nela.', 'watch']
            : s.paused ? ['warn', 'Robô pausado: mantém as posições abertas e não abre operações novas.', 'paused']
            : !s.running ? ['bad', 'Robô parado.', 'stopped']
            : brk ? ['warn', 'Robô em modo defensivo: mantém as posições abertas e não começa rodadas novas.', 'defensive']
            : ['ok', 'Robô funcionando' + (lastClose ? ` · Última operação fechada há ${fmt.ago((Date.now() - lastClose) / 1000)}` : ''), 'on'];
        $('top-last').textContent = lastClose ? `fechou há ${fmt.ago((Date.now() - lastClose) / 1000)}` : '';   // status do topo
        $('sum-robot').className = 'sum-robot ' + (stale ? 'off' : robot[0]); $('sum-robot-t').textContent = (stale && hasBot ? 'Última informação recebida: ' : '') + robot[1];
        if (ORBITA) {   // centro do anel do herói: o estado do robô em poucas palavras e há quanto tempo fechou a última operação
            $('orb-robot-p').className = 'orb-robot ' + (stale ? 'off' : robot[0]); $('orb-robot').textContent = robot[1].split(/[:·.]/)[0].trim();
            $('orb-last').textContent = lastClose ? `fechou uma operação há ${fmt.ago((Date.now() - lastClose) / 1000)}` : '';
        }
        renderBotStatus(hasBot ? botStatus(s, { h, brk: l.breaker, sc: l.start_coin, credits: c, stale, staleSec: (Date.now() - liveAt) / 1000, npos: pos.length, mine: !observer }) : null,
            lastClose, activePairs().map(coinBase), pos.length);
        // 2. risco: uma frase por item visível do painel de risco, com o nível da barra dele (a casca de celular e o Kepi usam as
        // frases; a do stop vem do stopSay e leva a marca 'stop'); no quadro, o mesmo item vira rótulo e número, na cor do nível quando pede atenção
        const lv = (id) => ({ hot: 2, warn: 1 }[riskLv[id]] || 0), items = [], rows = [];
        const dd = ft.drawdown_pct, tone = (n, v) => `<span class="${['', 'warn', 'bad'][n]}">${esc(v)}</span>`;
        if (say.kind === 'off') items.push([2, `${say.head}. ${say.how}`, 'stop']);
        else if (say.kind === 'fell') items.push([stop && !stop.effective ? 2 : 1, `${say.head}. ${say.act}`, 'stop']);
        else if (stop || isNum(dd)) items.push([lv('rk-dd-m'), `${say.head}.`, 'stop']);
        if (say.kind !== 'off' && isNum(dd)) {
            rows.push(['Queda desde o maior saldo', tone(lv('rk-dd-m'), dd < 0.05 ? 'nenhuma' : fmt.pct(dd, 1, false))]);
            if (stop) rows.push(['Queda que dispara o stop', esc(stopLimit(stop))]);
        }
        if (!$('tile-liq').hidden && s.liquidation) {
            items.push([lv('rk-liq-m'), `O saldo pode cair ${fmt.pct(s.liquidation.cushion_pct, 1, false)} antes de a corretora fechar tudo à força (liquidação); abaixo de 15% é crítico.`]);
            rows.push(['Folga até a liquidação', tone(lv('rk-liq-m'), fmt.pct(s.liquidation.cushion_pct, 1, false))]);
        }
        if (pos.length) {
            items.push([lv('rk-margin-m'), `${$('rk-margin').textContent} do saldo está preso como garantia das posições; acima de 70% é crítico.`]);
            rows.push(['Margem em uso', tone(lv('rk-margin-m'), $('rk-margin').textContent)]);
        }
        items.sort((a, b) => b[0] - a[0]);   // estável: no empate vale a ordem acima (queda, liquidação, margem)
        const worst = items.length ? items[0][0] : 0;
        const level = stale ? ['off', 'Sem atualização', '?'] : !stop && !worst ? ['off', '—', '?'] : SUM_LEVELS[worst];   // sem dado do stop não há verde
        $('sum-risk').className = 'sum-fact sum-risk ' + level[0]; $('sum-level-t').textContent = level[1][0].toUpperCase() + level[1].slice(1);   // o quadro já se chama "Risco agora"
        const lines = stale ? [`Sem dados novos há ${fmt.ago((Date.now() - liveAt) / 1000)}: os números desta tela podem estar desatualizados.`]
            : !items.length ? ['Nenhuma posição aberta agora.']
            : (worst ? items.filter(i => i[0] > 0) : items.slice(0, 1)).map(i => i[1]);
        // 3. em que saldo o robô para e o que acontece lá (em qualquer cor; os textos são os do stopSay)
        if (!stale && say.kind === 'ok') rows.push(['Falta para o stop', esc(fmt.money(stop.room_usd))], ['Stop (saldo em que o robô para)', esc('≈ ' + fmt.money(stop.floor_usd))]);
        const riskSub = stale || !items.length ? lines[0]
            : say.kind === 'off' || say.kind === 'fell' ? [say.head + '.', say.act, say.how].filter(Boolean).join(' ')   // vale mesmo com outro item pior
            : say.kind === 'hit' ? `${say.head}. ${say.act}`
            : say.kind === 'ok' ? (l.stop ? 'No stop, o robô fecha todas as posições.' : 'No stop, o robô pausa e não abre operações novas.') : '';
        $('sum-lines').innerHTML = (riskSub ? `<p class="sum-sub">${esc(riskSub)}</p>` : '') + (stale ? '' : sumRows(rows));
        // 4. preciso fazer alguma coisa?
        const acts = [];
        if (stale) acts.push('Verifique sua conexão com a internet e recarregue a página.');
        // PIX a caminho: em vez de "Comprar créditos" (pagar de novo), diz que o crédito entra em minutos
        const note = creditNote(c, observer), pixOn = !observer && pixNote(c), pixWay = ', mas o seu PIX já está a caminho: o crédito entra em alguns minutos';
        if (c && c.level !== 'exempt' && (c.exhausted || c.balance <= 0) && pixOn) acts.push(`${note ? note.head : 'Seus créditos acabaram'}${pixWay} e o robô volta a abrir rodadas novas.`);
        else if (c && (c.level === 'warn' || c.level === 'bad') && pixOn && !(c.exhausted || c.balance <= 0)) acts.push(`${note ? note.head : 'Seus créditos estão ficando baixos'}${pixWay}.`);
        else if (note) acts.push(`${note.head}: veja o aviso no topo da página.`);
        else if (c && (c.level === 'warn' || c.level === 'bad')) acts.push((observer ? 'Os créditos desta conta' : 'Seus créditos') + ' estão ficando baixos' + (isNum(c.cycles_left) ? ` (cerca de ${c.cycles_left} rodadas)` : '') + '.' + (observer ? '' : ' <button type="button" class="btn btn-xs" data-buy>Comprar créditos</button>'));
        if (hasBot && s.paused) acts.push(`O robô está pausado: ${esc(h.paused_reason || 'Motivo não registrado')}. Ele só volta a abrir operações quando for retomado.`);
        else if (hasBot && !s.running) acts.push('O robô está parado. Avise o operador.');
        if (!stale && worst === 2) acts.push('Risco alto: acompanhe de perto e veja os detalhes no painel completo.');
        $('sum-act').hidden = !acts.length; $('sum-act').innerHTML = acts.map(a => `<p>${a}</p>`).join('');   // nada a fazer: a manchete já diz
        // 5. quadros (sua moeda, melhor moeda agora, últimos 7 dias) e a manchete: uma frase com o robô, o risco e a semana
        const facts = sumFacts(l, state.hist); renderSumFacts(facts);
        const verdict = stale ? ['off', 'Sem atualização', 'Os números abaixo podem estar desatualizados.']
            : !hasBot ? ['off', 'Só acompanhamento', 'Esta conta não tem robô operando: aqui você acompanha saldo, posições e resultados.']
            : !s.running ? ['bad', 'Robô parado'] : worst === 2 ? ['bad', 'Risco alto'] : s.paused ? ['warn', 'Robô pausado']
            : acts.length ? ['warn', 'Precisa da sua atenção'] : worst === 1 ? ['warn', 'Atenção ao risco'] : level[0] === 'off' ? ['off', 'Robô funcionando'] : ['ok', 'Tudo em ordem'];
        if (verdict.length < 3) {
            const wk = facts.week, said = [s.paused ? 'o robô está pausado' : !s.running ? 'o robô está parado' : brk ? 'o robô está em modo defensivo' : 'o robô está trabalhando',
                { ok: 'o risco está dentro do esperado', warn: 'o risco pede atenção', bad: 'o risco está alto' }[level[0]],
                wk && wk.trades ? `nos últimos 7 dias o resultado foi ${fmt.money(wk.net, { signed: true })}` : ''].filter(Boolean);
            const txt = said.length > 1 ? said.slice(0, -1).join(', ') + ' e ' + said[said.length - 1] : said[0];
            verdict.push(txt[0].toUpperCase() + txt.slice(1) + '.');
        }
        $('sum-card').dataset.st = verdict[0];   // cor do estado no cartão (--st no CSS)
        $('sum-verdict').className = 'sum-verdict ' + verdict[0]; $('sum-verdict-t').textContent = verdict[1]; $('sum-verdict-d').textContent = verdict[2];
        state.sum = { stale, robot: robot[2], level: level[0], lines, others: stale ? [] : items.filter(i => i[0] > 0 && !i[2]).map(i => i[1]), lastClose, verdict: verdict.slice(1) };   // a casca de celular mostra o mesmo semáforo
        if (APP) APP.render(); else if (KEPI) KEPI.web(KEPI.ctx(kepiM), $('sum-robot-t').textContent);
    }
    setInterval(() => { try { renderSummary(); } catch (err) { console.error('render do resumo falhou', err); } }, 15e3);   // "sem atualização" aparece mesmo sem chegar dado
    $('sum-act').addEventListener('click', (e) => { if (e.target.closest('[data-buy]')) $('buy-credits-btn').click(); });

    // Simples = só o Resumo (e o "Resumo de ontem"); Completo = o painel inteiro. Preferência salva por usuário neste
    // navegador; sem escolha salva, cliente começa no Simples e admin no Completo. Um link do menu que aponta para um
    // card do Dashboard (Posições) abre no Completo sem mexer na preferência.
    const VIEW_KEY = 'tradingbot-view:' + (document.body.dataset.userId || '0');
    let viewPref = document.body.dataset.role === 'admin' ? 'full' : 'simple';
    try { const v = localStorage.getItem(VIEW_KEY); if (v === 'simple' || v === 'full') viewPref = v; } catch (e) { /* storage bloqueado */ }
    function setView(v, save) {
        const was = document.body.dataset.view; document.body.dataset.view = v;
        $$('.chip[data-view-set]').forEach(b => { const on = b.dataset.viewSet === v; b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); });
        if (save) { viewPref = v; try { localStorage.setItem(VIEW_KEY, v); } catch (e) { /* storage bloqueado */ } }
        if (v === 'full' && was !== 'full') Object.values(charts).forEach(ch => ch.resize());   // canvas escondido nasce com 0px
        if (was && was !== v) renderSummary();   // Kepi aparece na Mesa simples e não na completa
    }
    $$('[data-view-set]').forEach(b => b.addEventListener('click', () => setView(b.dataset.viewSet, true)));
    if (APP) viewPref = 'full';   // a casca já separa o essencial (Início) do resto (Mais)
    setView(viewPref, false);

    // ───────── Mercado (API pública da Bitget via /api/market/<par>) ─────────
    // Par = um cartão por moeda em operação na conta (ovChartSyms, a mesma lista do gráfico da visão geral); padrão = 1º par;
    // sem moeda em operação, estado vazio (sem BTC nem lista padrão). Os cartões trazem preço, 24h e mini-gráfico (/api/market/mini) e trocam o par.
    // Velas em lightweight-charts (Chart.js não tem candlestick); funding e long/short em Chart.js. Só busca com a página visível.
    const mk = { tf: '1m', sym: null, pairs: [], g: null, timer: null, miniTimer: null, data: null, shown: null };   // shown = par+tf já desenhado (1ª vista)
    function renderMarketPairs(live) {
        const pairs = ovChartSyms(live || {}).slice(0, 12);   // máx 12: /api/market/mini
        const changed = pairs.join() !== mk.pairs.join(); mk.pairs = pairs;
        $('mk-none').hidden = pairs.length > 0; $$('[data-page="market"] > section').forEach(s => { s.hidden = !pairs.length; });
        if (!pairs.includes(mk.sym)) { mk.sym = pairs[0] || null; if (mk.sym && mk.timer) fetchMarket(); }   // moeda saiu de operação: segue a 1ª
        if (!changed) return;
        renderMini(); if (mk.miniTimer) ovFetchMini();   // moeda nova na lista: busca a cotação dela já
    }
    $('mk-pairs').addEventListener('click', (e) => {
        const b = e.target.closest('[data-sym]'); if (!b || b.dataset.sym === mk.sym) return;
        mk.sym = b.dataset.sym; $$('#mk-pairs .asset').forEach(c => { const on = c === b; c.classList.toggle('on', on); c.setAttribute('aria-selected', String(on)); });
        fetchMarket();
    });
    const big = (v) => !isNum(v) ? '—' : v >= 1e9 ? (v / 1e9).toFixed(2).replace('.', ',') + ' bi' : v >= 1e6 ? (v / 1e6).toFixed(1).replace('.', ',') + ' mi' : fmt.num(v, 0);
    function renderMarket(d) {
        mk.data = d; const t = d.ticker || {}, f = d.funding || {}, ls = d.long_short, p = palette();
        if (d.symbol !== mk.sym) return;   // resposta atrasada de outro par
        $('mk-error').hidden = true;
        const base = String(d.symbol).replace(/USDT$/, '');
        $('mk-h').firstChild.nodeValue = `${d.symbol} perpétuo`;   // só o texto: o botão "i" do título fica
        $('mk-last-l').textContent = `${d.symbol} · Último`;
        $('mk-last').textContent = fmt.price(t.last); $('mk-last').className = 'kpi-v ' + clsN(t.change_24h_pct);
        $('mk-last-s').textContent = `${fmt.pct(t.change_24h_pct)} em 24h · Vol ${big(t.volume_usdt_24h)} USDT`;
        $('mk-range').innerHTML = `<span class="neg">mín ${esc(fmt.price(t.low_24h))}</span><span class="pos">máx ${esc(fmt.price(t.high_24h))}</span>`;
        $('mk-mark').textContent = fmt.price(t.mark);
        $('mk-mark-s').textContent = `índice ${fmt.price(t.index)} · Prêmio ${fmt.pct(t.basis_pct, 3)}`;
        $('mk-funding').textContent = fmt.pct(f.rate_pct, 4); $('mk-funding').className = 'kpi-v ' + clsN(f.rate_pct);
        const left = f.next_at ? (new Date(f.next_at).getTime() - Date.now()) / 1000 : null;
        $('mk-funding-s').textContent = `${sgn(f.rate_pct) > 0 ? 'Long paga short' : sgn(f.rate_pct) < 0 ? 'Short paga long' : 'neutro'} · Próximo em ${isNum(left) && left > 0 ? fmt.clock(left) : '—'} (a cada ${f.interval_hours || 8}h)`;
        const fb = $('mk-funding-bar'); fb.firstElementChild.style.width = `${Math.min(100, Math.abs(f.rate_pct || 0) / 0.1 * 100)}%`; fb.className = 'kpi-bar ' + (sgn(f.rate_pct) < 0 ? 'fund-neg' : 'fund-pos');
        $('mk-oi').textContent = isNum(t.open_interest_btc) ? `${big(t.open_interest_btc)} ${base}` : '—';
        $('mk-oi-s').textContent = isNum(t.open_interest_usdt) ? `≈ ${big(t.open_interest_usdt)} USDT em aberto` : 'Sem dado';
        if (ls) {
            $('mk-ls').textContent = `${fmt.pct(ls.accounts_long_pct, 1, false)} long`;
            $('mk-ls-s').textContent = `razão ${fmt.num(ls.accounts_ratio, 2)} · Posições ${fmt.pct(ls.positions_long_pct, 1, false)} long (razão ${fmt.num(ls.positions_ratio, 2)})`;
            $('mk-ls-bar').firstElementChild.style.width = `${ls.accounts_long_pct || 0}%`;
        } else { $('mk-ls').textContent = '—'; $('mk-ls-s').textContent = 'Sem dado'; }
        $('mk-sub').textContent = `Bitget USDT-M · ${d.interval} · ${(d.candles || []).length} velas · Atualizado ${fmt.time(d.fetched_at)}`;
        if (!mk.g && window.LightweightCharts) mk.g = buildChart($('mk-chart'));
        if (mk.g) { const key = `${d.symbol}/${d.interval}`; chartFill(mk.g, d.candles || [], mk.shown !== key); mk.shown = key; chartLevels(mk.g, mk.sym); }
        const fh = f.history || [], fl = fh.map(h => fmt.dateTime(h.t)), fd = fh.map(h => h.rate_pct);
        $('mk-funding-sub').textContent = fh.length ? `${fh.length} liquidações · Média ${fmt.pct(sum(fd) / fd.length, 4)}` : 'Sem dado';
        const tt = baseTooltip(p);
        if (charts.mkFund) { charts.mkFund.data.labels = fl; charts.mkFund.data.datasets[0].data = fd; charts.mkFund.data.datasets[0].backgroundColor = fd.map(v => v < 0 ? p.bad : p.good); charts.mkFund.update('none'); }
        else if ($('mk-funding-chart') && typeof Chart !== 'undefined') charts.mkFund = new Chart($('mk-funding-chart'), { type: 'bar', data: { labels: fl, datasets: [{ data: fd, backgroundColor: fd.map(v => v < 0 ? p.bad : p.good), borderRadius: 2, maxBarThickness: 14 }] },
            options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false }, tooltip: { ...tt, callbacks: { label: (it) => fmt.pct(it.parsed.y, 4) } } },
                scales: { x: { ticks: { color: p.mut, font: tickFont, maxTicksLimit: 6, maxRotation: 0, autoSkipPadding: 16 }, grid: { display: false } }, y: { ticks: { color: p.mut, font: tickFont, maxTicksLimit: 5, callback: v => fmt.pct(v, 3) }, grid: { color: p.grid } } } } });
        const lh = (ls && ls.history) || [], ll = lh.map(h => fmt.dateTime(h.t)), ld = lh.map(h => h.accounts_long_pct);
        $('mk-ls-sub').textContent = lh.length ? `últimas ${lh.length} h · Agora ${fmt.pct(ld[ld.length - 1], 1, false)} das contas long` : 'Sem dado';
        if (charts.mkLs) { charts.mkLs.data.labels = ll; charts.mkLs.data.datasets[0].data = ld; charts.mkLs.update('none'); }
        else if ($('mk-ls-chart') && typeof Chart !== 'undefined') charts.mkLs = new Chart($('mk-ls-chart'), { type: 'line', data: { labels: ll, datasets: [{ data: ld, borderColor: p.ac, backgroundColor: hexa(p.ac, 0.12), fill: true, borderWidth: 2, pointRadius: 0, tension: 0.3 }] },
            options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false }, tooltip: { ...tt, callbacks: { label: (it) => `${fmt.pct(it.parsed.y, 1, false)} long` } } },
                scales: { x: { ticks: { color: p.mut, font: tickFont, maxTicksLimit: 6, maxRotation: 0, autoSkipPadding: 16 }, grid: { display: false } }, y: { ticks: { color: p.mut, font: tickFont, maxTicksLimit: 5, callback: v => fmt.pct(v, 0, false) }, grid: { color: p.grid } } } } });
    }
    async function fetchMarket() {
        try {
            if (!mk.sym) renderMarketPairs(state.live);
            if (!mk.sym) return;   // nada em operação: a página mostra o estado vazio
            const r = await fetch(`/api/market/${encodeURIComponent(mk.sym)}?interval=${mk.tf}`, { credentials: 'include' });
            const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            renderMarket(d);
        } catch (err) { console.warn('mercado BTC falhou', err); const e = $('mk-error'); e.textContent = 'Bitget não respondeu: ' + err.message; e.hidden = false; }
    }
    function marketVisible(on) {
        clearInterval(mk.timer); clearInterval(mk.miniTimer); mk.timer = mk.miniTimer = null;
        if (!on) return;
        fetchMarket(); mk.timer = setInterval(fetchMarket, 15000);
        ovFetchMini(); mk.miniTimer = setInterval(ovFetchMini, 60000);   // cotações dos cartões de moeda
    }
    $$('#mk-tf .chip').forEach(b => b.addEventListener('click', () => { mk.tf = b.dataset.tf; fetchMarket(); }));


    // ───────── Visão geral (grade da referência) ─────────
    // Mini-cards, watchlist e gráfico leem a API pública da Bitget (/api/market/mini e /api/market/<par>) só com a página
    // visível; o resto deriva do /api/live (posições, martingale, créditos) e do /api/history (trades fechados).
    const OV_ROTATE_MS = 30000, OV_ROTATE_KEY = 'tradingbot-ov-rotate';   // o gráfico alterna sozinho entre os pares do seletor
    const ov = { sym: null, tf: '1m', g: null, shown: null, req: 0, timer: null, miniTimer: null, rotTimer: null, rotate: true, miniKey: '', mini: {}, trades: [] };
    // escada da conta exibida: `martingale` (runner deste processo) ou `ladder` (conta com worker / só leitura); {} em outra estratégia
    const mgOf = (l) => (l && (l.martingale || l.ladder)) || {};
    // pares da escada; sem nenhum, os pares com posição aberta, pro seletor do gráfico não ficar vazio
    const activePairs = (l = state.live || {}) => { const mp = Object.keys(mgOf(l).pairs || {}); return mp.length ? mp : [...new Set((l.positions || []).map(p => p.symbol))]; };
    // moedas do gráfico: só as em operação na conta (pares ativos do martingale + pernas abertas + posições, as fontes dos cards de Posições abertas)
    const ovChartSyms = (l) => [...new Set([...Object.keys(mgOf(l).pairs || {}), ...(mgOf(l).legs || []).filter(x => isNum(x.quantity) && x.quantity > 0).map(x => x.symbol), ...(l.positions || []).map(p => p.symbol)])];
    const rankedPairs = () => (((state.live && state.live.sheet) || {}).ranking || []).filter(r => !r.sheet_red).map(r => r.symbol);
    // pares com posição aberta (mesmas pernas do anel, drenagem inclusa); sem posição, os pares ativos do runner. Máx 12 (planilha e /api/market/mini)
    const miniSyms = () => { const open = [...new Set((mgOf(state.live).legs || []).filter(l => isNum(l.quantity) && l.quantity > 0).map(l => l.symbol))]; return (open.length ? open : activePairs()).slice(0, 12); };
    // Filtro/ordenação das tabelas da visão geral: estado em memória por tabela, reaplicado a cada render (a tabela
    // re-renderiza a cada poll). cfg: { sort, cols: {chave: fn(row)→valor}, match: fn(row, filtro)→bool, text: fn(row)→string, render }
    const tv = { watch: { sort: null, dir: -1, f: 'active', q: '' } };   // Moedas da estratégia abre em "Ativas" (o .on do chip está no template)
    function tableView(key, rows, cfg) {
        const v = tv[key] || (tv[key] = { sort: cfg.sort, dir: -1, f: '', q: '' });
        if (!v.bound) {
            v.bound = true;
            const render = () => { v.page = 1; delete steadyIds[key]; cfg.render(); };   // filtro/busca/ordenação voltam à página 1 e reordenam
            $$('#' + key + '-filters .chip').forEach(b => b.addEventListener('click', () => { v.f = b.dataset.f; $$('#' + key + '-filters .chip').forEach(x => x.classList.toggle('on', x === b)); render(); }));
            $(key + '-q').addEventListener('input', (e) => { v.q = e.target.value.trim().toUpperCase(); render(); });
            $$('#' + key + '-table th[data-sort]').forEach(th => th.querySelector('button').addEventListener('click', () => {
                const k = th.dataset.sort;
                if (v.sort === k) v.dir *= -1; else { v.sort = k; v.dir = k === 'symbol' ? 1 : -1; }
                render();
            }));
        }
        $$('#' + key + '-table th[data-sort]').forEach(th => { if (th.dataset.sort === v.sort) th.setAttribute('aria-sort', v.dir > 0 ? 'ascending' : 'descending'); else th.removeAttribute('aria-sort'); });
        $(key + '-card').classList.toggle('filtered', !!(v.f || v.q));
        const get = cfg.cols[v.sort] || (() => null);
        const cmp = (a, b) => (a == null) - (b == null) || (typeof a === 'string' ? a.localeCompare(b) : (a - b));   // nulos sempre no fim
        return steady(key, rows.filter(r => (!v.f || cfg.match(r, v.f)) && (!v.q || cfg.text(r).includes(v.q))).sort((a, b) => cmp(get(a), get(b)) * v.dir), r => r.symbol || r);
    }
    const watchFilter = (sym, f) => { const c = (((state.live && state.live.sheet) || {}).scores || {})[sym] || {}; return f === 'active' ? ovChartSyms(state.live || {}).includes(sym) : c.color === f; };
    // corte em 8 DEPOIS do filtro por cor/busca, pra sobrar até 8 que satisfaçam; moeda em operação nunca é cortada
    const watchSyms = (v = tv.watch) => { const a = ovChartSyms(state.live || {}), r = rankedPairs(); return [...a, ...r.filter(s => !a.includes(s))].filter(s => (!v.f || watchFilter(s, v.f)) && (!v.q || coinBase(s).includes(v.q))).slice(0, Math.max(8, a.length)); };
    function renderOverview(l) {
        const s = l.summary || {};
        renderHold(l.positions || []);
        renderCtl({ ...mgOf(l), sheet: l.sheet }, s, l.credits); renderGauge(s, l.forward_test || {});
        renderOvSyms(); renderWatch();
        if (state.hist) renderPulse();   // par novo na escada entra na tabela sem esperar o próximo histórico
        const k = quoteSyms().join(); if (ov.miniTimer && k !== ov.miniKey) { ov.miniKey = k; ovFetchMini(); }
        tickerTick(false);
    }
    function renderOverviewHist(trades) { ov.trades = trades; renderActivity(); renderTact(); renderPulse(); }
    // seletor do gráfico: só as moedas em operação (sem lista padrão). Aparece em qualquer conta do martingale (deste
    // processo, com worker ou só leitura), com os níveis da escada dela; em outra estratégia, só na página Mercado.
    function renderOvSyms() {
        const syms = ovChartSyms(state.live || {}), sel = $('ov-sym');
        if (syms.join() !== Array.from(sel.options).map(o => o.value).join()) sel.innerHTML = syms.map(x => `<option value="${esc(x)}">${esc(coinBase(x))}/USDT</option>`).join('');
        $('ov-chart-card').hidden = !mgOf(state.live).legs;
        $('ov-chart-card').classList.toggle('none', !syms.length); $('ov-chart-empty').hidden = !!syms.length;   // nada em operação: aviso no lugar do gráfico
        if (!ov.sym || !syms.includes(ov.sym)) { ovSet(syms[0] || null); if (ov.timer) ovFetchChart(); }   // moeda saiu de operação: vai pra 1ª operada
        sel.value = ov.sym || ''; const c = $('ov-coin'); c.textContent = coinBase(ov.sym).slice(0, 1) || '·'; c.style.setProperty('--c', ov.sym ? coinColor(ov.sym) : 'var(--bg-elevated)');
    }
    // troca de par: invalida a resposta em voo e limpa velas/preço do par anterior; sem isso o rótulo e as linhas do par novo
    // ficavam sobre as velas do velho até a resposta chegar (ou até o próximo poll, se ela falhasse)
    function ovSet(sym) {
        ov.sym = sym; ov.shown = null; ov.req++;
        $('ov-price').textContent = $('ov-chg').textContent = '—'; $('ov-chg').className = 'big-d';
        const g = ov.g; if (!g) return;
        [g.candles, g.vol, ...g.emas].forEach(x => x.setData([])); g.lines.forEach(x => g.candles.removePriceLine(x)); g.lines = []; g.loaded = false; g.legend.hidden = true;
    }
    const ovPick = () => { ovSet($('ov-sym').value); renderOvSyms(); ovFetchChart(); };
    $('ov-sym').addEventListener('change', () => { ovRotate(false); ovPick(); });   // escolha manual desliga a rotação pra não roubar o gráfico
    function ovRotate(on) { ov.rotate = on; const b = $('ov-rotate'); b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); try { localStorage.setItem(OV_ROTATE_KEY, on ? '1' : '0'); } catch (e) { /* storage bloqueado */ } }
    $('ov-rotate').addEventListener('click', () => ovRotate(!ov.rotate));
    // no celular começa desligada (o gráfico trocava de moeda sozinho no meio da análise): só liga por escolha da pessoa
    { let saved = null; try { saved = localStorage.getItem(OV_ROTATE_KEY); } catch (e) { /* storage bloqueado */ }
      if (saved === '0' || (PHONE.matches && saved !== '1')) ovRotate(false); }
    function ovRotateTick() {   // pausa com a aba oculta, no gráfico expandido e com 1 par só
        if (!ov.rotate || document.hidden || !chart.hidden) return;
        const syms = Array.from($('ov-sym').options).map(o => o.value); if (syms.length < 2) return;
        $('ov-sym').value = syms[(syms.indexOf(ov.sym) + 1) % syms.length]; ovPick();
    }
    $$('#ov-tf .chip').forEach(b => b.addEventListener('click', () => { ov.tf = b.dataset.tf; ovFetchChart(); }));
    $('ov-expand').addEventListener('click', () => { if (ov.sym) openChart(ov.sym); });
    async function ovFetchChart() {
        if (!ov.sym || $('ov-chart-card').hidden) return;   // card oculto: não gasta chamada na corretora
        const req = ++ov.req;   // só a última requisição desenha: resposta lenta de outro par/timeframe é descartada
        try {
            const r = await fetch(`/api/market/${encodeURIComponent(ov.sym)}?interval=${ov.tf}`, { credentials: 'include' });
            const d = await r.json(); if (req !== ov.req) return;
            if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            $('ov-chart-error').hidden = true;
            const t = d.ticker || {};
            $('ov-price').textContent = fmt.price(t.last); $('ov-chg').textContent = isNum(t.change_24h_pct) ? `${sgn(t.change_24h_pct) >= 0 ? '↗' : '↘'} ${fmt.pct(t.change_24h_pct)} (24h)` : '—'; $('ov-chg').className = 'big-d ' + clsN(t.change_24h_pct);
            if (!ov.g && window.LightweightCharts) ov.g = buildChart($('ov-chart'));
            if (ov.g) { const key = `${d.symbol}/${d.interval}`; chartFill(ov.g, d.candles || [], ov.shown !== key); ov.shown = key; chartLevels(ov.g, ov.sym); }
        } catch (err) { if (req !== ov.req) return; const e = $('ov-chart-error'); e.textContent = 'Bitget não respondeu: ' + err.message; e.hidden = false; }
    }
    // cotações do topo e dos cartões: moedas da conta, da estratégia e do Mercado + BTC (faixa de cotações e selo de tendência)
    function quoteSyms() { return [...new Set([...miniSyms(), ...watchSyms(), ...mk.pairs, 'BTCUSDT', ...watchSyms({})])]; }   // {} = sem filtro: a faixa não encolhe e "Todas" abre já com preço
    async function ovFetchMini() {
        const syms = quoteSyms();
        try {
            const r = await fetch(`/api/market/mini?symbols=${encodeURIComponent(syms.join(','))}`, { credentials: 'include' });
            const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            ov.mini = d.symbols || {}; renderMini(); renderWatch(); renderTicker(); renderTrend(d.btc_trend, d.market_read);
        } catch (err) { console.warn('mini mercado falhou', err); }
    }
    // selo "Tendência do mercado" do topo: a regra (alta/queda/lateral) mora no servidor (market.classify_trend); só informativo.
    // A leitura da IA (ai/market_read.py) vai num balão ao clicar, sempre como texto (vem de manchetes de terceiros).
    function renderTrend(t, read) {
        const el = $('btc-trend'), lbl = { alta: ['up', 'BTC em alta'], queda: ['down', 'BTC em queda'], lateral: ['', 'BTC lateral'] }[t && t.trend];
        el.hidden = !lbl; if (!lbl) { $('btc-read').hidden = true; return; }
        el.className = 'chip trend ' + lbl[0];
        el.innerHTML = `<b>${lbl[1]}</b><span class="trend-n">1h ${esc(fmt.pct(t.change_1h_pct))}</span><span class="trend-n">24h ${esc(fmt.pct(t.change_24h_pct))}</span>${read ? '<span class="trend-ai">IA</span>' : ''}`;
        const ok = !!(read && read.resumo), mins = ok ? Math.max(0, Math.round((Date.now() - Date.parse(read.at)) / 60000)) : 0;
        el.title = `${lbl[1]} · 1h ${fmt.pct(t.change_1h_pct)} · 24h ${fmt.pct(t.change_24h_pct)}\n` + (ok ? `Leitura da IA: ${read.resumo}` : 'Tendência do mercado pelo BTC (clique para a regra)');   // 1h/24h somem do selo no topo estreito
        el.setAttribute('aria-label', `Tendência do mercado: ${lbl[1]}${ok ? '. Leitura da IA disponível' : ''}`);
        $('btc-read').querySelector('.trend-pop-h').hidden = $('btc-read-text').hidden = $('btc-read-at').hidden = !ok;
        if (!ok) return;
        const b = $('btc-read-bias'); b.textContent = `Viés ${read.bias}`; b.className = { alta: 'pos', queda: 'neg' }[read.bias] || '';
        $('btc-read-text').textContent = read.resumo;
        $('btc-read-at').textContent = `Manchetes de cripto + tendência do BTC · atualizado ${mins < 1 ? 'agora' : `há ${mins} min`}`;
    }
    function trendPop(on) {
        const pop = $('btc-read'), chip = $('btc-trend'); pop.hidden = !on; chip.setAttribute('aria-expanded', String(on)); if (!on) return;
        const top = pop.offsetParent.getBoundingClientRect(), x = chip.getBoundingClientRect().left - top.left;
        pop.style.left = Math.max(12, Math.min(x, top.width - pop.offsetWidth - 12)) + 'px';   // alinhado ao selo, sem vazar da tela
    }
    $('btc-trend').addEventListener('click', (e) => { e.stopPropagation(); trendPop($('btc-read').hidden); });
    document.addEventListener('click', (e) => { if (!$('btc-read').hidden && !$('btc-read').contains(e.target)) trendPop(false); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('btc-read').hidden) trendPop(false); });
    function ovVisible(on) {
        clearInterval(ov.timer); clearInterval(ov.miniTimer); clearInterval(ov.rotTimer); ov.timer = ov.miniTimer = ov.rotTimer = null;
        if (!on) return;
        renderOvSyms(); ovFetchChart(); ovFetchMini();
        ov.timer = setInterval(ovFetchChart, 15000); ov.miniTimer = setInterval(ovFetchMini, 60000); ov.rotTimer = setInterval(ovRotateTick, OV_ROTATE_MS);
    }
    // Faixa de cotações do topo (todas as páginas): os mesmos pares e dados do /api/market/mini (posições, moedas da
    // estratégia e BTC). Duas cópias da lista para o letreiro rodar sem emenda; a 2ª é aria-hidden.
    function renderTicker() {
        const syms = quoteSyms().filter(x => ov.mini[x] && isNum(ov.mini[x].last));
        $('ticker').hidden = !syms.length; if (!syms.length) return;
        const run = syms.map(x => { const ch = ov.mini[x].change_24h_pct; return `<span class="tk"><b>${esc(coinBase(x))}</b> ${esc(fmt.price(ov.mini[x].last))} <span class="${clsN(ch)}">${esc(fmt.pct(ch))}</span></span>`; }).join('');
        $('ticker-track').innerHTML = `<span class="tk-run">${run}</span><span class="tk-run" aria-hidden="true">${run}</span>`;
    }
    // fora do Início e do Mercado (que têm timer próprio) o topo ainda precisa das cotações: 1 busca por minuto, e já na
    // primeira leitura da conta ou quando a lista de pares muda
    let tickKey = '';
    function tickerTick(force) {
        if (ov.miniTimer || mk.miniTimer || !state.live) return;
        const k = quoteSyms().join(); if (force || k !== tickKey) { tickKey = k; ovFetchMini(); }
    }
    setInterval(() => tickerTick(true), 60000);
    const dropCharts = (prefix) => Object.keys(charts).filter(k => k.startsWith(prefix)).forEach(k => { charts[k].destroy(); delete charts[k]; });
    const spark24 = (sym) => ((ov.mini[sym] || {}).spark || []).slice(-6);   // velas 4h: 6 pontos = 24h
    // Cartões de moeda da página Mercado: um botão por par (mk.pairs), o selecionado marcado; clicar troca o par da página
    function renderMini() {
        const syms = mk.pairs, p = palette(), box = $('mk-pairs'); dropCharts('mini-spark-'); box.hidden = !syms.length;
        box.innerHTML = syms.map(sym => { const q = ov.mini[sym] || {}, ch = q.change_24h_pct, on = sym === mk.sym;
            return `<button type="button" class="asset${on ? ' on' : ''}" role="tab" data-sym="${esc(sym)}" aria-selected="${on}" title="${esc(coinBase(sym))}: preço agora e variação em 24 h">${coinAvatar(sym)}<span class="asset-n"><b>${esc(coinBase(sym))}</b></span><span class="asset-v"><b>${fmt.price(q.last)}</b><small class="${clsN(ch)}">${isNum(ch) ? `${sgn(ch) >= 0 ? '↗' : '↘'} ${fmt.pct(ch)}` : '—'}</small></span><span class="wspark"><canvas id="mini-spark-${esc(coinBase(sym))}"></canvas></span></button>`; }).join('');
        syms.forEach(sym => sparkline(`mini-spark-${coinBase(sym)}`, spark24(sym), sgn((ov.mini[sym] || {}).change_24h_pct) < 0 ? p.bad : p.good));
    }
    function renderWatch() {
        const act = ovChartSyms(state.live || {}), p = palette(), scores = ((state.live && state.live.sheet) || {}).scores || {}, cl = { green: 'l', yellow: 'w', red: 's' };
        const tb = $('watch-table').querySelector('tbody');
        const syms = tableView('watch', watchSyms(), { sort: null, render: renderWatch, match: () => true, text: () => '',   // filtro/busca já aplicados em watchSyms (antes do corte)
            cols: { symbol: s => coinBase(s), last: s => (ov.mini[s] || {}).last, change: s => (ov.mini[s] || {}).change_24h_pct, star: s => (act.includes(s) ? 1 : 0) } });
        dropCharts('watch-spark-');
        const none = tv.watch.f !== 'active' ? '' : (tv.watch.q ? 'Nenhuma moeda ativa com esse nome.' : 'Nenhuma moeda em operação agora.') + ' Veja a lista completa em Todas.';
        if (!syms.length) { tb.innerHTML = `<tr><td colspan="6" class="empty sans">${none || ($('watch-card').classList.contains('filtered') ? 'Nenhuma moeda com esse filtro.' : 'Sem moedas na estratégia.')}</td></tr>`; return; }
        tb.innerHTML = syms.map((sym, i) => { const q = ov.mini[sym] || {}, sc = scores[sym] || {}, ch = q.change_24h_pct;
            return `<tr><td class="idx">${i + 1}</td><td class="sans">${coinCell(sym, `USDT perp`)} <span class="side mini ${cl[sc.color] || 'u'}" title="score da estratégia">${esc(sc.color === 'green' ? 'verde' : sc.color === 'yellow' ? 'amarelo' : sc.color === 'red' ? 'vermelho' : '—')}</span></td><td class="r">${fmt.price(q.last)}</td><td class="r ${clsN(ch)}">${fmt.pct(ch)}</td><td><span class="wspark"><canvas id="watch-spark-${esc(coinBase(sym))}"></canvas></span></td><td class="r"><span class="star${act.includes(sym) ? ' on' : ''}" title="${act.includes(sym) ? 'em operação' : 'fora de operação'}">${act.includes(sym) ? '★' : '☆'}</span></td></tr>`; }).join('');
        syms.forEach(sym => { const sp = (ov.mini[sym] || {}).spark || []; sparkline(`watch-spark-${coinBase(sym)}`, sp, sp.length > 1 && sp[sp.length - 1] < sp[0] ? p.bad : p.good); });
    }
    // valor redondo da faixa (1ª ordem, stop) na moeda principal: "$24" ou "R$ 130"
    const money0 = (v) => (fmt.curSym() === 'R$' ? 'R$ ' : '$') + fmt.num(fmt.cur(v), 0);
    // Controle rápido: estado dos botões (os handlers são os mesmos data-action), ciclos novos e parâmetros da faixa
    function renderCtl(m, s, credits) {
        const prm = m.params || {}, sheet = m.sheet || {}, row = sheet.rows && sheet.current != null ? sheet.rows[sheet.current] : null;
        const cycles = !s.paused && !(credits && credits.notice === 'blocked') && !((state.live && state.live.breaker) || {}).active;
        $('ctl-cycles').innerHTML = `<i class="tg${cycles ? ' on' : ''}" aria-hidden="true"></i>${cycles ? 'ligado' : 'desligado'}`; $('ctl-cycles').className = cycles ? 'pos' : 'neg';
        $('ctl-lev').textContent = isNum(prm.leverage) ? `${prm.leverage}×` : '—';
        $('ctl-first').textContent = isNum(prm.first_order_usdt) ? `${money0(prm.first_order_usdt)}${prm.double_first ? ' ×2' : ''}` : '—';
        const st = state.live && state.live.stop, noStop = !!st && !st.effective; $('ctl-stop').textContent = noStop ? 'Sem efeito' : fmt.money(st && st.floor_usd); $('ctl-stop').className = noStop ? 'neg' : '';
        $('ctl-band').textContent = row ? `${fmt.flat(row[1])} USDT` : 'Abaixo da 1ª';
        $('ctl-close').disabled = !(state.live && (state.live.positions || []).length);
    }
    // Saúde: quanto o saldo pode cair até o stop (0–100% do arco = 0–50% do saldo), rótulo por faixa
    function renderGauge(s, ft) {
        const stop = state.live && state.live.stop, noStop = !!stop && !stop.effective, room = stopRoom(stop, s.last_balance), k = noStop ? 1 : isNum(room) ? Math.max(0, Math.min(1, room / 50)) : 0, say = stopSay(state.live || {});
        const st = ORBITA ? orbitGauge(stop) : noStop ? 'bad' : !isNum(room) ? '' : room < 5 ? 'bad' : room < 20 ? 'warn' : '';
        if (!ORBITA) $('gauge-arc').style.strokeDashoffset = String(251.3 * (1 - k));
        $('gauge-arc').className.baseVal = 'g-val ' + st;
        $('gauge-v').textContent = isNum(room) ? fmt.pct(room, 1, false) : '—';
        $('gauge-l').textContent = say.kind === 'fell' || noStop ? say.tag : !isNum(room) ? '—' : say.tag || ORB_LABEL[st]; $('gauge-l').className = say.kind === 'fell' && !noStop ? 'warn' : st;
        const peak = stop && isNum(stop.peak_usd) ? stop.peak_usd : ft.peak_equity;   // na Órbita o stop está na ponta do anel e o que falta, na linha de risco ao lado
        $('gauge-legend').innerHTML = [!ORBITA && ['var(--good)', 'Faltam para o stop', fmt.money(stop && isNum(stop.room_usd) ? Math.max(0, stop.room_usd) : null)], ['var(--accent)', 'Maior saldo', fmt.money(peak)], !ORBITA && ['var(--bad)', 'Stop', noStop ? 'Sem efeito' : fmt.money(stop && stop.floor_usd)]].filter(Boolean)
            .map(([c, l, v]) => `<li><i style="--c:${c}"></i>${l}<b>${esc(v)}</b></li>`).join('');
    }
    // Órbita: o anel do herói vai de -135° (pico) a +135° (stop de portfólio); o satélite marca o saldo de agora no caminho
    // pico → stop e o arco preenchido é a queda já consumida (pico → satélite), na cor do nível de risco.
    const ORB_C = 170, ORB_R = 150;
    const orbPt = (a) => [ORB_C + ORB_R * Math.sin(a * Math.PI / 180), ORB_C - ORB_R * Math.cos(a * Math.PI / 180)];
    const orbFrac = (peak, stop, eq) => [peak, stop, eq].every(isNum) && peak > stop ? Math.max(0, Math.min(1, (peak - eq) / (peak - stop))) : 0;
    const orbLevel = (f) => f >= 0.8 ? 'bad' : f >= 0.5 ? 'warn' : '';   // mesmos limiares da régua de risco da Mesa (queda ÷ limite)
    const ORB_LABEL = { '': 'Dentro do esperado', warn: 'Atenção', bad: 'Perto do stop' };
    function orbitGauge(stop) {
        const noStop = !!stop && !stop.effective, eq = ((state.live && state.live.summary) || {}).last_balance;   // sem stop efetivo: anel inteiro vermelho e sem satélite, não há caminho até um stop
        const f = noStop ? 1 : stop ? orbFrac(stop.peak_usd, stop.floor_usd, eq) : 0, a = -135 + 270 * f, [x0, y0] = orbPt(a), [xp, yp] = orbPt(-135);
        $('gauge-arc').setAttribute('d', f > 0 ? `M${xp.toFixed(1)} ${yp.toFixed(1)}A${ORB_R} ${ORB_R} 0 ${a + 135 > 180 ? 1 : 0} 1 ${x0.toFixed(1)} ${y0.toFixed(1)}` : '');
        ['orb-sat', 'orb-sat-h'].forEach(id => { $(id).setAttribute('cx', x0.toFixed(1)); $(id).setAttribute('cy', y0.toFixed(1)); $(id).style.display = noStop || !stop ? 'none' : ''; });   // sem dado do stop: sem satélite, para não afirmar que está no pico
        $('orb-stop').textContent = noStop ? 'Stop sem efeito' : `Stop ${fmt.money(stop && stop.floor_usd)}`;
        return orbLevel(f);
    }
    const dayKey = (iso) => { const d = fmt._tz(iso); return d ? d.toISOString().slice(0, 10) : null; };
    const lastDays = (n) => { const out = []; for (let i = n - 1; i >= 0; i--) { const d = fmt._tz(new Date(Date.now() - i * 864e5).toISOString()); out.push(d.toISOString().slice(0, 10)); } return out; };
    // valor da célula do Pulso na moeda principal, sem o símbolo (cabe na célula; a moeda vai no subtítulo)
    const pulseNum = (v) => { const c = fmt.cur(v), z = sgn(c, 2); return (z < 0 ? '−' : z > 0 ? '+' : '') + fmt.num(Math.abs(c), 2); };
    // Pulso: P&L líquido por dia (7) × par (até 12) em tabela; fundo da célula ∝ |P&L| (verde/vermelho), linha de total.
    function renderPulse() {
        const days = lastDays(7), byPair = {};
        for (const t of ov.trades) { const k = dayKey(t.exit_time); if (!k || !days.includes(k)) continue; const b = byPair[t.symbol] || (byPair[t.symbol] = {}); b[k] = (b[k] || 0) + (t.pnl_net || 0); }
        const pairs = accountHasBot() ? [...new Set([...activePairs(), ...Object.keys(byPair)])].slice(0, 12) : [];   // sem robô não há histórico: zeros seriam falsos
        const mx = Math.max(0.01, ...pairs.flatMap(p => days.map(d => Math.abs((byPair[p] || {})[d] || 0))));
        const cell = (v, tip) => { const has = isNum(v) && sgn(fmt.cur(v), 2) !== 0;
            return `<td class="${has ? cls(v) : 'z'}" style="--k:${has ? (0.12 + 0.6 * Math.abs(v) / mx).toFixed(2) : 0}" title="${esc(tip)}: ${has ? fmt.money(v, { signed: true }) : 'sem operação'}">${has ? pulseNum(v) : '0,00'}</td>`; };
        const head = days.map((d, i) => `<th scope="col">${i === days.length - 1 ? 'Hoje' : esc(fmt.day(d).slice(0, 5))}</th>`).join('');
        const body = pairs.map(p => `<tr><th scope="row">${esc(coinBase(p))}</th>${days.map(d => cell((byPair[p] || {})[d], `${coinBase(p)} ${fmt.day(d)}`)).join('')}</tr>`).join('');
        const tot = days.map(d => sum(pairs.map(p => (byPair[p] || {})[d] || 0)));
        $('pulse').innerHTML = pairs.length ? `<table class="pulse-t"><thead><tr><th><span class="sr-only">Par</span></th>${head}</tr></thead><tbody>${body}</tbody>
            <tfoot><tr><th scope="row">Total</th>${tot.map(v => `<td class="${cls(v)}">${pulseNum(v)}</td>`).join('')}</tr></tfoot></table>`
            : `<span class="empty">${accountHasBot() ? 'Sem operações nos últimos 7 dias.' : 'Sem histórico: esta conta não tem robô.'}</span>`;
        $('pulse-cs').textContent = `P&L por dia e par, em ${fmt.curSym()}`;
    }
    // Posições (conta sem snapshot do martingale): UM lugar só, uma linha por PAR. LONG e SHORT do mesmo par viram
    // "hedge" com o resultado líquido; o clique abre as pernas alinhadas às mesmas colunas, com contratos, entrada, marca
    // e margem. ROE (resultado ÷ margem) e variação do preço são números diferentes da mesma perna: cada um tem rótulo.
    const holdOpen = new Set();
    const ageH = (p) => p.entry_time ? (Date.now() - new Date(p.entry_time).getTime()) / 36e5 : null;
    function renderHold(pos) {
        const tb = $('hold-table').querySelector('tbody'), total = sum(pos.map(p => p.notional).filter(isNum));
        const unreal = pos.map(p => p.unrealized_pnl_usd).filter(isNum), nPairs = new Set(pos.map(p => p.symbol)).size;
        $('hold-count').textContent = pos.length ? `${pos.length} ${pos.length === 1 ? 'posição' : 'posições'} em ${nPairs} ${nPairs === 1 ? 'par' : 'pares'}` : 'Nenhuma posição';
        $('hold-total-w').hidden = !pos.length;
        const ht = $('hold-total'); ht.textContent = unreal.length ? fmt.money(sum(unreal), { signed: true }) : '—'; ht.className = unreal.length ? cls(sum(unreal)) : '';
        // Stop/alvo por posição só aparecem quando alguma posição tem; sem nenhum, um aviso único no topo em vez de
        // "stop —" e "TP —" repetidos em toda linha.
        const hasLevels = (p) => p.custom_stop_loss > 0 || p.custom_take_profit > 0, note = $('hold-note');
        note.hidden = !pos.length || pos.some(hasLevels);
        if (!note.hidden) note.textContent = pos.some(p => /martingale/.test(p.strategy_type || ''))
            ? 'Nenhuma posição tem stop ou alvo próprio: nesta estratégia o robô decide a saída de cada posição, e a proteção é o stop da conta inteira.'
            : 'Nenhuma posição aberta tem stop ou alvo registrado.';
        const sideF = (tv.hold || {}).f || '';   // chip LONG/SHORT filtra as pernas ANTES de agrupar (a busca é por par, no tableView)
        const byPair = new Map();
        for (const p of pos) { if (sideF && p.side !== sideF) continue; (byPair.get(p.symbol) || byPair.set(p.symbol, []).get(p.symbol)).push(p); }
        const groups = [...byPair].map(([symbol, legs]) => {
            const nums = (k) => legs.map(l => l[k]).filter(isNum), pnl = nums('unrealized_pnl_usd'), mg = nums('margin_usd'), ages = legs.map(ageH).filter(isNum);
            const g = { symbol, legs: legs.slice().sort((a, b) => (a.side === 'LONG' ? 0 : 1) - (b.side === 'LONG' ? 0 : 1)), pnl: pnl.length ? sum(pnl) : null,
                notional: sum(nums('notional')), margin: mg.length ? sum(mg) : null, age: ages.length ? Math.max(...ages) : null };
            // ROE do par = resultado líquido sobre a margem das pernas (uma perna só: o ROE que a corretora informa)
            g.roe = legs.length === 1 && isNum(legs[0].roe_percent) ? legs[0].roe_percent : (isNum(g.pnl) && g.margin > 0 ? g.pnl / g.margin * 100 : null);
            return g;
        });
        const rows = tableView('hold', groups, { sort: 'notional', render: () => renderHold(((state.live || {}).positions) || []), match: () => true, text: g => coinBase(g.symbol),
            cols: { symbol: g => coinBase(g.symbol), pnl: g => g.pnl, roe: g => g.roe, notional: g => g.notional, age: g => g.age } });
        const pages = Math.ceil(rows.length / POS_PAGE_SIZE), v = tv.hold, page = v.page = Math.max(1, Math.min(v.page || 1, pages)), start = (page - 1) * POS_PAGE_SIZE;   // clamp: par fechado some → cai pra última página válida
        $('hold-pager').hidden = pages <= 1; $('hold-prev').disabled = page <= 1; $('hold-next').disabled = page >= pages;
        $('hold-page').textContent = `${start + 1}–${Math.min(start + POS_PAGE_SIZE, rows.length)} de ${rows.length}`;
        if (!rows.length) { tb.innerHTML = `<tr><td colspan="8" class="empty sans">${pos.length ? 'Nenhuma posição com esse filtro.' : 'Sem posições abertas.'}</td></tr>`; return; }
        const alloc = (n) => { const pct = total > 0 && isNum(n) ? n / total * 100 : 0; return `<span class="abar"><i style="width:${pct.toFixed(0)}%"></i></span>${fmt.pct(pct, 0, false)}`; };
        const sideTag = (s) => `<span class="side ${s === 'LONG' ? 'l' : 's'}">${esc(s)}</span>`;
        const legRow = (p) => {
            const det = [`${fmt.price(p.quantity)} contratos`, `entrada ${fmt.price(p.entry_price)}`,
                `marca ${fmt.price(p.mark_price)}${isNum(p.unrealized_pnl_percent) ? ` <span class="${clsN(p.unrealized_pnl_percent)}">(preço ${fmt.pct(p.unrealized_pnl_percent)})</span>` : ''}`,
                p.custom_stop_loss > 0 ? `stop ${fmt.price(p.custom_stop_loss)}` : '', p.custom_take_profit > 0 ? `alvo ${fmt.price(p.custom_take_profit)}` : '',
                isNum(p.risk_usd) ? `risco ${fmt.money(p.risk_usd)}${isNum(p.r_now) ? ` (${fmt.r(p.r_now)})` : ''}` : ''].filter(Boolean).map(t => `<span>${t}</span>`).join(' · ');
            // posição Donchian: régua stop/entrada/canal e a linha de perpétuo numa linha extra
            const extra = p.strategy_type === 'donchian_4h' && ruler(p) ? `<tr class="hold-leg hold-ruler"><td colspan="8">${ruler(p)}${futLine(p)}</td></tr>` : '';
            return `<tr class="hold-leg"><td class="sans"><span class="hold-leg-id">${sideTag(p.side)}${isNum(p.leverage) ? `<small>${p.leverage}×</small>` : ''}</span></td>
                <td class="sans hold-det">${det}</td>
                <td class="r ${cls(p.unrealized_pnl_usd)}" data-l="Resultado">${fmt.money(p.unrealized_pnl_usd, { signed: true })}</td>
                <td class="r ${clsN(p.roe_percent)}" data-l="Retorno">${fmt.pct(p.roe_percent, 1)}</td>
                <td class="r" data-l="Valor">${fmt.money(p.notional)}<small class="sub">margem ${fmt.money(p.margin_usd)}</small></td>
                <td>${alloc(p.notional)}</td><td class="r">${fmt.dur(ageH(p))}</td><td class="r">${closeCell(p)}</td></tr>${extra}`;
        };
        const blk = blockedCoins();
        tb.innerHTML = rows.slice(start, start + POS_PAGE_SIZE).map(g => {
            const open = holdOpen.has(g.symbol), hedge = g.legs.length > 1, lev = [...new Set(g.legs.map(l => l.leverage).filter(isNum))];
            return `<tr class="hold-g${open ? ' open' : ''}" data-hold="${esc(g.symbol)}">
                <td class="sans"><span class="cell-coin">${coinAvatar(g.symbol)}<span><button type="button" class="sym-btn" data-chart="${esc(g.symbol)}" title="Abrir o gráfico de ${esc(coinBase(g.symbol))}">${esc(coinBase(g.symbol))}</button><small>USDT perp${lev.length === 1 ? ` · ${lev[0]}×` : ''}${blk.has(coinBase(g.symbol)) ? ' · <span class="blk" title="Você bloqueou esta moeda: o robô não aumenta esta posição e ela fecha no alvo">bloqueada</span>' : ''}</small></span></span></td>
                <td class="sans">${hedge ? '<span class="side u">hedge</span> <small class="sub-i">LONG + SHORT</small>' : sideTag(g.legs[0].side)}</td>
                <td class="r ${cls(g.pnl)}" data-l="Resultado">${fmt.money(g.pnl, { signed: true })}${hedge ? '<small class="sub">líquido</small>' : ''}</td>
                <td class="r ${clsN(g.roe)}" data-l="Retorno">${fmt.pct(g.roe, 1)}</td>
                <td class="r" data-l="Valor">${fmt.money(g.notional)}</td>
                <td>${alloc(g.notional)}</td><td class="r">${fmt.dur(g.age)}</td>
                <td class="r"><button type="button" class="hold-tgl" aria-expanded="${open}" aria-label="${open ? 'Recolher' : 'Ver'} detalhes de ${esc(coinBase(g.symbol))}" title="${open ? 'Recolher' : 'Ver contratos, entrada, marca e margem'}"></button></td></tr>${open ? g.legs.map(legRow).join('') : ''}`;
        }).join('');
    }
    // paginação só re-renderiza o array em memória (sem fetch)
    const holdPage = d => { tv.hold.page = (tv.hold.page || 1) + d; renderHold(((state.live || {}).positions) || []); };
    $('hold-prev').addEventListener('click', () => holdPage(-1)); $('hold-next').addEventListener('click', () => holdPage(1));
    // clique na linha do par abre/fecha as pernas (botões internos, gráfico e Fechar, não alternam)
    $('hold-table').addEventListener('click', (e) => {
        if (e.target.closest('.pr-close, [data-chart]')) return;
        const row = e.target.closest('tr[data-hold]'); if (!row) return;
        const k = row.dataset.hold; if (holdOpen.has(k)) holdOpen.delete(k); else holdOpen.add(k);
        renderHold(((state.live || {}).positions) || []);
        const b = Array.from($('hold-table').querySelectorAll('tr[data-hold]')).find(r => r.dataset.hold === k); if (b) b.querySelector('.hold-tgl').focus({ preventScroll: true });
    });
    // Drenar/Manter (dono da conta, card das escadas): POST /api/control/drain com CSRF; o snapshot seguinte traz `draining` atualizado
    // Texto da confirmação (formModal). Em Cancelar a troca, o botão de sair é "Voltar": dois "Cancelar" confundiriam.
    function drainAsk(m, sym, on) {
        const c = coinBase(sym), sw = swapOf(m, sym), to = sw && coinBase(sw.to);
        if (on) return { title: `Drenar ${c}?`, submit: `Drenar ${c}`, body: `<ul class="ask-l">
            <li><b>Agora</b>${esc(c)} não fecha na hora: o que está aberto segue com os próximos degraus e fecha no alvo. Até lá, ainda pode dar prejuízo.</li>
            <li><b>Quando fechar</b>Entra a melhor moeda do ranking. Para escolher qual, use Trocar.</li>
            <li><b>Depois</b>${esc(c)} fica de fora por algumas horas e pode voltar. Para não voltar, bloqueie na página Moedas, só depois que ela fechar.</li></ul>` };
        if (!sw) return { title: `Manter ${c}?`, submit: `Manter ${c}`, hint: `${esc(c)} deixa de ser drenada e volta a operar normalmente, com rodadas novas.${(m.rotation || {}).coin === sym ? ' A troca automática só volta a olhar para ela depois de 6 horas.' : ''}` };
        return { title: `Cancelar a troca por ${to}?`, submit: 'Cancelar troca', cancel: 'Voltar', hint: sym in (m.pairs || {}) ? `${esc(c)} volta a operar normalmente, com rodadas novas, e ${esc(to)} não entra mais no lugar dela.`
            : `${esc(c)} já fechou. A vaga deixa de esperar ${esc(to)}, e o robô escolhe a próxima moeda pelo ranking.` };
    }
    const onDrain = async (e) => {
        const btn = e.target.closest('[data-drain]'); if (!btn) return;
        const sym = btn.dataset.drain, on = btn.dataset.on === '1';
        if (await formModal({ ...drainAsk(mgOf(state.live), sym, on), onSubmit: () => apiPost('/api/control/drain', { symbol: sym, on }) })) reqRefresh();   // a recusa do servidor aparece no próprio modal
    };
    // Trocar: lista das moedas que o robô pode operar nesta conta (a mesma da moeda inicial), da melhor para a pior do ranking
    const onSwap = async (e) => {
        const btn = e.target.closest('[data-swap]'); if (!btn) return;
        const sym = btn.dataset.swap, from = coinBase(sym), m = mgOf(state.live), sw = swapOf(m, sym), id = accountId() || document.body.dataset.accountId;
        btn.disabled = true;
        let d;
        try { d = await fetch(`/api/accounts/${encodeURIComponent(id)}/start_coins`, { credentials: 'include' }).then(r => r.json()); }
        catch (err) { d = { ok: false, error: err.message }; }
        btn.disabled = false;
        if (!d || !d.ok) return formModal({ title: `Trocar ${from}`, hint: esc((d && d.error) || 'Não deu para carregar as moedas.') });
        const taken = new Set([from, ...Object.keys(m.pairs || {}).map(coinBase), ...(m.swaps || []).filter(x => x.from !== sym && x.to !== sym).flatMap(x => [x.from, x.to]).map(coinBase)]);
        const coins = d.coins.filter(c => !taken.has(c.coin)).sort((a, b) => (a.rank || 1e9) - (b.rank || 1e9));
        if (!coins.length) return formModal({ title: `Trocar ${from}`, hint: 'Não há outra moeda liberada para esta conta. Libere moedas na página Moedas.' });
        const closed = !(sym in (m.pairs || {}));
        const ok = await formModal({ title: `Trocar ${from} por qual moeda?`, body: coinPicker(coins, 'radio', new Set(sw ? [coinBase(sw.to)] : [])), submit: 'Confirmar troca',
            hint: closed ? `${esc(from)} já fechou: a moeda escolhida entra na vaga em seguida.`
                : `<b>${esc(from)} não é fechada agora:</b> ela segue com os degraus até fechar no alvo, e só então a moeda escolhida entra. Até lá, ${esc(from)} ainda pode dar prejuízo se o preço for contra. Depois de entrar, a moeda nova segue as regras de sempre, e o ranking pode trocá-la.`,
            onSubmit: (v) => { if (!v.sc) throw new Error('Escolha uma moeda.'); return apiPost('/api/control/swap', { symbol: sym, to: v.sc }); } });
        if (ok) reqRefresh();
    };
    for (const id of ['mg-list', 'legs-swap']) { $(id).addEventListener('click', onDrain); $(id).addEventListener('click', onSwap); }
    // Atividade recente: 6 últimos eventos entre trades fechados, cobranças de crédito e PIX em aberto (recarga fica no extrato)
    function renderActivity() {
        const ev = ov.trades.filter(t => t.exit_time).map(t => ({ ts: t.exit_time, ic: cls(t.pnl_net) === 'neg' ? '↘' : '↗', k: cls(t.pnl_net), title: `Fechou ${coinBase(t.symbol)} ${t.side}`, sym: coinBase(t.symbol), side: t.side, sub: fmt.dateTime(t.exit_time), v: fmt.money(t.pnl_net, { signed: true }), vk: cls(t.pnl_net), pill: ['ok', 'Concluído'] }));
        const cr = (state.live && state.live.credits) || {};
        for (const e of cr.ledger || []) if (e.kind !== 'topup') ev.push({ ts: e.ts, ic: '$', k: 'ac', title: 'Cobrança de créditos', sub: fmt.dateTime(e.ts), v: `−${fmt.money(Math.abs(e.amount || 0))}`, vk: cls(-Math.abs(e.amount || 0)), pill: ['ok', 'Concluído'] });
        for (const c of cr.pending_charges || []) ev.push({ ts: c.ts, ic: '$', k: 'ac', title: c.status === 'paid_pending_fx' ? 'PIX recebido: crédito em minutos' : 'PIX aguardando pagamento', sub: fmt.dateTime(c.ts), v: fmtBrl(c.amount_brl || 0), vk: '', pill: c.status === 'paid_pending_fx' ? ['ok', 'Creditando'] : ['pend', 'Pendente'] });
        ev.sort((a, b) => new Date(b.ts) - new Date(a.ts));
        // fita (Mesa): há quanto tempo | par (ou o evento) | lado | valor; o título completo e a data ficam no title da linha
        $('act-list').innerHTML = ev.slice(0, 8).map(e => `<li title="${esc(e.title)} · ${esc(e.sub)}${e.pill[0] === 'pend' ? ' · ' + e.pill[1] : ''}"><time class="act-ago" datetime="${esc(e.ts)}">há ${esc(fmt.ago((Date.now() - new Date(e.ts).getTime()) / 1000))}</time><span class="act-t"><b>${esc(e.sym || e.title)}</b>${e.side ? `<span class="side ${e.side === 'LONG' ? 'l' : 's'}">${esc(e.side)}</span>` : ''}<span class="sr-only">${esc(e.title)}, ${esc(e.sub)}</span></span><span class="act-v"><b class="${e.vk}">${esc(e.v)}</b>${e.pill[0] === 'pend' ? `<span class="spill ${e.pill[0]}">${e.pill[1]}</span>` : ''}</span></li>`).join('') || '<li class="empty">Nada ainda.</li>';
    }
    // Atividade de trading: valor negociado por dia (qty × entrada), LONG × SHORT empilhados; legenda com totais + financiamento
    function renderTact() {
        const n = Number($('tact-days').value) || 7, days = lastDays(n), p = palette(), L = {}, S = {};
        for (const t of ov.trades) { const k = dayKey(t.exit_time || t.timestamp); if (!k || !days.includes(k)) continue; const v = (Number(t.qty) || 0) * (t.entry_price || 0); (t.side === 'SHORT' ? S : L)[k] = ((t.side === 'SHORT' ? S : L)[k] || 0) + v; }
        const dl = days.map(d => L[d] || 0), ds = days.map(d => S[d] || 0), labels = days.map(d => fmt.day(d).slice(0, 5));
        const s = (state.live && state.live.summary) || {};
        $('tact-legend').innerHTML = legendHtml([[`LONG ${fmt.money(sum(dl))}`, null, p.good], [`SHORT ${fmt.money(sum(ds))}`, null, p.bad]]);
        if (charts.tact) { charts.tact.data.labels = labels; charts.tact.data.datasets[0].data = dl; charts.tact.data.datasets[1].data = ds; charts.tact.update('none'); return; }
        if (!$('tact-chart') || typeof Chart === 'undefined') return;
        charts.tact = new Chart($('tact-chart'), { type: 'bar', data: { labels, datasets: [{ label: 'LONG', data: dl, backgroundColor: p.good, borderRadius: 0, maxBarThickness: 26 }, { label: 'SHORT', data: ds, backgroundColor: p.bad, borderRadius: 0, maxBarThickness: 26 }] },
            options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false }, tooltip: { ...baseTooltip(p), callbacks: { label: (it) => `${it.dataset.label} ${fmt.money(it.parsed.y)}` } } },
                scales: { x: { stacked: true, ticks: { color: p.mut, font: tickFont, maxTicksLimit: 8 }, grid: { display: false } }, y: { stacked: true, ticks: { color: p.mut, font: tickFont, maxTicksLimit: 5, callback: v => '$' + fmt.num(v, 0) }, grid: { color: p.grid } } } } });
    }
    $('tact-days').addEventListener('change', renderTact);

    // ───────── Relatórios › Histórico de fills (/api/fills: execuções da conta na exchange) ─────────
    const fl = { page: 1, symbol: '', side: '', from: '', to: '', sort: 'time', dir: 'desc', loaded: false };
    const flQuery = (extra) => { const q = new URLSearchParams(); q.set('sort', fl.sort); q.set('dir', fl.dir); if (fl.symbol) q.set('symbol', fl.symbol); if (fl.side) q.set('side', fl.side); if (fl.from) q.set('from', fl.from); if (fl.to) q.set('to', fl.to); Object.entries(extra || {}).forEach(([k, v]) => q.set(k, v)); return q.toString(); };
    async function fetchFills() {
        const tb = $('fills-table').querySelector('tbody'), err = $('fills-error');
        try {
            const r = await fetch(`/api/fills?${flQuery({ page: fl.page, per_page: 50 })}`, { credentials: 'include' });
            const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            err.hidden = true; fl.loaded = true;
            const sel = $('fl-symbol'), cur = sel.value;
            sel.innerHTML = '<option value="">todos</option>' + (d.symbols || []).map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join(''); sel.value = cur;
            $('fl-from').value = d.from; $('fl-to').value = d.to;
            $('fills-stats').innerHTML = `<span><b>${d.total}</b> ${d.total === 1 ? 'execução' : 'execuções'} de ${fmt.day(d.from)} a ${fmt.day(d.to)}</span><span>taxas <b class="${cls(d.fee_total)}">${esc(fmt.money(d.fee_total, { signed: true }))}</b></span><span>P&L realizado <b class="${cls(d.profit_total)}">${esc(fmt.money(d.profit_total, { signed: true }))}</b></span><span><b>${d.matched}</b> batem com operações do robô</span>`;
            $('fills-csv').href = withAccount(`/api/fills?${flQuery({ format: 'csv' })}`);
            tb.innerHTML = (d.fills || []).map(f => `<tr>
                <td>${esc(fmt.dateTime(new Date(f.time).toISOString()))}</td><td class="sans"><b>${esc(f.symbol)}</b></td>
                <td><span class="side ${f.position_side === 'LONG' ? 'l' : 's'}">${esc(f.position_side)}</span></td>
                <td class="sans act ${esc(f.action)}">${f.action === 'open' ? 'abre' : 'fecha'} <small>(${esc(f.side)})</small></td>
                <td class="r">${esc(fmt.price(f.price))}</td><td class="r">${esc(fmt.price(f.qty))}</td><td class="r">${esc(fmt.money(f.notional))}</td>
                <td class="r ${cls(f.fee)}">${esc(fmt.money(f.fee, { signed: true }))}${f.fee_coin && f.fee_coin !== 'USDT' ? ` <small>${esc(f.fee_coin)}</small>` : ''}</td>
                <td class="r ${cls(f.profit)}">${f.action === 'close' ? esc(fmt.money(f.profit, { signed: true })) : '—'}</td>
                <td class="sans">${esc(f.role || '—')}</td>
                <td class="sans">${f.bot_trade_id != null ? `<span class="bot">Kepi #${esc(f.bot_trade_id)}</span>` : '<span class="nobot">manual / fora do Kepi</span>'}</td>
            </tr>`).join('') || '<tr><td colspan="11" class="empty sans">Nenhuma execução no período.</td></tr>';
            $('fills-pager').hidden = d.pages <= 1; $('fills-page').textContent = `${d.page} / ${d.pages}`;
            $('fills-prev').disabled = d.page <= 1; $('fills-next').disabled = d.page >= d.pages;
        } catch (e) { err.textContent = 'Execuções indisponíveis: ' + e.message; err.hidden = false; tb.innerHTML = '<tr><td colspan="11" class="empty sans">—</td></tr>'; }
    }
    $('fills-filters').addEventListener('submit', (e) => { e.preventDefault(); fl.symbol = $('fl-symbol').value; fl.side = $('fl-side').value; fl.from = $('fl-from').value; fl.to = $('fl-to').value; fl.page = 1; fetchFills(); });
    $$('#fills-table th[data-sort]').forEach(th => th.querySelector('button').addEventListener('click', () => {
        const k = th.dataset.sort;
        if (fl.sort === k) fl.dir = fl.dir === 'asc' ? 'desc' : 'asc'; else { fl.sort = k; fl.dir = ['symbol', 'position_side', 'action', 'role'].includes(k) ? 'asc' : 'desc'; }
        $$('#fills-table th[data-sort]').forEach(x => x.removeAttribute('aria-sort'));
        th.setAttribute('aria-sort', fl.dir === 'asc' ? 'ascending' : 'descending');
        fl.page = 1; fetchFills();
    }));
    $('fills-prev').addEventListener('click', () => { fl.page -= 1; fetchFills(); });
    $('fills-next').addEventListener('click', () => { fl.page += 1; fetchFills(); });
    function fillsVisible(on) { if (on && !fl.loaded) fetchFills(); }

    // ───────── Relatórios › Relatório Impostos (/api/tax_report: extrato guardado da conta real em R$ pela PTAX do dia) ─────────
    // A moeda aqui é sempre R$ (é o que vai para a declaração), com o US$ ao lado; o botão R$/US$ do topo usa a cotação de agora e não vale nesta página.
    const tx = { loaded: false, year: '' };
    const TAX_STATUS = { complete: ['Completo', 'on'], open: ['Em andamento', ''], partial: ['Parcial', 'warn'], none: ['Sem dados', ''] };
    const txBrl = (v, signed) => { const s = sgn(v); return (s < 0 ? '−' : signed && s > 0 ? '+' : '') + 'R$\u00a0' + fmt.num(Math.abs(v)); };   // espaço fixo: o R$ não se separa do número
    const txMonth = (ym) => { const n = new Date(`${ym}-15T12:00:00Z`).toLocaleDateString('pt-BR', { month: 'long', timeZone: 'UTC' }); return n[0].toUpperCase() + n.slice(1); };
    function taxAlert(d) {
        if (!d.has_data) {
            return d.enabled ? 'Ainda não há extrato guardado desta conta. A primeira leitura sai poucos minutos depois de a conta ser ligada, e as próximas a cada 6 horas.'
                : 'A leitura do extrato está desligada neste servidor, então não há dados para mostrar.';
        }
        const out = d.test ? ['Conta demo: estes números são de teste e não servem para o imposto.'] : [], miss = d.months.filter(m => m.status === 'none' || m.status === 'partial').map(m => txMonth(m.month).toLowerCase());
        if (d.check && !d.check.ok) out.push(`A soma dos lançamentos não bate com o saldo informado pela corretora: diferença de ${fmt._usd(d.check.diff)}. Confira com o extrato da corretora antes de usar.`);
        const odd = d.other.filter(o => !o.known), oddN = sum(odd.map(o => o.entries));
        if (odd.length) out.push(`${pl(oddN, 'lançamento de um tipo que não reconhecemos ficou', 'lançamentos de tipos que não reconhecemos ficaram')} fora do resultado: veja em “Fora da conta”.`);
        if (miss.length) out.push(`Total parcial: ${miss.length === 1 ? 'falta extrato em' : 'faltam extratos de'} ${miss.join(', ').replace(/, ([^,]*)$/, ' e $1')}.${d.test ? '' : ' Para completar, use o extrato baixado na corretora.'}`);
        if (d.year_open) out.push('O ano ainda não terminou.');
        if (d.no_rate) out.push(`${pl(d.no_rate, 'lançamento ficou', 'lançamentos ficaram')} fora dos valores em reais, por falta da cotação do Banco Central.`);
        if (d.other_assets) out.push(`${pl(d.other_assets, 'lançamento em outra moeda (não dólar) ficou', 'lançamentos em outra moeda (não dólar) ficaram')} de fora.`);
        return out.join(' ');
    }
    // Selo do topo: responde "pode ter imposto?" pelo resultado desta conta. Nunca diz que não precisa declarar (a página não vê o resto da vida da pessoa).
    function taxOutlook(d) {
        const o = d.has_data && d.outlook, t = d.total.brl; if (!o) return '';
        const word = (v) => v < 0 ? 'prejuízo' : 'ganho', year = `O ano ${o.final ? 'fechou' : 'está'} com`;
        const [label, tone, text] = {
            gain: ['Pode haver imposto', 'warn', `${year} ganho. A Receita cobra 15% sobre ganho no exterior, sem valor isento: confirme com o contador.`],
            loss: ['Sem imposto nestas operações', '', `${year} prejuízo. Declare mesmo assim: ele pode abater ganhos dos próximos anos.`],
            depends: ['Depende do contador', 'warn', `Só as operações dão ${word(t.trading)}; com taxas e financiamento, dá ${word(t.net)}. O contador precisa dizer qual dos dois vale.`],
        }[o.result];
        return `<span class="tag ${tone}">${o.final ? label : `Até agora: ${label[0].toLowerCase()}${label.slice(1)}`}</span><span>${d.test ? 'Exemplo com números de teste. ' : ''}${text}</span>`;
    }
    function renderTax(d) {
        const t = d.total, sel = $('tax-year'), alert = taxAlert(d);
        tx.year = String(d.year);
        sel.innerHTML = d.years.map(y => `<option value="${y}"${y === d.year ? ' selected' : ''}>${y}</option>`).join('');
        $('tax-h').firstChild.textContent = `Resultado de ${d.year} `;
        $('tax-tag').textContent = d.test ? 'Teste' : 'Prévia';
        $('tax-alert').textContent = alert; $('tax-alert').hidden = !alert;
        $('tax-outlook').innerHTML = taxOutlook(d); $('tax-outlook').hidden = !$('tax-outlook').innerHTML;
        $('tax-sub').textContent = (d.test ? 'Conta demo' : 'Só a conta real') + ', em reais pela cotação oficial do dólar no dia de cada lançamento' + (d.coverage ? ` · Extrato guardado de ${fmt.day(d.coverage.from)} a ${fmt.day(d.coverage.to)}` : '');
        $('tax-months-card').hidden = $('tax-out-card').hidden = !d.has_data;
        const kpi = (k, l, s, lead) => `<article class="kpi${lead ? ' tax-lead' : ''}"><div class="kpi-h"><span class="kpi-l">${l}</span><b class="kpi-v ${clsN(t.brl[k])}">${esc(txBrl(t.brl[k], lead))}</b><small class="kpi-s">${esc(fmt._usd(t.usd[k], lead))}${s ? ` · ${s}` : ''}</small></div></article>`;
        $('tax-kpis').innerHTML = !d.has_data ? '' : kpi('trading', 'Ganhos menos perdas', 'só as operações, sem descontar custos', true) + kpi('net', 'Com taxas e financiamento', 'o mesmo resultado depois dos custos', true)
            + kpi('gains', 'Ganhos') + kpi('losses', 'Perdas') + kpi('fees', 'Taxas da corretora') + kpi('funding_paid', 'Financiamento pago') + kpi('funding_received', 'Financiamento recebido');
        const cells = (r) => r.status === 'none' ? '<td class="r">—</td>'.repeat(7)
            : ['gains', 'losses', 'fees', 'funding_paid', 'funding_received'].map(k => `<td class="r ${clsN(r.brl[k])}">${esc(txBrl(r.brl[k]))}</td>`).join('')
              + ['trading', 'net'].map(k => `<td class="r ${clsN(r.brl[k])}"><b>${esc(txBrl(r.brl[k], true))}</b></td>`).join('');
        const tag = (s) => `<span class="tag ${TAX_STATUS[s][1]}">${TAX_STATUS[s][0]}</span>`;
        $('tax-table').querySelector('tbody').innerHTML = d.months.map(m => `<tr class="${m.status === 'none' ? 'tax-none' : ''}"><td class="sans"><b>${esc(txMonth(m.month))}</b></td><td class="sans">${tag(m.status)}</td>${cells(m)}</tr>`).join('');
        $('tax-table').querySelector('tfoot').innerHTML = `<tr><td class="sans"><b>Total ${d.year}</b></td><td class="sans">${tag(t.status)}</td>${cells(t)}</tr>`;
        $('tax-months-sub').textContent = `Valores em reais · ${fmt.num(t.entries, 0)} ${t.entries === 1 ? 'lançamento' : 'lançamentos'} no ano${d.check && d.check.ok ? ' · A soma confere com o saldo da corretora' : ''}`;
        ['csv', 'entries'].forEach(f => { $(`tax-${f}`).href = withAccount(`/api/tax_report?year=${d.year}&format=${f}`); });
        const row = (k, v, s) => `<div><dt>${k}<small>${s}</small></dt><dd>${v}</dd></div>`, c = d.credits, tr = d.transfers;
        $('tax-out').innerHTML = row('Transferências recebidas', esc(fmt._usd(tr.in)), 'dinheiro que entrou na carteira de futuros: não é lucro') + row('Transferências enviadas', esc(fmt._usd(tr.out)), 'dinheiro que saiu da carteira de futuros: não é perda')
            + row('Créditos comprados na plataforma', esc(`R$ ${fmt.num(c.brl)}`) + (c.usdt ? ` + ${esc(fmt._usd(c.usdt))}` : ''), 'o que você pagou para usar o robô: a lei não prevê desconto')
            + d.other.map(o => row(esc(o.label), esc(fmt._usd(o.usd, true)), `${pl(o.entries, 'lançamento', 'lançamentos')}${o.known ? ': mostre ao contador' : ' de um tipo que não reconhecemos: confira no extrato da corretora'}`)).join('');
    }
    async function fetchTax() {
        const err = $('tax-error');
        try {
            const r = await fetch('/api/tax_report' + (tx.year ? `?year=${encodeURIComponent(tx.year)}` : ''), { credentials: 'include' });
            if (r.status === 404) throw new Error('nenhuma conta da corretora conectada');
            const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            renderTax(d); err.hidden = true; tx.loaded = true;
        } catch (e) { err.textContent = 'Relatório indisponível: ' + e.message; err.hidden = false; }
    }
    $('tax-form').addEventListener('submit', (e) => e.preventDefault());
    $('tax-year').addEventListener('change', () => { tx.year = $('tax-year').value; fetchTax(); });
    function taxVisible(on) { if (on && !tx.loaded) fetchTax(); }

    // ───────── Trading › Simulações (/api/simulation: meta R$ → alvo US$/dia; cenários p25/média/p75 da amostra do martingale) ─────────
    const sm = { loaded: false };
    const simQuery = () => { const q = new URLSearchParams(); if ($('sim-brl').value) q.set('target_brl', $('sim-brl').value); if ($('sim-fx').value) q.set('fx', $('sim-fx').value); q.set('days', $('sim-days').value); if ($('sim-capital').value) q.set('capital', $('sim-capital').value); if ($('sim-reserve').value !== '') q.set('reserve', $('sim-reserve').value); return q.toString(); };
    // US$ e R$ (câmbio da simulação) na ordem do toggle R$/US$ do topo; a meta é digitada em R$, então o passo 1 fica sempre R$ primeiro
    const pair = (usd, brl, brlFirst = inBrl()) => !isNum(brl) ? [fmt._usd(usd), ''] : brlFirst ? [`R$ ${fmt.num(brl)}`, fmt._usd(usd)] : [fmt._usd(usd), `R$ ${fmt.num(brl)}`];
    const both = (usd, brl, brlFirst) => { const [a, b] = pair(usd, brl, brlFirst); return esc(a) + (b ? ` <small>${esc(b)}</small>` : ''); };
    const perDay = (usd, brl, brlFirst) => { const [a, b] = pair(usd, brl, brlFirst); return `${esc(a)} por dia` + (b ? ` <small>(${esc(b)})</small>` : ''); };
    async function fetchSim() {
        const err = $('sim-error');
        try {
            const r = await fetch(`/api/simulation?${simQuery()}`, { credentials: 'include' });
            const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status));
            err.hidden = true; sm.loaded = true; state.sim = d; renderSim(d);
        } catch (e) { err.textContent = 'Simulação indisponível: ' + e.message; err.hidden = false; $('sim-kpis').innerHTML = ''; }
    }
    function renderSim(d) {
        const p = palette(), sc = d.scenarios, obs = sc[1], req = d.required, t = d.target, st = d.stats;
        if (isNum(d.fx) && !$('sim-fx').value) $('sim-fx').value = d.fx.toFixed(2);
        if (!$('sim-capital').value) $('sim-capital').value = Math.round(d.capital);
        $('sim-target').innerHTML = both(t.daily_usd, t.daily_brl, true) + `<small> · ${esc(fmt._usd(t.monthly_usd))}/mês</small>`;
        $('sim-sub').textContent = `amostra ${fmt.day(st.from)} → ${fmt.day(st.to)}: ${pl(st.sample_days, 'dia', 'dias')}, ${pl(st.cycles, 'ciclo', 'ciclos')}, acerto de ${fmt.pct(st.win_rate, 0, false)}, ${fmt._usd(st.pnl_per_cycle)}/ciclo · Líquido das taxas da corretora; impostos não incluídos · Simulação, não recomendação`;
        const kpi = (l, v, s, c, extra) => `<article class="kpi ${extra || ''}"><div class="kpi-h"><span class="kpi-l">${l}</span><b class="kpi-v ${c || ''}">${v}</b><small class="kpi-s">${s}</small></div></article>`;
        const dz = (n) => n === 0 ? 'Já alcançado' : isNum(n) ? span(n) : 'Não alcança';   // 1892 dias = "Cerca de 5 anos e 2 meses"
        const meta = isNum(t.monthly_brl) ? `R$ ${fmt.num(t.monthly_brl, 0)}` : fmt._usd(t.monthly_usd), cap = fmt._usd(d.capital);
        const steps = [
            kpi(`1. Para sacar ${esc(meta)} por mês, sem tirar o que já tem na corretora, você precisa ganhar`, perDay(t.daily_usd, t.daily_brl, true),
                `${esc(fmt._usd(t.monthly_usd))}/mês em ${d.days_per_month} dias${isNum(d.fx) ? ` · Câmbio R$ ${fmt.num(d.fx)}` : ''}`, '', 'sim-lead'),
            kpi(`2. O bot ganha hoje por dia, com ${esc(cap)}`, perDay(obs.daily_usd, obs.daily_brl),
                `${fmt.pct(obs.daily_pct)} ao dia (média de ${st.sample_days} dias) · Pior quartil ${fmt._usd(sc[0].daily_usd)} · Melhor ${fmt._usd(sc[2].daily_usd)} · ${esc(((a, b) => b ? `${a} (${b})` : a)(...pair(obs.monthly_usd, obs.monthly_brl)))}/mês`, clsN(obs.daily_usd)),
            kpi('3. Capital necessário na corretora', isNum(req.capital) ? fmt._usd(req.capital) : '—',
                isNum(req.capital) ? `para render ${fmt._usd(t.daily_usd)}/dia nessa taxa · ${fmt._usd(req.capital - d.capital, { signed: true })} em relação a hoje${req.sheet ? ` · Estratégia ${esc(req.sheet.label)}` : ''}`
                    + `<br>com reserva de segurança: ${esc(fmt._usd(req.reserve_floor))} <small>(capital + stop da faixa $${fmt.flat(req.sheet ? req.sheet.stop : 0)} + ${fmt.num(d.reserve_pct, 0)}%)</small>` : 'O retorno observado não é positivo: nenhum capital chega lá nesse ritmo'),
            kpi('4. Tempo reinvestindo até lá (sem depositar)', dz(req.days_to_target),
                `ritmo observado · Pior quartil dos dias: ${dz(sc[0].days_to_target)} · Melhor: ${dz(sc[2].days_to_target)}` + (isNum(req.capital) ? ` · Depois disso, saque ${fmt._usd(t.daily_usd)}/dia e o capital fica` : '')),
            kpi(`5. Ciclos por dia necessários (hoje: ${fmt.num(req.cycles_observed_per_day, 0)})`, isNum(req.cycles_needed_per_day) ? fmt.num(req.cycles_needed_per_day, 1) : '—',
                `alternativa sem aumentar o capital, a ${fmt._usd(req.pnl_per_cycle)}/ciclo`),
        ];
        // Faixa da planilha para a meta (servidor: d.sheet): faixa de hoje, faixa do capital necessário e as linhas entre elas
        const sh = d.sheet;
        if (sh && (sh.today_row || sh.target_row)) {
            const faixa = (r) => `faixa ${esc(r.label)} USDT${r.max_bank ? ` (${fmt.flat(r.min_bank)}–${fmt.flat(r.max_bank)})` : ` (≥ ${fmt.flat(r.min_bank)})`}`;
            const resumo = (r) => `${faixa(r)} · 1ª ordem $${fmt.flat(r.first_order)} / $${fmt.flat(r.first_order_short)} · ${r.leverage}× · Stop: queda de $${fmt.flat(r.stop)}${r.stop_pct ? ` (${r.stop_pct}%)` : ''} · ${pl(r.coins, 'moeda', 'moedas')}`;
            const hoje = `Hoje (${esc(fmt._usd(d.capital))}): ` + (sh.today_row ? resumo(sh.today_row) : 'abaixo da 1ª faixa da estratégia (90 USDT)');
            const meta = !isNum(req.capital) ? 'Meta: sem capital necessário (retorno não positivo)'
                : sh.above_last ? `Meta (${esc(fmt._usd(req.capital))}): acima da última faixa da estratégia (${fmt.flat(sh.last_bank)} USDT); fora do plano da estratégia`
                : sh.target_row ? `Meta (${esc(fmt._usd(req.capital))}): ${resumo(sh.target_row)}` + (sh.steps_up === 0 ? ' · Mesma faixa de hoje' : ` · ${pl(sh.steps_up, 'faixa', 'faixas')} acima`)
                : `Meta (${esc(fmt._usd(req.capital))}): abaixo da 1ª faixa da estratégia`;
            const ti = sh.today_row && sh.today_row.index, gi = sh.target_row && sh.target_row.index;
            const rows = sh.rows_between.map(r => `<tr class="${r.index === ti || r.index === gi ? 'cur' : ''}"><td class="sans">${esc(r.label)}${r.index === ti ? '<small>hoje</small>' : ''}${r.index === gi ? '<small>meta</small>' : ''}</td><td class="r">$${fmt.flat(r.first_order)} / $${fmt.flat(r.first_order_short)}</td><td class="r">${r.leverage}×</td><td class="r">$${fmt.flat(r.stop)}</td><td class="r">${r.coins}</td></tr>`).join('');
            steps.splice(3, 0, `<article class="kpi sim-lead sim-sheet" id="sim-sheet"><div class="kpi-h"><span class="kpi-l">Faixa da estratégia para a meta</span><small class="kpi-s">${hoje}</small><small class="kpi-s">${meta}</small></div>`
                + (rows ? `<div class="table-scroll"><table class="table"><thead><tr><th scope="col">Banca (USDT)</th><th scope="col" class="r">1ª ordem L / S</th><th scope="col" class="r">Alavancagem</th><th scope="col" class="r">Queda até o stop</th><th scope="col" class="r">Moedas</th></tr></thead><tbody>${rows}</tbody></table></div>` : '') + '</article>');
        }
        // Rumo ao capital necessário: progresso capital atual / necessário; dias = o mesmo cálculo do passo 4, refeito a cada carga
        if (isNum(req.capital)) {
            const done = d.capital >= req.capital, pct = Math.min(100, d.capital / req.capital * 100), eta = req.days_to_target;
            const txt = done ? `Capital atingido: a partir daqui você pode sacar ${fmt._usd(t.daily_usd)}/dia${isNum(t.daily_brl) ? ` (R$ ${fmt.num(t.daily_brl)})` : ''} e manter o capital`
                : `faltam ${fmt._usd(req.capital - d.capital)}` + (isNum(eta) ? ` · ${span(eta)} no ritmo atual (≈ ${addDays(dayStr(new Date()), eta).split('-').reverse().join('/')})` : ' · Não alcança no ritmo atual');
            steps.push(`<article class="kpi sim-lead sim-goal${done ? ' ok' : ''}" id="sim-goal"><div class="kpi-h"><span class="kpi-l">Rumo ao capital necessário</span><b class="kpi-v ${done ? 'pos' : ''}">${esc(fmt._usd(d.capital))} <small>/ ${esc(fmt._usd(req.capital))} · ${fmt.pct(pct, 0, false)}</small></b><small class="kpi-s">${txt}</small></div><div class="kpi-bar${done ? ' ok' : ''}" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}"><i style="width:${pct}%"></i></div></article>`);
        }
        $('sim-kpis').innerHTML = steps.join('');
        $('sim-plan-btn').disabled = !isNum(req.capital);
        $('sim-table').querySelector('tbody').innerHTML = sc.map(s => `<tr><td class="sans"><b>${esc(s.label)}</b></td><td class="r ${clsN(s.daily_pct)}">${esc(fmt.pct(s.daily_pct))}</td><td class="r ${clsN(s.daily_usd)}">${both(s.daily_usd, s.daily_brl)}</td><td class="r ${clsN(s.monthly_usd)}">${both(s.monthly_usd, s.monthly_brl)}</td><td class="r">${isNum(s.required_capital) ? esc(fmt._usd(s.required_capital)) : '—'}</td><td class="r">${dz(s.days_to_target)}</td><td class="sans">${s.sheet ? `${esc(s.sheet.label)} · 1ª ordem $${fmt.flat(s.sheet.first_order)} · Stop $${fmt.flat(s.sheet.stop)} · ${pl(s.sheet.coins, 'moeda', 'moedas')}` : '—'}</td></tr>`).join('');
        $('sim-recs').innerHTML = d.recommendations.map(r => `<li>${esc(r)}</li>`).join('');
        $('sim-fx-sens').textContent = d.fx_sensitivity.length ? 'câmbio: ' + d.fx_sensitivity.map(f => `R$ ${fmt.num(f.fx)} → ${fmt._usd(f.daily_usd)}/dia`).join(' · ') : '';
        $('sim-assumptions').innerHTML = d.assumptions.map(a => `<li>${esc(a)}</li>`).join('');
        const rk = d.risks; $('sim-chart-sub').textContent = `projeção de ${span(obs.curve.length - 1)} reinvestindo tudo${rk.stop_pct_of_capital >= 100 ? ` · Stop sem efeito: só dispararia com uma perda de $${fmt.flat(rk.stop_usd)}, maior que o capital` : isNum(rk.stop_pct_of_capital) ? ` · Stop: perda de $${fmt.flat(rk.stop_usd)} (${fmt.pct(rk.stop_pct_of_capital, 0, false)} do capital)` : ''}${rk.small_sample ? ` · Amostra curta (${rk.sample_days}d)` : ''}`;
        const el = $('sim-chart'); if (!el || typeof Chart === 'undefined') return;
        // cenários = séries, não estados: cores da paleta de séries (as do anel), nunca verde/amarelo/vermelho de status;
        // o capital necessário é uma referência neutra, tracejada. A legenda abaixo do gráfico usa as mesmas cores.
        const labels = obs.curve.map((_, i) => i), colors = [cssv('--ring-2'), cssv('--ring-1'), cssv('--ring-3')], hints = ['Dias mais fracos', 'Média dos dias', 'Dias mais fortes'];
        const dss = sc.map((s, i) => ({ label: s.label, data: s.curve, borderColor: colors[i], backgroundColor: colors[i], borderWidth: i === 1 ? 2.5 : 2, pointRadius: 0, tension: 0.2 }));
        if (isNum(req.capital)) dss.push({ label: 'Capital necessário', data: labels.map(() => req.capital), borderColor: p.dim, backgroundColor: p.dim, borderWidth: 1.5, borderDash: [6, 4], pointRadius: 0 });
        $('sim-legend').innerHTML = sc.map((s, i) => `<span><i class="sw" style="background:${colors[i]}"></i>${esc(String(s.label).replace(/\s*\(.*\)\s*$/, '').toLowerCase())}${hints[i] ? ` (${hints[i]})` : ''}</span>`).join('')
            + (isNum(req.capital) ? '<span><i class="sw sw-dash"></i>capital necessário (passo 3)</span>' : '');
        const opts = lineOpts(p, v => '$' + Math.round(v).toLocaleString('pt-BR')); opts.scales.x.ticks.callback = (v) => `d${labels[v]}`; opts.plugins.tooltip.callbacks.title = (it) => `dia ${it[0].label}`;
        if (charts.sim) { charts.sim.data.labels = labels; charts.sim.data.datasets = dss; charts.sim.update('none'); return; }
        charts.sim = new Chart(el, { type: 'line', data: { labels, datasets: dss }, options: opts });
    }
    $('sim-form').addEventListener('submit', (e) => { e.preventDefault(); fetchSim(); });
    function simVisible(on) { if (on && !sm.loaded) fetchSim(); }

    // ───────── Trading › Meu plano (/api/plan: alvo da simulação congelado; o servidor calcula progresso, dias e "pronto pra sacar") ─────────
    const dmy = (iso) => iso ? String(iso).slice(0, 10).split('-').reverse().join('/') : '—';
    async function fetchPlan() {
        try { const r = await fetch('/api/plan', { credentials: 'include' }); const d = await r.json(); if (!r.ok || d.ok === false) throw new Error(d.error || ('HTTP ' + r.status)); state.plan = d.plan; renderPlan(d.plan); }
        catch (e) { console.warn('plano falhou:', e); }
    }
    function renderPlan(p) {
        const card = $('plan-card'), top = $('plan-banner');
        if (!p) { card.hidden = true; top.hidden = true; return; }
        const st = p.state, kpi = (l, v, s, c, extra) => `<article class="kpi ${extra || ''}"><div class="kpi-h"><span class="kpi-l">${l}</span><b class="kpi-v ${c || ''}">${v}</b><small class="kpi-s">${s}</small></div></article>`;
        const meta = isNum(p.monthly_target_brl) ? `R$ ${fmt.num(p.monthly_target_brl, 0)}` : fmt._usd(p.monthly_target_usd);
        $('plan-sub').textContent = `criado em ${dmy(p.created_at)} · Meta ${meta}/mês (${fmt._usd(p.monthly_target_usd)} ao câmbio R$ ${fmt.num(p.fx_at_creation)}) · ${p.days_per_month} dias/mês · Ritmo atual ${fmt.pct(st.daily_pct)} ao dia`;
        const pct = st.progress_pct || 0, done = st.reached;
        const reserva = `Reserva: capital ${fmt.money(p.required_capital_usd)} + stop ${fmt.money(st.reserve_stop_usd)} + ${fmt.num(st.reserve_pct, 0)}% = ${fmt.money(st.reserve_floor_usd)}`;
        const rumo = done ? `Reserva atingida em ${dmy(p.reached_at)}: a partir daqui o lucro acima de ${fmt.money(st.reserve_floor_usd)} é saque`
            : `faltam ${fmt.money(st.remaining_usd)}` + (isNum(st.days_left) ? ` · ${span(st.days_left)} (≈ ${dmy(st.eta_date)})` : ' · Não alcança no ritmo atual');
        const kpis = [
            kpi('Meta mensal', esc(meta), `precisa ganhar ${esc(fmt.money(p.daily_target_usd))} por dia${brlTag(p.daily_target_usd)}`),
            kpi('Capital necessário na corretora', esc(fmt.money(p.required_capital_usd)), `equity hoje ${esc(fmt.money(st.equity))}${brlTag(st.equity)}`),
            `<article class="kpi sim-lead sim-goal${done ? ' ok' : ''}" id="plan-goal"><div class="kpi-h"><span class="kpi-l">${done ? 'Capital atingido' : 'Rumo ao capital necessário'}</span><b class="kpi-v ${done ? 'pos' : ''}">${esc(fmt.money(st.equity))} <small>/ ${esc(fmt.money(st.reserve_floor_usd))} · ${fmt.pct(pct, 0, false)}</small></b><small class="kpi-s">${esc(reserva)}</small><small class="kpi-s">${esc(rumo)}</small></div><div class="kpi-bar${done ? ' ok' : ''}" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}"><i style="width:${pct}%"></i></div></article>`,
        ];
        if (done) { // contador até o próximo saque: projeção no ritmo atual, não trava o excedente
            const acc = st.withdrawable_usd, tgt = p.monthly_target_usd, ready = st.ready_to_withdraw, eta = isNum(st.next_withdraw_eta_days), wpct = tgt > 0 ? Math.min(100, acc / tgt * 100) : 0;
            const num = ready ? 'Saque liberado' : eta ? `${st.next_withdraw_eta_days} dias` : '—';
            const sub = ready ? `${fmt.money(acc)} disponíveis acima da reserva` : eta ? `≈ ${dmy(st.next_withdraw_eta)} · ${fmt.money(tgt)} · Estimativa no ritmo atual` : 'Ritmo atual não permite estimar';
            kpis.push(`<article class="kpi sim-lead sim-goal${ready ? ' ok' : ''}" id="plan-next" title="estimativa no ritmo atual; o excedente pode ser sacado a qualquer momento"><div class="kpi-h"><span class="kpi-l">Próximo saque</span><b class="kpi-v ${ready ? 'pos' : ''}">${esc(num)}</b><small class="kpi-s">${esc(sub)}</small><small class="kpi-s">já acumulado ${esc(fmt.money(acc))} de ${esc(fmt.money(tgt))} (${fmt.pct(wpct, 1, false)})</small></div><div class="kpi-bar${ready ? ' ok' : ''}" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(wpct)}"><i style="width:${wpct}%"></i></div></article>`);
        }
        $('plan-kpis').innerHTML = kpis.join('');
        const alert = $('plan-alert');
        if (st.ready_to_withdraw) {
            const msg = `Pronto para sacar ${fmt.money(st.withdrawable_usd)}${fmt.moneyAlt(st.withdrawable_usd) ? ` (${fmt.moneyAlt(st.withdrawable_usd).replace('≈ ', '')})` : ''} — a reserva de ${fmt.money(st.reserve_floor_usd)} fica na corretora`;
            alert.innerHTML = `<span>${esc(msg)}</span><button class="btn btn-quiet btn-xs" type="button" id="plan-withdraw">Registrar saque</button>`; alert.className = 'banner plan-alert'; alert.hidden = false;
            $('plan-withdraw').addEventListener('click', () => registerWithdraw(st.withdrawable_usd));
            top.innerHTML = `<span>${esc(msg)}</span><a class="btn btn-quiet btn-xs" href="#sim/plan-card">Ver plano</a>`; top.className = 'banner plan-banner ok'; top.hidden = false;
        } else {
            top.hidden = true;
            alert.hidden = true;
        }
        const w = p.withdrawals || [];
        $('plan-withdrawals').textContent = w.length ? `Saques registrados (${w.length}): ` + w.slice(-5).reverse().map(x => `${dmy(x.at)} ${fmt.money(x.amount_usd)}`).join(' · ') : '';
        card.hidden = false;
    }
    async function registerWithdraw(amount) {
        const out = await formModal({ title: 'Registrar saque', hint: 'Anote aqui o valor que você sacou na corretora; o plano zera o ciclo e avisa de novo quando o próximo mês estiver pronto.', submit: 'Registrar',
            fields: [{ name: 'amount_usd', label: 'Valor sacado (US$)', type: 'number', value: Math.floor(amount * 100) / 100, required: true }, { name: 'at', label: 'Data', type: 'date', value: dayStr(new Date()), required: true }],
            onSubmit: (v) => apiPost('/api/plan/withdraw', { amount_usd: Number(v.amount_usd), at: v.at }) });
        if (out) { state.plan = out.plan; renderPlan(out.plan); }
    }
    $('sim-plan-btn').addEventListener('click', async () => {
        const d = state.sim; if (!d || !isNum(d.required.capital)) return;
        try {
            const out = await apiPost('/api/plan', { monthly_target_brl: d.target.brl_input, fx: d.fx, days_per_month: d.days_per_month, daily_target_usd: d.target.daily_usd, monthly_target_usd: d.target.monthly_usd, required_capital_usd: d.required.capital, reserve_pct: d.reserve_pct });
            state.plan = out.plan; renderPlan(out.plan); $('plan-card').scrollIntoView({ block: 'start' });
        } catch (e) { $('sim-error').textContent = 'Não deu pra criar o plano: ' + e.message; $('sim-error').hidden = false; }
    });
    $('plan-cancel').addEventListener('click', () => ask('Cancelar plano', 'O plano e o histórico de saques saem do painel; a simulação continua disponível para criar outro.', async () => { try { await apiPost('/api/plan', null, 'DELETE'); state.plan = null; renderPlan(null); } catch (e) { console.warn(e); } }));

    // ───────── Shell: KPIs com sparkline, páginas do menu, menu off-canvas, tema ─────────
    function sparkline(id, values, color) {
        const el = $(id); if (!el || typeof Chart === 'undefined') return;
        const data = values.map((y, x) => ({ x, y }));
        if (charts[id]) { const d = charts[id].data.datasets[0]; d.data = data; d.borderColor = color; d.backgroundColor = areaFill(color, 0.4); charts[id].update('none'); return; }
        charts[id] = new Chart(el, {
            type: 'line', data: { datasets: [{ data, borderColor: color, backgroundColor: areaFill(color, 0.4), fill: true, borderWidth: 2, pointRadius: 0, tension: 0.4 }] },
            options: { responsive: true, maintainAspectRatio: false, parsing: false, animation: false, events: [],
                plugins: { legend: { display: false }, tooltip: { enabled: false } }, scales: { x: { type: 'linear', display: false }, y: { display: false } } },
        });
    }
    // Conta de perpétuos: equity (curva do portfolio_history), margem usada × disponível, não realizado por perna,
    // realizado do dia UTC (net por dia, 30d) e funding acumulado (com comissões) sobre o acumulado por dia.
    function renderKpis() {
        const s = state.live && state.live.summary; if (!s) return;
        document.body.classList.add('loaded');   // tira os esqueletos de carregamento (CSS)
        const p = palette(), h = state.hist || {}, days = (h.daily_history || []).slice(-30), pos = (state.live.positions || []);
        const eq = s.last_balance, today = s.daily_pnl;
        // delta em pill ao lado do valor (ROI total; margem % da equity; não realizado, dia e funding como % da equity)
        const delta = (id, pct, signed = true) => { const d = $(id); d.hidden = !isNum(pct); d.textContent = fmt.pct(pct, pct !== null && Math.abs(pct) < 10 ? 2 : 1, signed); d.className = 'kpi-d ' + (signed ? clsN(pct) : ''); };
        $('kpi-equity').innerHTML = esc(fmt.money(eq)) + brlTag(eq); delta('kpi-equity-d', s.roi_percent);
        // saldo em carteira = o que já está realizado; saldo total = carteira + resultado das posições ainda abertas
        const wallet = isNum(eq) && isNum(s.unrealized_pnl) ? eq - s.unrealized_pnl : null;
        $('kpi-equity-s').textContent = !pos.length ? 'Tudo em carteira: nenhuma posição aberta'
            : isNum(wallet) ? `${fmt.money(wallet)} em carteira, mais o resultado das posições abertas` : 'Carteira mais o resultado das posições abertas';
        sparkline('kpi-equity-spark', (h.portfolio_history || []).map(q => q.equity ?? q.balance).filter(isNum), p.ac);
        const used = isNum(s.margin_used) ? s.margin_used : (pos.length ? sum(pos.map(q => q.margin_usd).filter(isNum)) : null);
        const pct = isNum(used) && isNum(eq) && eq > 0 ? used / eq * 100 : null;
        $('kpi-margin').innerHTML = esc(fmt.money(used)) + brlTag(used); delta('kpi-margin-d', pct, false);
        $('kpi-margin-s').textContent = pos.length ? `Em garantia das posições abertas, que somam ${fmt.money(sum(pos.map(q => q.notional).filter(isNum)))}` : 'Nenhuma posição aberta';
        const notion = sum(pos.map(q => q.notional).filter(isNum)), expo = pos.length && isNum(eq) && eq > 0 ? notion / eq : null;
        const mLevel = isNum(pct) && pct >= 70 ? 'hot' : isNum(pct) && pct >= 40 ? 'warn' : '';
        $('rk-margin').textContent = fmt.pct(pct, isNum(pct) && Math.abs(pct) < 10 ? 2 : 1, false); $('rk-margin').className = 'tv ' + (mLevel === 'hot' ? 'neg' : mLevel);
        $('rk-margin-f').textContent = pos.length ? `${fmt.money(used)} em garantia · As posições somam ${fmt.money(notion)}${isNum(expo) ? ` (${fmt.num(expo, 2)}× o saldo)` : ''}` : 'Nenhuma posição aberta';
        riskMeter('rk-margin-m', pct, mLevel);
        const avail = isNum(s.available_balance) ? s.available_balance : (isNum(used) && isNum(eq) ? eq - used : null);
        // % do disponível sobre o saldo EM CARTEIRA (a base que a corretora usa): sobre o saldo total passava de 100% quando
        // o resultado em aberto é negativo ("Disponível 110,3%"). A base vai escrita no texto; sem pill solta ao lado do valor.
        const availPct = isNum(avail) && isNum(wallet) && wallet > 0 ? avail / wallet * 100 : null;
        $('kpi-avail').innerHTML = esc(fmt.money(avail)) + brlTag(avail); $('kpi-avail-d').hidden = true;
        $('kpi-avail-s').textContent = isNum(availPct) && availPct <= 100 ? `${fmt.pct(availPct, 1, false)} do saldo em carteira, livre para novas ordens` : 'Livre para novas ordens';
        const bar = $('kpi-margin-bar'); bar.firstElementChild.style.width = `${Math.min(100, Math.max(0, pct || 0))}%`; bar.setAttribute('aria-valuenow', String(Math.round(pct || 0))); bar.classList.toggle('hot', isNum(pct) && pct >= 70);
        const legs = [...pos].sort((a, b) => Math.abs(b.unrealized_pnl_usd || 0) - Math.abs(a.unrealized_pnl_usd || 0));
        const ofEq = (v) => isNum(v) && isNum(eq) && eq > 0 ? v / eq * 100 : null;
        $('kpi-unreal').closest('.kpi').hidden = false;   // Mesa: não realizado é célula da faixa de KPIs
        $('kpi-unreal').innerHTML = esc(fmt.money(s.unrealized_pnl, { signed: true })) + brlTag(s.unrealized_pnl); $('kpi-unreal').className = 'kpi-v ' + cls(s.unrealized_pnl); delta('kpi-unreal-d', ofEq(s.unrealized_pnl));
        $('kpi-unreal-s').textContent = pos.length ? `${pl(pos.length, 'posição', 'posições')} · Valor ${fmt.money(sum(pos.map(q => q.notional).filter(isNum)))}` : 'Nenhuma posição aberta';
        $('kpi-unreal-legs').innerHTML = legs.slice(0, 6).map(q => `<span class="${cls(q.unrealized_pnl_usd)}">${esc(String(q.symbol || '').replace(/USDT$/, ''))} ${esc(q.side)} ${esc(fmt.money(q.unrealized_pnl_usd, { signed: true }))}${isNum(q.roe_percent) ? ` (${esc(fmt.pct(q.roe_percent, 1))})` : ''}</span>`).join('');
        $('kpi-pnl').innerHTML = esc(fmt.money(today, { signed: true })) + brlTag(today); $('kpi-pnl').className = 'kpi-v ' + cls(today); delta('kpi-pnl-d', isNum(today) && isNum(eq) && eq - today > 0 ? today / (eq - today) * 100 : null);
        const bd = s.daily_pnl_breakdown || {};
        const nToday = s.closed_trades_today ?? 0;
        $('kpi-pnl-s').textContent = `${nToday} ${nToday === 1 ? 'operação fechada' : 'operações fechadas'} ${fmt.money(bd.trades, { signed: true })} · Taxas ${fmt.money(bd.commission, { signed: true })} · Financiamento ${fmt.money(bd.funding, { signed: true })}`;
        sparkline('kpi-pnl-spark', days.map(d => d.net).filter(isNum), cls(today) === 'neg' ? p.bad : p.good);
        const fund = s.funding_fee_total;
        $('kpi-funding').innerHTML = esc(fmt.money(fund, { signed: true })) + brlTag(fund); $('kpi-funding').className = 'kpi-v ' + cls(fund); delta('kpi-funding-d', ofEq(fund));
        $('kpi-funding-s').textContent = `${cls(fund) === 'neg' ? 'pago' : cls(fund) === 'pos' ? 'recebido' : 'líquido'} desde a 1ª operação · Taxas ${fmt.money(s.commission_total, { signed: true })} · Hoje ${fmt.money(s.funding_fee_today, { signed: true })}`;
        sparkline('kpi-funding-spark', days.map(d => d.cumulative).filter(isNum), p.warn);
    }
    // Linha de perpétuo de uma posição/perna: alavancagem, notional, margem, marca, liquidação, ROE (o que a exchange deu).
    function futLine(p) {
        if (!p) return '';
        const it = [
            isNum(p.leverage) ? `<span>alav. <b>${p.leverage}×</b></span>` : '',
            isNum(p.notional) ? `<span>valor <b>${esc(fmt.money(p.notional))}</b></span>` : '',
            isNum(p.margin_usd) ? `<span>margem <b>${esc(fmt.money(p.margin_usd))}</b></span>` : '',
            isNum(p.mark_price) ? `<span>marca <b>${esc(fmt.price(p.mark_price))}</b></span>` : '',
            liqCell(p.liquidation_price, p.mark_price) !== '—' ? `<span class="liq">liquidação ${liqCell(p.liquidation_price, p.mark_price)}</span>` : '',
            isNum(p.roe_percent) ? `<span>retorno sobre a margem <b class="${clsN(p.roe_percent)}">${esc(fmt.pct(p.roe_percent, 1))}</b></span>` : '',
        ].filter(Boolean);
        return it.length ? `<div class="fut">${it.join('')}</div>` : '';
    }

    // ───────── Plataforma: formulário genérico no modal, Usuários (admin) e Meu perfil ─────────
    // POST JSON; o token da sessão entra no wrapper do fetch (sendApi).
    const ME_ID = parseInt(document.body.dataset.userId, 10) || 0;
    async function apiPost(path, body, method = 'POST', code = '') {
        const r = await fetch(path, { method, headers: { 'Content-Type': 'application/json', 'X-2FA-Code': code }, body: JSON.stringify(body || {}), credentials: 'include' });
        const data = await r.json().catch(() => ({}));
        if (!r.ok || data.ok === false) throw Object.assign(new Error(data.error || ('HTTP ' + r.status)), { stale: r.headers.get('X-CSRF-Refused') === '1' });
        return data;
    }
    // Falha ao pausar, retomar, frear ou fechar. stale = página desatualizada: o app na tela inicial do iPhone não tem recarregar próprio.
    function failModal(title, hint, stale) {
        return formModal(stale
            ? { title: 'Página desatualizada', hint: 'Nada foi feito. Recarregue e tente de novo.', submit: 'Recarregar', cancel: 'Agora não', stay: true, onSubmit: () => location.reload() }   // stay: no celular, fechar a janela faz history.back(), que cancelava o reload
            : { title, hint, cancel: 'Entendi' });
    }
    // formModal({title, hint, fields:[{name,label,type,value,required,hint,options:[[v,label]]}], submit, cancel, onSubmit, cls, stay}) → Promise(resultado de onSubmit | null)
    // Sem campos vira um aviso (ex.: senha gerada) com só o botão de fechar. onSubmit lança Error → mensagem no form.
    // cls: classe extra no cartão (visual próprio, ex. buy-modal); stay: o onSubmit bem-sucedido NÃO fecha (o fluxo segue no modal).
    const fm = $('form-modal'), fmForm = $('form-modal-form'), fmFields = $('form-fields'), fmErr = $('form-error');
    let fmResolve = null, fmSubmit = null, fmFocus = null, fmStay = false;
    function formModal(o) {
        fmForm.className = 'modal-card form-card' + (o.cls ? ' ' + o.cls : ''); fmStay = !!o.stay;
        $('form-title').textContent = o.title; $('form-hint').innerHTML = o.hint || ''; $('form-hint').hidden = !o.hint;
        fmFields.innerHTML = (o.fields || []).map(f => {
            const id = 'ff-' + f.name, req = f.required ? ' required' : '';
            const input = f.type === 'select'
                ? `<select id="${id}" name="${esc(f.name)}">${(f.options || []).map(([v, l]) => `<option value="${esc(v)}"${String(v) === String(f.value ?? '') ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>`
                : `<input id="${id}" name="${esc(f.name)}" type="${esc(f.type || 'text')}" value="${esc(f.value ?? '')}" autocomplete="${esc(f.autocomplete || 'off')}" autocapitalize="none" spellcheck="false"${req}${f.placeholder ? ` placeholder="${esc(f.placeholder)}"` : ''}${f.inputmode ? ` inputmode="${esc(f.inputmode)}"` : ''}>`;
            return `<label>${esc(f.label)}${input}${f.hint ? `<small>${f.hint}</small>` : ''}</label>`;
        }).join('') + (o.body || '');
        fmErr.hidden = true; fmErr.textContent = '';
        $('form-submit').textContent = o.submit || 'Salvar'; $('form-submit').hidden = !o.onSubmit; $('form-cancel').textContent = o.cancel || (o.onSubmit ? 'Cancelar' : 'Fechar');
        fmSubmit = o.onSubmit || null; fmFocus = document.activeElement; fm.hidden = false;
        const first = fmFields.querySelector('input, select'); (first || $('form-cancel')).focus();
        return new Promise(res => { fmResolve = res; });
    }
    function closeForm(result) { fm.hidden = true; const r = fmResolve; fmResolve = null; fmSubmit = null; if (fmFocus) fmFocus.focus(); if (r) r(result ?? null); }
    $('form-cancel').addEventListener('click', () => closeForm(null));
    fm.addEventListener('click', (e) => { if (e.target === fm) closeForm(null); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !fm.hidden && (!bc || bc.hidden)) closeForm(null); });
    fmForm.addEventListener('submit', async (e) => {
        e.preventDefault(); if (!fmSubmit) return closeForm(null);
        const vals = {}; new FormData(fmForm).forEach((v, k) => { vals[k] = String(v); });
        $('form-submit').disabled = true; fmErr.hidden = true;
        try { const out = await fmSubmit(vals); if (!fmStay) closeForm(out ?? true); }
        catch (err) { fmErr.textContent = err.message || String(err); fmErr.hidden = false; }
        finally { $('form-submit').disabled = false; }
    });
    // Senha gerada: mostrada UMA vez (não fica em lugar nenhum), com botão de copiar.
    function showSecret(title, who, secret) {
        const html = `<p class="cs">Anote agora: esta senha de <b>${esc(who)}</b> não é mostrada de novo.</p><div class="secret-box"><code id="secret-val">${esc(secret)}</code><button type="button" class="btn btn-quiet btn-xs" id="secret-copy">Copiar</button></div>`;
        formModal({ title, body: html });
        const b = $('secret-copy'); if (b) b.addEventListener('click', async () => { try { await navigator.clipboard.writeText(secret); b.textContent = 'Copiado'; } catch (e) { b.textContent = 'Selecione e copie'; } });
    }
    // Moeda inicial (sem par default): conta sem escolha abre este aviso (1× por conta nesta aba) e o play fica travado;
    // depois, "Trocar moeda inicial" no Controle rápido (o servidor exige robô pausado e sem posição na moeda atual).
    // 1 vaga na faixa = rádio (vals.sc); mais vagas = caixas sc-<MOEDA>.
    const startCoinsFrom = (vals, slots) => {
        const c = vals.sc ? [vals.sc] : Object.keys(vals).filter(k => k.startsWith('sc-')).map(k => k.slice(3));
        if (!c.length) throw new Error('Escolha uma moeda.');
        if (c.length > slots) throw new Error(slots === 1 ? 'A faixa da sua banca tem 1 vaga: escolha 1 moeda.' : `A faixa da sua banca tem ${slots} vagas: escolha até ${slots} moedas.`);
        return c;
    };
    const coinPicker = (coins, type, cur) => {   // moeda inicial e Trocar
        const label = { green: 'verde', yellow: 'amarelo', red: 'vermelho' }, cl = { green: 'l', yellow: 'w', red: 's' };
        return `<div class="sc-list" role="group" aria-label="Moedas">${coins.map(c => `<label class="sc-item"><input type="${type}" name="${type === 'checkbox' ? 'sc-' + esc(c.coin) : 'sc'}" value="${esc(c.coin)}"${cur.has(c.coin) ? ' checked' : ''}><b>${esc(c.coin)}</b>${label[c.color] ? `<span class="side mini ${cl[c.color]}">${label[c.color]}</span>` : ''}${c.rank ? `<small class="dim">${c.rank}º</small>` : ''}</label>`).join('')}</div>`;
    };
    let startCoinShown = null;
    function renderStartCoin(sc) {
        const mine = !!sc && !observer;
        const btn = $('ctl-start-coin'); btn.hidden = !mine;
        btn.textContent = mine && sc.needed ? 'Escolher moeda inicial' : 'Trocar moeda inicial';
        btn.classList.toggle('need', mine && !!sc.needed);   // sem moeda o robô não opera: vira o botão principal do Controle
        btn.title = mine && sc.needed ? 'Escolher a moeda em que o robô vai começar' : 'Escolher outra moeda para o robô começar (com o robô pausado)';
        if (sc && sc.needed) {
            $('ctl-resume').disabled = $('btn-resume').disabled = true;
            $('ctl-resume').title = 'Escolha a moeda inicial antes de dar play';
        }
        const steps = !APP && $('start-card');   // nos primeiros passos a moeda tem a vez dela na lista: nada de abrir sozinho
        if (mine && sc.needed && !steps && startCoinShown !== String(accountId())) { startCoinShown = String(accountId()); openStartCoin(true, true); }
    }
    async function openStartCoin(first, auto) {
        if (APP && APP.flow) return APP.flow.startCoin(auto);
        const id = accountId() || document.body.dataset.accountId;
        let d;
        try { d = await fetch(`/api/accounts/${encodeURIComponent(id)}/start_coins`, { credentials: 'include' }).then(r => r.json()); }
        catch (e) { d = { ok: false, error: e.message }; }
        if (!d || !d.ok) return formModal({ title: 'Moeda inicial', hint: esc((d && d.error) || 'Não deu para carregar as moedas.') });
        const multi = d.slots > 1, cur = new Set(d.chosen || (d.pairs || []).map(coinBase));
        const body = coinPicker(d.coins, multi ? 'checkbox' : 'radio', cur);
        const hint = (first ? '<b>O robô está pausado e não opera nenhuma moeda até você escolher.</b> ' : 'Só com o robô pausado e sem posição aberta na moeda atual. ')
            + `Escolha ${multi ? `até ${d.slots} moedas (a faixa da sua banca tem ${d.slots} vagas; as que sobrarem o robô preenche pelo ranking)` : 'a moeda'} em que o robô vai começar. Ele passa a operar quando você der play em Retomar.`;
        const ok = await formModal({ title: first ? 'Escolha a moeda inicial' : 'Trocar moeda inicial', hint, body, submit: 'Confirmar moeda',
            onSubmit: (v) => apiPost(`/api/accounts/${encodeURIComponent(id)}/start_coins`, { coins: startCoinsFrom(v, d.slots) }) });
        if (ok) reqRefresh();
    }
    $('ctl-start-coin').addEventListener('click', () => openStartCoin(!!(state.live && state.live.start_coin || {}).needed));
    $('bot-st-act').addEventListener('click', buyCredits);   // "Comprar créditos" do Status do robô, quando o crédito acaba
    const PW_FIELD = (label, hint) => ({ name: 'password', label, type: 'password', autocomplete: 'new-password', hint: hint || 'em branco = o painel gera uma senha e mostra uma vez' });

    // Menu do perfil (avatar do topo): abre/fecha com clique, Esc e clique fora; no celular recebe câmbio + tema.
    const profileBtn = $('profile-btn'), userMenu = $('user-menu');
    const menuOpen = (on) => { userMenu.hidden = !on; profileBtn.setAttribute('aria-expanded', String(on)); };
    profileBtn.addEventListener('click', () => menuOpen(userMenu.hidden));
    document.addEventListener('click', (e) => { if (!userMenu.hidden && !$('profile').contains(e.target)) menuOpen(false); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !userMenu.hidden) { menuOpen(false); profileBtn.focus(); } });
    { const mq = matchMedia('(max-width: 760px)'), tools = $('top-tools');
      const place = () => (mq.matches || APP ? $('um-tools') : $('clock').parentNode).insertBefore(tools, mq.matches || APP ? null : $('clock'));
      place(); mq.addEventListener('change', place); }
    // Layout (Mesa | Órbita): grava no usuário e recarrega, porque o servidor escolhe a folha de estilo e a marcação
    $$('[data-layout-set]').forEach(b => b.addEventListener('click', async () => {
        if (b.getAttribute('aria-checked') === 'true') return;
        $$('[data-layout-set]').forEach(x => { x.disabled = true; });
        try { await apiPost('/api/me/layout', { layout: b.dataset.layoutSet }); location.reload(); }
        catch (err) { $$('[data-layout-set]').forEach(x => { x.disabled = false; }); menuOpen(false); formModal({ title: 'Não deu para trocar o layout', hint: esc(err.message) }); }
    }));
    $('password-btn').addEventListener('click', async () => {
        menuOpen(false);
        const ok = await formModal({ title: 'Meu perfil', hint: 'Trocar a senha de acesso ao painel.', submit: 'Trocar senha',
            fields: [{ name: 'current', label: 'Senha atual', type: 'password', autocomplete: 'current-password', required: true },
                     { name: 'new', label: 'Nova senha', type: 'password', autocomplete: 'new-password', required: true, hint: 'Mínimo 8 caracteres' },
                     { name: 'again', label: 'Repita a nova senha', type: 'password', autocomplete: 'new-password', required: true }, ...CODE_FIELDS],
            onSubmit: (v) => apiPost('/api/me/password', v, 'POST', v.code) });
        if (ok) formModal({ title: 'Senha alterada', hint: 'A nova senha já vale no próximo login.' });
    });

    // ───────── 2FA (app autenticador) ─────────
    // Com 2FA ativo, as ações sensíveis pedem o código num modal e mandam em X-2FA-Code; sem 2FA passam direto.
    const TWOFA = document.body.getAttribute('data-2fa') === '1';
    const CODE_FIELD = { name: 'code', label: 'Código do app autenticador', inputmode: 'numeric', autocomplete: 'one-time-code', required: true, placeholder: '6 dígitos', hint: 'Ou um código de recuperação' };
    const CODE_FIELDS = TWOFA ? [CODE_FIELD] : [];
    async function askCode() {
        if (!TWOFA) return '';
        const out = await formModal({ title: 'Confirme com o código', hint: 'Abra o app autenticador no celular e digite o código de 6 dígitos.', submit: 'Confirmar', fields: [CODE_FIELD], onSubmit: (v) => v.code });
        return typeof out === 'string' ? out : null;
    }
    async function twofaSetup() {
        menuOpen(false);
        let setup; try { setup = await apiPost('/api/2fa/setup'); } catch (e) { formModal({ title: 'Não deu', hint: esc(e.message) }); return; }
        const body = `<div class="twofa-qr">${setup.qr_svg}</div><p class="cs">Não consegue ler o QR? Digite esta chave no app: <code>${esc(setup.secret)}</code></p>`;
        const out = await formModal({ title: 'Ativar 2FA', hint: 'Instale o <b>Google Authenticator</b> ou <b>Authy</b> no celular, toque em adicionar e aponte a câmera para o QR. Depois digite o código que aparecer.',
            body, fields: [CODE_FIELD], submit: 'Ativar', onSubmit: (v) => apiPost('/api/2fa/enable', { code: v.code }) });
        if (!out || !out.recovery) return;
        await twofaCodes(out.recovery);
        location.reload();   // menu/gate passam a refletir "2FA ativo"
    }
    function twofaCodes(codes) {   // mostrados uma vez só; resolve ao fechar
        const shown = formModal({ title: '2FA ativado', body: `<p class="cs">Guarde estes <b>códigos de recuperação</b> num lugar seguro (anotados ou no gerenciador de senhas). Cada um entra UMA vez no lugar do app, se você perder o celular. Eles não serão mostrados de novo.</p><ul class="twofa-codes">${codes.map(c => `<li>${esc(c)}</li>`).join('')}</ul><button type="button" class="btn btn-quiet btn-xs" id="secret-copy">Copiar</button>` });
        const b = $('secret-copy'); if (b) b.addEventListener('click', async () => { try { await navigator.clipboard.writeText(codes.join('\n')); b.textContent = 'Copiado'; } catch (e) { b.textContent = 'Selecione e copie'; } });
        return shown;
    }
    async function twofaDisable() {
        menuOpen(false);
        const ok = await formModal({ title: 'Desativar 2FA', hint: 'Sem o 2FA, só a senha protege o painel. Confirme com a senha e um código do app.', submit: 'Desativar',
            fields: [{ name: 'password', label: 'Senha atual', type: 'password', autocomplete: 'current-password', required: true }, CODE_FIELD],
            onSubmit: (v) => apiPost('/api/2fa/disable', { password: v.password }, 'POST', v.code) });
        if (ok) location.reload();
    }
    $('twofa-btn').addEventListener('click', TWOFA ? twofaDisable : twofaSetup);
    if ($('twofa-gate-start')) $('twofa-gate-start').addEventListener('click', twofaSetup);

    // Notificações Web Push (só com data-push-key no body = flag + chaves VAPID no servidor): registra /sw.js,
    // mostra o estado e alterna assinar (permissão + pushManager.subscribe + POST) / desassinar (DELETE).
    const pushBtn = $('push-btn'), PUSH_KEY = document.body.dataset.pushKey || '';
    if (pushBtn && PUSH_KEY) (async () => {
        const stateEl = $('push-state'), ios = /iP(hone|ad)/.test(navigator.userAgent), standalone = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
        const b64 = (s) => Uint8Array.from(atob((s + '==='.slice((s.length + 3) % 4)).replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
        if (!('serviceWorker' in navigator) || !('PushManager' in window)) { pushBtn.hidden = true; stateEl.textContent = ios && !standalone ? 'No iPhone: Compartilhar → Adicionar à Tela de Início, depois ative aqui.' : 'Navegador sem suporte a notificações.'; return; }
        let reg, sub = null;
        try { reg = await navigator.serviceWorker.register('/sw.js'); sub = await reg.pushManager.getSubscription(); } catch (e) { pushBtn.hidden = true; stateEl.textContent = 'Notificações indisponíveis: ' + e.message; return; }
        const show = () => {
            const denied = Notification.permission === 'denied';
            pushBtn.textContent = sub ? 'Desativar notificações' : 'Ativar notificações'; pushBtn.disabled = denied;
            stateEl.textContent = denied ? 'Bloqueadas pelo navegador (libere nas configurações do site).' : sub ? 'Notificações ativas neste aparelho.' : 'Desativadas.';
        };
        show();
        // a moeda do painel só existe neste navegador: conta ao servidor ao abrir e a cada troca, em fila para a última valer
        let sent = Promise.resolve();
        const sendCurrency = () => { sent = sent.then(() => sub && apiPost('/api/push/subscribe', { endpoint: sub.endpoint, currency }, 'PATCH')).catch(e => console.warn('moeda do push falhou:', e)); };
        sendCurrency(); $('fx-toggle').addEventListener('click', sendCurrency);
        pushBtn.addEventListener('click', async () => {
            pushBtn.disabled = true;
            try {
                if (sub) { await apiPost('/api/push/subscribe', { endpoint: sub.endpoint }, 'DELETE'); await sub.unsubscribe(); sub = null; }
                else {
                    if (await Notification.requestPermission() !== 'granted') return show();
                    sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64(PUSH_KEY) });
                    await apiPost('/api/push/subscribe', { ...sub.toJSON(), currency });
                }
            } catch (e) { stateEl.textContent = 'Não deu: ' + e.message; pushBtn.disabled = false; return; }
            pushBtn.disabled = false; show();
        });
    })();

    // Usuários (só admin; a página nem existe no HTML dos demais).
    const usersTable = $('users-table');
    async function loadUsers() {
        if (!usersTable) return;
        try {
            const r = await fetch('/api/users', { credentials: 'include' }); if (!r.ok) throw new Error('HTTP ' + r.status);
            renderUsers((await r.json()).users || []); $('users-error').hidden = true;
        } catch (e) { $('users-error').textContent = 'Não deu pra carregar os usuários: ' + e.message; $('users-error').hidden = false; }
    }
    function renderUsers(list) {
        const tb = usersTable.querySelector('tbody');
        if (!list.length) { tb.innerHTML = '<tr><td colspan="6" class="empty">Nenhum usuário.</td></tr>'; return; }
        tb.innerHTML = list.map(u => {
            const me = u.id === ME_ID, admin = u.role === 'admin';
            return `<tr class="${u.active ? '' : 'off'}" data-id="${u.id}">
                <td class="who"><b>${esc(u.display_name || u.username)}${me ? ' <small class="dim">(você)</small>' : ''}</b><small class="dim">${esc(u.username)}</small></td>
                <td class="sans"><span class="tag ${admin ? 'admin' : ''}">${admin ? 'admin' : 'user'}</span></td>
                <td class="r">${u.accounts}</td>
                <td class="sans">${esc(fmt.date(u.created_at))}</td>
                <td class="sans"><span class="tag ${u.active ? 'on' : 'off'}">${u.active ? 'ativo' : 'desativado'}</span></td>
                <td class="sans"><div class="row-acts">
                    <button class="btn" data-act="password" type="button">Redefinir senha</button>
                    <button class="btn ${admin ? 'warn' : ''}" data-act="role" type="button" ${me ? 'disabled title="você não altera o próprio papel"' : ''}>${admin ? 'Rebaixar a user' : 'Promover a admin'}</button>
                    <button class="btn ${u.active ? 'bad' : 'good'}" data-act="active" type="button" ${me ? 'disabled title="você não desativa a si mesmo"' : ''}>${u.active ? 'Desativar' : 'Ativar'}</button>
                </div></td></tr>`;
        }).join('');
    }
    if (usersTable) {
        $('users-new').addEventListener('click', async () => {
            const out = await formModal({ title: 'Novo usuário', hint: 'O usuário entra pelo mesmo login do painel.', submit: 'Criar',
                fields: [{ name: 'username', label: 'Login', required: true, placeholder: 'ex.: maria', hint: '3 a 32 caracteres: letras, números, ponto, hífen ou _' },
                         { name: 'display_name', label: 'Nome de exibição', placeholder: 'opcional' },
                         { name: 'role', label: 'Papel', type: 'select', value: 'user', options: [['user', 'User — vê só as próprias contas'], ['admin', 'Admin — gerencia usuários e contas']] },
                         PW_FIELD('Senha inicial'), ...CODE_FIELDS],
                onSubmit: (v) => apiPost('/api/users', v, 'POST', v.code) });
            if (out) { loadUsers(); if (out.password) showSecret('Usuário criado', out.user.username, out.password); }
        });
        usersTable.addEventListener('click', async (e) => {
            const b = e.target.closest('button[data-act]'); if (!b || b.disabled) return;
            const tr = b.closest('tr'), id = tr.dataset.id, name = tr.querySelector('.who small').textContent, act = b.dataset.act;
            if (act === 'password') {
                const out = await formModal({ title: `Redefinir senha de ${name}`, submit: 'Redefinir', fields: [PW_FIELD('Nova senha'), ...CODE_FIELDS], onSubmit: (v) => apiPost(`/api/users/${id}/password`, v, 'POST', v.code) });
                if (out && out.password) showSecret('Senha redefinida', name, out.password); else if (out) formModal({ title: 'Senha redefinida', hint: `A nova senha de <b>${esc(name)}</b> já vale.` });
            } else if (act === 'role') {
                const toAdmin = b.textContent.startsWith('Promover');
                ask(toAdmin ? `Promover ${name} a admin` : `Rebaixar ${name} a user`, toAdmin ? 'Admin gerencia usuários e todas as contas da plataforma.' : 'Passa a ver só as próprias contas.', async () => { const code = await askCode(); if (code === null) return; try { await apiPost(`/api/users/${id}/role`, { role: toAdmin ? 'admin' : 'user' }, 'POST', code); loadUsers(); } catch (err) { formModal({ title: 'Não deu', hint: esc(err.message) }); } });
            } else if (act === 'active') {
                const off = b.textContent === 'Desativar';
                ask(off ? `Desativar ${name}` : `Ativar ${name}`, off ? 'Deixa de conseguir entrar (sessões abertas caem). Nada é apagado; dá pra reativar depois.' : 'Volta a conseguir entrar no painel.', async () => { try { await apiPost(`/api/users/${id}/active`, { active: !off }); loadUsers(); } catch (err) { formModal({ title: 'Não deu', hint: esc(err.message) }); } });
            }
        });
    }
    function usersVisible(on) { if (on) loadUsers(); }

    // Contas (todos; admin vê todas com o dono). Chaves só na criação/substituição; nunca voltam.
    const acctTable = $('accounts-table'), IS_ADMIN = document.body.dataset.role === 'admin';
    const KEY_FIELDS = [{ name: 'api_key', label: 'API key', required: true, autocomplete: 'off' },
                        { name: 'api_secret', label: 'Secret', type: 'password', required: true, autocomplete: 'off' },
                        { name: 'passphrase', label: 'Passphrase', type: 'password', required: true, autocomplete: 'off', hint: 'a chave precisa de Futuros: leitura e escrita (ordens e posições), sem saque, liberada para o IP do servidor; só leitura não deixa o robô operar' }];
    const ENV_FIELD = { name: 'environment', label: 'Ambiente', type: 'select', value: 'demo', options: [['demo', 'Demo (paper trading da Bitget)'], ['prod', 'Produção (dinheiro real)']], hint: 'As chaves de demo e de produção são diferentes na Bitget' };
    const CPF_FIELD = { name: 'cpf', label: 'CPF', required: true, placeholder: '000.000.000-00', hint: 'obrigatório: 11 dígitos do titular, com ou sem pontos e traço, para o PIX automático (Asaas); fica guardado só com dígitos e aparece mascarado' };
    const KEY_UNCHECKED = 'Não deu para conferir na Bitget se a chave permite saque; confira lá que ela está sem saque.';
    let usersForOwner = null;
    async function loadAccounts() {
        try {
            const r = await fetch('/api/accounts', { credentials: 'include' }); if (!r.ok) throw new Error('HTTP ' + r.status);
            renderAccounts((await r.json()).accounts || []); $('accounts-error').hidden = true;
        } catch (e) { $('accounts-error').textContent = 'Não deu pra carregar as contas: ' + e.message; $('accounts-error').hidden = false; }
    }
    function renderAccounts(list) {
        const tb = acctTable.querySelector('tbody'), cols = IS_ADMIN ? 8 : 7;
        if (!list.length) { tb.innerHTML = `<tr><td colspan="${cols}" class="empty">Nenhuma conta. Cadastre a primeira em "+ Nova conta".</td></tr>`; return; }
        tb.innerHTML = list.map(a => {
            const chk = a.last_check_at ? `<span class="tag ${a.last_check_ok ? 'on' : 'off'}">${a.last_check_ok ? 'ok' : 'erro'}</span> <small class="dim">${esc(fmt.dateTime(a.last_check_at))}</small>${a.last_check_ok ? '' : `<br><small class="neg">${esc(a.last_check_msg)}</small>`}` : '<span class="dim">nunca</span>';
            const wd = a.key_withdraw ? '<br><small class="neg">a chave permite saque: troque por uma sem saque</small>' : a.has_keys && a.key_withdraw === null ? '<br><small class="dim">permissão de saque não conferida</small>' : '';
            return `<tr class="${a.active ? '' : 'off'}" data-id="${a.id}" data-label="${esc(a.label)}" data-env="${a.environment}" data-bot="${a.has_bot ? 1 : 0}" data-cpf="${esc(a.cpf || '')}">
                <td class="who"><b>${esc(a.label)}</b><small class="dim">${esc(a.exchange)} · #${a.id}</small></td>
                ${IS_ADMIN ? `<td class="sans">${esc(a.owner)}</td>` : ''}
                <td class="key">${a.has_keys ? '····' + esc(a.key_last4) : '<span class="tag warn">sem chaves</span>'}</td>
                <td class="sans">${envTag(a.environment)}</td>
                <td class="sans"><span class="tag ${a.active ? 'on' : 'off'}">${a.active ? 'ativa' : 'desativada'}</span> <span class="tag ${a.has_bot ? 'admin' : ''}">${a.has_bot ? 'bot' : 'só leitura'}</span></td>
                <td class="sans">${chk}${wd}</td>
                <td class="sans">${esc(fmt.date(a.created_at))}</td>
                <td class="sans"><div class="row-acts">
                    <button class="btn good" data-act="test" type="button" ${a.has_keys ? '' : 'disabled'}>Testar conexão</button>
                    <button class="btn" data-act="edit" type="button">Editar</button>
                    <button class="btn warn" data-act="keys" type="button">Substituir chaves</button>
                    ${IS_ADMIN && a.id !== 1 ? `<button class="btn" data-act="credits" data-pct="${a.credit_pct}" type="button">Créditos</button>` : ''}
                    ${IS_ADMIN && a.id !== 1 ? `<button class="btn ${a.worker_enabled ? 'warn' : 'good'}" data-act="worker" type="button" ${a.active && a.has_keys ? '' : 'disabled title="conta inativa ou sem chaves"'}>${a.worker_enabled ? 'Desligar bot' : 'Ligar bot'}</button>` : ''}
                    <button class="btn ${a.active ? 'bad' : 'good'}" data-act="active" type="button" ${a.id === 1 && a.active ? 'disabled title="conta do bot deste processo"' : ''}>${a.active ? 'Desativar' : 'Ativar'}</button>
                </div></td></tr>`;
        }).join('');
    }
    if (acctTable) {
        $('accounts-new').addEventListener('click', async () => {
            if (IS_ADMIN && !usersForOwner) { try { const r = await fetch('/api/users', { credentials: 'include' }); usersForOwner = ((await r.json()).users || []).filter(u => u.active); } catch (e) { usersForOwner = []; } }
            if (!IS_ADMIN) {   // o servidor exige o aceite da versão vigente antes de o cliente conectar uma conta
                const t = await fetch('/api/me', { credentials: 'include' }).then(r => r.json()).then(d => d.terms).catch(() => null);
                if (t && !t.accepted_at && !await formModal({ title: 'Termos de uso', hint: `Antes de conectar uma conta, leia os <a href="/termos" target="_blank" rel="noopener">termos de uso</a> (versão ${esc(t.version)}, de ${esc(t.date)}). Eles explicam o risco de perder todo o capital e como o serviço é cobrado.`,
                    submit: 'Li e aceito os termos', onSubmit: () => apiPost('/api/me/terms', { version: t.version }) })) return;
            }
            const fields = [{ name: 'exchange', label: 'Exchange', type: 'select', value: 'bitget', options: [['bitget', 'Bitget (futuros USDT-M)']] },
                            { name: 'label', label: 'Rótulo', placeholder: 'ex.: Bitget principal', hint: 'Como a conta aparece no seletor do topo' },
                            ENV_FIELD];
            if (IS_ADMIN && usersForOwner.length) fields.push({ name: 'user_id', label: 'Dono', type: 'select', value: String(ME_ID), options: usersForOwner.map(u => [String(u.id), `${u.display_name || u.username} (${u.username})`]) });
            fields.push(CPF_FIELD);
            const out = await formModal({ title: 'Nova conta', hint: 'As chaves são cifradas ao salvar e não são exibidas depois. O perfil inicial sai da banca: menos de 2.000 USDT = Moderado; 2.000 ou mais = Agressivo (você troca depois na Estratégia).', submit: 'Cadastrar', fields: fields.concat(KEY_FIELDS), onSubmit: (v) => apiPost('/api/accounts', v) });
            if (out && startLoad) { location.hash = '#overview'; return startLoad(); }   // primeiros passos: a lista conta o que vem depois
            if (out) { loadAccounts(); formModal({ title: 'Conta cadastrada', hint: (out.account.key_withdraw === null ? KEY_UNCHECKED + ' ' : '') + 'Use "Testar conexão" para validar as chaves. O seletor de conta no topo aparece depois de recarregar a página.' }); }
        });
        acctTable.addEventListener('click', async (e) => {
            const b = e.target.closest('button[data-act]'); if (!b || b.disabled) return;
            const tr = b.closest('tr'), id = tr.dataset.id, name = tr.dataset.label, act = b.dataset.act;
            if (act === 'test') {
                b.disabled = true; b.textContent = 'Testando…';
                try { const r = await apiPost(`/api/accounts/${id}/test`); formModal({ title: `Conexão ok — ${name}`, hint: `Saldo total <b>${esc(fmt.money(r.equity))}</b> · Disponível <b>${esc(fmt.money(r.available))}</b> · <b>${r.positions}</b> ${r.positions === 1 ? 'Posição aberta' : 'Posições abertas'}.${r.withdraw ? ' <b class="neg">A chave permite saque: troque por uma sem saque.</b>' : r.withdraw === null ? ' ' + KEY_UNCHECKED : ''}` }); }
                catch (err) { formModal({ title: `Falhou — ${name}`, hint: `A corretora respondeu: <b>${esc(err.message)}</b>` }); }
                loadAccounts();
            } else if (act === 'edit') {
                // a conta do bot segue o ambiente do processo: só o rótulo é editável nela
                const fields = [{ name: 'label', label: 'Rótulo', value: name, required: true }];
                if (tr.dataset.bot !== '1') fields.push({ ...ENV_FIELD, value: tr.dataset.env });
                if (IS_ADMIN) fields.push({ ...CPF_FIELD, value: tr.dataset.cpf, hint: tr.dataset.cpf ? 'mascarado; digite o CPF completo para trocar' : CPF_FIELD.hint });
                const ok = await formModal({ title: `Editar ${name}`, fields, submit: 'Salvar', onSubmit: async (v) => {
                    const r = await apiPost(`/api/accounts/${id}/label`, { label: v.label });
                    if (v.environment && v.environment !== tr.dataset.env) await apiPost(`/api/accounts/${id}/environment`, { environment: v.environment });
                    if (IS_ADMIN && v.cpf !== tr.dataset.cpf && !/\*/.test(v.cpf)) await apiPost(`/api/accounts/${id}/cpf`, { cpf: v.cpf });   // valor mascarado = não mexeu
                    return r; } });
                if (ok) loadAccounts();
            } else if (act === 'keys') {
                if (await formModal({ title: `Substituir chaves de ${name}`, hint: 'As três chaves são trocadas juntas; as antigas deixam de valer no painel. O robô ligado só usa a chave nova depois de reiniciar: não apague a antiga na Bitget antes disso.', submit: 'Substituir', fields: [...KEY_FIELDS, ...CODE_FIELDS], onSubmit: (v) => apiPost(`/api/accounts/${id}/keys`, v, 'POST', v.code) })) loadAccounts();
            } else if (act === 'credits') {
                if (await creditsTopup(id, name, b.dataset.pct)) loadAccounts();
            } else if (act === 'active') {

                const off = b.textContent === 'Desativar';
                ask(off ? `Desativar ${name}` : `Ativar ${name}`, off ? 'Some do seletor e das rotas de dados; o bot da conta é desligado; as chaves ficam guardadas. Dá pra reativar depois.' : 'Volta ao seletor e às rotas de dados.', async () => { try { await apiPost(`/api/accounts/${id}/active`, { active: !off }); loadAccounts(); } catch (err) { formModal({ title: 'Não deu', hint: esc(err.message) }); } });
            } else if (act === 'worker') {
                const off = b.textContent === 'Desligar bot';
                ask(off ? `Desligar o bot de ${name}` : `Ligar o bot de ${name}`, off ? 'O worker salva o estado e encerra em até 30 s; posições abertas ficam na corretora sem acompanhamento.' : 'O worker sobe pausado em até 30 s (se o servidor tiver vaga); depois é só Retomar no painel.', async () => { try { await apiPost(`/api/accounts/${id}/worker`, { enabled: !off }); loadAccounts(); } catch (err) { formModal({ title: 'Não deu', hint: esc(err.message) }); } });
            }
        });
    }
    function accountsVisible(on) { if (on) loadAccounts(); }

    // Recarga manual (admin) com extrato resumido; usada na página Contas e na página Créditos. Devolve a resposta do POST (ou null).
    async function creditsTopup(id, name, pct) {
        let cur = null; try { const r = await fetch(`/api/accounts/${id}/credits`, { credentials: 'include' }); cur = await r.json(); } catch (e) { cur = null; }
        const rate = cur && isNum(cur.rate_brl) ? cur.rate_brl : fxRate();
        const brl = fmtBrl;
        const line = (e) => e.kind === 'topup' && isNum(e.amount_brl) ? `${brl(e.amount_brl)} → ${fmt.num(e.amount, 2)} USDT @ ${fmt.num(e.rate)}` : `${e.kind === 'topup' ? '+' : '−'}${fmt.money(e.amount)}`;
        const ledger = cur && cur.ledger && cur.ledger.length ? '<br>Últimos lançamentos: ' + cur.ledger.slice(0, 5).map(e => `<span class="spill ${e.kind === 'topup' ? 'ok' : 'pend'}">${e.kind === 'topup' ? 'Recarga' : 'Cobrança'}</span> ${esc(line(e))} <small class="dim">${esc(fmt.dateTime(e.ts))}${e.note && !isNum(e.amount_brl) ? ' · ' + esc(e.note) : ''}</small>`).join('; ') : '';
        const pending = formModal({ title: `Créditos de ${name}`, hint: `Saldo atual <b>${cur ? esc(fmt.money(cur.balance)) : '—'}</b>${cur && fmt.moneyAlt(cur.balance) ? ` (${esc(fmt.moneyAlt(cur.balance))})` : ''}. O cliente paga em reais por PIX (mínimo R$ 50,00); o valor vira USDT pela cotação de agora. Com saldo ≤ 0 o martingale não abre ciclo novo.${ledger}`, submit: 'Lançar',
            fields: [{ name: 'amount_brl', label: 'Valor em R$', value: '', placeholder: '0,00', hint: rate ? `cotação ${esc(fmt.num(rate))} · ≈ <span id="ff-brl-usdt">0,00</span> USDT · <a href="#" id="ff-adv">avançado: valor em USDT</a>` : 'cotação indisponível; tente de novo · <a href="#" id="ff-adv">avançado: valor em USDT</a>' },
                     { name: 'amount', label: 'Valor em USDT (manual)', value: '0', hint: 'sem conversão; 0 = só alterar o percentual' },
                     { name: 'credit_pct', label: '% do lucro líquido por ciclo positivo', value: pct },
                     { name: 'note', label: 'Observação', placeholder: 'ex.: PIX 28/11' }],
            onSubmit: (v) => {
                const amount_brl = moneyIn(v.amount_brl || ''), amount = moneyIn(v.amount);   // sem cotação o campo em R$ vem desabilitado (fora do form)
                if (isNaN(amount_brl) || isNaN(amount)) throw new Error('Valor inválido: use vírgula só para os centavos, sem ponto de milhar (ex.: 1234,56). Nada foi lançado.');
                return apiPost(`/api/accounts/${id}/credits`, { amount_brl, amount, credit_pct: Number(v.credit_pct), note: v.note });
            } });
        const fBrl = $('ff-amount_brl'), fUsd = $('ff-amount');
        fBrl.disabled = !rate; fUsd.closest('label').hidden = true;
        fBrl.addEventListener('input', () => { const u = $('ff-brl-usdt'); if (u) u.textContent = fmt.num(moneyIn(fBrl.value) / rate, 2); });
        $('ff-adv').addEventListener('click', (e) => { e.preventDefault(); fUsd.closest('label').hidden = false; fUsd.focus(); });
        const out = await pending;
        if (out) { const t = out.topup; formModal({ title: `Créditos de ${name}`, hint: `${t ? `Recarga ${esc(brl(t.amount_brl))} → <b>${esc(fmt.num(t.amount_usdt, 2))} USDT</b> @ ${esc(fmt.num(t.rate))}. ` : ''}Saldo agora <b>${esc(fmt.money(out.balance))}</b> · ${out.credit_pct}% por ciclo${out.exhausted ? ' · <b>sem crédito: ciclos novos não abrem</b>' : ''}.` }); }
        return out;
    }

    // ───────── Plataforma › Clientes (admin): /api/admin/clients; clicar na linha abre a conta no painel ─────────
    const clientsTable = $('clients-table');
    // Consultas à Bitget de todos os robôs do servidor (o servidor soma, decide o nível e escreve o aviso)
    function renderApiUsage(u) {
        $('api-usage').hidden = !u; if (!u) return;
        const tone = u.level === 'ok' ? '' : u.level, use = u.blocked ? '' : tone, tile = (label, val, c = '') => `<div class="pcard ${c}"><small>${label}</small><b>${val}</b></div>`;
        $('api-usage-tiles').innerHTML = tile('No último minuto', fmt.num(u.rpm, 0), use) + tile(`Uso do limite de ${fmt.num(u.limit, 0)}`, `${fmt.num(u.pct, 0)}%`, use)
            + tile('Contas somadas', u.accounts) + tile('Recusadas no último minuto', u.refused, u.blocked ? 'bad' : u.refused ? 'warn' : '');
        const msg = $('api-usage-msg'); msg.className = tone ? `banner ${tone}` : 'cs';
        msg.textContent = u.message + (u.missing ? ` Atenção: ${u.missing} ${u.missing === 1 ? 'robô ligado ainda não informou' : 'robôs ligados ainda não informaram'} o consumo; o total real é maior.` : '')
            + (u.refused_at ? ` Última recusa da Bitget: ${fmt.time(new Date(u.refused_at * 1000).toISOString())}.` : '');
    }
    async function loadClients() {
        if (!clientsTable) return;
        const tb = clientsTable.querySelector('tbody');
        try {
            const r = await fetch('/api/admin/clients', { credentials: 'include' }); if (!r.ok) throw new Error('HTTP ' + r.status);
            const d = await r.json(); $('clients-error').hidden = true;
            $('clients-at').textContent = d.updated_at ? `atualizado ${fmt.time(d.updated_at)}` : '—';
            const w = d.workers || {}; $('clients-cap').textContent = isNum(w.max) ? `Bots: ${w.running}/${w.max} neste servidor` : '';
            renderApiUsage(d.bitget);
            const money = (v) => isNum(v) ? `<span class="${cls(v)}">${fmt.money(v, { signed: true })}</span>` : '—';
            const queue = (c) => c.worker_state === 'queued_full' ? `<br><small class="neg">fila: servidor cheio (${w.running}/${w.max})</small>` : c.worker_state === 'starting' ? '<br><small class="dim">iniciando</small>' : '';
            const st = (c) => `<span class="tag ${c.status === 'rodando' ? 'on' : c.status === 'pausado' ? 'warn' : c.status === 'parado' || c.status === 'indisponível' ? 'off' : ''}">${esc(c.status)}</span>${queue(c)}`;
            tb.innerHTML = (d.clients || []).map(c => `<tr class="clickable" data-id="${c.id}" title="Abrir ${esc(c.label)} no painel">
                <td class="who"><b>${esc(c.label)}</b><small class="dim">${esc(c.owner)} · #${c.id}${c.user_id !== ME_ID ? ' · Somente visualização' : ''}</small></td>
                <td class="sans">${envTag(c.environment)}</td><td class="sans">${st(c)}</td>
                <td class="r">${isNum(c.equity) ? fmt.money(c.equity) : '—'}</td><td class="r">${money(c.pnl_today)}</td><td class="r">${money(c.pnl_7d)}</td><td class="r">${money(c.pnl_total)}</td>
                <td class="r">${isNum(c.drawdown_pct) ? fmt.pct(c.drawdown_pct, 2, false) : '—'}</td><td class="r">${isNum(c.positions) ? c.positions : '—'}</td><td class="r">${isNum(c.max_level) ? c.max_level : '—'}</td>
                <td class="r">${fmt.money(c.credits)}</td>
                <td class="sans">${c.defensive == null ? '—' : `<button class="btn ${c.defensive ? 'warn' : ''}" type="button" data-def="${c.defensive ? 0 : 1}" data-acc="${c.id}" title="${c.defensive ? 'Desligar o modo defensivo manual' : 'Sem rodadas novas nesta conta'}">${c.defensive ? '● defensivo' : 'Modo defensivo'}</button>`}</td></tr>`).join('') || '<tr><td colspan="12" class="empty">Nenhuma conta ativa.</td></tr>';
            clientsRows = d.clients || [];
        } catch (err) { $('clients-error').textContent = 'Clientes indisponíveis: ' + err.message; $('clients-error').hidden = false; }
    }
    let clientsRows = [];
    // Freio manual por conta (admin em qualquer conta): um código 2FA serve para a leva toda ("em todas")
    async function setDefensive(ids, on) {
        const code = await askCode(); if (code === null) return;
        const fails = []; let stale = 0;
        for (const id of ids) {
            try { await apiPost(`/api/control/defensive?account=${encodeURIComponent(id)}`, { on }, 'POST', code); }
            catch (err) { fails.push(`Freio da conta #${id}: ${esc(err.message)}`); if (err.stale) stale++; }
        }
        if (fails.length) failModal('O comando falhou', fails.join('<br>'), stale === ids.length);   // loadClients apaga o aviso da página
        loadClients();
    }
    if (clientsTable) clientsTable.addEventListener('click', (e) => {
        const def = e.target.closest('button[data-def]');
        if (def) { e.stopPropagation(); setDefensive([def.dataset.acc], def.dataset.def === '1'); return; }
        const all = e.target.closest('button[data-all]');
        if (all) { e.stopPropagation(); setDefensive(clientsRows.filter(c => c.defensive != null).map(c => c.id), all.dataset.all === '1'); return; }
        const tr = e.target.closest('tr[data-id]'); if (!tr) return;
        try { localStorage.setItem(ACCT_KEY, tr.dataset.id); } catch (err) { /* storage bloqueado */ }
        location.hash = '#overview'; location.reload();   // o seletor lê a conta do storage no boot (mesmo caminho do change)
    });
    function clientsVisible(on) { if (on) loadClients(); }

    // ───────── Plataforma › Créditos (admin): /api/admin/credits — uso da ferramenta por cliente ─────────
    const creditsTable = $('credits-table');
    let creditsSort = { key: 'balance', dir: 1 };
    const fxNote = () => inBrl() ? ` · Em R$ pela cotação de agora (${fmt.num(fxRate())})` : '';   // o crédito é guardado em USDT
    const LEVELS = { ok: ['on', 'ok'], warn: ['warn', 'atenção'], bad: ['off', 'Sem crédito'], exempt: ['', 'DEMO · Sem consumo'] };
    function renderCreditsAdmin() {   // nome próprio: como `renderCredits` sobrescrevia (hoisting) o render do chip/tile de créditos do cliente
        const tb = creditsTable.querySelector('tbody'), attn = $('credits-attn').checked, d = state.credits || {}, t = d.totals || {};
        $('credits-at').textContent = (d.updated_at ? `atualizado ${fmt.time(d.updated_at)}` : '—') + fxNote();
        const tile = (label, val, cls = '') => `<div class="pcard ${cls}"><small>${label}</small><b>${val}</b></div>`;
        $('credits-totals').innerHTML = tile('Saldo total', fmt.money(t.balance || 0)) + tile('Consumido hoje', fmt.money(t.consumed_today || 0)) + tile('Consumido 7 dias', fmt.money(t.consumed_7d || 0))
            + tile('Consumido 30 dias', fmt.money(t.consumed_30d || 0)) + tile('Recargas 30 dias', fmt.money(t.topups_30d || 0))
            + tile('Em atenção', `${t.warn || 0}`, t.warn ? 'warn' : '') + tile('Sem crédito / ≤ 10%', `${t.exhausted || 0} / ${t.bad || 0}`, t.bad ? 'bad' : '');
        $$('#credits-table th[data-sort]').forEach(th => { if (th.dataset.sort === creditsSort.key) th.setAttribute('aria-sort', creditsSort.dir > 0 ? 'ascending' : 'descending'); else th.removeAttribute('aria-sort'); });
        const cmp = (a, b) => (a == null) - (b == null) || (a - b);   // nulos sempre no fim
        const rows = (d.accounts || []).filter(c => !attn || c.level === 'warn' || c.level === 'bad').sort((a, b) => cmp(a[creditsSort.key], b[creditsSort.key]) * creditsSort.dir);
        const avg = (v) => isNum(v) ? (inBrl() ? 'R$\u00a0' : '$') + fmt.num(fmt.cur(v), 4) : '—';   // centavos por rodada: 4 casas
        const lvl = (c) => { const [k, t] = LEVELS[c.level] || ['', c.level]; return `<span class="tag ${k}">${esc(c.level === 'bad' && !(c.balance <= 0) ? `≤ 10% (${fmt.num(c.pct_of_topup, 0)}%)` : t)}</span>`; };
        tb.innerHTML = rows.map(c => `<tr class="lvl-${esc(c.level)}${c.active ? '' : ' off'}" data-id="${c.id}">
            <td class="who" data-ledger="${c.id}" title="Ver extrato de ${esc(c.label)}"><b>${esc(c.label)}</b><small class="dim">${esc(c.owner)} · #${c.id} · ${[c.demo && 'demo', c.credit_pct > 0 && c.credit_pct + '%'].filter(Boolean).join(' · ')}</small></td>
            <td class="sans">${lvl(c)}</td><td class="r">${fmt.money(c.balance)}</td>
            <td class="sans">${c.last_topup ? `${esc(fmt.money(c.last_topup.amount))} <small class="dim">${esc(fmt.date(c.last_topup.ts))}</small>` : '—'}</td>
            <td class="r">${fmt.money(c.consumed_today)}</td><td class="r">${fmt.money(c.consumed_7d)}</td><td class="r">${fmt.money(c.consumed_30d)}</td>
            <td class="r">${c.rounds_30d}</td><td class="r">${avg(c.avg_cycle_cost)}</td><td class="r">${isNum(c.cycles_left) ? c.cycles_left : '—'}</td>
            <td class="r">${isNum(c.days_left) ? fmt.num(c.days_left, 1) : '—'}</td>
            <td class="sans">${(c.pending_charges || []).length ? c.pending_charges.map(p => `<span class="tag warn">${esc(fmtBrl(p.amount_brl))}</span>`).join(' ') : '—'}</td>
            <td class="sans"><small class="dim">${esc(fmt.dateTime(c.last_consume_ts))}</small></td>
            <td class="sans">${!(c.credit_pct > 0) ? '' : `<button class="btn" type="button" data-topup="${c.id}" data-pct="${c.credit_pct}" data-name="${esc(c.label)}">Recarregar</button>`}</td></tr>`).join('')
            || `<tr><td colspan="14" class="empty">${attn ? 'Nenhuma conta em atenção.' : 'Nenhuma conta de cliente com crédito.'}</td></tr>`;
    }
    async function loadCredits() {
        if (!creditsTable) return;
        try {
            const r = await fetch('/api/admin/credits', { credentials: 'include' }); if (!r.ok) throw new Error('HTTP ' + r.status);
            state.credits = await r.json(); $('credits-error').hidden = true;
            renderCreditsAdmin();
        } catch (err) { $('credits-error').textContent = 'Créditos indisponíveis: ' + err.message; $('credits-error').hidden = false; }
    }
    async function creditsLedger(id, name) {
        let cur = null; try { const r = await fetch(`/api/accounts/${id}/credits`, { credentials: 'include' }); cur = await r.json(); } catch (e) { cur = null; }
        const rows = ((cur && cur.ledger) || []).map(e => `<tr><td><small class="dim">${esc(fmt.dateTime(e.ts))}</small></td><td><span class="spill ${e.kind === 'topup' ? 'ok' : 'pend'}">${e.kind === 'topup' ? 'Recarga' : String(e.ref || '').startsWith('ia:') ? 'IA' : 'Rodada'}</span></td><td class="r ${cls(e.kind === 'topup' ? e.amount : -e.amount)}">${e.kind === 'topup' ? '+' : '−'}${esc(fmt.money(e.amount))}</td><td><small class="dim">${esc(e.ref || '')}${e.note ? ' · ' + esc(e.note) : ''}</small></td></tr>`).join('');
        formModal({ title: `Extrato de ${name}`, hint: cur ? `Saldo <b>${esc(fmt.money(cur.balance))}</b> · Últimos ${(cur.ledger || []).length} lançamentos${fxNote()}` : 'Extrato indisponível',
            body: rows ? `<div class="table-scroll"><table class="ledger">${rows}</table></div>` : '<p class="empty">Sem lançamentos.</p>' });
    }
    if (creditsTable) {
        creditsTable.addEventListener('click', async (e) => {
            const th = e.target.closest('th[data-sort]');
            if (th) { const k = th.dataset.sort; if (creditsSort.key === k) creditsSort.dir *= -1; else creditsSort = { key: k, dir: 1 }; renderCreditsAdmin(); return; }
            const top = e.target.closest('button[data-topup]');
            if (top) { if (await creditsTopup(top.dataset.topup, top.dataset.name, top.dataset.pct)) loadCredits(); return; }
            const who = e.target.closest('td[data-ledger]');
            if (who) creditsLedger(who.dataset.ledger, who.querySelector('b').textContent);
        });
        $('credits-attn').addEventListener('change', renderCreditsAdmin);
    }
    function creditsVisible(on) { if (on) loadCredits(); }

    // ───────── Moedas (página #coins): o dono da conta tira moedas do robô ─────────
    // GET/POST /api/accounts/N/blocklist. Marcada = liberada (padrão: todas). `saved` = o que o servidor tem; `draft` = o
    // que está na tela. Nada vale até Salvar; a confirmação diz o que acontece com moeda que tem posição aberta.
    // Helpers puros (tests/js/test_coins.js): a busca ignora caixa, espaços e o sufixo USDT; pendências = o que muda ao salvar.
    const coinMatch = (coin, q) => { const t = String(q || '').toUpperCase().replace(/\s+/g, '').replace(/USDT$/, ''); return !t || String(coin).toUpperCase().includes(t); };
    const coinsPending = (saved, draft) => ({ block: [...draft].filter(c => !saved.has(c)).sort(), allow: [...saved].filter(c => !draft.has(c)).sort() });
    const listPt = (a) => a.length < 2 ? (a[0] || '') : `${a.slice(0, -1).join(', ')} e ${a[a.length - 1]}`;
    // "Bloquear todas": lista longa vira contagem (a barra de pendências não vira um parágrafo)
    const coinsList = (a) => a.length > 8 ? `${a.length} moedas` : listPt(a);
    // marca "bloquear todas, inclusive as novas" (`all`): só "Bloquear todas" liga; liberar qualquer moeda desliga
    const COINS_ALL_MSG = 'Todas bloqueadas, inclusive moedas que entrarem depois. O robô não abre ciclos novos.';
    const coinsPayload = (draft, all) => ({ blocked: [...draft].sort(), all: !!all });
    // marca ligada: toda moeda da lista aparece bloqueada, até a que entrou depois de salvar (não está em `blocked`)
    // ordem de prioridade do robô: em uso primeiro, depois o ranking (rank_pairs, o mesmo da vaga livre), sem nota no fim, empate
    // alfabético; bloqueada fica na posição dela (o robô só a pula) e a ordem não depende do que está marcado
    const coinsOrder = (used) => (a, b) => (used.has(b.coin) - used.has(a.coin)) || ((a.rank ?? 1e9) - (b.rank ?? 1e9)) || a.coin.localeCompare(b.coin);
    const coinsSaved = (d) => new Set([...(d.blocked || []), ...(d.all ? (d.coins || []).map(c => c.coin) : [])]);
    // Troca automática (card da página Moedas). rotateInfo: `r` = `rotation` do robô (Rotation.payload), `x` = {on, hasBot, paused, legs}; textos sem escape
    const ROT_WAIT = {
        margin: (a, b) => `${b} está à frente de ${a} no ranking, mas por pouco. O Kepi só troca quando a diferença é clara.`,
        age: (a, b) => `${b} passou à frente de ${a}, mas o Kepi espera 6 horas desde que a moeda entrou, ou desde que você pediu para manter.`,
        paused: () => 'O Kepi está pausado. Nenhuma troca começa até você retomar.',
        breaker: () => 'O freio de mercado está ativo. Nenhuma troca começa até ele soltar.',
        credit: () => 'Sem créditos, nenhuma troca começa.',
        leaving: () => 'Outra moeda já está saindo. O Kepi espera ela fechar.',
        slots: () => 'O Kepi espera as moedas em uso caberem nas vagas da sua banca.',
    };
    const ROT_WHY = { back: 'ela voltou às melhores do ranking', off: 'você desligou a troca automática', blocked: 'ela foi bloqueada', owner: 'você decidiu o que fazer com ela',
        other: 'você mandou outra moeda sair', stop: 'o stop fechou as posições', gone: 'ela saiu da vaga' };
    function rotateInfo(r, x) {
        const b = (s) => String(s || '').replace(/USDT$/, ''), v = r && r.view, out = b((r && r.coin) || (v && v.leaves)), into = b(v && v.enters);
        if (!x.hasBot) return { title: 'Esta conta ainda não tem robô ligado', text: 'A troca automática fica disponível quando ele for ligado.' };
        if (r && r.coin) {
            const wait = listPt((v && v.unsure || []).map(b));
            const next = `entra a melhor do ranking naquela hora${into ? ` (agora é ${into})` : ''}.`, hold = `Aguardando a avaliação de ${wait} para confirmar a troca.`;
            return { run: true, keep: r.coin, title: `${out} saindo${into && !wait ? ` → ${into} entra quando fechar` : ''}`,
                text: (x.legs ? `${out} tem ${x.legs === 1 ? '1 posição aberta: ela segue' : `${x.legs} posições abertas: elas seguem`} com os degraus até o alvo, e isso pode levar dias. ${wait ? hold : `Quando fechar, ${next}`}`
                    : `${out} já fechou${wait ? `. ${hold}` : `: ${next}`}`) + (x.paused ? ' Com o Kepi pausado, a troca espera você retomar.' : '') };
        }
        if (x.stuck) return { title: x.on ? 'Ligada, mas sem efeito agora' : 'Sem comparação agora', text: x.stuck };
        if (!v) return x.paused ? { title: 'O Kepi está pausado', text: 'A comparação com o ranking volta quando você retomar.' } : { title: 'O Kepi ainda está avaliando as moedas', text: 'Quando terminar, a comparação com o ranking aparece aqui.' };
        const rk = (s) => `${v.ranks[s]}ª`, best = v.best.map(b), n = best.length;
        const calm = !out && (n === 1 ? `${best[0]} é a melhor do ranking agora, entre as liberadas.` : n ? `${listPt(best)} são as ${{ 2: 'duas', 3: 'três' }[n] || n} melhores do ranking agora, entre as liberadas.` : 'Nenhuma moeda liberada pode entrar agora.');
        const why = v.wait ? ROT_WAIT[v.wait](out, into) : '';
        if (!x.on) return out && !v.wait ? { title: `Se estivesse ligada agora: ${out} sairia`, text: `${out} é a ${rk(v.leaves)} do ranking e ${into} é a ${rk(v.enters)}. ${out} terminaria no alvo e só depois ${into} entraria.` }
            : { title: 'Se estivesse ligada agora: nenhuma moeda sairia', text: calm || why };
        return { title: 'Nenhuma troca em andamento', text: (calm || why || `${out} é a próxima a sair.`) + ' O Kepi confere de hora em hora.' };
    }
    // por que o robô não está comparando moedas agora (além de pausa e freio, que a comparação já explica); '' = está
    function rotateStuck(m, running) {
        if (!running || !m.enabled) return 'O robô desta conta está parado. A troca automática só funciona com ele rodando.';
        if (m.awaiting_start) return 'Falta escolher a moeda inicial. Depois disso, o Kepi passa a comparar com o ranking.';
        return m.rotation && m.rotation.auto_pairs === false ? 'A escolha automática de moedas está desativada na plataforma. Sem ela, o Kepi não troca nenhuma moeda.' : '';
    }
    // a última linha do histórico e, se ela não for uma troca concluída, também a última troca
    function rotateLog(log, when) {
        const b = (s) => String(s || '').replace(/USDT$/, ''), all = log || [], last = all[all.length - 1], done = [...all].reverse().find(e => e.kind === 'enter');
        const line = (e) => e.kind === 'enter' ? `Última troca: ${when(e.at)} · ${b(e.coin)} saiu, ${b(e.to)} entrou.`
            : `${when(e.at)} · ` + (e.kind === 'start' ? `${b(e.coin)} começou a sair: ${b(e.to)} passou à frente no ranking.`
                : e.kind === 'exit' ? `${b(e.coin)} fechou e saiu: sua banca pede menos moedas agora.` : `Troca de ${b(e.coin)} cancelada: ${ROT_WHY[e.why] || 'ela segue em operação'}.`);
        return [...new Set([last, done].filter(Boolean))].map(line);
    }
    // Ordem pronta no alvo (card da página Moedas): `t` = `target_order` do robô (TargetOrders.payload), `x` = {on, hasBot, stuck, price}; textos sem escape
    function targetInfo(t, x) {
        const b = (s) => String(s || '').replace(/USDT$/, ''), live = (t && t.live) || [], near = String((t && t.near) || 0.6).replace('.', ',');
        if (!x.hasBot) return { title: 'Esta conta ainda não tem robô ligado', text: 'A ordem pronta fica disponível quando ele for ligado.' };
        if (t && t.supported === false) return { title: 'Ainda não funciona nesta corretora', text: 'Por enquanto, só na Bitget. Aqui o Kepi fecha a mercado, como sempre.' };
        if (x.on && x.stuck) return { title: 'Ligada, mas sem efeito agora', text: x.stuck };
        if (live.length) return { run: true, title: live.length === 1 ? '1 ordem pronta agora' : `${live.length} ordens prontas agora`,
            text: listPt(live.map(o => `${b(o.symbol)} ${o.side === 'SHORT' ? 'short' : 'long'} a ${x.price(o.price)}`)) + (x.on ? '.' : ': o Kepi vai cancelar.') };
        return x.on ? { title: 'Nenhuma ordem pronta agora', text: `Ela aparece quando falta ${near}% ou menos para o alvo de uma posição.` }
            : { title: 'Hoje o Kepi fecha a mercado', text: 'Ele espera o preço bater no alvo e fecha com a taxa cheia da corretora.' };
    }
    // resultado desde que a chave foi ligada; null = nenhum fechamento ainda. Na demo o preço do simulador não é o do mercado: sem estimativa
    function targetStats(t) {
        const s = (t && t.stats) || {}, n = (s.fills || 0) + (s.market || 0);
        return n ? { fills: `${s.fills || 0} de ${n}`, saved: s.saved || 0, net: t.demo ? null : (s.saved || 0) - (s.missed || 0) } : null;
    }
    const coinsSt = { data: null, saved: new Set(), draft: new Set(), savedAll: false, draftAll: false, q: '', filter: 'all', sig: '' };
    const COIN_EVAL = { green: ['l', 'Favorável', 'Oscila pouco e sem tendência forte'], yellow: ['w', 'Atenção', 'Perto do limite'], red: ['s', 'Arriscada agora', 'Oscilando demais ou em tendência forte'] };
    const coinsAcct = () => accountId() || document.body.dataset.accountId;
    const coinsEditable = () => !!(coinsSt.data && coinsSt.data.can_edit) && !observer;
    // do /api/live: moedas com posição aberta, moedas que o robô está usando, moedas sem contrato nesta conta e vagas da faixa de banca
    function coinsCtx() {
        const l = state.live || {}, sh = l.sheet || {}, row = sh.current == null ? null : (sh.rows || [])[sh.current];
        return { open: new Set((l.positions || []).map(p => coinBase(p.symbol))), used: new Set(activePairs().map(coinBase)), unav: new Set(sh.unavailable || []), slots: row ? row[8] : null };
    }
    const coinsSig = (cx) => [[...cx.open].sort(), [...cx.used].sort(), [...cx.unav].sort(), cx.slots].join('|');
    function coinsNote(msg, kind) { const n = $('coins-note'); n.hidden = !msg; n.textContent = msg || ''; n.className = 'banner' + (kind ? ' ' + kind : ''); }
    function renderCoins() {
        const d = coinsSt.data; if (!d) return;
        renderRotate(); renderTarget();
        const cx = coinsCtx(), editable = coinsEditable(), off = coinsSt.draft, f = coinsSt.filter;
        coinsSt.sig = coinsSig(cx);
        const rows = d.coins.filter(c => coinMatch(c.coin, coinsSt.q) && (f === 'all' || (f === 'on' && !off.has(c.coin)) || (f === 'off' && off.has(c.coin)) || (f === 'used' && cx.used.has(c.coin)))).sort(coinsOrder(cx.used));
        $('coins-list').innerHTML = rows.map(c => {
            const ev = COIN_EVAL[c.color], sub = cx.unav.has(c.coin) ? 'Sem contrato nesta conta' : isNum(c.rank) ? `${c.rank}ª opção do robô` : 'Ainda sem avaliação';
            const tip = ev ? `Avaliação do robô agora: ${ev[1]} (${ev[2]})` + ((c.reasons || []).length ? ` · ${c.reasons.join('; ')}` : '') : '';
            const use = cx.open.has(c.coin) ? '<em class="coin-use" title="O robô tem posição aberta nesta moeda agora">posição aberta</em> · ' : cx.used.has(c.coin) ? '<em class="coin-use">em uso</em> · ' : '';
            return `<li class="coin-row${off.has(c.coin) ? ' off' : ''}"><label>
                <input type="checkbox" data-coin="${esc(c.coin)}"${off.has(c.coin) ? '' : ' checked'}${editable ? '' : ' disabled'} aria-label="${esc(c.coin)}: o robô pode operar">
                ${coinAvatar(c.coin)}<span class="coin-row-id"><span class="coin-row-top"><b>${esc(c.coin)}</b>
                <span class="coin-row-tags">${ev ? `<span class="side ${ev[0]}" title="${esc(tip)}">${ev[1]}</span>` : ''}<span class="tag off coin-off-tag">bloqueada</span></span></span>
                <small>${use}${esc(sub)}</small></span>
            </label></li>`;   // selo na linha do nome: o subtítulo ganha a largura toda e quebra menos
        }).join('');
        const q = coinsSt.q.trim(), gone = (d.avoided || []).filter(c => q && coinMatch(c, q)), empty = $('coins-empty');
        empty.hidden = rows.length > 0;
        empty.textContent = rows.length ? '' : gone.length ? `${listPt(gone)}: a estratégia já não opera ${gone.length === 1 ? 'essa moeda' : 'essas moedas'}, não é preciso bloquear.`
            : q ? `Nenhuma moeda da estratégia com "${q}".` : f === 'off' ? 'Nenhuma moeda bloqueada: o robô pode operar todas.' : f === 'used' ? 'O robô não está operando nenhuma moeda agora.' : 'Nenhuma moeda nesta lista.';
        const scored = d.coins.some(c => COIN_EVAL[c.color]);
        $('coins-avoided').textContent = (scored ? 'Avaliação do robô: Favorável = oscila pouco e sem tendência forte · Atenção = perto do limite · Arriscada agora = oscilando demais ou em tendência forte (o robô evita sozinho). A ordem de opção muda com o mercado. ' : '')
            + ((d.avoided || []).length ? `A estratégia já não opera ${listPt(d.avoided)} (voláteis demais): não é preciso bloquear.` : '');
        renderCoinsMeta();
    }
    // contadores, avisos e barra de salvar: muda a cada clique, sem redesenhar a lista (a linha não some sob o filtro nem perde o foco)
    function renderCoinsMeta() {
        const d = coinsSt.data; if (!d) return;
        const cx = coinsCtx(), n = coinsSt.draft.size, total = d.coins.length, p = coinsPending(coinsSt.saved, coinsSt.draft), allNew = coinsSt.draftAll && !coinsSt.savedAll;
        const dirty = p.block.length + p.allow.length > 0 || coinsSt.draftAll !== coinsSt.savedAll;
        const tag = $('coins-count'); tag.textContent = `${total - n} de ${total} liberadas`; tag.className = 'tag ' + (n ? 'warn' : 'on');
        $('coins-sub').textContent = 'Ligada = o robô pode operar · Desligada = o robô não opera · A escolha vale só para esta conta'
            + (isNum(cx.slots) ? ` · Com a sua banca o robô usa até ${pl(cx.slots, 'moeda', 'moedas')} ao mesmo tempo` : '')
            + (n ? ` · ${n} ${n === 1 ? 'bloqueada' : 'bloqueadas'}` : '');
        $('coins-all').hidden = !coinsEditable() || !n;
        $('coins-none').hidden = !coinsEditable() || coinsSt.draftAll;
        $('coins-save').hidden = !dirty;
        $('coins-pending').textContent = [p.block.length || allNew ? `Bloquear ${allNew ? 'todas, inclusive as novas' : coinsList(p.block)}` : '', p.allow.length ? `Liberar ${coinsList(p.allow)}` : ''].filter(Boolean).join(' · ') + ' · Ainda não salvo';
        // aviso fixo: quem não pode mexer, conta sem robô e moeda já bloqueada que ainda tem posição aberta
        const stuck = [...coinsSt.saved].filter(c => cx.open.has(c)).sort();
        const allOff = coinsSt.draftAll ? COINS_ALL_MSG : total > 0 && n >= total ? 'Com todas bloqueadas o robô não abre ciclos novos; moeda que entrar depois fica liberada.' : '';
        const info = [allOff, !coinsEditable() ? 'Somente visualização: só o dono da conta escolhe as moedas.'
            : !d.has_bot ? 'Esta conta ainda não tem robô ligado. A escolha fica salva e passa a valer quando ele for ligado.'
            : stuck.length ? `${listPt(stuck)} ${stuck.length === 1 ? 'está bloqueada e ainda tem posição aberta' : 'estão bloqueadas e ainda têm posição aberta'}: o robô não aumenta, e ela fecha sozinha quando chegar no alvo. Para sair antes, feche a posição no Início.` : ''].filter(Boolean).join(' ');
        $('coins-info').hidden = !info; $('coins-info').textContent = info;
    }
    const rotateWhen = (at) => { const d = new Date(at * 1000), t = d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }); return (d.toDateString() === new Date().toDateString() ? 'hoje' : d.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' })) + ', ' + t; };
    function renderRotate() {
        const d = coinsSt.data, m = mgOf(state.live), r = m.rotation, v = r && r.view, on = !!d.auto_rotate, cx = coinsCtx(), box = $('ar-on'), mine = coinsEditable();
        const rank = (s) => coinBase(s) + (v && v.ranks[s] ? ` (${v.ranks[s]}ª)` : ''), legs = ((state.live || {}).positions || []).filter(p => r && p.symbol === r.coin).length;
        const stuck = d.has_bot ? rotateStuck(m, !!((state.live || {}).summary || {}).running) : '';
        const i = rotateInfo(r, { on, stuck, hasBot: d.has_bot, paused: !!((state.live || {}).summary || {}).paused, legs });
        $('ar-card').hidden = false;
        box.checked = on; box.disabled = !mine || (!d.has_bot && !on);
        $('ar-tag').textContent = on ? 'Ligada' : 'Desligada'; $('ar-tag').className = 'tag' + (on ? ' on' : '');
        const info = !mine ? 'Somente visualização: só o dono da conta liga ou desliga.' : !on && d.has_bot && !TWOFA ? 'Para ligar, ative antes a verificação em duas etapas (2FA).' : on && d.has_bot && !stuck && r && !r.on ? 'Ligada. O Kepi passa a seguir em até 30 segundos.' : '';
        $('ar-info').hidden = !info; $('ar-info').textContent = info;
        $('ar-used').textContent = listPt(Object.keys(m.pairs || {}).map(rank)) || 'nenhuma';
        $('ar-best').textContent = v && v.best.length ? listPt(v.best.map(coinBase)) : '—';
        $('ar-slots').textContent = v ? v.slots : cx.slots ?? '—';
        const html = `<div class="leg-exit${i.run ? ' on' : ''}"><p><b>${esc(i.title)}</b><small>${esc(i.text)}</small></p>${i.keep && mine ? `<div class="le-b"><button class="btn" type="button" data-drain="${esc(i.keep)}" data-on="0">Manter ${esc(coinBase(i.keep))}</button></div>` : ''}</div>`
            + (on || r && r.coin ? rotateLog(r && r.log, rotateWhen).map(t => `<p class="ar-log">${esc(t[0].toUpperCase() + t.slice(1))}</p>`).join('') : '');
        if ($('ar-now').dataset.html !== html) { $('ar-now').innerHTML = html; $('ar-now').dataset.html = html; }   // sem mudança não redesenha: o foco fica no Manter
    }
    function renderTarget() {
        const d = coinsSt.data, m = mgOf(state.live), t = m.target_order, on = !!d.target_order, box = $('to-on'), mine = coinsEditable(), sum = (state.live || {}).summary || {};
        const stuck = !d.has_bot ? '' : !sum.running || !m.enabled ? 'O robô desta conta está parado. A ordem pronta só funciona com ele rodando.' : '';
        const i = targetInfo(t, { on, stuck, hasBot: d.has_bot, price: fmt.price }), st = targetStats(t), cant = t && t.supported === false;
        $('to-card').hidden = false;
        box.checked = on; box.disabled = !mine || (!on && (!d.has_bot || cant));
        $('to-tag').textContent = on ? 'Ligada' : 'Desligada'; $('to-tag').className = 'tag' + (on ? ' on' : '');
        const info = !mine ? 'Somente visualização: só o dono da conta liga ou desliga.' : cant ? '' : !on && d.has_bot && !TWOFA ? 'Para ligar, ative antes a verificação em duas etapas (2FA).'
            : on && d.has_bot && !stuck && !(t && t.on) ? 'Ligada. O Kepi passa a seguir em até 30 segundos.'
            : on && t && t.demo ? 'Conta demo: serve para ver a ordem funcionando. Os preços são do simulador da corretora, então os números não mostram o ganho de uma conta real.' : '';
        $('to-info').hidden = !info; $('to-info').textContent = info;
        $('to-kv').hidden = !st;
        if (st) {
            $('to-fills').textContent = st.fills; $('to-saved').textContent = fmt.money(st.saved);
            $('to-net').textContent = st.net === null ? '—' : fmt.money(st.net, { signed: true }); $('to-net').className = st.net === null ? '' : cls(st.net);
        }
        const html = `<div class="leg-exit${i.run ? ' on' : ''}"><p><b>${esc(i.title)}</b><small>${esc(i.text)}</small></p></div>`;
        if ($('to-now').dataset.html !== html) { $('to-now').innerHTML = html; $('to-now').dataset.html = html; }   // sem mudança não redesenha: o leitor de tela não repete
    }
    // as duas chaves da página: `field` = campo do blocklist_payload e rota de /api/accounts/N
    const saveSwitch = (field) => async (on, code) => {
        const d = await apiPost(`/api/accounts/${encodeURIComponent(coinsAcct())}/${field}`, { on }, 'POST', code);
        coinsSt.data[field] = d.on; renderRotate(); renderTarget(); reqRefresh();
        return true;
    };
    const saveRotate = saveSwitch('auto_rotate'), saveTarget = saveSwitch('target_order');
    // ligar uma chave pede o código do app autenticador; sem 2FA ativo, oferece ativar
    async function switchNeeds2fa(label) {
        if (TWOFA) return false;
        if (await formModal({ title: 'Ative o 2FA primeiro', hint: `Ligar ${label} pede o código do app autenticador do celular. Ative a verificação em duas etapas e depois volte aqui.`, submit: 'Ativar 2FA', cancel: 'Agora não', onSubmit: () => true })) twofaSetup();
        return true;
    }
    $('ar-on').addEventListener('change', async () => {
        const on = $('ar-on').checked; $('ar-on').checked = !on;   // só muda quando o servidor aceitar
        if (!on) {
            const out = esc(coinBase((mgOf(state.live).rotation || {}).coin || ''));
            await formModal({ title: 'Desligar a troca automática?', submit: 'Desligar', cancel: 'Agora não', onSubmit: () => saveRotate(false),
                hint: (out ? `${out} deixa de sair e volta a operar normalmente.<br><br>` : '')
                    + '<b>Volta a valer a regra de sempre:</b> uma moeda avaliada como Arriscada que estiver no empate ou no lucro pode ser encerrada a preço de mercado, logo em seguida, para dar lugar a outra.<br><br>Para ligar de novo, você vai precisar do código do 2FA.' });
            return;
        }
        if (await switchNeeds2fa('a troca automática')) return;
        const v = (mgOf(state.live).rotation || {}).view, a = v && !v.wait && esc(coinBase(v.leaves)), b = v && esc(coinBase(v.enters));
        await formModal({ title: 'Ligar a troca automática?', submit: 'Ligar', cancel: 'Agora não', fields: [CODE_FIELD], onSubmit: (f) => saveRotate(true, f.code),
            hint: 'O Kepi vai tirar da operação a moeda que sair das melhores do ranking e pôr a melhor no lugar, uma por vez, sem perguntar de novo.<br><br>'
                + (a ? `<b>Agora: ${a} começa a sair e ${b} deve entrar quando ela fechar.</b><br><br>` : '<b>Agora nenhuma moeda sairia.</b><br><br>')
                + `Não garante lucro nem evita prejuízo: até fechar, ${a || 'a moeda que sai'} continua fazendo degraus e contando no stop. Você pode desligar quando quiser.` });
    });
    $('ar-card').addEventListener('click', onDrain);
    $('to-on').addEventListener('change', async () => {
        const on = $('to-on').checked; $('to-on').checked = !on;   // só muda quando o servidor aceitar
        if (!on) {
            await formModal({ title: 'Desligar a ordem pronta?', submit: 'Desligar', cancel: 'Agora não', onSubmit: () => saveTarget(false),
                hint: 'O Kepi cancela as ordens que estiverem prontas e volta a fechar a mercado quando o preço bater no alvo.<br><br>Para ligar de novo, você vai precisar do código do 2FA.' });
            return;
        }
        if (await switchNeeds2fa('a ordem pronta no alvo')) return;
        await formModal({ title: 'Ligar a ordem pronta no alvo?', submit: 'Ligar', cancel: 'Agora não', fields: [CODE_FIELD], onSubmit: (f) => saveTarget(true, f.code),
            hint: 'Quando o preço chegar perto do alvo, o Kepi deixa a ordem de fechar na corretora, com taxa menor. Quando o alvo bate, ele espera a ordem por uns 9 segundos. Se ela não for executada, fecha a mercado.<br><br>'
                + 'O alvo, os degraus e o stop não mudam.<br><br>Não garante lucro: em cerca de 1 a cada 3 fechamentos, vender a mercado na hora teria saído um pouco melhor. Você pode desligar quando quiser.' });
    });
    async function loadCoins() {
        const on = document.body.dataset.strategy === 'martingale_hedge' && !!coinsAcct();
        $('coins-card').hidden = !on; if (!on) $('ar-card').hidden = $('to-card').hidden = true;
        pageEmpties();
        if (!on) return;
        try {
            const r = await fetch(`/api/accounts/${encodeURIComponent(coinsAcct())}/blocklist`, { credentials: 'include' }), d = await r.json().catch(() => ({}));
            if (!r.ok || !d.ok) throw new Error(d.error || ('HTTP ' + r.status));
            const p = coinsPending(coinsSt.saved, coinsSt.draft), dirty = p.block.length + p.allow.length > 0;   // voltou à página com alteração por salvar: mantém
            const dirtyAll = coinsSt.draftAll !== coinsSt.savedAll;
            coinsSt.data = d; coinsSt.saved = coinsSaved(d); coinsSt.savedAll = !!d.all;
            if (!dirty && !dirtyAll) { coinsSt.draft = coinsSaved(d); coinsSt.draftAll = coinsSt.savedAll; }
            renderCoins();
        } catch (e) { coinsNote('Não deu para carregar as moedas: ' + e.message, 'bad'); }
    }
    function coinsVisible(on) { if (on) loadCoins(); }
    // /api/live novo: só redesenha se mudou o que a lista mostra (posição aberta, em uso, sem contrato, vagas)
    function coinsLive() {
        if (document.body.dataset.pageNow !== 'coins' || !coinsSt.data) return;
        if (coinsSig(coinsCtx()) !== coinsSt.sig) renderCoins(); else { renderRotate(); renderTarget(); }
    }
    async function saveCoins() {
        try {
            const d = await apiPost(`/api/accounts/${encodeURIComponent(coinsAcct())}/blocklist`, coinsPayload(coinsSt.draft, coinsSt.draftAll));
            coinsSt.data = d; coinsSt.saved = coinsSaved(d); coinsSt.draft = coinsSaved(d); coinsSt.savedAll = coinsSt.draftAll = !!d.all;
            renderCoins(); coinsNote('Escolha salva. O robô passa a seguir em até 30 segundos.', 'ok'); reqRefresh();
        } catch (e) { coinsNote('Não deu para salvar: ' + e.message, 'bad'); }
    }
    $('coins-q').addEventListener('input', (e) => { coinsSt.q = e.target.value; renderCoins(); });
    $('coins-filter').addEventListener('click', (e) => { const b = e.target.closest('[data-cf]'); if (!b) return; coinsSt.filter = b.dataset.cf; renderCoins(); });
    $('coins-list').addEventListener('change', (e) => {
        const cb = e.target.closest('input[data-coin]'); if (!cb || !coinsSt.data) return;
        if (cb.checked) { coinsSt.draft.delete(cb.dataset.coin); coinsSt.draftAll = false; }   // liberar uma desliga a marca
        else coinsSt.draft.add(cb.dataset.coin);
        cb.closest('.coin-row').classList.toggle('off', !cb.checked);
        coinsNote(''); renderCoinsMeta();
    });
    $('coins-all').addEventListener('click', () => { coinsSt.draft = new Set(); coinsSt.draftAll = false; coinsNote(''); renderCoins(); });
    $('coins-none').addEventListener('click', () => { coinsSt.draft = new Set(coinsSt.data.coins.map(c => c.coin)); coinsSt.draftAll = true; coinsNote(''); renderCoins(); });
    $('coins-undo').addEventListener('click', () => { coinsSt.draft = new Set(coinsSt.saved); coinsSt.draftAll = coinsSt.savedAll; coinsNote(''); renderCoins(); });
    $('coins-apply').addEventListener('click', () => {
        const p = coinsPending(coinsSt.saved, coinsSt.draft), open = coinsCtx().open, hot = p.block.filter(c => open.has(c));
        const all = coinsSt.draftAll;
        const msg = [p.block.length ? `O robô deixa de abrir operações em ${coinsList(p.block)}${all ? '' : ' e usa outra moeda no lugar'}.` : '',
            all ? COINS_ALL_MSG : '',
            hot.length ? `${listPt(hot)} ${hot.length === 1 ? 'tem posição aberta' : 'têm posição aberta'}: o robô para de aumentar e ela fecha sozinha quando chegar no alvo, o que pode demorar. Para sair antes, feche a posição no Início.` : '',
            p.allow.length ? `${listPt(p.allow)} ${p.allow.length === 1 ? 'volta' : 'voltam'} a poder ser ${p.allow.length === 1 ? 'escolhida' : 'escolhidas'} pelo robô.` : '',
            'Vale só para esta conta, em até 30 segundos.'].filter(Boolean).join(' ');
        ask('Salvar a escolha de moedas?', msg, saveCoins, hot.length > 0);
    });

    const PAGES = $$('.page').map(p => p.dataset.page);
    // nome de cada página = rótulo do item do menu (um nome só em todo o site); vai para o título da aba e o cabeçalho
    const BASE_TITLE = document.title, HEADLINE = $('page-title').textContent;
    const pageLabel = (name) => { const t = document.querySelector(`.page[data-page="${name}"]`).dataset.title; if (t) return t; const a = $$('.nav a.nav-item').find(x => x.dataset.page === name && !x.dataset.target); return a ? a.querySelector('span').textContent : name; };
    const pageY = {};   // rolagem de cada página no celular
    // hash = "pagina" ou "pagina/id-do-card" (link direto para um card: mostra a página e rola até ele, abrindo-o)
    function showPage(hash) {
        const [raw, rawTarget] = String(hash || '').split('/');
        const moved = APP && rawTarget && $(rawTarget) && $(rawTarget).closest('.page');   // casca de celular: o card mora em outra página
        const name = moved ? moved.dataset.page : PAGES.includes(raw) ? raw : PAGES[0];
        const inPage = !!rawTarget && !!$(rawTarget) && !!$(rawTarget).closest(`.page[data-page="${name}"]`);   // "#sim/plan-card": card da página sem item no menu
        const target = ($$('.nav a[data-target]').some(a => a.dataset.target === rawTarget) || inPage) ? rawTarget : '';   // link antigo sem tile (#system/eng-card) ativa o tile da página
        const navTarget = $$('.nav a[data-target]').some(a => a.dataset.page === name && a.dataset.target === target) ? target : '';   // card sem item próprio no menu marca o item da página
        const prev = document.body.dataset.pageNow; if (prev) pageY[prev] = window.scrollY;
        $$('.page').forEach(p => { p.hidden = p.dataset.page !== name; });
        document.body.dataset.pageNow = name;   // CSS: cards de saldo completos só no Início
        const label = pageLabel(name);
        document.title = `${label} · ${BASE_TITLE}`;   // histórico do navegador e várias abas: cada página com o seu nome
        $('page-title').textContent = name === PAGES[0] ? HEADLINE : label;
        if (name === 'overview') setView(target ? 'full' : viewPref, false);   // card do Dashboard pedido pelo menu: precisa do painel completo
        $$('a[data-page]').forEach(a => {
            // no menu lateral o item ativo é o que casa página E card (Dashboard só sem card); na tabbar basta a página
            const on = a.dataset.page === name && (!a.closest('.nav') || (a.dataset.target || '') === navTarget);
            a.classList.toggle('on', on); if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
        });
        let el = target && $(target);
        if (el && el.hidden && target === 'legs-card' && state.live && !state.live.martingale) el = $('hold-card');
        if (el && !el.hidden) { if (el.tagName === 'DETAILS') el.open = true; }
        else { const cards = $$(`.page[data-page="${name}"] .card`).filter(c => !c.hidden); if (cards.length && cards.every(c => c.tagName === 'DETAILS')) cards[0].open = true; }   // página só com cards recolhíveis: abre o primeiro
        // barra inferior do celular: "Mais" fica marcado quando a página atual só existe no menu (Simulações, Execuções, Contas…)
        $('tab-more').classList.toggle('on', !$$('.tabbar a').some(a => a.dataset.page === name));
        pageEmpties();
        Object.values(charts).forEach(c => c.resize());   // canvas em página oculta nasce com 0px
        closeSidebar();
        marketVisible(name === 'market');
        ovVisible(name === (APP ? 'chart' : 'overview'));
        fillsVisible(name === 'fills');
        taxVisible(name === 'tax');
        simVisible(name === 'sim');
        usersVisible(name === 'users');
        clientsVisible(name === 'clients');
        creditsVisible(name === 'credits');
        coinsVisible(name === 'coins');
        accountsVisible(name === 'accounts');
        if (APP) APP.page(name);
        if (el && !el.hidden) el.scrollIntoView({ block: 'start' });
        else if (PHONE.matches && prev && prev !== name) window.scrollTo(0, pageY[name] || 0);   // cada aba abre no topo ou onde ficou, não na altura da anterior
    }
    // página sem nenhum card visível (ex.: fora do martingale) mostra um aviso em vez de ficar em branco
    function pageEmpties() { $$('.page').forEach(p => { const e = p.querySelector('.page-empty'); if (e) e.hidden = Array.from(p.children).some(c => c !== e && !c.hidden); }); }
    // gaveta do menu: aberta pelo ☰ do topo e pelo "Mais" da barra inferior (os dois anunciam o mesmo estado)
    function setSidebar(open) { document.body.classList.toggle('nav-open', open); $('sidebar-backdrop').hidden = !open; [$('sidebar-toggle'), $('tab-more')].forEach(b => b.setAttribute('aria-expanded', String(open))); }
    function closeSidebar() { setSidebar(false); }
    $('tab-more').addEventListener('click', () => setSidebar(!document.body.classList.contains('nav-open')));
    $('sidebar-toggle').addEventListener('click', () => { if (sideDesk.matches) setFolded(!isFolded()); else setSidebar(!document.body.classList.contains('nav-open')); });   // desktop: ☰ recolhe/expande o trilho
    $('sidebar-backdrop').addEventListener('click', closeSidebar);
    // menu recolhido (desktop): o <head> aplica data-side antes do paint; aqui o botão, o Ctrl/Cmd+B e a dica com o nome do item
    const sideFold = $('sidebar-collapse'), sideDesk = matchMedia('(min-width: 1101px)');
    const isFolded = () => document.documentElement.dataset.side === 'folded';
    function setFolded(folded) {
        if (folded) document.documentElement.dataset.side = 'folded'; else delete document.documentElement.dataset.side;
        sideFold.setAttribute('aria-expanded', String(!folded));
        sideFold.querySelector('span').textContent = folded ? 'Expandir menu' : 'Recolher menu';
        if (sideDesk.matches) { const bg = $('sidebar-toggle'); bg.setAttribute('aria-label', folded ? 'Expandir menu' : 'Recolher menu'); bg.setAttribute('aria-expanded', String(!folded)); }
        try { localStorage.setItem(ORBITA ? 'orbe-side-orbita' : 'orbe-side', folded ? 'folded' : 'open'); } catch (e) { /* storage bloqueado */ }
        sideTip.hidden = true;
    }
    const sideTip = document.createElement('div'); sideTip.className = 'side-tip'; sideTip.hidden = true; sideTip.setAttribute('aria-hidden', 'true'); document.body.appendChild(sideTip);
    $$('#sidebar .nav-item[title], #sidebar .nav-exit[title]').forEach(a => a.removeAttribute('title'));   // a dica abaixo substitui o title nativo (sem dica dupla)
    function sideTipShow(e) {
        const el = isFolded() && sideDesk.matches && e.target.closest && e.target.closest('#sidebar :is(.nav-item, .side-fold, .side-acct)');
        if (!el || (e.type === 'focusin' && !el.matches(':focus-visible'))) { sideTip.hidden = true; return; }
        sideTip.textContent = el.matches('.side-acct') ? Array.from(el.querySelectorAll('.side-id > *'), x => x.textContent).join(' · ') : el.querySelector('span').textContent;
        const r = el.getBoundingClientRect(); sideTip.hidden = false;
        sideTip.style.left = (r.right + 10) + 'px'; sideTip.style.top = (r.top + r.height / 2 - sideTip.offsetHeight / 2) + 'px';
    }
    ['mouseover', 'focusin'].forEach(t => $('sidebar').addEventListener(t, sideTipShow));
    ['mouseleave', 'focusout'].forEach(t => $('sidebar').addEventListener(t, () => { sideTip.hidden = true; }));
    $('nav').addEventListener('scroll', () => { sideTip.hidden = true; }, { passive: true });
    sideFold.addEventListener('click', () => setFolded(!isFolded()));
    setFolded(isFolded());
    document.addEventListener('keydown', (e) => {
        if (e.key.toLowerCase() !== 'b' || !(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || !sideDesk.matches) return;
        if (e.target.closest && e.target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) return;
        e.preventDefault(); setFolded(!isFolded());
    });
    const startLoad = KEPI && !APP && $('start-card') ? KEPI.start({ ...kepiM, fmt, esc, reqRefresh, openStartCoin: () => openStartCoin(true) }) : null;
    if (APP) APP.start({ state, fmt, esc, isNum, cls, sum, coinBase, mgOf, accountHasBot, observer, acctSel, stopOf, stopRoom, orbFrac, netOf, stopSay, legFlag, legOut, legPnlAt, liqCell,
        exitButtons, swapOf, swapNotes, onDrain, onSwap, closeCell, onClose, legOrder: () => steadyIds.legs || [],
        apiPost, formModal, twofaCodes, twofa: TWOFA, buyConfirm, creditPct, creditNote, pixNote, brlIn, fmtBrl, fxRate, inBrl, reqRefresh, askCode, acctId: () => accountId() || document.body.dataset.accountId, selectAccount: (id) => { try { localStorage.setItem(ACCT_KEY, id); } catch (e) { /* storage bloqueado */ } }, MIN_TOPUP_BRL, MAX_TOPUP_BRL, QUICK_BRL });
    window.addEventListener('hashchange', () => showPage(location.hash.slice(1)));
    showPage(location.hash.slice(1));
    // Tema: grava em localStorage (o <head> aplica antes do primeiro paint). Os gráficos leem as cores ao nascer: destrói e redesenha.
    // A troca esmaece (View Transitions, ~0,45 s no style.css) em vez de virar de uma vez: sair do escuro para o claro não ofusca.
    // A barra do navegador no celular (meta theme-color, escura no HTML) acompanha o fundo do tema.
    const THEME_KEY = 'tradingbot-theme';
    const syncThemeColor = () => { const m = document.querySelector('meta[name="theme-color"]'); if (m) m.content = cssv('--bg-app'); };
    syncThemeColor();
    const applyTheme = (next) => {
        document.documentElement.dataset.theme = next;
        try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* storage bloqueado */ }
        syncThemeColor();
        Object.values(charts).forEach(c => c.destroy()); Object.keys(charts).forEach(k => { delete charts[k]; });
        if (mk.g) { mk.g.api.remove(); mk.g = null; mk.shown = null; if (mk.data) renderMarket(mk.data); }
        if (ov.g) { ov.g.api.remove(); ov.g = null; ov.shown = null; ovFetchChart(); }
        if (state.live) renderLive(state.live);
        if (state.hist) renderHistory(state.hist);
        if (state.pnl) renderPnl(state.pnl);
        if (state.sim) renderSim(state.sim);
    };
    $('theme-toggle').addEventListener('click', () => {
        const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
        if (document.startViewTransition && !matchMedia('(prefers-reduced-motion: reduce)').matches) document.startViewTransition(() => applyTheme(next));
        else applyTheme(next);
    });

    // ───────── Boot ─────────
    initChips(); initTrades(); initPnl();
    fetchHistory();   // também dispara o primeiro fetchPnl()
    // conta só-leitura: etiqueta no topo, sem botões de controle/Fechar, sem cards do bot (forward test, equity, trades)
    $('ro-tag').hidden = accountHasBot(); $('ro-pnl-card').hidden = accountHasBot();
    document.body.classList.toggle('readonly', !accountHasBot());
    document.body.classList.toggle('observer', observer);
    if (observer) { $('observer-tag').hidden = false; $('observer-tag').textContent = `Somente visualização · Conta de ${acctSel.selectedOptions[0].dataset.ownerName}`; }
    // socket só na conta do bot deste processo: o `snapshot` é broadcast dele e sobrescreveria o polling de outra conta
    if (typeof io !== 'undefined' && accountIsProc()) {
        socket = io({ transports: ['polling', 'websocket'], reconnectionDelayMax: 10000 });
        socket.on('connect', () => { setConn('connected'); socket.emit('request_snapshot'); });
        // o servidor encerra o socket quando a sessão dele acaba; se esta aba tem sessão nova (trocou a própria senha), reconecta
        socket.on('disconnect', (why) => { setConn('polling'); startPolling(); if (why === 'io server disconnect') socket.connect(); });
        socket.on('connect_error', () => { setConn('polling'); startPolling(); });
        socket.on('snapshot', applyLive);
        socket.on('control_changed', () => reqRefresh());
        ['position_opened', 'position_closed'].forEach(ev => socket.on(ev, () => { reqRefresh(); fetchHistory(); }));
        ['regime_changed', 'balance_update'].forEach(ev => socket.on(ev, () => reqRefresh()));
    } else { setConn('polling'); startPolling(); }
    setTimeout(() => { if (!state.live) { setConn('polling'); startPolling(); } }, 1500);

    // Início no desktop: duas pilhas independentes (livro → Desempenho|Pulso → … à esquerda; velas → Risco → … à direita)
    // numa grade de linhas de 4px; cada cartão ocupa as linhas da própria altura, então o livro curto não deixa vazio
    // embaixo e o comprido não estica as velas. A ordem e as colunas vêm do mesa.css (.ov-mason).
    const ovPage = document.querySelector('.page[data-page="overview"]'), ovWide = window.matchMedia('(min-width: 1181px)');
    const ovItems = (el) => [...el.children].flatMap(c => getComputedStyle(c).display === 'contents' ? ovItems(c) : [c]);
    let ovRaf = 0;
    const ovLayout = () => {
        ovRaf = 0;
        const on = ovWide.matches;
        ovPage.classList.toggle('ov-mason', on);
        const items = ovItems(ovPage);
        items.forEach(el => { el.style.gridRowEnd = ''; el.style.minHeight = ''; });
        if (!on) return;
        const pair = [$('eq-card'), $('pulse-card')].filter(el => el && el.getClientRects().length);
        const tall = Math.max(0, ...pair.map(el => el.getBoundingClientRect().height));
        if (pair.length === 2) pair.forEach(el => { el.style.minHeight = tall + 'px'; });   // lado a lado: mesma altura
        // o cartão preenche as linhas que ocupa menos 1px: sem isso sobravam 0 a 3px de fundo e a divisória variava de 1 a 4px
        const span = (el) => { const h = el.getBoundingClientRect().height; if (!h) return; const n = Math.ceil((h + 1) / 4); el.style.gridRowEnd = `span ${n}`; el.style.minHeight = (n * 4 - 1) + 'px'; };
        items.forEach(span);
        // pilhas de alturas diferentes: o gráfico da pilha mais curta (Atividade de trading à esquerda, velas à direita)
        // cresce até igualar, com teto de 400px; o resto do vazio, se houver, fica no fim da pilha
        const side = (el) => { const c = getComputedStyle(el); return c.gridColumnEnd === '-1' ? '' : c.gridColumnStart === '3' ? 'r' : 'l'; };
        const bottom = (k) => Math.max(0, ...items.filter(el => el.getClientRects().length && side(el) === k).map(el => el.getBoundingClientRect().bottom));
        const diff = bottom('r') - bottom('l'), grow = diff > 0 ? $('tact-card') : $('ov-chart-card');
        if (grow && grow.getClientRects().length && side(grow) === (diff > 0 ? 'l' : 'r') && Math.abs(diff) > 8) {
            grow.style.minHeight = (grow.getBoundingClientRect().height + Math.min(400, Math.abs(diff))) + 'px';
            span(grow);
        }
    };
    const ovQueue = () => { if (!ovRaf) ovRaf = requestAnimationFrame(ovLayout); };
    if (ovPage && window.ResizeObserver && !ORBITA) {   // Órbita: grade própria no orbita.css, sem pilhas medidas
        const ro = new ResizeObserver(ovQueue);
        ovItems(ovPage).forEach(el => ro.observe(el));
        ovWide.addEventListener('change', ovQueue);
        ovQueue();
    }
})();
