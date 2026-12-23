import { describe, expect, it } from "vitest";
import type { Attendance, CampusEvent } from "../types";
import { isCheckInOpen } from "./checkin";
import {
  attendanceSources,
  canCheckInFromNextUp,
  deriveEventRowState,
  groupEventsByDay,
  hasEventStarted,
  pickNextUp,
  spotsLeftText,
} from "./eventList";
import { formatEventDayHeading, formatEventTimeRange } from "./eventTime";

// Intl separates time and AM/PM with a narrow no-break space; collapse all whitespace.
const squash = (text: string): string => text.replace(/\s+/g, " ");

const NOW = new Date("2026-11-04T12:00:00Z");

/** Builds an event relative to NOW; offsets are in minutes. */
function makeEvent(overrides: Partial<CampusEvent> = {}, startMin = 120, lengthMin = 120) {
  const start = new Date(NOW.getTime() + startMin * 60_000);
  const end = new Date(start.getTime() + lengthMin * 60_000);
  return {
    id: "e1",
    organization: { id: "o1", name: "Club", slug: "club" },
    title: "Event",
    description: "",
    category: "workshop",
    status: "published",
    audience: "campus",
    starts_at: start.toISOString(),
    ends_at: end.toISOString(),
    timezone: "UTC",
    location: "Room 1",
    capacity: null,
    active_registrations_count: 0,
    spots_left: null,
    is_registered: false,
    ...overrides,
  } as CampusEvent;
}
describe("hasEventStarted", () => {
  it("counts an event as started from its start instant, not before", () => {
    const start = "2026-11-04T12:00:00Z";
    expect(hasEventStarted(start, new Date("2026-11-04T11:59:59Z"))).toBe(false);
    expect(hasEventStarted(start, new Date("2026-11-04T12:00:00Z"))).toBe(true);
    expect(hasEventStarted(start, new Date("2026-11-04T12:30:00Z"))).toBe(true);
  });
});

describe("formatEventTimeRange", () => {
  it("drops the first AM/PM when both times share it and names the zone once", () => {
    expect(
      squash(formatEventTimeRange("2026-11-04T18:00:00Z", "2026-11-04T20:00:00Z", "UTC")),
    ).toBe("6:00–8:00 PM UTC");
  });

  it("keeps both AM/PM when the range crosses noon", () => {
    expect(
      squash(formatEventTimeRange("2026-11-04T11:00:00Z", "2026-11-04T13:00:00Z", "UTC")),
    ).toBe("11:00 AM–1:00 PM UTC");
  });

  it("keeps both AM/PM when the range crosses midnight", () => {
    expect(
      squash(formatEventTimeRange("2026-11-04T21:26:00Z", "2026-11-05T00:36:00Z", "UTC")),
    ).toBe("9:26 PM–12:36 AM UTC");
  });

  it("reads the event's zone, not the runtime's", () => {
    expect(
      squash(
        formatEventTimeRange("2026-11-04T23:00:00Z", "2026-11-05T01:00:00Z", "America/New_York"),
      ),
    ).toBe("6:00–8:00 PM EST");
  });
});

describe("formatEventDayHeading", () => {
  it("formats as weekday day month without a comma", () => {
    expect(formatEventDayHeading("2026-11-04T18:00:00Z", "UTC", NOW)).toBe("Wed 4 November");
  });

  it("adds the year only when it is not the current year", () => {
    expect(formatEventDayHeading("2025-11-04T18:00:00Z", "UTC", NOW)).toBe("Tue 4 November 2025");
  });

  it("reads the day in the event's zone", () => {
    // 02:00Z on 5 Nov is still the evening of 4 Nov in New York.
    expect(formatEventDayHeading("2026-11-05T02:00:00Z", "America/New_York", NOW)).toBe(
      "Wed 4 November",
    );
  });
});

describe("groupEventsByDay", () => {
  it("groups consecutive events on one calendar day and keeps order", () => {
    const a = makeEvent({ id: "a" }, 60);
    const b = makeEvent({ id: "b" }, 180);
    const c = makeEvent({ id: "c" }, 60 * 30);
    const groups = groupEventsByDay([a, b, c], NOW);
    expect(groups.map((g) => g.events.map((e) => e.id))).toEqual([["a", "b"], ["c"]]);
    expect(groups.map((g) => g.label)).toEqual(["Wed 4 November", "Thu 5 November"]);
  });

  it("returns no groups for no events", () => {
    expect(groupEventsByDay([], NOW)).toEqual([]);
  });
});

describe("isCheckInOpen", () => {
  it("opens 30 minutes before the start and closes at the end", () => {
    const start = "2026-11-04T18:00:00Z";
    const end = "2026-11-04T20:00:00Z";
    expect(isCheckInOpen(start, end, new Date("2026-11-04T17:29:00Z"))).toBe(false);
    expect(isCheckInOpen(start, end, new Date("2026-11-04T17:30:00Z"))).toBe(true);
    expect(isCheckInOpen(start, end, new Date("2026-11-04T19:59:00Z"))).toBe(true);
    expect(isCheckInOpen(start, end, new Date("2026-11-04T20:00:00Z"))).toBe(false);
  });
});

describe("attendanceSources", () => {
  it("keeps where each attendance was recorded, and leaves out voided ones", () => {
    const attended = (id: string, source: string, is_voided = false) =>
      ({ source, is_voided, registration: { event: { id } } }) as Attendance;
    const sources = attendanceSources([
      attended("a", "engage"),
      attended("b", "imported"),
      attended("c", "engage", true),
    ]);

    expect([...sources]).toEqual([
      ["a", "engage"],
      ["b", "imported"],
    ]);
    const ended = makeEvent({ is_registered: true }, -600);
    expect(deriveEventRowState(ended, "imported", NOW).status).toBe("attendance_imported");
  });
});

describe("deriveEventRowState", () => {
  it("offers RSVP and a going count to an unregistered student", () => {
    const state = deriveEventRowState(
      makeEvent({ capacity: 40, active_registrations_count: 12, spots_left: 28 }),
      null,
      NOW,
    );
    expect(state).toMatchObject({
      status: null,
      goingLabel: "12 of 40 going",
      primary: "rsvp",
      secondary: null,
    });
  });

  it("shows nothing for an empty uncapped event except RSVP", () => {
    const state = deriveEventRowState(makeEvent(), null, NOW);
    expect(state.goingLabel).toBeNull();
    expect(state.primary).toBe("rsvp");
  });

  it("offers walk-in check-in as the quieter action once the window is open", () => {
    const state = deriveEventRowState(makeEvent({}, -10), null, NOW);
    expect(state.primary).toBe("rsvp");
    expect(state.secondary).toBe("check_in");
  });

  it("makes Check in the primary action for a registered student when the window is open", () => {
    const state = deriveEventRowState(makeEvent({ is_registered: true }, -10), null, NOW);
    expect(state).toMatchObject({ status: "going", primary: "check_in", secondary: "cancel_rsvp" });
  });

  it("disables Check in until the window opens for a registered student", () => {
    const state = deriveEventRowState(makeEvent({ is_registered: true }, 120), null, NOW);
    expect(state.status).toBe("going");
    expect(state.primary).toBeNull();
    expect(state.checkInDisabledUntil?.toISOString()).toBe("2026-11-04T13:30:00.000Z");
  });

  it("shows Full with a reason and no RSVP at capacity", () => {
    const state = deriveEventRowState(
      makeEvent({ capacity: 40, active_registrations_count: 40, spots_left: 0 }),
      null,
      NOW,
    );
    expect(state).toMatchObject({ status: "full", primary: null, full: true });
  });

  it("does not call a registered student's own event Full", () => {
    const state = deriveEventRowState(
      makeEvent({ capacity: 40, spots_left: 0, is_registered: true }),
      null,
      NOW,
    );
    expect(state.status).toBe("going");
    expect(state.full).toBe(false);
  });

  it("shows Checked in with no further action", () => {
    const state = deriveEventRowState(makeEvent({ is_registered: true }, -10), "engage", NOW);
    expect(state).toMatchObject({ status: "checked_in", primary: null, secondary: null });
  });

  it("shows Ended for a finished event and Checked in when the student attended", () => {
    const ended = makeEvent({}, -300);
    expect(deriveEventRowState(ended, null, NOW)).toMatchObject({
      status: "ended",
      primary: null,
    });
    expect(deriveEventRowState(ended, "engage", NOW).status).toBe("checked_in");
  });

  it("shows Cancelled and Draft with no actions", () => {
    expect(deriveEventRowState(makeEvent({ status: "cancelled" }), null, NOW)).toMatchObject({
      status: "cancelled",
      primary: null,
    });
    expect(deriveEventRowState(makeEvent({ status: "draft" }), null, NOW)).toMatchObject({
      status: "draft",
      primary: null,
      secondary: null,
    });
  });
});

describe("pickNextUp", () => {
  it("returns the first registered, published, unfinished event", () => {
    const notRegistered = makeEvent({ id: "a" }, 30);
    const cancelled = makeEvent({ id: "b", is_registered: true, status: "cancelled" }, 40);
    const going = makeEvent({ id: "c", is_registered: true }, 90);
    const later = makeEvent({ id: "d", is_registered: true }, 300);
    expect(pickNextUp([notRegistered, cancelled, going, later], NOW)?.id).toBe("c");
  });

  it("returns null when the student has no upcoming RSVP", () => {
    expect(pickNextUp([makeEvent({ id: "a" }, 30)], NOW)).toBeNull();
    expect(pickNextUp([], NOW)).toBeNull();
  });
});

describe("deriveEventRowState for waitlists", () => {
  const full = {
    capacity: 2,
    active_registrations_count: 2,
    spots_left: 0,
    waitlist_enabled: true,
  };

  it("shows a Waitlist status and no RSVP on a full event with a waitlist", () => {
    const state = deriveEventRowState(makeEvent({ ...full, waitlist_count: 1 }), null, NOW);
    expect(state.status).toBe("waitlist");
    expect(state.primary).toBeNull();
    expect(state.secondary).toBeNull();
    expect(state.full).toBe(false);
  });

  it("keeps the Full status and text for a full event without a waitlist", () => {
    const state = deriveEventRowState(makeEvent({ ...full, waitlist_enabled: false }), null, NOW);
    expect(state.status).toBe("full");
    expect(state.full).toBe(true);
  });

  it("shows Waitlist for a viewer waiting for a seat, even when a spot has opened", () => {
    const state = deriveEventRowState(
      makeEvent({ ...full, spots_left: 1, registration_status: "waitlisted" }),
      null,
      NOW,
    );
    expect(state.status).toBe("waitlist");
    expect(state.primary).toBeNull();
    expect(state.full).toBe(false);
  });

  it("shows Waitlist for a viewer holding an offer, and offers no RSVP", () => {
    const state = deriveEventRowState(
      makeEvent({ ...full, registration_status: "offered" }),
      null,
      NOW,
    );
    expect(state.status).toBe("waitlist");
    expect(state.primary).toBeNull();
  });

  it("lets a seated viewer keep their going status on a full event", () => {
    const state = deriveEventRowState(
      makeEvent({ ...full, is_registered: true, registration_status: "registered" }),
      null,
      NOW,
    );
    expect(state.status).toBe("going");
    expect(state.secondary).toBe("cancel_rsvp");
  });

  it("reports an ended event as ended, not Waitlist", () => {
    const state = deriveEventRowState(
      makeEvent({ ...full, registration_status: "waitlisted" }, -180, 60),
      null,
      NOW,
    );
    expect(state.status).toBe("ended");
  });
});

describe("canCheckInFromNextUp", () => {
  it("offers check-in while the window is open and the student has not checked in", () => {
    // Started 10 minutes ago: the window opens 15 minutes before the start.
    expect(canCheckInFromNextUp(makeEvent({}, -10, 120), false, NOW)).toBe(true);
  });

  it("hides check-in once the student has checked in, even while the window is open", () => {
    expect(canCheckInFromNextUp(makeEvent({}, -10, 120), true, NOW)).toBe(false);
  });

  it("hides check-in before the window opens", () => {
    expect(canCheckInFromNextUp(makeEvent({}, 120, 120), false, NOW)).toBe(false);
  });
});

describe("spots left", () => {
  it("says 1 spot left in the singular", () => {
    const state = deriveEventRowState(
      makeEvent({ capacity: 40, active_registrations_count: 39, spots_left: 1 }),
      null,
      NOW,
    );
    expect(state.goingLabel).toBe("1 spot left");
    expect(state.full).toBe(false);
  });

  it("says the plural at 3 spots left and at the top of the range, 5 spots left", () => {
    const three = deriveEventRowState(
      makeEvent({ capacity: 40, active_registrations_count: 37, spots_left: 3 }),
      null,
      NOW,
    );
    const five = deriveEventRowState(
      makeEvent({ capacity: 40, active_registrations_count: 35, spots_left: 5 }),
      null,
      NOW,
    );
    expect(three.goingLabel).toBe("3 spots left");
    expect(five.goingLabel).toBe("5 spots left");
  });

  it("keeps the going count at 6 spots left", () => {
    const state = deriveEventRowState(
      makeEvent({ capacity: 40, active_registrations_count: 34, spots_left: 6 }),
      null,
      NOW,
    );
    expect(state.goingLabel).toBe("34 of 40 going");
  });

  it("keeps the going count for an uncapped event, which has no spots left", () => {
    const state = deriveEventRowState(makeEvent({ active_registrations_count: 4 }), null, NOW);
    expect(state.goingLabel).toBe("4 going");
  });

  it("shows Full, not a spots-left label, when no spot is left", () => {
    const state = deriveEventRowState(
      makeEvent({ capacity: 40, active_registrations_count: 40, spots_left: 0 }),
      null,
      NOW,
    );
    expect(state.status).toBe("full");
    expect(state.goingLabel).toBeNull();
  });

  it("does not add spots left for a student who is already going", () => {
    const state = deriveEventRowState(
      makeEvent({
        capacity: 40,
        active_registrations_count: 38,
        spots_left: 2,
        is_registered: true,
      }),
      null,
      NOW,
    );
    expect(state.status).toBe("going");
    expect(state.goingLabel).toBeNull();
  });

  it("gives the detail page the same text, and nothing for an uncapped or unlimited event", () => {
    expect(spotsLeftText(40, 1)).toBe("1 spot left");
    expect(spotsLeftText(40, 5)).toBe("5 spots left");
    expect(spotsLeftText(40, 6)).toBeNull();
    expect(spotsLeftText(40, 0)).toBeNull();
    expect(spotsLeftText(null, null)).toBeNull();
  });
});
