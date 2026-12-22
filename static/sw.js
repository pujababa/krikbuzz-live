const CACHE_VERSION = "krikbuzz-shell-v1";
const SHELL_ASSETS = [
  "/login",
  "/static/styles.css",
  "/static/login.css",
  "/static/offline-db.js",
  "/static/app.js",
  "/static/login.js",
  "/static/admin.js",
  "/manifest.webmanifest",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

const NEVER_CACHE_PREFIXES = [
  "/api/auth/",
  "/api/admin/",
  "/api/favourites",
  "/ws",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_VERSION).then((cache) => cache.addAll(SHELL_ASSETS))
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((key) => key !== CACHE_VERSION)
          .map((key) => caches.delete(key))
      )
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never cache sensitive or authenticated endpoints
  if (
    req.headers.has("Authorization") ||
    NEVER_CACHE_PREFIXES.some((prefix) => url.pathname.startsWith(prefix)) ||
    url.pathname.includes("/predictions") ||
    url.pathname.includes("/chat")
  ) {
    return;
  }

  // App shell & static assets: network-first for HTML/JS/CSS so updates arrive cleanly,
  // falling back to cache when offline.
  if (
    url.pathname === "/" ||
    url.pathname === "/admin" ||
    url.pathname.startsWith("/static/") ||
    url.pathname === "/manifest.webmanifest"
  ) {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp && resp.status === 200) {
            const copy = resp.clone();
            caches.open(CACHE_VERSION).then((cache) => cache.put(req, copy));
          }
          return resp;
        })
        .catch(() => caches.match(req))
    );
  }
});
