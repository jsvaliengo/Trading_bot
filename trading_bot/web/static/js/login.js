/* Tela de entrada no celular (<html data-app>): mostrar a senha, trocar para código de recuperação, ajuda e espera do bloqueio.
   No computador sai na primeira linha. Sem este arquivo o login continua funcionando: o formulário é HTML puro. */
(function () {
    'use strict';
    if (!('app' in document.documentElement.dataset)) return;
    const $ = (id) => document.getElementById(id), on = (id, f) => { const e = $(id); if (e) e.addEventListener('click', f); };
    on('password-eye', (e) => {
        const f = $('password'), b = e.currentTarget, show = f.type === 'password';
        f.type = show ? 'text' : 'password'; b.setAttribute('aria-pressed', String(show)); b.setAttribute('aria-label', show ? 'Esconder a senha' : 'Mostrar a senha');
    });
    on('code-swap', (e) => {
        const f = $('code'), rec = f.inputMode === 'numeric';
        f.inputMode = rec ? 'text' : 'numeric'; f.autocomplete = rec ? 'off' : 'one-time-code'; f.placeholder = rec ? '' : '6 dígitos'; f.value = '';
        f.classList.toggle('rec', rec);
        $('code-l').textContent = rec ? 'Código de recuperação' : 'Código do app autenticador';
        document.querySelector('.login-lead')?.replaceChildren(rec ? 'É um dos códigos que você guardou ao ativar a verificação.' : 'São 6 dígitos, no Google Authenticator ou Authy.');
        e.currentTarget.textContent = rec ? 'Usar o código do app' : 'Usar um código de recuperação';
        f.blur(); f.focus();   // o iPhone só troca o teclado num foco novo
    });
    // o servidor é quem bloqueia; aqui o botão só acompanha a espera
    const wait = document.querySelector('[data-blocked]');
    if (wait) { wait.disabled = true; setTimeout(() => { wait.disabled = false; }, wait.dataset.blocked * 60e3); }
    const help = $('help'), main = document.querySelector('main');
    if (!help) return;
    // a folha ocupa uma entrada do histórico: o voltar do sistema a fecha em vez de sair do login
    const show = (open) => { help.hidden = !open; main.inert = open; (open ? $('help-t') : $('help-open')).focus({ preventScroll: true }); };
    const close = () => { if (!help.hidden) history.back(); };
    on('help-open', () => { history.pushState(null, ''); show(true); }); on('help-x', close);
    window.addEventListener('popstate', () => show(false));
    help.addEventListener('click', (e) => { if (e.target === help) close(); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
})();
