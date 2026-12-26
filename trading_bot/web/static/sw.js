/* Service worker do Orbe (escopo raiz via /sw.js): só Web Push — mostra a notificação e abre o painel ao clicar. */
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('push', (e) => {
    let d = {};
    try { d = e.data ? e.data.json() : {}; } catch (err) { d = { body: e.data && e.data.text() }; }
    e.waitUntil(self.registration.showNotification(d.title || 'Orbe', {
        body: d.body || '', icon: '/static/icon-180.png?v=kepi', badge: '/static/favicon.svg', tag: d.tag, data: { url: d.url || '/' },
    }));
});
self.addEventListener('notificationclick', (e) => {
    e.notification.close();
    const url = new URL((e.notification.data && e.notification.data.url) || '/', self.location.origin).href;
    e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
        const open = list.find((c) => c.url.startsWith(self.location.origin));
        return open ? open.focus() : self.clients.openWindow(url);
    }));
});
