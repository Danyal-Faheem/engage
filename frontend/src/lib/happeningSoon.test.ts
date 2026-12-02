import { describe, expect, it } from "vitest";
import type { CampusEvent } from "../types";
import { HAPPENING_SOON_LIMIT, pickHappeningSoon } from "./happeningSoon";

const NOW = new Date("2026-12-02T12:00:00Z");

/** Builds an event that starts `startMin` minutes after NOW and lasts `lengthMin` minutes. */
function makeEvent(
  id: string,
  startMin: number,
  overrides: Partial<CampusEvent> = {},
): CampusEvent {
  const start = new Date(NOW.getTime() + startMin * 60_000);
  const end = new Date(start.getTime() + 120 * 60_000);
  return {
    id,
    organization: { id: "o1", name: "Club", slug: "club", category: "academic", logo_url: "" },
    title: `Event ${id}`,
    status: "published",
    starts_at: start.toISOString(),
    ends_at: end.toISOString(),
    timezone: "UTC",
    ...overrides,
  } as CampusEvent;
}

describe("pickHappeningSoon", () => {
  it("keeps published events that have not ended, soonest first", () => {
    const events = [makeEvent("later", 300), makeEvent("soon", 60), makeEvent("next", 180)];

    expect(pickHappeningSoon(events, NOW).map((event) => event.id)).toEqual([
      "soon",
      "next",
      "later",
    ]);
  });

  it("drops drafts and cancelled events", () => {
    const events = [
      makeEvent("draft", 60, { status: "draft" }),
      makeEvent("cancelled", 90, { status: "cancelled" }),
      makeEvent("live", 120),
    ];

    expect(pickHappeningSoon(events, NOW).map((event) => event.id)).toEqual(["live"]);
  });

  it("keeps an event that started and is still running, and drops one that has ended", () => {
    const running = makeEvent("running", -10);
    const ended = makeEvent("ended", -300);

    expect(pickHappeningSoon([ended, running], NOW).map((event) => event.id)).toEqual(["running"]);
  });

  it("returns at most six events by default, and the limit when one is given", () => {
    const events = Array.from({ length: 9 }, (_, index) => makeEvent(`e${index}`, index * 10));

    expect(HAPPENING_SOON_LIMIT).toBe(6);
    expect(pickHappeningSoon(events, NOW)).toHaveLength(6);
    expect(pickHappeningSoon(events, NOW, 2).map((event) => event.id)).toEqual(["e0", "e1"]);
  });

  it("returns nothing for an empty list and does not change the list it is given", () => {
    const events = [makeEvent("b", 120), makeEvent("a", 60)];
    const before = events.map((event) => event.id);

    expect(pickHappeningSoon([], NOW)).toEqual([]);
    pickHappeningSoon(events, NOW);
    expect(events.map((event) => event.id)).toEqual(before);
  });
});
