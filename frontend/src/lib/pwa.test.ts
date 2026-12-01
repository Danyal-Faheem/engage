import { afterEach, describe, expect, it, vi } from "vitest";
import { clearOfflineCaches, registerServiceWorker } from "./pwa";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("clearOfflineCaches", () => {
  it("deletes only the worker's own caches, and leaves other origins' caches alone", async () => {
    const deleted: string[] = [];
    vi.stubGlobal("caches", {
      keys: vi.fn(async () => [
        "engage-shell-v1",
        "engage-assets-v1",
        "engage-data-v1",
        "other-app-cache",
      ]),
      delete: vi.fn(async (name: string) => {
        deleted.push(name);
        return true;
      }),
    });
    await clearOfflineCaches();
    expect(deleted.sort()).toEqual(["engage-assets-v1", "engage-data-v1", "engage-shell-v1"]);
  });

  it("resolves quietly when the Cache API is missing or refuses", async () => {
    vi.stubGlobal("caches", undefined);
    await expect(clearOfflineCaches()).resolves.toBeUndefined();
    vi.stubGlobal("caches", {
      keys: vi.fn(async () => {
        throw new Error("storage blocked");
      }),
    });
    await expect(clearOfflineCaches()).resolves.toBeUndefined();
  });
});

describe("registerServiceWorker", () => {
  it("does not register outside production builds", () => {
    const register = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { serviceWorker: { register } });
    registerServiceWorker();
    expect(register).not.toHaveBeenCalled();
  });
});
