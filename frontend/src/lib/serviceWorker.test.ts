/**
 * Runs the real service worker script (served from service/src/engage/pwa/sw.js) in a sandbox with a
 * fake Cache Storage and fetch, and checks which requests it may answer from a cache.
 */

import { readFileSync } from "node:fs";
import vm from "node:vm";
import { describe, expect, it, vi } from "vitest";

const ORIGIN = "https://engage.test";
const WORKER_SOURCE = readFileSync(
  new URL("../../../service/src/engage/pwa/sw.js", import.meta.url),
  "utf8",
);

type Listener = (event: FakeEvent) => void;

interface FakeEvent {
  request?: FakeRequest;
  respondWith?: (value: Promise<Response>) => void;
  waitUntil?: (value: Promise<unknown>) => void;
  responded?: Promise<Response>;
}

interface FakeRequest {
  url: string;
  method: string;
  mode: string;
  headers: Headers;
}

/** A response the worker treats as same-origin "basic": not opaque, not redirected. */
function basicResponse(status: number, body = "payload"): Response {
  const response = new Response(body, { status });
  Object.defineProperty(response, "type", { value: "basic" });
  return response;
}

function request(
  path: string,
  init: { method?: string; mode?: string; headers?: HeadersInit } = {},
) {
  return {
    url: `${ORIGIN}${path}`,
    method: init.method ?? "GET",
    mode: init.mode ?? "cors",
    headers: new Headers(init.headers),
  } satisfies FakeRequest;
}

/** A window the worker can find with clients.matchAll. */
interface FakeClient {
  url: string;
  focus: () => Promise<unknown>;
  navigate: (url: string) => Promise<unknown>;
}

/** Loads the worker into a fresh sandbox and returns handles for the test. */
function loadWorker(
  network: (input: string | FakeRequest) => Promise<Response>,
  windows: FakeClient[] = [],
) {
  const listeners: Record<string, Listener[]> = {};
  const stores = new Map<string, Map<string, Response>>();
  const fetchMock = vi.fn(network);
  const openedWindows: string[] = [];

  const fakeCaches = {
    open: async (name: string) => {
      if (!stores.has(name)) stores.set(name, new Map());
      const store = stores.get(name) as Map<string, Response>;
      const keyOf = (key: FakeRequest | string) =>
        typeof key === "string" ? `${ORIGIN}${key}` : key.url;
      return {
        match: async (key: FakeRequest | string) => store.get(keyOf(key)),
        put: async (key: FakeRequest | string, response: Response) => {
          store.set(keyOf(key), response);
        },
        delete: async (key: FakeRequest | string) => store.delete(keyOf(key)),
        keys: async () => [...store.keys()].map((url) => ({ url })),
      };
    },
    keys: async () => [...stores.keys()],
    delete: async (name: string) => stores.delete(name),
  };

  const self = {
    location: { origin: ORIGIN },
    addEventListener: (type: string, fn: Listener) => {
      listeners[type] = [...(listeners[type] ?? []), fn];
    },
    skipWaiting: async () => undefined,
    clients: {
      claim: async () => undefined,
      matchAll: async () => windows,
      openWindow: async (url: string) => {
        openedWindows.push(url);
        return null;
      },
    },
    registration: { showNotification: async () => undefined },
  };

  vm.runInNewContext(WORKER_SOURCE, {
    self,
    caches: fakeCaches,
    fetch: fetchMock,
    Response,
    Headers,
    URL,
    console,
  });

  /** Dispatches an install event and resolves once the worker's precache work has finished. */
  const dispatchInstall = async (): Promise<void> => {
    let pending: Promise<unknown> | undefined;
    const event: FakeEvent = {
      waitUntil: (value) => {
        pending = value;
      },
    };
    for (const listener of listeners.install ?? []) listener(event);
    await pending;
  };

  /** Dispatches an activate event and resolves once the worker has finished cleaning its caches. */
  const dispatchActivate = async (): Promise<void> => {
    let pending: Promise<unknown> | undefined;
    const event: FakeEvent = {
      waitUntil: (value) => {
        pending = value;
      },
    };
    for (const listener of listeners.activate ?? []) listener(event);
    await pending;
  };

  /** Dispatches a fetch event and returns the promise the worker handed to respondWith, if any. */
  const dispatchFetch = async (req: FakeRequest): Promise<Response | undefined> => {
    let responded: Promise<Response> | undefined;
    const event: FakeEvent = {
      request: req,
      respondWith: (value) => {
        responded = value;
      },
    };
    for (const listener of listeners.fetch ?? []) listener(event);
    return responded ? await responded : undefined;
  };

  /** Dispatches a notificationclick for a notification carrying `data`, and waits for the work. */
  const dispatchNotificationClick = async (data: { url: string }): Promise<void> => {
    let pending: Promise<unknown> | undefined;
    const event = {
      notification: { close: () => undefined, data },
      waitUntil: (value: Promise<unknown>) => {
        pending = value;
      },
    };
    for (const listener of listeners.notificationclick ?? []) listener(event as FakeEvent);
    await pending;
  };

  return {
    dispatchActivate,
    dispatchFetch,
    dispatchInstall,
    dispatchNotificationClick,
    fetchMock,
    openedWindows,
    stores,
    listeners,
  };
}

describe("service worker: what may be answered from the cache", () => {
  it("never stores API responses, so event lists and check-in passes stay off a shared device", async () => {
    const eventId = "9f3f1c2a-1111-4444-8888-0123456789ab";
    const worker = loadWorker(async () => basicResponse(200, "private"));
    for (const path of [
      "/api/v1/events/?tab=upcoming",
      "/api/v1/events/?tab=mine",
      `/api/v1/events/${eventId}/pass/`,
      `/api/v1/events/${eventId}/`,
      "/api/v1/me/record/",
    ]) {
      expect(await worker.dispatchFetch(request(path))).toBeUndefined();
    }
    expect(worker.fetchMock).not.toHaveBeenCalled();
    expect(worker.stores.size).toBe(0);
  });

  it("does not handle writes, requests with credentials, or other origins", async () => {
    const worker = loadWorker(async () => basicResponse(200));
    expect(
      await worker.dispatchFetch(request("/api/v1/events/?tab=mine", { method: "POST" })),
    ).toBeUndefined();
    expect(
      await worker.dispatchFetch(
        request("/api/v1/events/?tab=mine", { headers: { Authorization: "Bearer x" } }),
      ),
    ).toBeUndefined();
    const foreign = {
      ...request("/api/v1/events/?tab=mine"),
      url: "https://elsewhere.test/api/v1/events/?tab=mine",
    };
    expect(await worker.dispatchFetch(foreign)).toBeUndefined();
    expect(worker.fetchMock).not.toHaveBeenCalled();
  });

  it("answers page navigations from the app shell and leaves server paths to the network", async () => {
    const worker = loadWorker(async () => basicResponse(200, "<html></html>"));
    const page = await worker.dispatchFetch(request("/events/12", { mode: "navigate" }));
    expect(page?.status).toBe(200);
    expect(worker.stores.get("engage-shell-v2")?.has(`${ORIGIN}/`)).toBe(true);
    for (const path of [
      "/admin/",
      "/lti/launch/",
      "/auth/logout/",
      "/unsubscribe/x/",
      "/api/v1/me/",
    ]) {
      expect(await worker.dispatchFetch(request(path, { mode: "navigate" }))).toBeUndefined();
    }
  });

  it("stores only a 200 shell, and a later 404 page never evicts the saved shell", async () => {
    let status = 404;
    const worker = loadWorker(async () => basicResponse(status, "shell"));
    await worker.dispatchFetch(request("/events/missing", { mode: "navigate" }));
    expect(worker.stores.get("engage-shell-v2")?.has(`${ORIGIN}/`) ?? false).toBe(false);
    status = 200;
    await worker.dispatchFetch(request("/events/12", { mode: "navigate" }));
    status = 404;
    const page = await worker.dispatchFetch(request("/events/gone", { mode: "navigate" }));
    expect(page?.status).toBe(404);
    const saved = worker.stores.get("engage-shell-v2")?.get(`${ORIGIN}/`);
    expect(await saved?.text()).toBe("shell");
  });

  it("precaches the shell and every bundle it names when the worker installs", async () => {
    const shell =
      '<script type="module" src="/static/assets/index-a1.js"></script>' +
      '<link rel="stylesheet" href="/static/assets/index-b2.css">';
    const worker = loadWorker(async (input) => {
      const url = typeof input === "string" ? input : input.url;
      return basicResponse(200, url.endsWith("/") ? shell : "bundle");
    });
    await worker.dispatchInstall();
    expect(worker.stores.get("engage-assets-v2")?.size).toBe(2);
    expect(worker.stores.get("engage-shell-v2")?.has(`${ORIGIN}/`)).toBe(true);
  });

  it("deletes every cache outside the current version when it activates", async () => {
    const worker = loadWorker(async () => basicResponse(200));
    for (const name of [
      "engage-data-v1",
      "engage-shell-v1",
      "engage-assets-v1",
      "engage-shell-v2",
      "engage-assets-v2",
      "other-app",
    ]) {
      worker.stores.set(name, new Map());
    }
    await worker.dispatchActivate();
    expect([...worker.stores.keys()].sort()).toEqual(["engage-assets-v2", "engage-shell-v2"]);
  });

  it("focuses the open app window and navigates it to the notification's page", async () => {
    const navigate = vi.fn(async () => undefined);
    const worker = loadWorker(
      async () => basicResponse(200),
      [{ url: `${ORIGIN}/events/1`, focus: async () => undefined, navigate }],
    );
    await worker.dispatchNotificationClick({ url: "/events/42" });
    expect(navigate).toHaveBeenCalledWith("/events/42");
    expect(worker.openedWindows).toEqual([]);
  });

  it("opens a new window on the page when the open window refuses to navigate", async () => {
    const navigate = vi.fn(async () => {
      throw new TypeError("navigate refused");
    });
    const worker = loadWorker(
      async () => basicResponse(200),
      [{ url: `${ORIGIN}/events/1`, focus: async () => undefined, navigate }],
    );
    await worker.dispatchNotificationClick({ url: "/events/42" });
    expect(navigate).toHaveBeenCalledWith("/events/42");
    expect(worker.openedWindows).toEqual(["/events/42"]);
  });

  it("keeps hashed bundles in their own cache, served cache-first", async () => {
    const worker = loadWorker(async () => basicResponse(200, "js"));
    const bundle = request("/static/assets/index-abc123.js");
    await worker.dispatchFetch(bundle);
    await worker.dispatchFetch(bundle);
    expect(worker.fetchMock).toHaveBeenCalledTimes(1);
    expect(worker.stores.get("engage-assets-v2")?.has(bundle.url)).toBe(true);
  });
});
