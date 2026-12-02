import { describe, expect, it } from "vitest";
import {
  eventDiscoveryParams,
  eventDiscoveryQuery,
  hasDiscoveryFilters,
  thisWeekRange,
} from "./eventFilters";

// Local-time constructors, so the expected instants hold in any test machine's time zone.
const NOW = new Date(2026, 11, 1, 15, 30);

describe("eventDiscoveryQuery", () => {
  it("leaves out every filter that is off", () => {
    expect(eventDiscoveryQuery({}, NOW)).toEqual({});
    expect(eventDiscoveryQuery({ q: "   ", thisWeek: false }, NOW)).toEqual({});
    expect(eventDiscoveryQuery({ following: false, interested: false }, NOW)).toEqual({});
  });

  it("trims the search text and drops it when blank", () => {
    expect(eventDiscoveryQuery({ q: "  rover  " }, NOW).q).toBe("rover");
    expect(eventDiscoveryQuery({ q: "" }, NOW)).not.toHaveProperty("q");
  });

  it("sets following and interested only when they are on", () => {
    expect(eventDiscoveryQuery({ following: true, interested: true }, NOW)).toEqual({
      following: true,
      interested: true,
    });
  });

  it("sets This week to the local midnight of today up to the midnight seven days on", () => {
    expect(eventDiscoveryQuery({ thisWeek: true }, NOW)).toEqual({
      from: new Date(2026, 11, 1).toISOString(),
      to: new Date(2026, 11, 8).toISOString(),
    });
  });
});

describe("free food filter", () => {
  it("sends free_food only when the filter is on", () => {
    expect(eventDiscoveryQuery({ freeFood: true })).toEqual({ free_food: true });
    expect(eventDiscoveryQuery({ freeFood: false })).toEqual({});
    expect(eventDiscoveryQuery({})).not.toHaveProperty("free_food");
  });

  it("writes free_food=true to the events list request", () => {
    expect(eventDiscoveryParams({ free_food: true }).toString()).toBe("free_food=true");
  });

  it("counts as a filter, so an empty result says the filters matched nothing", () => {
    expect(hasDiscoveryFilters({ freeFood: true })).toBe(true);
  });
});

describe("eventDiscoveryParams", () => {
  it("writes nothing for the empty query", () => {
    expect(eventDiscoveryParams({}).toString()).toBe("");
  });

  it("writes following and interested as 1", () => {
    const params = eventDiscoveryParams({ following: true, interested: true });
    expect(params.get("following")).toBe("1");
    expect(params.get("interested")).toBe("1");
  });

  it("combines every filter in one query string", () => {
    const params = eventDiscoveryParams(
      eventDiscoveryQuery({ q: "robot", thisWeek: true, following: true, interested: true }, NOW),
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
