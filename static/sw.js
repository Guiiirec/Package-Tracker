// Sert uniquement à afficher les notifications (obligatoire sur mobile) et à rouvrir le site au clic.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

// Notification envoyée par le serveur : arrive même quand le site est fermé.
self.addEventListener("push", (event) => {
  let notice = { title: "Colis en route", body: "Un colis a été mis à jour." };
  try { notice = { ...notice, ...event.data.json() }; } catch (error) { /* message par défaut */ }
  event.waitUntil(self.registration.showNotification(notice.title, {
    body: notice.body, tag: `colis-${notice.id || "info"}`, icon: "/static/icon-192.png", badge: "/static/icon-192.png",
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (pages.length) return pages[0].focus();
    return self.clients.openWindow("/");
  })());
});
