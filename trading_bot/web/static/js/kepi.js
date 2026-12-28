/*
 * Kepi, o robô do Orbe: a regra de quando ele aparece é a mesma no celular (mobile.js) e no computador (main.js,
 * assistant.js). Carrega antes de todos. `c` vem de ctx(): sum é o resumo do main.js (renderSummary).
 */
(function () {
    'use strict';
    const SRC = document.currentScript.src;
    // M: o que o main.js entrega ao celular em APP.start
    const ctx = (M) => { const l = M.state.live; return { live: l, sum: M.state.sum || {}, hist: M.state.hist, stop: M.stopOf(l, l.forward_test || {}), hasBot: M.accountHasBot(), observer: M.observer }; };
    // o servidor chama de "pausa manual" também a pausa do stop de portfólio: quem conta a verdade é o último fechamento
    function byStop({ live: l, hist }) {
        const at = (t) => t.exit_time ? new Date(t.exit_time).getTime() : 0, last = ((hist || {}).recent_trades || []).reduce((a, t) => !a || at(t) > at(a) ? t : a, null);
        return /drawdown|stop/i.test((l.health || {}).paused_reason || '') || /stop de portf/i.test((last || {}).close_reason || '');
    }
    // Kepi (nome e imagem) só com a conta em ordem: dado novo, robô ligado ou pausado por escolha, stop com efeito, sem risco alto (inclui
    // margem apertada) e com créditos. Fora disso o texto é direto ("Robô …") e não há imagem. É a única porta: todo Kepi passa por aqui.
    function calm({ live: l, sum: u, hist, stop }) {
        const fell = u.robot === 'paused' && (!hist || byStop({ live: l, hist }));   // sem histórico ainda, espera
        return !u.stale && ['on', 'paused', 'defensive'].includes(u.robot) && u.level !== 'bad' && !!stop && !!stop.effective && !(l.credits || {}).exhausted && !fell;
    }
    // desenho do momento; em modo defensivo Kepi não está trabalhando, então não há imagem
    const pose = (c) => calm(c) ? { on: 'trabalhando', paused: 'pausado' }[c.sum.robot] || '' : '';
    // onde ele explica em vez de mostrar o robô (assistente): conta sem robô também vale, se não houver alerta
    const helps = (c) => c.hasBot ? !!pose(c) : !c.observer && !c.sum.stale && c.sum.level !== 'bad';
    // "Nenhuma posição aberta": o desenho e a frase; `p` vazio = sem Kepi
    function idle(c, p = pose(c)) {
        const { live: l, sum: u } = c, off = !c.hasBot ? 'Esta conta é só para acompanhamento.' : u.stale ? 'Sem dados novos: não dá para saber o que o robô está fazendo agora.' : (l.summary || {}).paused ? 'O robô está pausado e não abre operações novas.'
            : u.robot === 'stopped' ? 'O robô está parado. Avise o operador.' : (l.credits || {}).notice === 'blocked' ? 'Sem créditos, o robô não abre operações novas.' : (l.breaker || {}).active ? 'Em modo defensivo, o robô não abre operações novas.' : l.blocked_all ? 'Todas as moedas estão bloqueadas: o robô não abre operações novas.' : '';
        return { img: p === 'pausado' ? p : p && !off ? 'esperando' : '', text: off || (p ? 'Kepi está procurando a próxima entrada. Você não precisa fazer nada.' : 'O robô está procurando a próxima entrada.') };
    }
    const art = (name) => { const u = new URL(SRC); u.pathname = u.pathname.replace(/js\/[^/]*$/, `img/kepi-${name}.webp`); return u.href; };   // mantém o ?v= do deploy
    // só um sinal no aparelho: "o último estado visto era tranquilo?". A abertura e o login o leem antes de mostrar Kepi
    let saved = null;
    function remember(on) { const v = on ? '1' : '0'; if (v !== saved) try { localStorage.setItem('orbe-calm', saved = v); } catch (e) { /* storage bloqueado */ } }

    // ───────── computador ─────────
    const $ = (id) => document.getElementById(id);
    // a imagem é sempre o mesmo nó e o src só muda com o desenho: não pisca a cada atualização
    function put(img, name) { if (name && img.dataset.k !== name) { img.src = art(name); img.dataset.k = name; } img.hidden = !name; }
    const ORBITA = document.documentElement.dataset.layout === 'orbita';
    function empty(list, c) {   // lista de posições vazia; a Mesa completa não tem Kepi, só a frase
        const e = ORBITA ? idle(c) : idle(c, '');
        if (!list.querySelector('.kepi-empty')) list.innerHTML = '<div class="empty kepi-empty"><img alt="" width="132" height="132" loading="lazy" hidden><p><b>Nenhuma posição aberta</b><span></span></p></div>';
        put(list.querySelector('img'), e.img && e.img + '-folha'); list.querySelector('span').textContent = e.text;
    }
    function web(c, robotText) {   // depois de cada resumo: anel da Órbita ou Resumo da Mesa, o nome e a lista vazia
        const p = ORBITA || document.body.dataset.view === 'simple' ? pose(c) : '', who = `Kepi está ${p}`;   // a Mesa completa fica sem Kepi
        const img = $('kepi-now'); if (img) put(img, p && p + '-folha');
        if (p) { $('sum-robot-t').textContent = robotText.replace(/^Robô (funcionando|pausado)/, who); if (ORBITA) $('orb-robot').textContent = who; }
        document.body.classList.toggle('kepi-ok', helps(c)); remember(calm(c));
        const list = $('mg-list'); if (list.querySelector('.kepi-empty')) empty(list, c);
    }
    window.orbeKepi = { ctx, byStop, calm, pose, idle, art, remember, empty, web };
})();
