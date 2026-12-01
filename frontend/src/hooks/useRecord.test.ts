import { beforeEach, describe, expect, it, vi } from "vitest";

const getRecord = vi.fn();
const listShares = vi.fn();
const getPublic = vi.fn();

vi.mock("../lib/api", () => ({
  api: {
    record: {
      get: (...args: unknown[]) => getRecord(...args),
      listShares: (...args: unknown[]) => listShares(...args),
      getPublic: (...args: unknown[]) => getPublic(...args),
    },
  },
}));

const {
  involvementRecordQueryOptions,
  publicRecordQueryOptions,
  RECORD_SHARES_QUERY_KEY,
  recordSharesQueryOptions,
} = await import("./useRecord");

describe("record query options", () => {
  beforeEach(() => {
    getRecord.mockReset();
    listShares.mockReset();
    getPublic.mockReset();
  });

  it("reads the signed-in student's own record through the API", async () => {
    const options = involvementRecordQueryOptions();
    getRecord.mockResolvedValue({ display_name: "Ada", campus_name: "Engage", terms: [] });

    expect(options.queryKey).toEqual(["involvement-record"]);
    await options.queryFn?.({} as never);
    expect(getRecord).toHaveBeenCalledTimes(1);
  });

  it("lists the live share links under their own key", async () => {
    const options = recordSharesQueryOptions();
    listShares.mockResolvedValue([]);

    expect(options.queryKey).toEqual(RECORD_SHARES_QUERY_KEY);
    await options.queryFn?.({} as never);
    expect(listShares).toHaveBeenCalledTimes(1);
  });

  it("keys a shared record by its token, so two links never share a cache entry", () => {
    expect(publicRecordQueryOptions("token-a").queryKey).toEqual([
      "public-involvement-record",
      "token-a",
    ]);
    expect(publicRecordQueryOptions("token-a").queryKey).not.toEqual(
      publicRecordQueryOptions("token-b").queryKey,
    );
  });

  it("reads a shared record by token and never retries a dead link", async () => {
    const options = publicRecordQueryOptions("token-a");
    getPublic.mockRejectedValue(new Error("Not found"));

    expect(options.retry).toBe(false);
    await expect(options.queryFn?.({} as never)).rejects.toThrow("Not found");
    expect(getPublic).toHaveBeenCalledWith("token-a");
  });
});
