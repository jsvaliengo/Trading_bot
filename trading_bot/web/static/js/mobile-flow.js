/*
 * Telas cheias do celular (perfil, ajustes, senha, duas etapas, créditos). Cada uma é uma .page criada aqui, então endereço (#perfil),
 * voltar do navegador e título são os do main.js. Regras, permissões e textos de erro continuam no servidor e no main.js: aqui só se
 * desenha e se chama a mesma rota. Carrega entre o mobile.js e o main.js; sem este arquivo o menu antigo do perfil segue valendo.
 */
(function () {
    'use strict';
    const APP = window.orbeApp; if (!APP) return;
    const $ = (id) => document.getElementById(id), root = document.documentElement;
    const TITLE = { perfil: 'Perfil', ajustes: 'Ajustes', senha: 'Trocar a senha', etapas: 'Verificação em duas etapas', creditos: 'Créditos', comprar: 'Comprar créditos', outro: 'Outro valor', pix: 'Pagar com PIX', pago: 'Crédito lançado' };
    const LIVE = ['perfil', 'ajustes', 'creditos', 'pago'];   // acompanham os dados; as demais só redesenham quando a pessoa age, para não mexer no que ela digita
    const el = (name) => document.querySelector(`.app-scr[data-page="${name}"]`);
    for (const [name, title] of Object.entries(TITLE)) {
        const p = document.createElement('div'); p.className = 'page app-scr'; p.dataset.page = name; p.dataset.title = title; p.hidden = true;
        document.querySelector('.wrap').append(p);
    }
    const WHATS = 'https://wa.me/5511985909902';

    let M = null, now = '', from = 'overview', me = null;
    const S = {};   // o que a pessoa escolheu na tela: brl, err, flash, qr, rec, tf, pix, paid, all
    const esc = (v) => M.esc(v);

    // ───────── peças ─────────
    const P = { chev: 'M9 6l6 6-6 6', back: 'M15 5l-7 7 7 7', eye: 'M2.500 12S6 5.500 12 5.500 21.500 12 21.500 12 18 18.500 12 18.500 2.500 12 2.500 12zM12 9.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5z', ok: 'M5 12.500l4.500 4.500L19 7.500', warn: 'M12 4L2.500 20h19zM12 10v4.500M12 17.300v.01',
        lock: 'M6 11h12v9H6zM8.500 11V8a3.500 3.500 0 0 1 7 0v3', key: 'M14.500 9.500a4 4 0 1 0-4 4 4 4 0 0 0 4-4zM13.500 12.500L20 19M17 16l2-2', swap: 'M4 8h15l-3.500-3.500M20 16H5l3.500 3.500', card: 'M3 7h18v11H3zM3 11h18', gear: 'M4 8h9M19 8h1M4 16h1M11 16h9M16 5.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5zM8 13.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5z',
        chat: 'M4 5h16v11H11l-4 4v-4H4z', doc: 'M7 3h7l4 4v14H7zM10 12h5M10 16h5', exit: 'M10 4H5v16h5M14 8l4 4-4 4M18 12H9', bell: 'M6 16V11a6 6 0 0 1 12 0v5l1.500 2h-15zM10 20.500h4', moon: 'M19 14.500A7.500 7.500 0 1 1 9.500 5a6 6 0 0 0 9.500 9.500z', cash: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM14.500 9c-1-1.200-5-1.400-5 .8 0 2.500 5 1.500 5 4.200 0 2.300-4 2.200-5 .8M12 6.500v11',
        desk: 'M3 5h18v11H3zM9 20h6M12 16v4', wait: 'M12 3.500a8.500 8.500 0 1 0 0 17 8.500 8.500 0 0 0 0-17zM12 7.500V12l3 2', copy: 'M9 9h11v11H9zM5 15H4V4h11v1' };
    const ic = (n, c = '') => `<svg class="app-ic ${c}" viewBox="0 0 24 24" aria-hidden="true"><path d="${P[n]}"/></svg>`;
    const bar = (to, right = '') => `<div class="fbar">${to ? `<a href="#${to}" aria-label="Voltar">${ic('back')}</a>` : '<span></span>'}${right}</div>`;
    const h1 = (t) => `<h1 tabindex="-1">${t}</h1>`;
    const btn = (t, act, c = 'pri', x = '') => `<button type="button" class="fb ${c}" data-f="${act}" ${x}>${t}</button>`;
    const link = (t, to, c = 'pri') => `<a class="fb ${c}" href="${to}"${/^https/.test(to) ? ' target="_blank" rel="noopener"' : ''}>${t}</a>`;
    const submit = (t) => `<button class="fb pri" ${S.busy ? 'disabled' : ''}>${S.busy ? 'Aguarde…' : t}</button>`;
    const msg = (i, b, s, c = '', role = '') => `<div class="fmsg ${c}" ${role && `role="${role}"`}>${ic(i)}<span><b>${b}</b>${s ? `<small>${s}</small>` : ''}</span></div>`;
    // o lugar do erro (e o do QR) existe sempre: o draw compara por posição, e um bloco a mais faria a senha digitada pular de campo
    const slot = (h) => `<div class="fslot">${h || ''}</div>`;
    const err = () => slot(S.err && msg('warn', esc(S.err), '', 'bad', 'alert'));
    const inner = (i, t, e) => `${ic(i)}<span class="t">${t}</span>${e ? `<span class="e">${e}</span>` : ''}${ic('chev', 'chev')}`;
    const go = (i, t, to, e = '') => `<li><a class="frow" href="${to}">${inner(i, t, e)}</a></li>`;
    const act = (i, t, a, e = '') => `<li><button type="button" class="frow" data-f="${a}">${inner(i, t, e)}</button></li>`;
    const list = (h) => `<ul class="flist">${h}</ul>`;
    const kepi = (name) => `<img class="kepi" src="${esc(APP.art(name))}" alt="" width="176" height="176">`;
    // o celular só mostra o teclado certo pelo inputmode; `code`: 6 dígitos ou, com S.rec, um código de recuperação
    function field(name, label, o = {}) {
        const code = o.code, rec = code && S.rec, mode = o.mode || (code ? rec ? 'text' : 'numeric' : '');
        return `<label class="ff"><span id="fl-${name}">${rec ? 'Código de recuperação' : label}</span><span class="fin${code ? rec ? ' rec' : ' code' : ''}">${o.cur ? `<span class="cur" aria-hidden="true">${o.cur}</span>` : ''}<input name="${name}" aria-labelledby="fl-${name}" type="${o.pw ? 'password' : 'text'}" value="${esc(o.value || '')}" autocomplete="${o.ac || (code && !rec ? 'one-time-code' : 'off')}" autocapitalize="none" autocorrect="off" spellcheck="false" ${mode && `inputmode="${mode}"`}>${o.pw ? `<button type="button" data-f="eye" aria-pressed="false" aria-label="Mostrar">${ic('eye')}</button>` : ''}</span>${o.hint ? `<small id="fh-${name}">${o.hint}</small>` : ''}</label>`;
    }
    async function copy(b, text) {
        let t = 'Copiado'; const was = b.dataset.label || (b.dataset.label = b.lastChild.data);
        try { await navigator.clipboard.writeText(text); } catch (e) { t = 'Selecione e copie'; }
        b.lastChild.data = t; setTimeout(() => { b.lastChild.data = was; }, 2500);
    }

    // Kepi nestas telas: a mesma porta do painel (calm). Cliente que ainda não tem robô também o vê: não há risco nenhum a esconder
    const nice = () => M.accountHasBot() ? !!(M.state.live && M.state.live.summary) && APP.calm() : !M.observer;
    const credits = () => (M.state.live || {}).credits, hasAccount = () => !!document.body.dataset.accountId;
    async function loadMe() { if (me) return; const r = await fetch('/api/me', { credentials: 'include' }); if (!r.ok) throw new Error('Sem resposta do servidor. Tente de novo.'); me = await r.json(); }

    // ───────── Perfil e ajustes ─────────
    function perfil() {
        const h = $('app-head').dataset, c = credits(), w = h.name.trim().split(/\s+/), ini = (w.length > 1 ? w[0][0] + w[w.length - 1][0] : h.name.slice(0, 2)).toUpperCase();
        return `<div class="fprof">${bar(from)}<div class="av" aria-hidden="true">${esc(ini)}</div>${h1(esc(h.name))}<p>Usuário ${esc(h.user)}</p></div><div class="fbody pg">
            ${list(go('swap', 'Contas', '#accounts', esc(hasAccount() ? $('app-acct-n').textContent : 'Nenhuma')) + (M.observer ? '' : go('card', 'Créditos', '#creditos', c && c.level !== 'exempt' ? esc(M.fmt.money(c.balance)) : '')) + go('lock', 'Trocar a senha', '#senha') + go('gear', 'Ajustes', '#ajustes'))}
            ${list(($('assistant-btn') ? act('chat', 'Assistente', 'assistant') : '') + go('doc', 'Termos de uso', '/termos'))}
            ${list(`<li><button type="button" class="frow out" data-f="logout">${ic('exit')}<span class="t">Sair</span></button></li>`)}</div>`;
    }
    const seg = (i, t, a, opts, on) => `<li><div class="frow">${ic(i)}<span class="t">${t}</span><span class="app-seg" role="group" aria-label="${t}">${opts.map(([k, l]) => `<button type="button" data-f="${a}" data-v="${k}" aria-pressed="${k === on}">${l}</button>`).join('')}</span></div></li>`;
    function pushRow() {   // botão e estado são os do main.js: aqui só o desenho de chave
        const b = $('push-btn'), s = $('push-state'); if (!b) return '';
        const t = `${ic('bell')}<span class="t">Avisar quando uma operação fechar<small>${esc(s.textContent)}</small></span>`;
        return `<li>${b.hidden ? `<div class="frow">${t}</div>` : `<button type="button" class="frow" role="switch" aria-checked="${/^Desativar/.test(b.textContent)}" data-f="push" ${b.disabled ? 'aria-disabled="true"' : ''}>${t}<span class="fsw"></span></button>`}</li>`;
    }
    const theme = () => root.dataset.theme === 'light' ? 'light' : 'dark';
    function ajustes() {
        const group = (t, h) => h ? `<h2 class="fgl">${t}</h2>${list(h)}` : '';
        return `${bar('perfil')}<div class="fbody pg">${h1('Ajustes')}${S.flash ? msg('ok', S.flash[0], S.flash[1], 'ok', 'status') : ''}
            ${group('Notificações', pushRow())}
            ${group('Aparência', seg('moon', 'Tema', 'theme', [['dark', 'Escuro'], ['light', 'Claro']], theme()) + seg('cash', 'Moeda principal', 'cur', [['USD', 'US$'], ['BRL', 'R$']], M.inBrl() ? 'BRL' : 'USD') + act('desk', 'Layout no computador', 'layout', root.dataset.layout === 'orbita' ? 'Órbita' : 'Mesa'))}
            ${group('Segurança', go('lock', 'Trocar a senha', '#senha') + (M.twofa ? act('key', 'Verificação em duas etapas', 'twofa-off', 'Ligada') : go('key', 'Verificação em duas etapas', '#etapas', 'Desligada')))}
            ${group('Ajuda e aplicativo', go('doc', 'Termos de uso', '/termos') + act('desk', 'Usar a versão completa', 'full'))}</div>`;
    }
    const senha = () => `${bar('ajustes')}<form class="fbody" data-form="senha" novalidate>${h1('Trocar a senha')}${err()}
        ${field('current', 'Senha atual', { pw: 1, ac: 'current-password' })}${field('new', 'Nova senha', { pw: 1, ac: 'new-password', hint: 'Mínimo de 8 caracteres.' })}${field('again', 'Repita a nova senha', { pw: 1, ac: 'new-password' })}
        ${M.twofa ? field('code', 'Código do app autenticador', { code: 1 }) : ''}<div class="fend" style="margin-top:0">${submit('Trocar senha')}${M.twofa ? btn(S.rec ? 'Usar o código do app' : 'Usar um código de recuperação', 'rec', 'txt') : ''}</div></form>`;
    function etapas() {
        const t = S.tf, top = `${h1(TITLE.etapas)}<p class="lead">Além da senha, você digita um código de 6 dígitos gerado por um app, como Google Authenticator ou Authy.</p>`;
        if (!t) return `${bar('ajustes')}<div class="fbody">${top}${S.err ? `${err()}<div style="margin-top:16px">${btn('Tentar de novo', 'tf-retry')}</div>` : '<p class="sm" style="margin-top:16px" role="status">Preparando…</p>'}</div>`;
        return `${bar('ajustes')}<form class="fbody" data-form="etapas" novalidate>${top}<h2 class="fgl">1. Cadastre o Orbe no app</h2><a class="fb" href="${esc(t.uri)}">Abrir no app autenticador</a>
            <div class="fcard" style="display:flex;align-items:center;gap:12px;margin-top:10px;padding:14px 16px"><span style="flex:1;min-width:0;line-height:1.35"><small class="sm">Ou copie a chave</small><br><b style="overflow-wrap:anywhere">${esc(t.secret.replace(/(.{4})(?=.)/g, '$1 '))}</b></span><button type="button" class="fb s" data-f="tf-copy">${ic('copy')}Copiar</button></div>
            ${btn(S.qr ? 'Esconder o QR code' : 'Mostrar o QR code, para outro aparelho', 'qr', 'txt', `aria-expanded="${!!S.qr}"`)}${slot(S.qr && `<div class="fqr" role="img" aria-label="QR code da chave">${t.qr_svg}</div>`)}
            <h2 class="fgl" style="padding:8px 4px 0">2. Digite o código que apareceu</h2>${err()}${field('code', 'Código do app autenticador', { code: 1 })}<div class="fend">${submit('Ativar')}</div></form>`;
    }
    async function tfLoad() {
        S.err = '';
        try { S.tf = await M.apiPost('/api/2fa/setup'); } catch (e) { S.err = e.message; }
        if (now === 'etapas') paint();
    }

    // ───────── Créditos ─────────
    const kind = (e) => e.kind === 'topup' ? /^(asaas:|pix)/.test(e.ref || '') ? 'Recarga por PIX' : 'Recarga' : /^ia:/.test(e.ref || '') ? 'Assistente' : 'Rodada no lucro';
    function creditos() {
        const c = credits(), top = `${bar('perfil')}<div class="fbody pg">${h1('Créditos')}`;
        if (!c) return `${top}<p class="lead" style="margin:0 4px">${hasAccount() ? 'Carregando o saldo…' : 'Conecte a sua conta da Bitget para usar créditos.'}</p></div>`;
        const { fmt } = M, exempt = c.level === 'exempt', n = M.creditNote(c, M.observer), k = exempt ? '' : n ? n.k.trim() || 'warn' : { bad: 'bad', warn: 'warn' }[c.level] || '', p = M.observer ? null : M.pixNote(c), rows = c.ledger || [], pct = Math.max(0, Math.min(100, Number(c.pct_of_topup) || 0));
        const notes = (n ? msg('warn', esc(n.head), esc(n.body.replace(/^(?:[^.]*\d\)?)?\. /, '')), n.k.trim()) : '') + (p ? msg('wait', p.head, p.body, p.k === 'paid' ? 'ok' : '', 'status') : '');
        return `${top}${notes && `<div style="display:grid;gap:8px;margin-bottom:12px">${notes}</div>`}
            <section class="fcard fbal ${k}" aria-label="Saldo de créditos"><p>Saldo</p><p class="v">${esc(fmt.money(c.balance))}</p>
            ${exempt ? '<p class="sm" style="margin-top:8px">Esta conta não consome créditos.</p>' : `<div class="mt" role="progressbar" aria-label="Saldo sobre a última recarga" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}"><i style="width:${pct}%"></i></div><div class="two"><span>${M.isNum(c.cycles_left) ? `≈ ${c.cycles_left} rodada${c.cycles_left === 1 ? '' : 's'}` : 'Nenhuma rodada cobrada ainda'}</span>${M.isNum(c.last_topup_usd) ? `<span>última recarga ${esc(fmt.money(c.last_topup_usd))}</span>` : ''}</div>`}
            ${M.observer ? '' : link('Comprar créditos', '#comprar', exempt ? '' : 'pri')}</section>
            ${k || exempt ? '' : `<section class="fcard fsay"><div><b>Para que servem</b><p class="sm" style="margin-top:4px">Pagam o serviço: ${esc(M.creditPct())}% do lucro líquido de cada rodada que fecha no positivo. Rodada no prejuízo não paga nada.</p></div>${nice() ? kepi('explicando-passos') : ''}</section>`}
            <h2 class="fgl">Extrato</h2>${rows.length ? list((S.all ? rows : rows.slice(0, 8)).map(e => `<li><div class="frow"><span class="t">${kind(e)}<small>${esc(fmt.dateTime(e.ts))}</small></span><span class="e amt${e.kind === 'topup' ? ' up' : ' ' + M.cls(-e.amount)}">${e.kind === 'topup' ? '+' : '−'}${esc(fmt.money(e.amount))}</span></div></li>`).join('')) : '<p class="sm" style="margin:0 4px">Nenhum lançamento ainda.</p>'}
            ${!S.all && rows.length > 8 ? btn('Ver mais', 'all', 'txt') : ''}</div>`;
    }
    const auto = () => !!(me && me.asaas);
    // o crédito entra pelo líquido: no PIX automático a tarifa sai antes (número do servidor); no PIX direto ao operador não há tarifa
    const net = (v) => v - (auto() ? me.pix_fee_brl : 0);
    const usdt = (v) => M.fxRate() ? `${M.fmt.num(net(v) / M.fxRate(), 2)} USDT` : '';
    const real = (v) => M.fmtBrl(v).replace(',00', '').replace(/\u00a0/g, ' ');
    const range = () => auto() ? `de ${real(M.MIN_TOPUP_BRL)} a ${real(M.MAX_TOPUP_BRL)}` : `a partir de ${real(M.MIN_TOPUP_BRL)}`;
    const inRange = (v) => v >= M.MIN_TOPUP_BRL && !(auto() && v > M.MAX_TOPUP_BRL);
    const quote = () => `Pela cotação de agora (${M.fmt.num(M.fxRate())})${auto() ? ', já sem a tarifa do PIX. O crédito usa a cotação do pagamento.' : '. O crédito usa a cotação da hora em que o operador lança a recarga.'}`;
    function comprar() {
        const title = h1('Quanto quer comprar?'), p = M.pixNote(credits()), quick = M.QUICK_BRL.includes(S.brl);
        if (!me) return `${bar('creditos')}<div class="fbody">${title}${S.err ? `${err()}<div style="margin-top:16px">${btn('Tentar de novo', 'me-retry')}</div>` : '<p class="sm" style="margin-top:14px" role="status">Carregando…</p>'}</div>`;
        return `${bar('creditos')}<div class="fbody">${title}${p ? `<div style="margin-top:14px">${msg('wait', p.head, p.k === 'paid' ? 'O crédito entra em alguns minutos. Só compre de novo se quiser mais créditos.' : 'Se você já pagou, não pague de novo: o crédito entra assim que o banco confirmar.')}</div>` : ''}${err()}
            <div class="fopts" role="radiogroup" aria-label="Valor">${M.QUICK_BRL.map(v => `<button type="button" class="fopt" role="radio" aria-checked="${v === S.brl}" data-f="brl" data-v="${v}"><span class="t"><b>${real(v)}</b><small>${usdt(v) ? `cerca de ${usdt(v)}` : 'cotação indisponível agora'}</small></span><span class="radio"></span></button>`).join('')}
            <button type="button" class="fopt" role="radio" aria-checked="${!quick}" data-f="other"><span class="t"><b>Outro valor</b><small>${quick ? range() : real(S.brl)}</small></span><span class="radio"></span></button></div>
            <p class="sm" style="margin:12px 0 0">${M.fxRate() ? quote() : ''}</p><div class="fend">${btn(S.busy ? 'Gerando…' : 'Continuar', 'buy', 'pri', S.busy ? 'disabled' : '')}</div></div>`;
    }
    const outroHint = () => { const v = M.brlIn(S.raw || ''), r = range(); return `${r[0].toUpperCase()}${r.slice(1)}.${inRange(v) && usdt(v) ? ` Cerca de ${usdt(v)}. ${quote()}` : ''}`; };
    const outro = () => !me ? comprar() : `${bar('comprar')}<form class="fbody" data-form="outro" novalidate>${h1('Outro valor')}${err()}${field('brl', 'Valor em reais', { cur: 'R$', mode: 'decimal', value: S.raw, hint: outroHint() })}<div style="margin-top:18px">${submit('Continuar')}</div></form>`;
    async function buy() {
        const v = S.brl; S.err = '';
        if (!(await M.buyConfirm(v, net(v)))) return;
        await unlayered(); S.busy = true; paint();
        try {
            if (auto()) {
                const d = await M.apiPost('/api/pix/charges', { amount_brl: v });
                S.pix = { id: d.charge_id, brl: d.amount_brl, code: d.payload, qr: `<img alt="" src="${esc(d.qr_image)}">`, until: M.fmt.time(d.expires_at) };
            } else {
                const r = await fetch(`/api/pix/credits?amount_brl=${encodeURIComponent(v)}`, { credentials: 'include' }), d = await r.json().catch(() => ({}));
                if (r.status !== 404 && !r.ok) throw new Error(d.error || ('HTTP ' + r.status));
                S.pix = r.ok ? { brl: d.amount_brl, code: d.code, qr: d.qr_svg, who: `${d.name}, chave ${d.key}` } : { brl: v };   // 404: servidor sem chave PIX, combina com o operador
            }
            S.qr = false; S.st = ''; location.hash = '#pix';
        } catch (e) { S.err = /cadastre o CPF/.test(e.message) ? 'Falta o seu CPF para gerar o PIX. Peça ao operador para cadastrar, pelo WhatsApp (11) 98590-9902.' : e.message; }
        S.busy = false; paint();
    }
    const STATUS = { '': ['wait', 'Aguardando o pagamento', 'O crédito entra sozinho assim que o banco confirmar. Pode sair desta tela.'], fx: ['ok', 'Pagamento recebido', 'Falta a cotação para lançar o crédito. Ele entra sozinho em alguns minutos.', 'ok'],
        old: ['warn', 'Este PIX venceu', 'Gere outro para pagar. Se você já pagou, o crédito entra assim que o banco confirmar.', 'bad'], net: ['warn', 'Sem resposta do servidor', 'Continuamos tentando. Se você já pagou, não pague de novo.'] };
    function pix() {
        const p = S.pix, back = link('Voltar aos créditos', '#creditos', ''), old = S.st === 'old';
        if (!p.code) return `${bar('comprar')}<div class="fbody">${h1(`Recarga de ${real(p.brl)}`)}<p class="lead">A chave PIX ainda não está configurada. Combine a recarga com o operador pelo WhatsApp.</p><div class="fend">${link('Falar com o operador', WHATS)}${back}</div></div>`;
        const st = p.id ? STATUS[S.st] : ['chat', 'Depois do PIX, mande o comprovante', 'O operador lança a recarga à mão, e ela aparece em Créditos.'];
        return `${bar('comprar')}<div class="fbody">${h1(`PIX de ${real(p.brl)}`)}${old ? '' : `<p class="lead">Copie o código e cole no app do seu banco, em PIX copia e cola.${p.until ? ` Vale até ${esc(p.until)}.` : ''}</p>
            <div class="fpix">${esc(p.code)}</div>${p.who ? `<p class="sm" style="margin:8px 0 0">Recebedor: ${esc(p.who)}</p>` : ''}<div style="margin-top:14px"><button type="button" class="fb pri" data-f="pix-copy">${ic('copy')}Copiar código PIX</button></div>${btn(S.qr ? 'Esconder o QR code' : 'Mostrar o QR code', 'qr', 'txt', `aria-expanded="${!!S.qr}"`)}${S.qr ? `<div class="fqr" role="img" aria-label="QR code do PIX">${p.qr}</div>` : ''}`}
            <div style="margin-top:14px">${msg(...st, 'status')}</div><div class="fend">${old ? link('Gerar outro PIX', '#comprar') : p.id ? '' : link('Enviar comprovante no WhatsApp', WHATS, '')}${back}</div></div>`;
    }
    const pago = () => `${bar('')}<div class="fbody"><div class="fmid">${nice() ? kepi('acenando-abertura') : ''}${h1('Crédito lançado')}<p class="lead">${esc(M.fmt.num(S.paid, 2))} USDT do seu PIX já estão no saldo.</p>${credits() ? list(`<li><div class="frow"><span class="t">Saldo de créditos</span><span class="e amt">${esc(M.fmt.money(credits().balance))}</span></div></li>`) : ''}</div><div class="fend">${link('Voltar aos créditos', '#creditos')}</div></div>`;
    let timer = null;
    async function poll() {   // só com a tela aberta; fora dela o aviso de PIX a caminho do painel assume
        clearTimeout(timer); if (now !== 'pix' || !S.pix.id) return;
        const id = S.pix.id; let next;
        try {
            const r = await fetch(`/api/pix/charges/${id}`, { credentials: 'include' }), d = await r.json(); if (!r.ok) throw new Error(d.error);
            if (now !== 'pix' || S.pix.id !== id) return;
            if (d.status === 'paid') { S.paid = d.credited_usdt; S.pix = null; location.replace('#pago'); return; }
            next = { paid_pending_fx: 'fx', expired: 'old' }[d.status] || '';
        } catch (e) { next = 'net'; }
        if (now !== 'pix') return;
        if (next !== S.st) { S.st = next; paint(); }
        clearTimeout(timer); if (next !== 'old') timer = setTimeout(poll, 5000);
    }

    // ───────── navegação e ações ─────────
    const SCREENS = { perfil, ajustes, senha, etapas, creditos, comprar, outro, pix, pago };
    const paint = () => { if (now) APP.draw(el(now), SCREENS[now]()); };
    const NEEDS = { pix: () => S.pix, pago: () => S.paid, etapas: () => !M.twofa };   // aberta sem o passo anterior (recarregou, link direto): volta um nível
    const needMe = () => loadMe().then(() => { S.err = ''; }, (e) => { S.err = e.message; }).then(paint);
    const ENTER = { etapas: tfLoad, comprar: needMe, outro: needMe, pix: () => { timer = setTimeout(poll, 5000); }, pago: () => M.reqRefresh() };
    const toggle = (on, id) => { if (!on) $(id).click(); paint(); };
    const ACT = {
        eye(b) { const i = b.parentNode.querySelector('input'), show = i.type === 'password'; i.type = show ? 'text' : 'password'; b.setAttribute('aria-pressed', String(show)); b.setAttribute('aria-label', show ? 'Esconder' : 'Mostrar'); },
        rec() { S.rec = !S.rec; const i = el(now).querySelector('[name="code"]'); i.value = ''; i.blur(); paint(); i.focus(); },   // o iPhone só troca o teclado num foco novo
        qr() { S.qr = !S.qr; paint(); },
        all() { S.all = true; paint(); },
        assistant: () => $('assistant-btn').click(),
        logout: () => document.querySelector('#user-menu form').requestSubmit(),
        push: () => { if (!$('push-btn').disabled) $('push-btn').click(); },
        theme: (b) => toggle(b.dataset.v === theme(), 'theme-toggle'),
        cur: (b) => toggle((b.dataset.v === 'BRL') === M.inBrl(), 'fx-toggle'),
        layout: () => APP.openSheet({ kind: 'text', title: 'Layout no computador', html: `<ul class="app-list">${[['mesa', 'Mesa', 'Terminal: grade densa'], ['orbita', 'Órbita', 'Anéis e cartões amplos']].map(([k, n, d]) => `<li><button type="button" class="app-row" data-f="layout-set" data-v="${k}" aria-pressed="${root.dataset.layout === k}"><span class="radio" aria-hidden="true"></span><span class="t"><b>${n}</b><small>${d}</small></span></button></li>`).join('')}</ul><p class="hint">Muda só o painel no computador. O celular continua igual.</p>` }),
        'layout-set': async (b) => { APP.closeSheet(); await unlayered(); document.querySelector(`[data-layout-set="${b.dataset.v}"]`).click(); },
        'twofa-off': () => $('twofa-btn').click(),
        full: () => document.querySelector('[data-app-click="app-full"]').click(),
        'tf-retry': tfLoad, 'me-retry': needMe,
        'tf-copy': (b) => copy(b, S.tf.secret),
        'pix-copy': (b) => copy(b, S.pix.code),
        brl(b) { S.brl = Number(b.dataset.v); S.err = ''; paint(); },
        other() { location.hash = '#outro'; },
        buy,
    };
    async function run(f) {   // envio de formulário: um por vez, com o erro do servidor no topo da tela
        if (S.busy) return;
        S.busy = true; S.err = ''; paint();
        try { await f(); } catch (e) { S.err = e.message || String(e); }
        S.busy = false; paint();
        const a = S.err && now && el(now).querySelector('[role="alert"]'); if (a) a.scrollIntoView({ block: 'center' });
    }
    const FORMS = {
        senha: (v) => run(async () => { await M.apiPost('/api/me/password', v, 'POST', v.code || ''); S.flash = ['Senha alterada', 'A nova senha já vale no próximo login.']; location.hash = '#ajustes'; }),
        etapas: (v) => run(async () => { const d = await M.apiPost('/api/2fa/enable', { code: v.code }); await M.twofaCodes(d.recovery); await unlayered(); location.replace('#ajustes'); location.reload(); }),
        outro(v) { const n = M.brlIn(v.brl); if (!inRange(n)) { S.err = `Digite um valor ${range()}.`; return paint(); } S.brl = n; buy(); },
    };
    document.addEventListener('click', (e) => { const b = e.target.closest('[data-f]'); if (b && M) ACT[b.dataset.f](b); });
    document.addEventListener('submit', (e) => { const f = e.target.closest('[data-form]'); if (!f) return; e.preventDefault(); if (document.activeElement) document.activeElement.blur(); FORMS[f.dataset.form](Object.fromEntries(new FormData(f))); });
    document.addEventListener('input', (e) => { if (now === 'outro' && e.target.name === 'brl') { S.raw = e.target.value; S.err = ''; paint(); } });
    document.addEventListener('visibilitychange', () => { if (!document.hidden && now === 'pix') poll(); });   // voltou do app do banco
    $('profile-btn').addEventListener('click', (e) => { e.stopImmediatePropagation(); location.hash = '#perfil'; });   // registrado antes do main.js: a tela substitui o menu
    if ($('push-state')) new MutationObserver(() => { if (now === 'ajustes') paint(); }).observe($('push-state'), { childList: true });

    // Voltar do sistema (Android, gesto do iPhone) com janela ou folha aberta fecha a de cima, não a página: abrir empilha uma entrada no
    // histórico e fechar por outro caminho a desfaz. Se a página já mudou (link dentro da folha), a entrada fica: um voltar a mais, sem efeito.
    const LAYERS = [['buy-confirm', 'buy-confirm-back'], ['form-modal', 'form-cancel'], ['confirm-modal', 'confirm-cancel'], ['chart-modal', 'chart-close'], ['assistant', 'assistant-close'], ['app-sheet', 'app-sheet-x']].filter(([id]) => $(id));
    const openLayers = () => LAYERS.filter(([id]) => !$(id).hidden), marked = () => !!(history.state && history.state.layer);
    const unlayered = () => marked() ? new Promise(r => window.addEventListener('popstate', r, { once: true })) : null;   // janela recém-fechada: espera a entrada dela sair antes de navegar
    new MutationObserver(() => { const n = openLayers().length; if (n && !marked()) history.pushState({ layer: 1 }, ''); else if (!n && marked()) history.back(); })
        .observe(document.body, { subtree: true, attributes: true, attributeFilter: ['hidden'] });
    window.addEventListener('popstate', () => { const top = openLayers()[0]; if (top && !marked()) { $(top[1]).click(); if (openLayers().length) history.pushState({ layer: 1 }, ''); } });

    APP.flow = {
        start(api) { M = api; S.brl = 100; },
        render() { if (LIVE.includes(now)) paint(); },
        page(name) {
            const prev = now; now = SCREENS[name] ? name : '';
            if (prev && prev !== now) { clearTimeout(timer); el(prev).replaceChildren(); S.rec = S.all = false; S.tf = null; S.err = ''; if (prev === 'ajustes') S.flash = null; }   // senha e chave digitadas não ficam na página
            document.body.toggleAttribute('data-scr', !!now); document.body.toggleAttribute('data-busy', ['pix', 'etapas', 'senha', 'outro'].includes(now));
            if (!now) { from = name; return; }
            if (NEEDS[now] && !NEEDS[now]()) { now = ''; location.replace(name === 'etapas' ? '#ajustes' : '#creditos'); return; }
            if (prev === now) return;
            paint(); if (ENTER[now]) ENTER[now]();
            window.scrollTo(0, 0); el(now).querySelector('h1').focus({ preventScroll: true });
        },
    };
})();
