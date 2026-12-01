import { beforeEach, describe, expect, it, vi } from "vitest";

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
const { fetchSession } = await import("./useAuth");

const USER = { id: "u1", email: "learner@example.edu" };

describe("fetchSession", () => {
  beforeEach(() => {
    getMeMock.mockReset();
    clearOfflineCachesMock.mockReset();
    clearOfflineCachesMock.mockResolvedValue(undefined);
    forgetThisDeviceMock.mockReset();
    forgetThisDeviceMock.mockResolvedValue(undefined);
  });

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
