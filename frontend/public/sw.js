// Ledgr service worker — deliberately minimal and hand-written rather than
// build-tool-generated: it exists to satisfy PWA installability criteria
// (a fetch handler is required) and to make repeat visits feel instant by
// caching the static app shell, not to provide full offline data access.
// API requests (anything under /api/) are always network-only — showing
// stale fee balances or invoice data from a cache would be actively
// misleading in a finance app, so that's a deliberate exclusion, not an
// oversight.

// v2: v1 kept every page address it was opened at (password-reset and email-confirmation links included, with
// their one-time token) and every file of every deploy. Activating v2 deletes it.
const CACHE_NAME = 'ledgr-shell-v2';

// Every deploy brings new file names, so without a cap the cache on a parent's phone only ever grows. One deploy
// of the app is about 60 files and a person only fetches the ones they use; past this many the oldest go first
// (a cache lists its entries in the order they were added).
const MAX_ENTRIES = 120;

// Every page of the app is the same index.html, so the shell is stored once under '/', never under the address it
// was opened at (which can hold a one-time token).
const SHELL = '/';

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
    )
  );
  self.clients.claim();
});

async function trim(cache) {
  const keys = await cache.keys();
  await Promise.all(keys.slice(0, Math.max(0, keys.length - MAX_ENTRIES)).map((key) => cache.delete(key)));
}

// Only a real file is worth keeping: not an error, not a redirect, and not the app's HTML page standing in for a
// script that no longer exists (an old page asking for a file the last deploy removed).
function isCacheableAsset(response) {
  if (!response || !response.ok || response.type !== 'basic') return false;
  return !(response.headers.get('content-type') || '').includes('text/html');
}

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);

  // Only ever cache same-origin GET requests. Never intercept the API —
  // financial data must always come from the network, never a cache.
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) {
    return;
  }

  // Navigations (loading a page/route): try the network first so a user
  // with connectivity always gets the current app, falling back to the
  // cached shell only when offline.
  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          if (response.ok && response.type === 'basic') {
            const copy = response.clone();
            event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.put(SHELL, copy)));
          }
          return response;
        })
        .catch(() => caches.match(SHELL).then((cached) => cached || Response.error()))
    );
    return;
  }

  // Static assets (JS/CSS/images/fonts): cache-first for speed, with a
  // network fallback that also refreshes the cache for next time.
  event.respondWith(
    caches.match(event.request).then((cached) => {
      if (cached) return cached;
      return fetch(event.request).then((response) => {
        if (isCacheableAsset(response)) {
          const copy = response.clone();
          event.waitUntil(
            caches.open(CACHE_NAME).then(async (cache) => {
              await cache.put(event.request, copy);
              await trim(cache);
            })
          );
        }
        return response;
      });
    })
  );
});
