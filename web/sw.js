// CareHub service worker: app shell offline, never caches resident data, shows alert notifications.
const CACHE = 'carehub-shell-v1.6.10';
const SHELL = ['/', '/report', '/resident', '/help', '/check', '/qr.js', '/analytics', '/login', '/app.css', '/theme.js', '/i18n.js', '/common.js', '/favicon.svg', '/icon-192.png', '/offline.html', '/live', '/scene3d.js'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname === '/health') return;     // live data: network only
  // network-first so staff always get the newest UI; fall back to cache, then an explicit offline page
  e.respondWith(fetch(e.request).then(res => {
    if (res.ok) { const copy = res.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
    return res;
  }).catch(async () => (await caches.match(e.request)) || (e.request.mode === 'navigate' ? caches.match('/offline.html') : Response.error())));
});
// Web Push from CareHub (critical alerts while the app is closed)
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { title: 'CareHub', body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'CareHub alert', {
    body: d.body || '', tag: d.tag || 'carehub', renotify: true, requireInteraction: !!d.urgent,
    icon: '/icon-192.png', badge: '/icon-192.png', vibrate: d.urgent ? [400, 150, 400, 150, 400] : [200],
    data: { url: d.url || '/' } }));
});
self.addEventListener('pushsubscriptionchange', e => {
  // browser rotated the subscription: re-register it (the cookie session authenticates the request)
  e.waitUntil(self.registration.pushManager.subscribe(e.oldSubscription ? e.oldSubscription.options : { userVisibleOnly: true })
    .then(sub => fetch('/api/push/subscribe', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sub.toJSON()) })).catch(() => { }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const target = (e.notification.data && e.notification.data.url) || '/';
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
    for (const c of list) { if ('focus' in c) { c.navigate(target); return c.focus(); } }
    return self.clients.openWindow(target);
  }));
});
