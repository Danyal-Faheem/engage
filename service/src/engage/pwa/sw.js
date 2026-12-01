/*
 * Engage service worker. Hand-written, no build step. Django serves it at /sw.js (scope /).
 *
 * What it keeps offline:
 *  - the app shell (the HTML at "/", which the SPA renders for every route) and the hashed
 *    bundles it names, so the app opens with no network;
 *  - GET responses of the signed-in learner's event lists (tab=upcoming and tab=mine) and their
 *    check-in passes, so they can be read offline.
 * Nothing else under /api/ is cached, and nothing that carries an Authorization header. Writes are
 * never queued. The page clears every "engage-" cache on sign-out.
 */

const VERSION = "v1";
const CACHE_PREFIX = "engage-";
const SHELL_CACHE = `${CACHE_PREFIX}shell-${VERSION}`;
const ASSET_CACHE = `${CACHE_PREFIX}assets-${VERSION}`;
const DATA_CACHE = `${CACHE_PREFIX}data-${VERSION}`;
const CURRENT_CACHES = [SHELL_CACHE, ASSET_CACHE, DATA_CACHE];

const SHELL_URL = "/";
const ICON_URL = "/static/icon-192.png";
// Vite writes hashed bundles under /static/assets/ (base "/static/" in production builds).
const ASSET_PATH = /^\/static\/assets\//;
const ASSET_REFERENCE = /(?:src|href)="(\/static\/assets\/[^"]+)"/g;
const EVENTS_PATH = "/api/v1/events/";
const PASS_PATH = /^\/api\/v1\/events\/[0-9a-fA-F-]{36}\/pass\/$/;
// Paths that belong to the server, not the SPA. Navigations to them are left to the network.
const SERVER_PATH =
  /^\/(?:api|admin|lti|auth|media|unsubscribe|static|fake_oauth|fake_lms|fake_canvas|fake_sso|healthz|metrics|sw\.js|manifest\.webmanifest)(?:\/|$)/;

function isCacheable(response) {
  return response.ok && response.type === "basic" && !response.redirected;
}

function isCachedApi(url) {
  if (url.pathname === EVENTS_PATH) {
    const tab = url.searchParams.get("tab");
    return tab === "upcoming" || tab === "mine";
  }
  return PASS_PATH.test(url.pathname);
}

/**
 * Network first. The cache answers only when the request itself fails (offline). A 401, 403 or
 * 404 evicts the entry, so a signed-out or revoked learner never gets old data back.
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
  } else if ([401, 403, 404].includes(response.status)) {
    await cache.delete(key);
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
        names
          .filter((name) => name.startsWith(CACHE_PREFIX) && !CURRENT_CACHES.includes(name))
          .map((name) => caches.delete(name)),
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
    return;
  }
  if (isCachedApi(url)) {
    event.respondWith(networkFirst(request, DATA_CACHE, request));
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
          await open.navigate(target);
        }
        return;
      }
      await self.clients.openWindow(target);
    })(),
  );
});
