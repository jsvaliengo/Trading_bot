/*
 * Kepi, o robô do Orbe: a regra de quando ele aparece e os primeiros passos são os mesmos no celular (mobile.js, mobile-flow.js) e no
 * computador (main.js, assistant.js). Carrega antes de todos. `c` vem de ctx(): sum é o resumo do main.js (renderSummary).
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
    // onde ele explica em vez de mostrar o robô (assistente, primeiros passos): conta ainda sem robô também vale, se não houver alerta
    const helps = (c) => c.hasBot ? !!pose(c) : !c.observer && !c.sum.stale && c.sum.level !== 'bad';
    const rising = ({ live: l, sum: u }) => u.robot === 'stopped' && !!((l || {}).start_coin || {}).needed;   // robô novo subindo, ainda sem moeda escolhida
    // "Nenhuma posição aberta": o desenho e a frase; `p` vazio = sem Kepi
    function idle(c, p = pose(c)) {
        const { live: l, sum: u } = c, off = c.setup || rising(c) ? 'O robô ainda não foi ligado nesta conta.' : !c.hasBot ? 'Esta conta é só para acompanhamento.' : u.stale ? 'Sem dados novos: não dá para saber o que o robô está fazendo agora.' : (l.summary || {}).paused ? 'O robô está pausado e não abre operações novas.'
            : u.robot === 'stopped' ? 'O robô está parado. Avise o operador.' : (l.credits || {}).notice === 'blocked' ? 'Sem créditos, o robô não abre operações novas.' : (l.breaker || {}).active ? 'Em modo defensivo, o robô não abre operações novas.' : l.blocked_all ? 'Todas as moedas estão bloqueadas: o robô não abre operações novas.' : '';
        return { img: p === 'pausado' ? p : p && !off ? 'esperando' : '', text: off || (p ? 'Kepi está procurando a próxima entrada. Você não precisa fazer nada.' : 'O robô está procurando a próxima entrada.') };
    }
    const art = (name) => { const u = new URL(SRC); u.pathname = u.pathname.replace(/js\/[^/]*$/, `img/kepi-${name}.webp`); return u.href; };   // mantém o ?v= do deploy
    // só um sinal no aparelho: "o último estado visto era tranquilo?". A abertura e o login o leem antes de mostrar Kepi
    let saved = null;
    function remember(on) { const v = on ? '1' : '0'; if (v !== saved) try { localStorage.setItem('orbe-calm', saved = v); } catch (e) { /* storage bloqueado */ } }

    // Primeiros passos: a lista e o que o servidor já deu como pronto (conta, créditos, snapshot do painel), iguais no celular e no computador
    const steps = {
        list: [['Conectar a Bitget', 'Com uma chave sem permissão de saque.'], ['Comprar créditos', 'Eles pagam o serviço. A partir de R$ 50.'], ['Liberar o robô', 'O servidor libera sozinho depois da conexão.'], ['Escolher a moeda', 'Em qual moeda o robô começa.'], ['Ligar o robô', 'Ele só opera depois que você ligar.']],
        need: 'Tenha em mãos o seu CPF e a conta na Bitget com futuros e modo hedge ligados. Depósito mínimo recomendado, na Bitget: 90 USDT.',
        now(M, a, c) {
            const l = M.state.live || {}, sc = l.start_coin, s = l.summary || {}, ok = !!a && a.last_check_ok !== false, bot = ok && a.has_bot && !!s.running, coin = bot && !!sc && !sc.needed;   // has_bot sozinho é só o pedido: sem vaga no servidor o robô não sobe
            const d = [ok, !!c && (c.level === 'exempt' || c.balance > 0), bot, coin, coin && !s.paused], at = d.indexOf(false), bad = !!a && a.last_check_ok === false, wait = ok && !bot;
            const [title, text] = at < 0 ? ['Tudo pronto', 'O robô está ligado.'] : d[4] ? ['Faltam os créditos', 'O robô está ligado, mas não abre operação nova sem créditos.'] : bad ? ['Falta acertar a chave', 'A Bitget recusou a chave da sua conta.'] : wait ? ['Quase lá', 'O robô costuma ficar liberado em cerca de 1 minuto. Se demorar, o operador precisa abrir uma vaga no servidor.'] : !a ? ['Vamos deixar tudo pronto', 'São 5 passos. Dá para parar e voltar depois.'] : ['Continue de onde parou', 'Faltam poucos passos para o robô operar.'];
            const sub = [ok && M.esc(a.label || 'Conta conectada'), d[1] && (c.level === 'exempt' ? 'Esta conta não consome créditos' : `Saldo: ${M.esc(M.fmt.money(c.balance))}`), wait && 'Aguardando o servidor', coin && (sc.chosen || []).map(M.esc).join(', ')];
            return { d, at, bad, wait, title, text, sub: sub.map((t, i) => t || (d[i] ? 'Pronto' : '')) };   // '' = vale a explicação da lista
        },
    };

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
    // Primeiros passos do cliente sem conta (#start-card, só no computador): mesma lista do celular; cada botão é uma ação que o painel já tem
    function start(M) {
        const card = $('start-card'), body = $('start-body'), face = $('start-kepi'); let st = {}, err = '', shown = '';
        const btn = (t, act, c = '') => `<button type="button" class="btn ${c}" data-start="${act}">${t}</button>`;
        function paint() {
            const { a, c } = st, { d, at, bad, wait, title, text, sub } = steps.now(M, a, c), pri = (i) => i === at ? 'btn-primary' : '';
            const main = !a ? btn('Conectar a Bitget', 'connect', 'btn-primary') : bad ? '<a class="btn btn-primary" href="#accounts">Trocar as chaves em Contas</a>' : (!d[1] ? btn('Comprar créditos', 'buy', pri(1)) : '')
                + (!d[2] ? '<a class="btn" href="https://wa.me/5511985909902" target="_blank" rel="noopener">Falar com o suporte</a>' : !d[3] ? btn('Escolher a moeda', 'coin', pri(3)) : !d[4] ? btn('Ligar o robô', 'on', pri(4)) : btn('Ver o painel', 'panel', pri(-1)));
            const html = `<h2 id="start-h">${title}</h2><p>${text}</p>${err && `<p class="neg" role="alert">${M.esc(err)}</p>`}
                <ol>${steps.list.map(([b, s], i) => `<li class="${d[i] ? 'done' : i === at ? 'now' : ''}"><i aria-hidden="true">${d[i] ? '✓' : i + 1}</i><b>${b}${d[i] ? '<span class="sr-only"> (pronto)</span>' : ''}</b><span>${sub[i] || s}</span></li>`).join('')}</ol>
                ${a ? '' : `<p class="start-need">${steps.need}</p>`}<div class="start-a">${main}${$('assistant-btn') ? btn('Tirar dúvidas', 'ask', 'btn-quiet') : ''}</div>
                <small>Há risco de perder todo o dinheiro investido. Leia os <a href="/termos" target="_blank" rel="noopener">termos de uso</a>.</small>`;
            if (html !== shown) body.innerHTML = shown = html;
            put(face, bad || err || (M.accountHasBot() && !(M.state.live && calm(ctx(M)))) ? '' : wait ? 'esperando-folha' : 'explicando-passos');
        }
        async function load() {
            try {
                const get = async (url) => { const r = await fetch(url, { credentials: 'include' }); if (!r.ok) throw new Error('Sem resposta do servidor. Tentando de novo.'); return r.json(); };
                const a = (await get('/api/me')).accounts[0], c = a ? await get(`/api/accounts/${a.id}/credits`) : null;
                st = { a, c }; err = '';
                if (a) { document.body.dataset.accountId = a.id; if (steps.now(M, a, c).d[2]) document.body.dataset.hasBot = '1'; M.reqRefresh(); }   // moeda e robô ligado vêm do snapshot do painel
            } catch (e) { err = e.message; }
            paint();
        }
        card.addEventListener('click', (e) => { const b = e.target.closest('[data-start]'); if (b) ({ connect: () => $('accounts-new').click(), buy: () => $('buy-credits-btn').click(), ask: () => $('assistant-btn').click(), on: () => $('btn-resume').click(), coin: M.openStartCoin, panel: () => location.reload() })[b.dataset.start](); });
        document.body.classList.add('kepi-ok'); paint(); load(); setInterval(() => { if (!document.hidden) load(); }, 10000);   // o servidor sobe o robô em até 1 min: a lista anda sozinha
        return load;
    }
    window.orbeKepi = { ctx, byStop, calm, pose, helps, rising, idle, steps, art, remember, put, empty, web, start };
})();
