/*
 * Engage service worker. Hand-written, no build step. Django serves it at /sw.js (scope /).
 *
 * What it keeps offline: the app shell only (the HTML at "/", which the SPA renders for every
 * route, and the hashed bundles it names), so the installed app opens with no network. It never
 * stores API responses: a shared device must not show one learner's events or passes to the next.
 * Nothing that carries an Authorization header is handled, and writes are never queued. On
 * activate, every cache this version does not name is deleted, including caches from older
 * versions.
 */

const VERSION = "v2";
const CACHE_PREFIX = "engage-";
const SHELL_CACHE = `${CACHE_PREFIX}shell-${VERSION}`;
const ASSET_CACHE = `${CACHE_PREFIX}assets-${VERSION}`;
const CURRENT_CACHES = [SHELL_CACHE, ASSET_CACHE];

const SHELL_URL = "/";
const ICON_URL = "/static/icon-192.png";
// Vite writes hashed bundles under /static/assets/ (base "/static/" in production builds).
const ASSET_PATH = /^\/static\/assets\//;
const ASSET_REFERENCE = /(?:src|href)="(\/static\/assets\/[^"]+)"/g;
// Paths that belong to the server, not the SPA. Navigations to them are left to the network.
const SERVER_PATH =
  /^\/(?:api|admin|lti|auth|media|unsubscribe|static|fake_oauth|fake_lms|fake_canvas|fake_sso|healthz|metrics|sw\.js|manifest\.webmanifest)(?:\/|$)/;

/** Only a complete, same-origin 200 may be stored. Errors and redirects are never saved. */
function isCacheable(response) {
  return response.status === 200 && response.type === "basic" && !response.redirected;
}

/**
 * Network first. The cache answers only when the request itself fails (offline). A response that
 * is not a 200 never replaces the saved copy, so an error page cannot wipe the offline shell.
 */
async function networkFirst(request, cacheName, key) {
  const cache = await caches.open(cacheName);
  let response;
  try {
    response = await fetch(request);
  } catch (error) {
    const cached = await cache.match(key);
    if (cached) {
      return cached;
    }
    throw error;
  }
  if (isCacheable(response)) {
    try {
      await cache.put(key, response.clone());
    } catch (error) {
      // Storage full or blocked: serve the live response anyway.
    }
  }
  return response;
}

/** Hashed bundles never change, so a cached copy is always right. */
async function cacheFirst(request, cacheName) {
  const cache = await caches.open(cacheName);
  const cached = await cache.match(request);
  if (cached) {
    return cached;
  }
  const response = await fetch(request);
  if (isCacheable(response)) {
    try {
      await cache.put(request, response.clone());
    } catch (error) {
      // Storage full or blocked: the response still reaches the page.
    }
  }
  return response;
}

/** Drop cached bundles that the newest shell no longer references, so old deploys do not pile up. */
async function pruneAssets(html) {
  const live = new Set([...html.matchAll(ASSET_REFERENCE)].map((match) => match[1]));
  const cache = await caches.open(ASSET_CACHE);
  for (const request of await cache.keys()) {
    if (!live.has(new URL(request.url).pathname)) {
      await cache.delete(request);
    }
  }
}

async function navigationResponse(request) {
  const response = await networkFirst(request, SHELL_CACHE, SHELL_URL);
  if (isCacheable(response)) {
    response
      .clone()
      .text()
      .then(pruneAssets)
      .catch(() => {});
  }
  return response;
}

/** Fetch the shell and its bundles while the worker installs, so the first offline load works. */
async function precacheShell() {
  const shell = await fetch(SHELL_URL, { cache: "no-cache" });
  if (!shell.ok) {
    throw new Error(`Shell unavailable (${shell.status})`);
  }
  const html = await shell.text();
  const paths = [...new Set([...html.matchAll(ASSET_REFERENCE)].map((match) => match[1]))];
  const assets = await caches.open(ASSET_CACHE);
  await Promise.all(
    paths.map(async (path) => {
      const response = await fetch(path);
      if (!response.ok) {
        throw new Error(`Bundle unavailable: ${path}`);
      }
      await assets.put(path, response);
    }),
  );
  const shellCache = await caches.open(SHELL_CACHE);
  await shellCache.put(
    SHELL_URL,
    new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8" } }),
  );
}

/** Only same-origin in-app paths may be opened from a notification. Anything else goes to "/". */
function safeTarget(value) {
  if (typeof value !== "string" || !value.startsWith("/")) {
    return "/";
  }
  try {
    const target = new URL(value, self.location.origin);
    if (target.origin === self.location.origin) {
      return `${target.pathname}${target.search}${target.hash}`;
    }
  } catch (error) {
    // Malformed URL: fall through to the default.
  }
  return "/";
}

self.addEventListener("install", (event) => {
  event.waitUntil(precacheShell().then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys();
      await Promise.all(
        names.filter((name) => !CURRENT_CACHES.includes(name)).map((name) => caches.delete(name)),
      );
      await self.clients.claim();
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") {
    return;
  }
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || request.headers.has("Authorization")) {
    return;
  }
  if (request.mode === "navigate") {
    if (!SERVER_PATH.test(url.pathname)) {
      event.respondWith(navigationResponse(request));
    }
    return;
  }
  if (ASSET_PATH.test(url.pathname)) {
    event.respondWith(cacheFirst(request, ASSET_CACHE));
  }
});

// The payload carries only a title and an in-app path. The title shows; the body stays empty.
self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (error) {
    data = {};
  }
  const title =
    typeof data.title === "string" && data.title.trim() ? data.title.trim().slice(0, 200) : "Engage";
  event.waitUntil(
    self.registration.showNotification(title, {
      icon: ICON_URL,
      data: { url: safeTarget(data.url) },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = safeTarget(event.notification.data && event.notification.data.url);
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      const open = windows.find((client) => new URL(client.url).origin === self.location.origin);
      if (open) {
        await open.focus();
        if ("navigate" in open) {
          try {
            await open.navigate(target);
            return;
          } catch (error) {
            // Some browsers refuse to navigate a window they do not control: open a new one below.
          }
        }
      }
      await self.clients.openWindow(target);
    })(),
  );
});
