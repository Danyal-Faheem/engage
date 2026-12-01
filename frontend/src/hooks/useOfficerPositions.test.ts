import { beforeEach, describe, expect, it, vi } from "vitest";

const getOfficerPositions = vi.fn();

vi.mock("../lib/api", () => ({
  api: {
    organizations: {
      getOfficerPositions: (...args: unknown[]) => getOfficerPositions(...args),
    },
  },
}));

const { officerPositionsQueryOptions } = await import("./useOfficerPositions");

describe("officerPositionsQueryOptions", () => {
  beforeEach(() => {
    getOfficerPositions.mockReset();
    getOfficerPositions.mockResolvedValue([]);
  });

  it("asks the API for the club's positions when the viewer may read them", async () => {
    const options = officerPositionsQueryOptions("robotics-society", true);

    expect(options.enabled).toBe(true);
    expect(options.queryKey).toEqual(["organizations", "positions", "robotics-society"]);
    await options.queryFn();
    expect(getOfficerPositions).toHaveBeenCalledWith("robotics-society");
  });

  it("does not request positions from a viewer who may not read them", () => {
    expect(officerPositionsQueryOptions("robotics-society", false).enabled).toBe(false);
  });

  it("does not request positions before the club is known", () => {
    expect(officerPositionsQueryOptions(null).enabled).toBe(false);
    expect(officerPositionsQueryOptions(undefined).enabled).toBe(false);
  });
});
