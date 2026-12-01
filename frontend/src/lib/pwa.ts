/**
 * Service worker registration and the offline cache clean-up that runs on sign-out and when the
 * session is anonymous. The worker keeps only the app shell offline, never API data. It is
 * hand-written and served by the backend at /sw.js (service/src/engage/pwa/sw.js).
 */

/** Every cache the service worker creates starts with this prefix, so sign-out can find them. */
const CACHE_PREFIX = "engage-";

/**
 * Say whether this page runs inside another site's frame, such as an LMS launch.
 *
 * @returns True when framed, or when the parent window cannot be read (treated as framed).
 */
export function isFramed(): boolean {
  try {
    return window.top !== window.self;
  } catch {
    return true;
  }
}

/**
 * Registers the service worker once the page has loaded. Production builds only, and never inside
 * a frame, where a worker would cache another site's embedded pages. A failed registration is
 * ignored: the app then works online only.
 */
export function registerServiceWorker(): void {
  if (!import.meta.env.PROD || !("serviceWorker" in navigator) || isFramed()) {
    return;
  }
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {
      // Offline support is optional.
    });
  });
}

/**
 * Deletes every offline cache of this origin. Called before sign-out, so the next person to use a
 * shared device cannot read the previous learner's events or check-in passes.
 *
 * @returns A promise that resolves once the caches are gone, or once storage refuses.
 */
export async function clearOfflineCaches(): Promise<void> {
  if (typeof caches === "undefined") {
    return;
  }
  try {
    const names = await caches.keys();
    await Promise.all(
      names.filter((name) => name.startsWith(CACHE_PREFIX)).map((name) => caches.delete(name)),
    );
  } catch {
    // Storage is blocked, so there is nothing this page can clear.
  }
}
