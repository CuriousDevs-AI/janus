// Janus service worker: browser push (announcements, kudos, red alerts), the installable app's
// offline shell, and background sync for changes salespeople make offline.
//
// What is cached, and what never is:
// - Cache Storage holds only Janus's own files: the "You're offline" page, the offline lists page
//   (/offline, a shell with no data in it), icons and the hashed /_next/static files.
// - API answers (/api/...) are never cached here. Offline data lives in the app's IndexedDB copy,
//   keyed per company and person and deleted on sign-out (lib/offline/store.ts).
// - Caches are versioned; a new VERSION drops the old ones on activate. The app also deletes every
//   janus- cache on sign-out and company switch.

const VERSION = "2026-11-30.1";
const SHELL = `janus-shell-${VERSION}`;
const STATIC = `janus-static-${VERSION}`;
const OFFLINE_PAGE = "/offline.html";
const LISTS_PAGE = "/offline";
const PRECACHE = [OFFLINE_PAGE, "/icons/icon-192.png", "/icons/maskable-192.png"];
const STATIC_LIMIT = 400;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL).then((cache) => cache.addAll(PRECACHE)).catch(() => undefined).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(names.filter((name) => name.startsWith("janus-") && name !== SHELL && name !== STATIC).map((name) => caches.delete(name))))
      .then(() => self.clients.claim()),
  );
});

// --- Fetch -------------------------------------------------------------------------------------

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) {
    // Live updates stream as they always have.
    if ((request.headers.get("accept") || "").includes("text/event-stream")) return;
    // Network only: on failure an honest JSON answer the app shows as its error, never a stored copy.
    event.respondWith(fetch(request).catch(() => offlineJson()));
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(navigate(request, url));
    return;
  }
  if (url.pathname.startsWith("/_next/static/")) {
    event.respondWith(networkFirst(request, STATIC));
    return;
  }
  if (url.pathname.startsWith("/icons/") || url.pathname === "/manifest.webmanifest") {
    event.respondWith(networkFirst(request, SHELL));
  }
});

function offlineJson() {
  return new Response(JSON.stringify({ error: { code: "offline", message: "You're offline. Janus will load this when you're back online." } }), {
    status: 503,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

/** Pages always come from the network. Offline, the lists page comes from its cached shell and every other page is the honest offline page. */
async function navigate(request, url) {
  try {
    const response = await fetch(request);
    if (url.pathname === LISTS_PAGE && response.ok && response.type === "basic") {
      const copy = response.clone();
      caches.open(SHELL).then((cache) => cache.put(LISTS_PAGE, copy)).catch(() => undefined);
    }
    return response;
  } catch {
    const cache = await caches.open(SHELL);
    if (url.pathname === LISTS_PAGE) {
      const lists = await cache.match(LISTS_PAGE);
      if (lists) return lists;
    }
    return (await cache.match(OFFLINE_PAGE)) || new Response("You're offline.", { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
  }
}

/** The network first (the browser's own HTTP cache makes hashed files free); the stored copy only when offline. */
async function networkFirst(request, name) {
  try {
    const response = await fetch(request);
    if (response.ok && response.type === "basic" && !(response.headers.get("cache-control") || "").includes("no-store")) {
      const copy = response.clone();
      caches.open(name).then((cache) => cache.put(request, copy).then(() => trim(cache))).catch(() => undefined);
    }
    return response;
  } catch {
    const cached = await caches.match(request);
    if (cached) return cached;
    throw new Error("offline");
  }
}

async function trim(cache) {
  const keys = await cache.keys();
  if (keys.length > STATIC_LIMIT) await Promise.all(keys.slice(0, keys.length - STATIC_LIMIT).map((key) => cache.delete(key)));
}

/** Stores the offline pages and the files the lists page needs, so they open with no connection. */
async function warm() {
  const shell = await caches.open(SHELL);
  await shell.addAll(PRECACHE).catch(() => undefined);
  const response = await fetch(LISTS_PAGE, { credentials: "same-origin" }).catch(() => null);
  if (!response || !response.ok || response.type !== "basic") return;
  await shell.put(LISTS_PAGE, response.clone());
  const html = await response.text();
  const files = [...new Set((html.match(/\/_next\/static\/[^"'\s\\)<>]+/g) || []))].slice(0, 200);
  const statics = await caches.open(STATIC);
  await Promise.all(files.map(async (file) => {
    if (await statics.match(file)) return;
    const asset = await fetch(file).catch(() => null);
    if (asset && asset.ok) await statics.put(file, asset).catch(() => undefined);
  }));
}

self.addEventListener("message", (event) => {
  if (event.origin && event.origin !== self.location.origin) return;
  const type = event.data && event.data.type;
  if (type === "janus-warm") event.waitUntil(warm().catch(() => undefined));
});

// --- Background sync ---------------------------------------------------------------------------
// With a Janus tab open, the tab sends (lib/offline/sync.ts has the full rules). With none open,
// the worker sends the simple cases itself, after checking the signed-in person is the one who made
// the changes. The send rules below follow outcomeOf() in lib/offline/core.ts.

const DB_NAME = "janus-offline";
const DB_VERSION = 1;

self.addEventListener("sync", (event) => {
  if (event.tag === "janus-offline-queue") event.waitUntil(replayQueue());
});

async function replayQueue() {
  const windows = await self.clients.matchAll({ type: "window" });
  if (windows.length) {
    windows.forEach((client) => client.postMessage({ type: "janus-sync" }));
    return;
  }
  const send = async () => {
    const db = await openDb();
    try {
      const items = (await getAll(db)).filter((item) => item.status === "waiting").sort((a, b) => a.createdAt - b.createdAt);
      if (!items.length) return;
      const me = await fetch("/api/backend/me", { credentials: "same-origin", cache: "no-store" }).catch(() => null);
      if (!me) throw new Error("offline"); // the browser tries the sync again later
      if (!me.ok) return; // signed out: the app wipes the copy on its next start
      const session = await me.json().catch(() => null);
      const scope = session && session.tenant && session.user ? `t${session.tenant.id}:u${session.user.id}` : "";
      for (const item of items) {
        if (item.scope !== scope) continue; // someone else is signed in now: never send another person's change
        const sending = { ...item, status: "sending", triedAt: Date.now(), attempts: (item.attempts || 0) + 1 };
        await put(db, sending);
        const response = await fetch(`/api/backend${item.request.path}`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Idempotency-Key": item.key },
          body: JSON.stringify(item.request.body),
        }).catch(() => null);
        if (!response) {
          const resendable = item.kind === "create-lead" || item.kind === "complete-task";
          await put(db, { ...sending, status: resendable ? "waiting" : "unsure" });
          throw new Error("offline");
        }
        const data = await response.json().catch(() => null);
        const code = (data && data.error && data.error.code) || "";
        if (response.ok || (response.status === 409 && item.kind === "complete-task" && code === "already_completed")) {
          await put(db, { ...sending, status: "synced", syncedAt: Date.now(), problem: undefined });
        } else if (response.status === 401) {
          await put(db, { ...sending, status: "waiting" });
          return;
        } else if ([408, 425, 429].includes(response.status) || response.status >= 500) {
          await put(db, { ...sending, status: "waiting" });
        } else {
          const message = (data && data.error && data.error.message) || "Janus could not save this change.";
          await put(db, { ...sending, status: "needs-you", problem: { message, code: code || `http_${response.status}` } });
        }
      }
    } finally {
      db.close();
    }
  };
  if (self.navigator && self.navigator.locks) return self.navigator.locks.request("janus-offline-sync", { ifAvailable: true }, (lock) => (lock ? send() : undefined));
  return send();
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains("records")) db.createObjectStore("records", { keyPath: "key" }).createIndex("scope", "scope");
      if (!db.objectStoreNames.contains("queue")) db.createObjectStore("queue", { keyPath: "key" }).createIndex("scope", "scope");
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function getAll(db) {
  return new Promise((resolve, reject) => {
    const request = db.transaction("queue").objectStore("queue").getAll();
    request.onsuccess = () => resolve(request.result || []);
    request.onerror = () => reject(request.error);
  });
}

function put(db, item) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction("queue", "readwrite");
    tx.objectStore("queue").put(item);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

// --- Push --------------------------------------------------------------------------------------

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { title: "Janus", body: event.data ? event.data.text() : "" };
  }
  const title = typeof data.title === "string" && data.title ? data.title : "Janus";
  // Only links inside Janus are followed.
  const url = typeof data.url === "string" && data.url.startsWith("/") && !data.url.startsWith("//") ? data.url : "/team";
  event.waitUntil(
    self.registration.showNotification(title, {
      body: typeof data.body === "string" ? data.body : "",
      tag: typeof data.tag === "string" ? data.tag : undefined,
      icon: "/icons/icon-192.png",
      data: { url },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL(event.notification.data?.url || "/team", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      const open = windows.find((client) => new URL(client.url).origin === self.location.origin);
      if (open) return open.focus().then(() => open.navigate(url));
      return self.clients.openWindow(url);
    }),
  );
});
