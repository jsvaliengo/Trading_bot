/*
 * Casca de celular: roda ANTES do main.js. Com <html data-app> clona o #app-tpl e move os cartões existentes (mesmos ids e
 * handlers) para as páginas dela; o main.js continua dono de dados, contas, permissões e confirmações e entrega as funções em
 * start(). Aqui só se desenha: cabeçalho, Início, Posições e a folha de detalhe.
 */
(function () {
    'use strict';
    const root = document.documentElement, $ = (id) => document.getElementById(id), KEY = 'orbe-mobile', SRC = document.currentScript.src;
    const setVersion = (full) => { try { if (full) localStorage.setItem(KEY, 'full'); else localStorage.removeItem(KEY); } catch (e) { /* storage bloqueado */ } location.reload(); };
    if ('appOff' in root.dataset) { $('app-return').hidden = false; $('app-return').addEventListener('click', () => setVersion(false)); }
    if (!('app' in root.dataset)) return;

    const TABS = ['overview', 'positions', 'chart', 'pnl', 'more'];
    const page = (name) => document.querySelector(`.page[data-page="${name}"]`);
    // para onde vai cada cartão do painel (ordem = ordem na página); o que não está aqui fica no lugar de sempre
    const MOVES = { positions: ['hold-card'], chart: ['ov-chart-card'], robot: ['ctl-card'], alloc: ['ring-card'], activity: ['act-card', 'tact-card'],
        risk: ['sum-card', 'gauge-card', '.kpis-top', 'risk-card', 'ring-stats', 'status'], watch: ['watch-card'],
        pnl: ['app-cal', 'report-card', 'eq-card', 'pulse-card', 'ro-pnl-card', 'ft-card', 'eqperf-row'] };
    const node = (k) => k[0] === '.' ? document.querySelector(k) : $(k);

    function build() {
        const main = document.querySelector('.main'), wrap = document.querySelector('.wrap');
        const t = $('app-tpl').content.cloneNode(true), el = (id) => t.getElementById(id);
        el('app-head').append($('profile'));
        const cal = $('pnl-cal'); el('app-cal').append($('pnl-cal-sub').closest('.card-head'), cal.previousElementSibling, cal);
        page('pnl').prepend(el('app-cal'));
        main.prepend(el('app-head')); main.append(el('app-tabs')); document.body.append(el('app-sheet'));
        page('overview').prepend(el('app-home'));
        wrap.append(...t.querySelectorAll('.page'));
        for (const [name, keys] of Object.entries(MOVES)) {
            const to = page(name), els = keys.map(node).filter(Boolean);
            if (name === 'pnl') to.prepend(...els); else if (name === 'positions') to.insertBefore(els[0], $('app-close-all')); else to.append(...els);
        }
        $('app-btc').append($('btc-trend'), $('btc-read')); page('watch').prepend($('ticker'));
        $('app-legs-note').before($('legs-flag'));
        const clock = document.createElement('p'); clock.className = 'cs'; clock.append('Hora em São Paulo: ', $('clock')); page('system').append(clock);
        page('pnl').dataset.title = 'Resultado'; page('tax').dataset.title = 'Taxas e impostos';
        if (page('credits')) page('credits').dataset.title = 'Créditos dos clientes';
        const up = document.createElement('a'); up.id = 'app-up'; up.href = '#more'; up.textContent = 'Mais'; $('page-title').before(up);
        const e = document.createElement('div'); e.id = 'app-ttl-e'; $('page-title').after(e);
    }
    try { build(); } catch (err) { console.error('casca de celular não montou; segue a versão completa', err); delete root.dataset.app; return; }

    // Atualiza sem recriar: compara com o que está na tela e troca só texto e atributos. O nó fica, então o foco, o leitor de tela,
    // o toque em curso e a rolagem não se perdem a cada poll. A confirmação de "Fechar" (.pr-close) é do main.js: só o valor acompanha.
    function morph(a, b) {
        if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) return a.replaceWith(b);
        if (a.nodeType !== 1) { if (a.data !== b.data) a.data = b.data; return; }
        if (a.classList.contains('pr-close')) {
            if (b.dataset.symbol !== a.dataset.symbol || b.dataset.side !== a.dataset.side) a.replaceWith(b); else a.dataset.pnl = b.dataset.pnl;
            return;
        }
        for (const x of [...a.attributes]) if (!b.hasAttribute(x.name)) a.removeAttribute(x.name);
        for (const x of b.attributes) if (a.getAttribute(x.name) !== x.value) a.setAttribute(x.name, x.value);
        const old = [...a.childNodes], now = [...b.childNodes];
        now.forEach((n, i) => { if (old[i]) morph(old[i], n); else a.append(n); });
        old.slice(now.length).forEach(n => n.remove());
    }
    function draw(el, html) { const t = document.createElement('template'); t.innerHTML = html; const b = el.cloneNode(false); b.append(t.content); morph(el, b); }

    let M = null, sheet = null, focusBack = null;   // sheet: { kind, sym, side }
    const chev = '<svg class="app-ic chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>';
    const SIDE = { LONG: 'Long', SHORT: 'Short' };
    const signed = (v) => M.fmt.money(v, { signed: true });
    const isOpen = (l) => M.isNum(l.quantity) && l.quantity > 0;
    const n0 = (v) => M.isNum(v) ? v : '—';

    // Pares da conta exibida, na ordem estável do main.js. Escada (martingale ou ladder) tem as duas pernas; fora dela, as posições.
    function pairs() {
        const l = M.state.live, m = M.mgOf(l), out = new Map();
        const at = (x) => { const i = M.legOrder().indexOf(`${x.symbol}_${x.side}`); return i < 0 ? 1e9 : i; };
        const legs = m.legs ? m.legs.slice().sort((a, b) => at(a) - at(b)) : (l.positions || []).map(p => ({ ...p, avg_price: p.entry_price }));
        for (const x of legs) (out.get(x.symbol) || out.set(x.symbol, []).get(x.symbol)).push(x);
        return [...out].map(([sym, ls]) => { const open = ls.filter(isOpen), v = open.map(x => x.unrealized_pnl_usd).filter(M.isNum);
            return { sym, m, open, leg: (s) => ls.find(x => x.side === s), net: v.length ? M.sum(v) : null, mark: (ls.find(x => M.isNum(x.mark_price)) || {}).mark_price, out: M.legOut(m, sym) }; });
    }
    const equity = () => (M.state.live.summary || {}).last_balance;
    const posOf = (l) => (M.state.live.positions || []).find(p => p.symbol === l.symbol && p.side === l.side);
    const amount = (v, tag = 'b', c = '') => `<${tag} class="${c} ${M.isNum(v) ? M.cls(v) : ''}">${M.esc(M.isNum(v) ? signed(v) : '—')}</${tag}>`;
    const badge = (p) => { const f = p.open.map(l => M.legFlag(l, equity())), w = f.includes('bad') ? 'risco' : f.includes('warn') ? 'atenção' : '';
        return (p.out ? `<span class="app-bd">${p.out}</span>` : '') + (w ? `<span class="app-bd${w === 'risco' ? ' bad' : ''}">${w}</span>` : ''); };
    const waiting = (p) => p.out ? 'não abre mais' : (M.state.live.summary || {}).paused ? 'robô pausado' : 'aguardando entrada';
    const capped = (l) => l.max_levels > 0 && l.level >= l.max_levels;
    // por que o robô não fará o próximo degrau (martingale.py, _leg_tick/_can_add): bloqueada pelo dono ou pausado; drenada CONTINUA os degraus
    const held = (l) => M.legOut(M.mgOf(M.state.live), l.symbol) === 'bloqueada' ? 'moeda bloqueada' : (M.state.live.summary || {}).paused ? 'robô pausado' : '';

    // anel da moeda: um gomo por degrau, Long por fora e Short por dentro
    function orb(p) {
        let h = '';
        for (const [s, r, c] of [['LONG', 20.5, 'var(--good)'], ['SHORT', 13, 'var(--bad)']]) {
            const l = p.leg(s), n = (l && l.max_levels) || 9, on = l && isOpen(l) ? l.level : 0, g = 1.2 / r;
            for (let i = 0; i < n; i++) { const a = -Math.PI / 2 + i * 2 * Math.PI / n + g, b = a + 2 * Math.PI / n - 2 * g, at = (t) => `${(24 + r * Math.cos(t)).toFixed(2)} ${(24 + r * Math.sin(t)).toFixed(2)}`;
                h += `<path d="M${at(a)}A${r} ${r} 0 0 1 ${at(b)}" stroke="${i < on ? c : 'var(--app-track)'}"/>`; }
        }
        return `<svg class="app-orb" viewBox="0 0 48 48" fill="none" stroke-width="5" aria-hidden="true">${h}</svg>`;
    }
    // Kepi (nome e imagem) só com a conta em ordem: dado novo, robô ligado ou pausado por escolha, stop com efeito, sem risco alto (inclui
    // margem apertada) e com créditos. Fora disso o texto é direto ("Robô …") e não há imagem. É a única porta: todo Kepi passa por aqui.
    function calm() {
        const l = M.state.live, u = M.state.sum || {}, stop = M.stopOf(l, l.forward_test || {}), at = (t) => t.exit_time ? new Date(t.exit_time).getTime() : 0;
        const last = ((M.state.hist || {}).recent_trades || []).reduce((a, t) => !a || at(t) > at(a) ? t : a, null);
        // o servidor chama de "pausa manual" também a pausa do stop de portfólio: quem conta a verdade é o último fechamento (sem histórico ainda, espera)
        const fell = u.robot === 'paused' && (!M.state.hist || /drawdown|stop/i.test((l.health || {}).paused_reason || '') || /stop de portf/i.test((last || {}).close_reason || ''));
        return !u.stale && ['on', 'paused', 'defensive'].includes(u.robot) && u.level !== 'bad' && !!stop && !!stop.effective && !(l.credits || {}).exhausted && !fell;
    }
    // desenho do momento; em modo defensivo Kepi não está trabalhando, então não há imagem
    const pose = () => calm() ? { on: 'trabalhando', paused: 'pausado' }[M.state.sum.robot] || '' : '';
    const art = (name) => { const u = new URL(SRC); u.pathname = u.pathname.replace(/js\/[^/]*$/, `img/kepi-${name}.webp`); return u.href; };   // mantém o ?v= do deploy
    const big = (name) => name ? `<img class="app-kepi-g" src="${M.esc(art(`${name}-folha`))}" alt="" width="176" height="176" loading="lazy">` : '';
    // conta do próprio cliente no meio dos primeiros passos: sem robô ainda, ou com o robô novo subindo (sem moeda escolhida)
    const setup = () => !M.accountHasBot() && !M.observer && document.body.dataset.role !== 'admin' && !!document.body.dataset.accountId;
    const rising = () => (M.state.sum || {}).robot === 'stopped' && !!((M.state.live || {}).start_coin || {}).needed;
    const empty = () => {
        const l = M.state.live, u = M.state.sum || {}, off = setup() || rising() ? 'O robô ainda não foi ligado nesta conta.' : !M.accountHasBot() ? 'Esta conta é só para acompanhamento.' : u.stale ? 'Sem dados novos: não dá para saber o que o robô está fazendo agora.' : (l.summary || {}).paused ? 'O robô está pausado e não abre operações novas.'
            : u.robot === 'stopped' ? 'O robô está parado. Avise o operador.' : (l.credits || {}).notice === 'blocked' ? 'Sem créditos, o robô não abre operações novas.' : (l.breaker || {}).active ? 'Em modo defensivo, o robô não abre operações novas.' : l.blocked_all ? 'Todas as moedas estão bloqueadas: o robô não abre operações novas.' : '';
        const p = pose(), img = p === 'pausado' ? p : p && !off ? 'esperando' : '';
        return `<div class="app-empty">${big(img)}<b>Nenhuma posição aberta</b>${off || (p ? 'Kepi está procurando a próxima entrada. Você não precisa fazer nada.' : 'O robô está procurando a próxima entrada.')}</div>`;
    };

    // ───────── Início ─────────
    const LEVEL = { ok: 'Banca dentro do esperado', warn: 'Risco: atenção', bad: 'Risco alto', off: 'Sem dados do risco' };
    function hero() {
        const { fmt, esc, state } = M, l = state.live, s = l.summary || {}, ft = l.forward_test || {}, u = state.sum || {}, stop = M.stopOf(l, ft), no = !!stop && !stop.effective;
        const eq = fmt.money(s.last_balance), net = M.netOf(s, ft), room = M.stopRoom(stop, s.last_balance), L = 2 * Math.PI * 35, arc = 0.75 * L;
        const k = stop && !no && M.isNum(stop.peak_usd) ? 1 - M.orbFrac(stop.peak_usd, stop.floor_usd, s.last_balance) : 0;
        const txt = (y, z, t) => `<text x="42" y="${y}" text-anchor="middle" font-size="${z}" font-weight="600" fill="#1A1203" stroke="none">${esc(t)}</text>`;
        const ring = `<svg class="r" viewBox="0 0 84 84" fill="none" stroke-width="8" stroke-linecap="round" aria-hidden="true"><g transform="rotate(135 42 42)"><circle cx="42" cy="42" r="35" stroke="rgba(26,18,3,.2)" stroke-dasharray="${arc.toFixed(1)} ${L.toFixed(1)}"/>${k > 0 ? `<circle cx="42" cy="42" r="35" stroke="#1A1203" stroke-dasharray="${(arc * k).toFixed(1)} ${L.toFixed(1)}"/>` : ''}</g>${no ? '<path d="M42 28v17M42 56v.01" stroke="#8E1029" stroke-width="7"/>' : txt(45, 19, M.isNum(room) ? fmt.pct(room, 0, false) : '—') + txt(60, 13, 'folga')}</svg>`;
        const lv = u.stale ? 'off' : u.level, hot = no || lv === 'bad' || lv === 'warn';
        const title = no ? 'Sem stop efetivo' : u.stale ? 'Sem atualização' : LEVEL[lv] || LEVEL.off;
        const why = no ? M.noStopWhy(stop).replace(/^o/, 'O') : u.stale || hot ? (u.lines || [])[0] || '' : stop && M.isNum(stop.floor_usd) ? `O stop é em ${fmt.money(stop.floor_usd)}` : 'Stop: —';
        draw($('app-hero'), `<div class="a"><div><p>Saldo total</p><p class="v${eq.length > 13 ? ' xl' : eq.length > 9 ? ' l' : ''}">${esc(eq)}</p><p>${esc(fmt.moneyAlt(s.last_balance))}</p></div>${ring}</div>
            <div class="two"><div><span>Hoje</span><b>${esc(signed(s.daily_pnl))}</b></div><div><span>Desde o início</span><b>${esc(signed(net))}</b></div></div>
            <button type="button" class="hf${no || lv === 'bad' ? ' x' : ''}" data-app-open="health" aria-haspopup="dialog"><span class="t"><b>${esc(title)}</b><small>${esc(why)}</small></span>${chev}</button>`);
    }
    function robot() {
        const { fmt, esc, state } = M, l = state.live, s = l.summary || {}, u = state.sum || {}, why = (l.health || {}).paused_reason || '', plain = !calm(), who = plain ? 'Robô' : 'Kepi está';
        const T = { watch: ['off', 'Só leitura', 'Conta só para acompanhamento', 'Não há robô operando nela.'],
            paused: ['warn', 'Pausado', `${who} pausado`, `${why ? `Motivo: ${why}. ` : ''}Não abre nem reforça posições; as abertas ainda fecham no alvo.`],
            stopped: ['bad', 'Parado', 'Robô parado', 'Avise o operador.'],
            defensive: ['warn', 'Defensivo', `${who} em modo defensivo`, 'Mantém as abertas e não começa rodadas novas.'],
            on: ['ok', 'Funcionando', plain ? 'Robô funcionando' : 'Kepi está trabalhando', u.lastClose ? `Último fechamento há ${fmt.ago((Date.now() - u.lastClose) / 1000)}` : 'Nenhuma operação fechada ainda'] };
        const wait = ['off', 'Sem robô', 'Robô ainda não liberado', setup() ? 'Conclua os primeiros passos para ele operar.' : 'Costuma levar cerca de 1 minuto.'];
        const [tone, pill, title, sub] = setup() || rising() ? wait : T[u.robot] || T.watch, k = u.stale ? 'off' : tone;
        $('app-pill').className = `app-pill ${k}`; $('app-pill').querySelector('span').textContent = pill;
        draw($('app-robot-t'), `<b class="st ${k}">${esc(title)}</b><small>${esc(u.stale && u.robot !== 'watch' && !rising() ? `Última informação recebida. ${sub}` : sub)}</small>`);
        const p = pose(), face = $('app-kepi'), src = p && art(`${p}-cartao`);
        if (p && face.src !== src) face.src = src;
        face.hidden = !p;
        $('app-kepi-b').hidden = !p; draw($('app-kepi-b'), p ? `${big(p)}<b>${esc(title)}</b>` : '');
        const own = M.accountHasBot() && !M.observer, need = !!(l.start_coin && l.start_coin.needed);
        if (!own) return;   // observador e só leitura: os botões nem existem (start os remove)
        $('app-pause').hidden = !!s.paused; $('app-resume').hidden = !s.paused || need; $('app-resume').disabled = $('ctl-resume').disabled; $('app-start-coin').hidden = !need;
    }
    function homePositions(ps) {
        const { esc } = M, open = ps.filter(p => p.open.length);
        draw($('app-home-pos'), !open.length ? empty() : `<ul class="app-cards">${open.map(p => {
            const l = p.open.slice().sort((a, b) => (b.level || 0) - (a.level || 0))[0], n = l.level;
            const say = M.isNum(n) ? `${SIDE[l.side]} no degrau ${n} de ${n0(l.max_levels)}` : p.open.map(x => SIDE[x.side]).join(' e ');
            return `<li><button type="button" class="app-row" data-app-coin="${esc(p.sym)}" aria-haspopup="dialog">${orb(p)}<span class="t"><b>${esc(M.coinBase(p.sym))}${badge(p)}</b><small class="seal${n > 2 ? ' hot' : ''}">${esc(say)}</small></span>${amount(p.net, 'span', 'e')}${chev}</button></li>`; }).join('')}</ul>`);
    }

    // ───────── Posições ─────────
    const ladder = (l) => l.max_levels > 0 ? `<span class="app-lad" aria-hidden="true">${Array.from({ length: l.max_levels }, (_, i) => `<i${i < l.level ? ' class="on"' : ''}></i>`).join('')}</span>` : '';
    const gap = (pct) => M.isNum(pct) ? `<small>falta ${M.fmt.pct(Math.abs(pct), 2, false)}</small>` : '';
    const tri = (l) => `<span class="app-tri"><span><em>Preço médio</em><b>${M.fmt.price(l.avg_price)}</b></span><span><em>Alvo</em><b>${M.fmt.price(l.tp_price)}</b>${gap(l.tp_pct)}</span><span><em>Próx. degrau</em>${capped(l) ? '<b>Teto</b><small>último degrau</small>' : held(l) ? `<b>—</b><small>${held(l)}</small>` : `<b>${M.fmt.price(l.next_add_price)}</b>${gap(l.next_add_pct)}`}</span></span>`;
    function positions(ps) {
        const { esc, fmt } = M, all = ps.flatMap(p => p.open), mg = !!M.mgOf(M.state.live).legs;
        const total = (s) => { const v = all.filter(l => l.side === s).map(l => l.unrealized_pnl_usd).filter(M.isNum); return v.length ? signed(M.sum(v)) : '—'; };
        $('app-legs-note').textContent = !all.length ? '' : [`Long ${total('LONG')}`, `Short ${total('SHORT')}`, mg && M.accountHasBot() && !(M.state.live.summary || {}).running ? 'robô parado, degraus do último registro' : ''].filter(Boolean).join(' · ');
        $('app-legs-note').hidden = !all.length;
        $('app-pos').hidden = !mg && ps.length > 0;   // fora da escada a tabela "Posições abertas" (hold-card) já mostra tudo
        if (!mg && ps.length) return;
        draw($('app-pos'), !ps.length ? empty() : ps.map(p => `<button type="button" class="app-pos" data-app-coin="${esc(p.sym)}" aria-haspopup="dialog">
            <span class="h"><strong>${esc(M.coinBase(p.sym))}</strong><span class="p">${fmt.price(p.mark)}</span>${badge(p)}${amount(p.net)}${chev}</span>${['LONG', 'SHORT'].map(s => { const l = p.leg(s); if (!l) return '';
                const tag = `<span class="app-tag ${s.toLowerCase()}">${SIDE[s]}</span>`;
                return `<span class="leg"><span class="lh">${tag}${isOpen(l) ? `<span class="n">${M.isNum(l.level) ? `Degrau <b>${l.level}</b> de ${n0(l.max_levels)}` : 'Posição aberta'}</span>${amount(l.unrealized_pnl_usd)}` : `<span class="n">${waiting(p)}</span>`}</span>${isOpen(l) ? ladder(l) + tri(l) : ''}</span>`; }).join('')}</button>`).join(''));
    }

    // ───────── Folhas ─────────
    // Régua vertical: preço sobe, marca sobe. O ponto no eixo é a posição real; só os rótulos se afastam para não encostar.
    function rule(l) {
        const { fmt, esc } = M, money = (v, t) => M.isNum(v) ? `${signed(v)} ${t}` : '';
        const m = [['Alvo', l.tp_price, '--good', money(l.tp_pnl_usd, 'se fechar aqui')], ['Preço agora', l.mark_price, '--text', money(l.unrealized_pnl_usd, 'agora')],
            ['Preço médio', l.avg_price, '--app-info', M.isNum(l.breakeven_price) ? `empata em ${fmt.price(l.breakeven_price)}, com as taxas` : ''],
            [`Degrau ${M.isNum(l.level) ? l.level + 1 : 'seguinte'}`, capped(l) || held(l) ? null : l.next_add_price, '--accent', money(l.next_add_pnl_usd, 'se chegar; o robô reforça aqui')]].filter(r => M.isNum(r[1])).sort((a, b) => b[1] - a[1]);
        if (m.length < 2) return '';
        const H = 46 * m.length + 48, hi = m[0][1], lo = m[m.length - 1][1], y = (v) => 24 + (hi > lo ? (hi - v) / (hi - lo) : 0.5) * (H - 48), Y = m.map(r => y(r[1])), at = [...Y], z = m.length - 1;
        for (let i = 1; i <= z; i++) at[i] = Math.max(at[i], at[i - 1] + 48);
        at[z] = Math.min(at[z], H - 22); for (let i = z - 1; i >= 0; i--) at[i] = Math.min(at[i], at[i + 1] - 48);
        const line = (a, b, c) => `<line x1="12" x2="12" y1="${a.toFixed(1)}" y2="${b.toFixed(1)}" stroke="var(${c})" stroke-width="6" stroke-linecap="round"/>`;
        return `<div class="app-rule" style="height:${H}px"><svg aria-hidden="true">${line(Y[0], Y[z], '--app-track')}${M.isNum(l.tp_price) && M.isNum(l.avg_price) ? line(y(l.avg_price), y(l.tp_price), '--good') : ''}${m.map((r, i) => `<path d="M20 ${Y[i].toFixed(1)}L44 ${at[i].toFixed(1)}" stroke="var(${r[2]})" stroke-width="1.5" opacity=".6"/><circle cx="12" cy="${Y[i].toFixed(1)}" r="${r[0] === 'Preço agora' ? 8 : 6}" fill="var(${r[2]})" stroke="var(--app-up)" stroke-width="2.5"/>`).join('')}</svg>${m.map((r, i) => `<div class="m" style="top:${at[i].toFixed(1)}px"><span>${esc(r[0])}<small>${esc(r[3])}</small></span><b>${fmt.price(r[1])}</b></div>`).join('')}</div>`;
    }
    const kv = (rows) => `<dl class="app-kv">${rows.filter(Boolean).map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl>`;
    function coinSheet() {
        const { fmt, esc } = M, p = pairs().find(x => x.sym === sheet.sym);
        if (!p) return ['Posição fechada', '<p>Esta moeda não tem mais posição aberta.</p>'];
        // abre no lado que mais perde; depois a escolha é da pessoa
        if (!sheet.side || !p.leg(sheet.side)) sheet.side = ((p.open.slice().sort((a, b) => (a.unrealized_pnl_usd || 0) - (b.unrealized_pnl_usd || 0))[0]) || p.leg('LONG') || p.leg('SHORT')).side;
        const l = p.leg(sheet.side), pos = isOpen(l) ? posOf(l) : null, own = M.accountHasBot() && !M.observer, age = pos && pos.entry_time ? (Date.now() - new Date(pos.entry_time).getTime()) / 36e5 : null;
        const seg = `<div class="app-seg" role="group" aria-label="Lado">${['LONG', 'SHORT'].filter(s => p.leg(s)).map(s => { const x = p.leg(s); return `<button type="button" data-app-side="${s}" aria-pressed="${s === sheet.side}">${SIDE[s]}${isOpen(x) && M.isNum(x.level) ? `, degrau ${x.level}` : ''}</button>`; }).join('')}</div>`;
        const stopTxt = M.isNum(l.stop_price) ? `${fmt.price(l.stop_price)}${M.isNum(l.breakeven_price) ? ` <small>(${signed(M.legPnlAt(l, l.stop_price))})</small>` : ''}` : '—';
        const facts = isOpen(l) ? kv([['Degrau', `${n0(l.level)} de ${n0(l.max_levels)}`], ['Contratos', fmt.price(l.quantity)], ['Valor', fmt.money(l.notional)], pos && ['Margem', fmt.money(pos.margin_usd)],
            pos && ['Alavancagem', M.isNum(pos.leverage) ? `${pos.leverage}×` : '—'], pos && ['Retorno sobre a margem', fmt.pct(pos.roe_percent, 1)], pos && ['Variação do preço', fmt.pct(pos.unrealized_pnl_percent)], ['Stop', stopTxt],
            pos && ['Liquidação', M.liqCell(pos.liquidation_price, pos.mark_price)], pos && ['Aberta há', fmt.dur(age)]])
            : kv([M.isNum(l.next_add_price) && ['Próxima entrada', fmt.price(l.next_add_price)], M.isNum(l.tp_price) && ['Alvo', fmt.price(l.tp_price)]]);
        const drain = M.drainButton(p.m, p.sym), close = own && pos ? M.closeCell(pos) : '';
        const hint = [p.out === 'bloqueada' ? 'Moeda bloqueada: não faz novos degraus, fecha no alvo e não reabre.' : p.out ? 'Drenando: continua os degraus até o limite da conta, fecha no alvo e não reabre.' : '',
            !drain ? '' : p.out ? 'Manter: volta a operar normalmente.' : 'Drenar: continua os degraus até o limite da conta, fecha no alvo e não reabre.', close && `Fechar: sai agora do ${SIDE[l.side]}, a mercado.`].filter(Boolean).join(' ');
        return [M.coinBase(p.sym), `${seg}<div>${isOpen(l) ? rule(l) : `<p class="wait">Sem posição neste lado: ${waiting(p)}.</p>`}</div><button type="button" class="btn app-wide" data-app-chart="${esc(p.sym)}">Ver no gráfico</button><div class="app-acts">${drain}${close}</div>${hint ? `<p class="hint">${hint}</p>` : ''}<div>${facts}</div>`];
    }
    function healthSheet() {
        const { fmt, esc, state } = M, l = state.live, s = l.summary || {}, stop = M.stopOf(l, l.forward_test || {}), no = !!stop && !stop.effective, u = state.sum || {}, peak = stop && M.isNum(stop.peak_usd) ? stop.peak_usd : (l.forward_test || {}).peak_equity;
        return ['Saúde da banca', `${no ? `<p class="alert">Sem stop efetivo: ${esc(M.noStopWhy(stop))}</p>` : ''}${kv([['Saldo mais alto', fmt.money(peak)], ['Saldo agora', fmt.money(s.last_balance)], ['Stop', no ? 'sem efeito' : stop ? fmt.money(stop.floor_usd) : '—'], ['Folga até o stop', no ? '—' : `${fmt.pct(M.stopRoom(stop, s.last_balance), 1, false)}${stop && M.isNum(stop.room_usd) ? ` <small>(${fmt.money(Math.max(0, stop.room_usd))})</small>` : ''}`]])}
            ${(u.lines || []).map(t => `<p>${esc(t)}</p>`).join('')}${u.floorTxt ? `<p>${esc(u.floorTxt)}</p>` : ''}<a class="btn app-wide" href="#risk">Ver risco detalhado</a>`];
    }
    function accountSheet() {
        const { esc, acctSel } = M, me = document.body.dataset.userId, real = (env) => env === 'demo' ? 'Demo, sem dinheiro real' : 'Dinheiro real';
        const rows = acctSel ? [...acctSel.options].map(o => [o.value, o.textContent, real(o.dataset.env) + (o.dataset.owner !== me ? ' · somente visualização' : ''), o.selected]) : [['', $('app-acct-n').textContent, real(document.body.dataset.acctEnv), true]];
        return ['Contas', `<ul class="app-list">${rows.map(([v, n, d, on]) => `<li><button type="button" class="app-row" data-app-acct="${esc(v)}" aria-pressed="${on}"><span class="radio" aria-hidden="true"></span><span class="t"><b>${esc(n)}</b><small>${esc(d)}</small></span></button></li>`).join('')}</ul><a class="btn app-wide" href="#accounts">Gerenciar contas</a>`];
    }
    const SHEETS = { coin: coinSheet, health: healthSheet, accounts: accountSheet, text: () => [sheet.title, sheet.html] };
    function drawSheet() { if (!sheet) return; const [t, html] = SHEETS[sheet.kind](); $('app-sheet-t').textContent = t; draw($('app-sheet-b'), html); }
    function openSheet(s) {
        if (!M || !M.state.live && !['accounts', 'text'].includes(s.kind)) return;
        sheet = s; focusBack = document.activeElement; $('app-sheet-b').replaceChildren(); drawSheet(); $('app-sheet-b').scrollTop = 0;
        $('app-sheet').hidden = false; document.querySelector('.shell').inert = true; $('app-sheet-t').focus({ preventScroll: true });
    }
    function closeSheet() {
        if (!sheet) return;
        sheet = null; $('app-sheet').hidden = true; $('app-sheet').firstElementChild.style.transform = ''; document.querySelector('.shell').inert = false;
        if (focusBack && focusBack.isConnected) focusBack.focus({ preventScroll: true });
    }
    const modalOpen = () => !!document.querySelector('.modal:not([hidden])');
    function bindSheet() {
        const w = $('app-sheet'), card = w.firstElementChild, grab = $('app-grab');
        $('app-sheet-x').addEventListener('click', closeSheet);
        w.addEventListener('click', (e) => { if (e.target === w) closeSheet(); });
        document.addEventListener('keydown', (e) => {
            if (!sheet || modalOpen()) return;   // confirmação ou 2FA por cima: o teclado é dela
            if (e.key === 'Escape') { e.stopPropagation(); closeSheet(); }
        }, true);
        let y0 = null, t0 = 0, dy = 0;   // arrastar para baixo fecha
        grab.addEventListener('pointerdown', (e) => { if (e.target.closest('button')) return; y0 = e.clientY; t0 = e.timeStamp; dy = 0; grab.setPointerCapture(e.pointerId); });
        grab.addEventListener('pointermove', (e) => { if (y0 === null) return; dy = Math.max(0, e.clientY - y0); card.style.transform = `translateY(${dy}px)`; });
        const end = (e) => { if (y0 === null) return; y0 = null; if (e.type === 'pointerup' && (dy > 110 || (dy > 30 && dy / Math.max(1, e.timeStamp - t0) > 0.5))) closeSheet(); else card.style.transform = ''; };
        grab.addEventListener('pointerup', end); grab.addEventListener('pointercancel', end);
        const b = $('app-sheet-b');
        b.addEventListener('click', M.onClose); b.addEventListener('click', M.onDrain);
        b.addEventListener('click', (e) => {
            const x = e.target.closest('button, a'); if (!x) return;
            if (x.dataset.appSide) { sheet.side = x.dataset.appSide; drawSheet(); }
            else if (x.dataset.appChart) { const sel = $('ov-sym'); sel.value = x.dataset.appChart; if (sel.value) sel.dispatchEvent(new Event('change')); location.hash = '#chart'; }
            else if ('appAcct' in x.dataset) { if (M.acctSel && x.dataset.appAcct !== M.acctSel.value) { M.acctSel.value = x.dataset.appAcct; M.acctSel.dispatchEvent(new Event('change')); } else closeSheet(); }
            else if (x.dataset.drain && x.disabled) closeSheet();   // confirmou (onDrain desabilita e envia): o resultado aparece na página
            else if (x.hash && x.hash === location.hash) closeSheet();
        });
    }

    // abertura: sai no 1º dado, na 1ª falha ou no tempo limite; nunca segura o painel, que carrega por baixo dela
    const opened = () => { const s = $('app-splash'); if (s) s.remove(); };
    setTimeout(opened, 3000);
    // só um sinal no aparelho: "o último estado visto era tranquilo?". A abertura e o login o leem antes de mostrar Kepi
    let calmSaved = null;
    function saveCalm() { const v = calm() ? '1' : '0'; if (v !== calmSaved) try { localStorage.setItem('orbe-calm', calmSaved = v); } catch (e) { /* storage bloqueado */ } }

    window.orbeApp = {
        opened, draw, art, calm, openSheet, closeSheet,
        start(api) {
            M = api;
            if (this.flow) this.flow.start(api);
            const own = M.accountHasBot() && !M.observer, opt = M.acctSel && M.acctSel.selectedOptions[0];
            if (opt) $('app-acct-n').textContent = opt.textContent;
            const env = opt ? opt.dataset.env : document.body.dataset.acctEnv;
            if (M.observer) $('app-hello').textContent = 'Somente visualização'; else if (!M.accountHasBot() && !setup()) $('app-hello').textContent = 'Só leitura'; else if (env === 'demo') $('app-hello').textContent = 'Demo, sem dinheiro real';
            if (!own) document.querySelectorAll('#app-robot button, #app-close-all').forEach(b => b.remove());
            $('app-steps').hidden = !setup();
            if (M.observer) document.querySelector('#app-more [href="#creditos"]').closest('li').remove();
            bindSheet();
            $('app-acct').addEventListener('click', () => openSheet({ kind: 'accounts' }));
            $('app-home').addEventListener('click', (e) => { const x = e.target.closest('[data-app-open], [data-app-coin]'); if (x) openSheet(x.dataset.appCoin ? { kind: 'coin', sym: x.dataset.appCoin } : { kind: x.dataset.appOpen }); });
            $('app-pos').addEventListener('click', (e) => { const x = e.target.closest('[data-app-coin]'); if (x) openSheet({ kind: 'coin', sym: x.dataset.appCoin }); });
            if (own) $('app-start-coin').addEventListener('click', () => $('ctl-start-coin').click());
            $('app-more').addEventListener('click', (e) => {
                const x = e.target.closest('[data-app-click]'); if (!x) return;
                e.stopPropagation();   // o menu do perfil fecha com clique fora dele: este clique não pode chegar lá
                if (x.dataset.appClick === 'app-full') setVersion(true); else $(x.dataset.appClick).click();
            });
            $('fx-toggle').addEventListener('click', () => this.render());
        },
        render() {
            if (this.flow) this.flow.render();
            const l = M && M.state.live; if (!l) return;
            saveCalm();
            const ps = pairs(), s = l.summary || {}, name = document.body.dataset.pageNow;
            hero(); robot(); homePositions(ps); positions(ps); drawSheet();
            const close = $('app-close-all'); if (close) { close.disabled = !(l.positions || []).length; close.hidden = !ps.length; }
            const open = ps.flatMap(p => p.open).map(x => x.unrealized_pnl_usd).filter(M.isNum), net = M.netOf(s, l.forward_test || {});
            draw($('app-ttl-e'), name === 'positions' && open.length ? `Resultado em aberto${amount(M.sum(open))}` : name === 'pnl' ? `Desde o início${amount(net)}` : '');
            const c = l.credits, v = $('app-v-credits'); if (v) { v.textContent = c && c.level !== 'exempt' ? M.fmt.money(c.balance) : ''; v.className = 'e ' + (c && c.level === 'bad' ? 'neg' : c && c.level === 'warn' ? 'warn' : ''); }
            $('app-v-profile').textContent = $('profile-tag').textContent;
        },
        page(name) {
            closeSheet();
            if (this.flow) this.flow.page(name);
            const tab = TABS.includes(name); $('app-up').hidden = tab;
            if (!tab) $('app-tab-more').setAttribute('aria-current', 'true');
            try { this.render(); } catch (err) { console.error('render da casca falhou', err); }   // dado estranho não pode travar a navegação
        },
    };
})();
