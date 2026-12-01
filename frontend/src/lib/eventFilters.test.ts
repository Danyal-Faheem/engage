import { describe, expect, it } from "vitest";
import { eventDiscoveryParams, hasDiscoveryFilters, thisWeekRange } from "./eventFilters";

// Local-time constructors, so the expected instants hold in any test machine's time zone.
const NOW = new Date(2026, 11, 1, 15, 30);

describe("eventDiscoveryParams", () => {
  it("adds nothing when no filter is set", () => {
    expect(eventDiscoveryParams({}, NOW).toString()).toBe("");
    expect(eventDiscoveryParams({ q: "   ", thisWeek: false }, NOW).toString()).toBe("");
  });

  it("trims the search text and drops it when blank", () => {
    expect(eventDiscoveryParams({ q: "  rover  " }, NOW).get("q")).toBe("rover");
    expect(eventDiscoveryParams({ q: "" }, NOW).has("q")).toBe(false);
  });

  it("sends following and interested as 1 only when they are on", () => {
    const on = eventDiscoveryParams({ following: true, interested: true }, NOW);
    expect(on.get("following")).toBe("1");
    expect(on.get("interested")).toBe("1");

    const off = eventDiscoveryParams({ following: false, interested: false }, NOW);
    expect(off.has("following")).toBe(false);
    expect(off.has("interested")).toBe(false);
  });

  it("sends This week as the local midnight of today up to the midnight seven days on", () => {
    const params = eventDiscoveryParams({ thisWeek: true }, NOW);

    expect(params.get("from")).toBe(new Date(2026, 11, 1).toISOString());
    expect(params.get("to")).toBe(new Date(2026, 11, 8).toISOString());
  });

  it("combines every filter in one query string", () => {
    const params = eventDiscoveryParams(
      { q: "robot", thisWeek: true, following: true, interested: true },
      NOW,
    );

    expect([...params.keys()].sort()).toEqual(
      ["following", "from", "interested", "q", "to"].sort(),
    );
  });
});

describe("thisWeekRange", () => {
  it("rolls over the month boundary", () => {
    const range = thisWeekRange(new Date(2026, 11, 28, 9, 0));

    expect(range.from).toBe(new Date(2026, 11, 28).toISOString());
    expect(range.to).toBe(new Date(2027, 0, 4).toISOString());
  });
});

describe("hasDiscoveryFilters", () => {
  it("is false for a blank search and no toggles", () => {
    expect(hasDiscoveryFilters({ q: "  " })).toBe(false);
  });

  it("is true for any toggle or a real search", () => {
    expect(hasDiscoveryFilters({ q: "rover" })).toBe(true);
    expect(hasDiscoveryFilters({ thisWeek: true })).toBe(true);
    expect(hasDiscoveryFilters({ following: true })).toBe(true);
    expect(hasDiscoveryFilters({ interested: true })).toBe(true);
  });
});
