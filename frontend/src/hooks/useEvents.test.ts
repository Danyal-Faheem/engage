import { hashKey } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { eventDiscoveryQuery } from "../lib/eventFilters";
import { eventsListKey } from "./useEvents";

// Local-time constructors, so the day boundaries hold in any test machine's time zone.
const MORNING = new Date(2026, 11, 1, 9, 0);
const EVENING = new Date(2026, 11, 1, 23, 59);
const NEXT_MORNING = new Date(2026, 11, 2, 0, 1);

describe("eventsListKey", () => {
  it("is the same for a page that sets the discovery flags off and one that leaves them unset", () => {
    const strip = eventsListKey({ tab: "upcoming" }, eventDiscoveryQuery({}, MORNING));
    const list = eventsListKey(
      { tab: "upcoming" },
      eventDiscoveryQuery(
        { q: "  ", thisWeek: false, following: false, interested: false },
        MORNING,
      ),
    );

    expect(hashKey(list)).toBe(hashKey(strip));
  });

  it("differs once a discovery filter is on", () => {
    const plain = eventsListKey({ tab: "upcoming" }, eventDiscoveryQuery({}, MORNING));
    const following = eventsListKey(
      { tab: "upcoming" },
      eventDiscoveryQuery({ following: true }, MORNING),
    );

    expect(hashKey(following)).not.toBe(hashKey(plain));
  });

  it("keeps This week on the same list all day and moves it to a new list at midnight", () => {
    const key = (now: Date) =>
      hashKey(eventsListKey({ tab: "upcoming" }, eventDiscoveryQuery({ thisWeek: true }, now)));

    expect(key(MORNING)).toBe(key(EVENING));
    expect(key(NEXT_MORNING)).not.toBe(key(EVENING));
  });
});
