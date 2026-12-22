import { focusManager, onlineManager, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const getMeMock = vi.fn();
const clearOfflineCachesMock = vi.fn();
const forgetThisDeviceMock = vi.fn();

vi.mock("../lib/api", () => {
  class ApiError extends Error {
    constructor(public status: number) {
      super(`API Error ${status}`);
    }
  }
  return {
    ApiError,
    api: { auth: { getMe: (...args: unknown[]) => getMeMock(...args) } },
  };
});

vi.mock("../lib/pwa", () => ({
  clearOfflineCaches: (...args: unknown[]) => clearOfflineCachesMock(...args),
}));

vi.mock("../lib/push", () => ({
  forgetThisDevice: (...args: unknown[]) => forgetThisDeviceMock(...args),
}));

const { ApiError } = await import("../lib/api");
const { fetchSession, sessionQuery, sessionStatus } = await import("./useAuth");

const USER = { id: "u1", email: "learner@example.edu" };

const NETWORK_FAILURE = new TypeError("Failed to fetch");

beforeEach(() => {
  getMeMock.mockReset();
  clearOfflineCachesMock.mockReset();
  clearOfflineCachesMock.mockResolvedValue(undefined);
  forgetThisDeviceMock.mockReset();
  forgetThisDeviceMock.mockResolvedValue(undefined);
});

describe("fetchSession", () => {
  it("returns the signed-in user and leaves the offline copies alone", async () => {
    getMeMock.mockResolvedValue(USER);

    await expect(fetchSession()).resolves.toEqual(USER);
    expect(clearOfflineCachesMock).not.toHaveBeenCalled();
  });

  it("clears the offline copies and this browser's push when the session is anonymous", async () => {
    getMeMock.mockRejectedValue(new ApiError(401));

    await expect(fetchSession()).resolves.toBeNull();
    expect(clearOfflineCachesMock).toHaveBeenCalledTimes(1);
    expect(forgetThisDeviceMock).toHaveBeenCalledTimes(1);
  });

  it("still answers null for an anonymous session when clearing fails", async () => {
    getMeMock.mockRejectedValue(new ApiError(403));
    clearOfflineCachesMock.mockRejectedValue(new Error("storage blocked"));

    await expect(fetchSession()).resolves.toBeNull();
  });

  it("keeps the offline copies on a network failure, so an offline app is not wiped", async () => {
    getMeMock.mockRejectedValue(new TypeError("Failed to fetch"));

    await expect(fetchSession()).rejects.toThrow("Failed to fetch");
    expect(clearOfflineCachesMock).not.toHaveBeenCalled();
    expect(forgetThisDeviceMock).not.toHaveBeenCalled();
  });
});

describe("sessionStatus", () => {
  let client: QueryClient;
  let observer: QueryObserver<Awaited<ReturnType<typeof fetchSession>>>;
  let unsubscribe: () => void;

  /** Starts the session check the way a mounted `useAuth` does. */
  function mount(): void {
    unsubscribe = observer.subscribe(() => {});
  }

  /** The status a component would see right now. */
  function status(): string {
    return sessionStatus(observer.getCurrentResult());
  }

  beforeEach(() => {
    vi.useFakeTimers();
    client = new QueryClient();
    client.mount();
    observer = new QueryObserver(client, sessionQuery);
  });

  afterEach(() => {
    unsubscribe();
    client.unmount();
    client.clear();
    onlineManager.setOnline(true);
    focusManager.setFocused(undefined);
    vi.useRealTimers();
  });

  it("is signed in once the server names the user", async () => {
    getMeMock.mockResolvedValue(USER);
    mount();
    expect(status()).toBe("loading");

    await vi.advanceTimersByTimeAsync(0);
    expect(status()).toBe("signed-in");
  });

  it.each([401, 403])("is signed out on a %i, without another try", async (code) => {
    getMeMock.mockRejectedValue(new ApiError(code));
    mount();

    await vi.advanceTimersByTimeAsync(10_000);
    expect(status()).toBe("signed-out");
    expect(getMeMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a network failure", NETWORK_FAILURE],
    ["a 502", new ApiError(502)],
  ])("is unreachable after %s and two more tries", async (_name, failure) => {
    getMeMock.mockRejectedValue(failure);
    mount();

    await vi.advanceTimersByTimeAsync(2_999);
    expect(status()).toBe("loading");
    expect(getMeMock).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(1);
    expect(status()).toBe("unreachable");
    expect(getMeMock).toHaveBeenCalledTimes(3);
  });

  it("is unreachable at once on another 4xx, which a repeat would not fix", async () => {
    getMeMock.mockRejectedValue(new ApiError(429));
    mount();

    await vi.advanceTimersByTimeAsync(0);
    expect(status()).toBe("unreachable");
    expect(getMeMock).toHaveBeenCalledTimes(1);
  });

  it("recovers when a later try succeeds", async () => {
    getMeMock.mockRejectedValueOnce(NETWORK_FAILURE).mockResolvedValue(USER);
    mount();

    await vi.advanceTimersByTimeAsync(1_000);
    expect(status()).toBe("signed-in");
  });

  it("stays unreachable while it is checked again, so the screen does not blink", async () => {
    getMeMock.mockRejectedValue(NETWORK_FAILURE);
    mount();
    await vi.advanceTimersByTimeAsync(3_000);

    void observer.refetch();
    await vi.advanceTimersByTimeAsync(500);
    expect(observer.getCurrentResult().isFetching).toBe(true);
    expect(status()).toBe("unreachable");

    getMeMock.mockResolvedValue(USER);
    await vi.advanceTimersByTimeAsync(500);
    expect(status()).toBe("signed-in");
  });

  it("does not start again when more of the page mounts", async () => {
    getMeMock.mockRejectedValue(NETWORK_FAILURE);
    mount();
    await vi.advanceTimersByTimeAsync(3_000);

    const header = new QueryObserver(client, sessionQuery);
    const unmountHeader = header.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(10_000);
    unmountHeader();
    expect(getMeMock).toHaveBeenCalledTimes(3);
  });

  it("still asks the server when the browser says it is offline", async () => {
    onlineManager.setOnline(false);
    getMeMock.mockResolvedValue(USER);
    mount();

    await vi.advanceTimersByTimeAsync(0);
    expect(status()).toBe("signed-in");
  });

  it("is unreachable when the check is paused with no error, as in a hidden tab", async () => {
    focusManager.setFocused(false);
    getMeMock.mockRejectedValue(NETWORK_FAILURE);
    mount();

    await vi.advanceTimersByTimeAsync(1_000);
    expect(observer.getCurrentResult()).toMatchObject({ isPaused: true, error: null });
    expect(status()).toBe("unreachable");
  });

  it("stays signed in when a later check fails", async () => {
    getMeMock.mockResolvedValueOnce(USER).mockRejectedValue(new ApiError(502));
    mount();
    await vi.advanceTimersByTimeAsync(0);

    void observer.refetch();
    await vi.advanceTimersByTimeAsync(3_000);
    expect(observer.getCurrentResult().isError).toBe(true);
    expect(status()).toBe("signed-in");
  });

  it("is signed out when a later check answers 401", async () => {
    getMeMock.mockResolvedValueOnce(USER).mockRejectedValue(new ApiError(401));
    mount();
    await vi.advanceTimersByTimeAsync(0);

    void observer.refetch();
    await vi.advanceTimersByTimeAsync(0);
    expect(status()).toBe("signed-out");
  });

  it("checks an old session again when the connection returns", async () => {
    getMeMock.mockResolvedValue(USER);
    mount();
    await vi.advanceTimersByTimeAsync(1000 * 60 * 6);

    onlineManager.setOnline(false);
    onlineManager.setOnline(true);
    await vi.advanceTimersByTimeAsync(0);
    expect(getMeMock).toHaveBeenCalledTimes(2);
  });
});
