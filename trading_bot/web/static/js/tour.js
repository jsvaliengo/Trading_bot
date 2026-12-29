/*
 * Tutorial por página: "Tutorial" no topo da página, "Tutorial desta página" no menu do perfil, "Tutorial do Início" no Mais do
 * celular e um convite único na 1ª visita do cliente, só no Início (admin não recebe). Carrega depois do main.js e só lê o DOM.
 *
 * Os passos saem do próprio painel, na ordem da tela: cada bloco visível com botão "i" (data-info = o que é; data-tip = o que pede
 * atenção e costuma passar despercebido, como a ordem certa para trocar de moeda) ou com data-tour-text/-title/-tip (blocos da
 * casca de celular sem "i"). Um passo por bloco: o "i" de um item dentro de um card já explicado (ex.: as barras do Risco da conta)
 * não vira passo; data-tour="0" tira um "i" do tutorial. O bloco fica em destaque, o resto escurece e não recebe clique; o balão
 * tem Voltar/Próximo e, no último passo, segue para a próxima página do menu. Teclado: ← → e Esc. Kepi no balão só com a conta em
 * ordem (a mesma regra do resto do painel: body.kepi-ok no computador, orbeApp.calm() no celular).
 */
(function () {
    'use strict';
    const doc = document, root = doc.documentElement, body = doc.body, $ = (id) => doc.getElementById(id);
    const APP = 'app' in root.dataset;
    const KEY = 'orbe-tour:' + (body.dataset.userId || '0');   // convite já visto neste aparelho
    const BLOCK = '[data-tour-text], .kpi, .card, .bot-st-in, .bot-ctl, section';   // o bloco de um "i" = o mais próximo destes
    const reduced = matchMedia('(prefers-reduced-motion: reduce)'), narrow = matchMedia('(max-width: 600px)');
    const seen = () => { try { return localStorage.getItem(KEY) === '1'; } catch (e) { return true; } };   // storage bloqueado: sem convite
    const markSeen = () => { try { localStorage.setItem(KEY, '1'); } catch (e) { /* storage bloqueado */ } };
    const visible = (el) => { if (!el || !el.isConnected || !el.getClientRects().length) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    const nameOf = (b) => ((b.parentElement && b.parentElement.firstChild && b.parentElement.firstChild.textContent) || '').trim();   // "Saldo total" do <span>Saldo total<button class="info">
    const dock = () => APP || narrow.matches;   // celular: balão preso no pé da tela

    // passos da página aberta: o que está à vista, na ordem do documento (as outras páginas estão com hidden)
    function steps() {
        const scope = doc.querySelector('.main') || body, used = new Set(), out = [];
        scope.querySelectorAll('.info, [data-tour-text]').forEach((el) => {
            if (el.dataset.tour === '0' || !visible(el)) return;
            const info = el.classList.contains('info'), block = info ? (el.closest(BLOCK) || el.parentElement) : el;
            if (used.has(block) || !visible(block)) return;
            used.add(block);
            out.push({ block, title: info ? nameOf(el) : (el.dataset.tourTitle || ''), text: (info ? el.dataset.info : el.dataset.tourText) || '', tip: (info ? el.dataset.tip : el.dataset.tourTip) || '' });
        });
        return out;
    }
    // próxima página no menu (celular: na barra de baixo), para o "Continuar em …" do último passo
    function nextPage() {
        const links = APP ? Array.from(doc.querySelectorAll('.app-tabs a[data-page]')) : Array.from(doc.querySelectorAll('.nav a.nav-item[data-page]')).filter(a => !a.dataset.target);
        const pages = links.map(a => ({ page: a.dataset.page, label: ((a.querySelector('span') || a).textContent || '').trim() })).filter(p => p.page !== 'more');
        const i = pages.findIndex(p => p.page === body.dataset.pageNow);
        return i >= 0 && i < pages.length - 1 ? pages[i + 1] : null;
    }
    function kepiOn() {
        if (!window.orbeKepi) return false;
        if (APP) { try { return !!(window.orbeApp && window.orbeApp.calm()); } catch (e) { return false; } }   // antes do 1º dado o calm() não tem estado
        return body.classList.contains('kepi-ok');
    }
    function kepi(img) {
        const on = kepiOn();
        if (on && !img.dataset.k) { img.src = window.orbeKepi.art('explicando-passos'); img.dataset.k = '1'; }
        img.hidden = !on;
    }
    const el = (tag, cls, html) => { const e = doc.createElement(tag); if (cls) e.className = cls; if (html) e.innerHTML = html; return e; };

    // ───────── tutorial ─────────
    let ui = null, list = [], at = 0, back = null, ro = null, frame = 0;
    function build() {
        const shade = el('div', 'tour-shade'), ring = el('div', 'tour-ring');
        shade.addEventListener('click', (e) => e.stopPropagation());   // o painel atrás não recebe clique durante o tutorial
        const pop = el('div', 'tour-pop', '<div class="tour-head"><img class="tour-kepi" alt="" width="60" height="60" hidden><div><small class="tour-n"></small><h2 class="tour-t" id="tour-t"></h2></div></div>'
            + '<div class="tour-bar" aria-hidden="true"><i></i></div><p class="tour-d" id="tour-d"></p>'
            + '<div class="tour-tip" hidden><b>Atenção</b><p></p></div><button type="button" class="tour-more" hidden></button>'
            + '<div class="tour-acts"><button type="button" class="btn btn-quiet tour-x">Sair</button><button type="button" class="btn tour-prev">Voltar</button><button type="button" class="btn btn-primary tour-next">Próximo</button></div>'
            + '<span class="sr-only" aria-live="polite"></span>');
        pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-modal', 'true'); pop.setAttribute('aria-labelledby', 'tour-t'); pop.setAttribute('aria-describedby', 'tour-d');
        const q = (s) => pop.querySelector(s);
        const u = { shade, ring, pop, kepi: q('.tour-kepi'), n: q('.tour-n'), t: q('.tour-t'), bar: q('.tour-bar'), d: q('.tour-d'), tip: q('.tour-tip'), tipT: q('.tour-tip p'),
            more: q('.tour-more'), x: q('.tour-x'), prev: q('.tour-prev'), next: q('.tour-next'), live: q('[aria-live]') };
        u.x.addEventListener('click', () => close());
        u.prev.addEventListener('click', () => go(at - 1));
        u.next.addEventListener('click', () => go(at + 1));
        u.more.addEventListener('click', () => startAt(u.more.dataset.page));
        body.append(shade, ring, pop);
        return u;
    }
    function start() {
        if (ui) close(false);
        markSeen();   // quem abriu o tutorial não precisa mais do convite
        hideInvite();
        const menu = $('user-menu'); if (menu && !menu.hidden && $('profile-btn')) $('profile-btn').click();   // aberto pelo menu do perfil
        const pop = $('info-pop'); if (pop) pop.hidden = true;
        back = doc.activeElement; list = steps(); at = 0; ui = build();
        doc.addEventListener('keydown', onKey, true);
        window.addEventListener('scroll', onMove, { passive: true, capture: true });
        window.addEventListener('resize', onMove);
        ro = window.ResizeObserver ? new ResizeObserver(onMove) : null;
        if (list.length) render(); else empty();
    }
    function close(restore = true) {
        if (!ui) return;
        doc.removeEventListener('keydown', onKey, true);
        window.removeEventListener('scroll', onMove, { capture: true });
        window.removeEventListener('resize', onMove);
        if (ro) ro.disconnect();
        cancelAnimationFrame(frame);
        ui.shade.remove(); ui.ring.remove(); ui.pop.remove(); ui = null; list = [];
        if (restore && back && back.isConnected && back.focus) back.focus({ preventScroll: true });
    }
    // i fora da lista: depois do último = concluir; antes do primeiro = fica. Bloco que sumiu desde o início (o painel se atualiza
    // sozinho, ex.: Posições abertas troca de tabela para escada) é pulado na mesma direção.
    function go(i) {
        if (!ui) return;
        const dir = i >= at ? 1 : -1;
        while (i >= 0 && i < list.length && !visible(list[i].block)) i += dir;
        if (i >= list.length) { close(); return; }
        if (i < 0) return;
        at = i; render();
    }
    function render() {
        const s = list[at], n = list.length, last = at === n - 1, nx = last ? nextPage() : null;
        ui.pop.classList.remove('center'); ui.shade.classList.remove('dim'); ui.ring.hidden = false;
        ui.n.textContent = `${at + 1} de ${n}`; ui.bar.hidden = false; ui.bar.firstChild.style.width = ((at + 1) / n * 100) + '%';
        ui.t.textContent = s.title; ui.d.textContent = s.text;
        ui.tip.hidden = !s.tip; ui.tipT.textContent = s.tip;
        ui.prev.hidden = false; ui.prev.disabled = at === 0; ui.next.textContent = last ? 'Concluir' : 'Próximo';
        ui.more.hidden = !nx; if (nx) { ui.more.textContent = `Continuar em ${nx.label} →`; ui.more.dataset.page = nx.page; }
        kepi(ui.kepi);
        ui.live.textContent = `${at + 1} de ${n}. ${s.title}. ${s.text}${s.tip ? ' Atenção: ' + s.tip : ''}`;
        if (ro) { ro.disconnect(); ro.observe(s.block); ro.observe(ui.pop); }
        ui.pop.classList.toggle('dock', dock());
        reveal(s.block); place();
        ui.next.focus({ preventScroll: true });
    }
    function empty() {   // página sem nenhum bloco com explicação à vista (ex.: o Gráfico do celular)
        ui.ring.hidden = true; ui.shade.classList.add('dim'); ui.pop.classList.add('center'); ui.pop.classList.remove('dock');
        ui.n.textContent = ''; ui.bar.hidden = true; ui.t.textContent = 'Nada para explicar aqui';
        ui.d.textContent = 'Esta página não tem blocos com explicação agora. Abra o tutorial em outra página, como o Início.';
        ui.tip.hidden = true; ui.prev.hidden = true; ui.next.textContent = 'Fechar'; ui.more.hidden = true;
        kepi(ui.kepi); ui.live.textContent = ui.d.textContent;
        ui.next.focus({ preventScroll: true });
    }
    const headH = () => (APP ? (($('app-head') || {}).offsetHeight || 0) : (((doc.querySelector('.top') || {}).offsetHeight) || 0)) + 14;
    // rola só o necessário: o bloco (e o balão, no computador) à vista; no celular o bloco fica acima do balão preso no pé
    function reveal(block) {
        const r = block.getBoundingClientRect(), vh = window.innerHeight, top = headH(), ph = ui.pop.offsetHeight + 16;
        const ok = dock() ? r.top >= top && r.bottom <= vh - ph : r.top >= top && (r.bottom + ph <= vh - 8 || (r.bottom <= vh - 8 && r.top - ph >= top));
        if (ok) return;
        const room = vh - top - 8;
        const y = !dock() && r.height + ph <= room ? r.top - top - (room - r.height - ph) / 2 : r.top - top;
        window.scrollBy({ top: y, behavior: reduced.matches ? 'auto' : 'smooth' });
    }
    // destaque em volta do bloco + balão embaixo (ou em cima) dele; bloco maior que a tela: balão por cima, no pé da tela
    function place() {
        if (!ui || !list.length) return;
        const s = list[at];
        if (!visible(s.block)) { go(at + 1); return; }
        const r = s.block.getBoundingClientRect(), pad = 6, vw = root.clientWidth, vh = window.innerHeight;
        Object.assign(ui.ring.style, { left: (r.left - pad) + 'px', top: (r.top - pad) + 'px', width: (r.width + pad * 2) + 'px', height: (r.height + pad * 2) + 'px' });
        const pop = ui.pop;
        pop.classList.toggle('dock', dock());
        if (dock()) { pop.style.left = pop.style.top = ''; return; }
        const w = pop.offsetWidth, h = pop.offsetHeight, gap = 14;
        const below = r.bottom + gap + h <= vh - 8, above = !below && r.top - gap - h >= 8;
        const left = Math.max(8, Math.min(vw - w - 8, r.width > w ? r.left : r.left + r.width / 2 - w / 2));
        pop.style.left = left + 'px'; pop.style.top = (below ? r.bottom + gap : above ? r.top - gap - h : vh - h - 16) + 'px';
        pop.classList.toggle('up', above); pop.classList.toggle('over', !below && !above);
        pop.style.setProperty('--ax', Math.max(18, Math.min(w - 18, r.width > w ? 32 : r.left + r.width / 2 - left)) + 'px');
    }
    function onMove() { cancelAnimationFrame(frame); frame = requestAnimationFrame(place); }
    function onKey(e) {
        if (!ui) return;
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
        else if (e.key === 'ArrowRight' && list.length) { e.preventDefault(); go(at + 1); }
        else if (e.key === 'ArrowLeft' && list.length) { e.preventDefault(); go(at - 1); }
        else if (e.key === 'Tab') {   // foco preso no balão
            const f = Array.from(ui.pop.querySelectorAll('button')).filter(b => !b.disabled && !b.hidden);
            if (!f.length) return;
            const i = f.indexOf(doc.activeElement), j = i < 0 ? 0 : (i + (e.shiftKey ? f.length - 1 : 1)) % f.length;
            e.preventDefault(); f[j].focus({ preventScroll: true });
        }
    }
    // outra página: troca a página e espera o main.js mostrar os cards dela
    function startAt(page) {
        if (!page || body.dataset.pageNow === page) { start(); return; }
        close(false); location.hash = page; setTimeout(start, 450);
    }
    window.addEventListener('hashchange', () => { if (ui) close(false); hideInvite(); offerSoon(); });   // outra página (menu ou voltar do navegador): sai o tutorial e o convite; de volta ao Início, convida de novo

    // ───────── convite da 1ª visita (cliente) ─────────
    let invite = null, offerT = 0;
    function hideInvite() { if (invite) { invite.remove(); invite = null; } }
    function showInvite() {
        const k = kepiOn();
        invite = el('div', 'tour-invite', '<img class="tour-kepi" alt="" width="64" height="64" hidden><div><h2 class="tour-t" id="tour-inv-t"></h2><p class="tour-d"></p>'
            + '<div class="tour-acts"><button type="button" class="btn btn-quiet" data-inv="no">Agora não</button><button type="button" class="btn btn-primary" data-inv="go">Começar</button></div></div>');
        invite.setAttribute('role', 'dialog'); invite.setAttribute('aria-labelledby', 'tour-inv-t');
        invite.querySelector('.tour-t').textContent = k ? 'Oi, eu sou o Kepi' : 'Quer conhecer esta página?';
        invite.querySelector('.tour-d').textContent = (k ? 'Posso mostrar o que é cada bloco desta página, um de cada vez, com as dicas que costumam passar despercebidas.'
            : 'O tutorial mostra o que é cada bloco desta página, um de cada vez, com as dicas que costumam passar despercebidas.')
            + (APP ? ' Depois, é só abrir de novo em Mais, Tutorial do Início.' : ' Depois, é só abrir de novo pelo menu do seu perfil.');
        kepi(invite.querySelector('.tour-kepi'));
        invite.addEventListener('click', (e) => {
            const b = e.target.closest('[data-inv]'); if (!b) return;
            markSeen(); hideInvite();
            if (b.dataset.inv === 'go') start();
        });
        body.append(invite);
    }
    // espera o painel carregar e nada estar aberto por cima (abertura do celular, moeda inicial, 2FA, assistente, folhas)
    const BUSY = '#app-splash:not([hidden]), .modal:not([hidden]), #twofa-gate, .app-sheet:not([hidden]), #assistant:not([hidden]), body[data-scr]';
    function offer(tries = 0) {
        if (seen() || ui || invite || (body.dataset.pageNow || 'overview') !== 'overview') return;
        const loading = /Carregando/.test((($('state-pill') || {}).textContent) || '') && tries < 4;
        if (loading || !body.dataset.pageNow || doc.querySelector(BUSY)) { if (tries < 24) offerSoon(tries + 1); return; }
        showInvite();
    }
    function offerSoon(tries = 0) { clearTimeout(offerT); if (body.dataset.role !== 'admin' && !seen()) offerT = setTimeout(() => offer(tries), 2500); }

    const btn = $('tour-btn'); if (btn) btn.addEventListener('click', start);
    const item = $('tour-menu'); if (item) item.addEventListener('click', start);
    offerSoon();
    window.orbeTour = { start, startAt, steps, close };
})();
