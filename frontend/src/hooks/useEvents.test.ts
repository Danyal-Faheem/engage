import { hashKey } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { eventsListKey } from "./useEvents";

describe("eventsListKey", () => {
  it("is the same for a page that sets the discovery flags off and one that leaves them unset", () => {
    const upcomingStrip = eventsListKey({ tab: "upcoming" });
    const upcomingList = eventsListKey({
      tab: "upcoming",
      q: undefined,
      thisWeek: false,
      following: false,
      interested: false,
    });

    expect(hashKey(upcomingList)).toBe(hashKey(upcomingStrip));
  });

  it("differs once a discovery filter is on", () => {
    const plain = eventsListKey({ tab: "upcoming" });

    expect(hashKey(eventsListKey({ tab: "upcoming", following: true }))).not.toBe(hashKey(plain));
    expect(hashKey(eventsListKey({ tab: "upcoming", thisWeek: true }))).not.toBe(hashKey(plain));
  });
});
