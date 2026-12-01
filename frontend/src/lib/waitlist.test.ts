import { describe, expect, it } from "vitest";
import {
  isViewerRegistered,
  offerDeadlineText,
  offerHoursError,
  ordinal,
  showsWaitlistStatus,
  type WaitlistFields,
  waitlistAction,
  waitlistPositionText,
  waitlistWrite,
} from "./waitlist";

// Intl separates the clock time from AM/PM with a narrow no-break space; collapse all whitespace.
const squash = (text: string): string => text.replace(/\s+/g, " ");

const NOW = new Date("2026-11-04T12:00:00Z");
const LATER = "2026-11-04T20:00:00Z";

/** A published, full event with a waitlist that the viewer has not joined. */
function fields(overrides: Partial<WaitlistFields> = {}): WaitlistFields {
  return {
    status: "published",
    ends_at: LATER,
    is_registered: false,
    registration_status: null,
    waitlist_enabled: true,
    spots_left: 0,
    waitlist_position: null,
    offer_expires_at: null,
    ...overrides,
  };
}

describe("ordinal", () => {
  it.each([
    [1, "1st"],
    [2, "2nd"],
    [3, "3rd"],
    [4, "4th"],
    [10, "10th"],
    [11, "11th"],
    [12, "12th"],
    [13, "13th"],
    [14, "14th"],
    [21, "21st"],
    [22, "22nd"],
    [23, "23rd"],
    [101, "101st"],
    [111, "111th"],
    [112, "112th"],
    [113, "113th"],
    [121, "121st"],
  ])("formats %i as %s", (n, text) => {
    expect(ordinal(n)).toBe(text);
  });

  it.each([0, -1, 1.5, Number.NaN])("rejects %s, which is not a place", (n) => {
    expect(() => ordinal(n)).toThrow(RangeError);
  });
});

describe("waitlistAction", () => {
  it("offers to claim an open offer, with its deadline", () => {
    expect(
      waitlistAction(
        fields({ registration_status: "offered", offer_expires_at: "2026-11-05T12:00:00Z" }),
        NOW,
      ),
    ).toEqual({ kind: "claim", expiresAt: "2026-11-05T12:00:00Z" });
  });

  it("still offers to claim when the API sent no deadline", () => {
    expect(waitlistAction(fields({ registration_status: "offered" }), NOW)).toEqual({
      kind: "claim",
      expiresAt: null,
    });
  });

  it("offers to leave a waitlist place, with the place", () => {
    expect(
      waitlistAction(fields({ registration_status: "waitlisted", waitlist_position: 3 }), NOW),
    ).toEqual({ kind: "leave", position: 3 });
  });

  it("offers to join a full event with a waitlist", () => {
    expect(waitlistAction(fields(), NOW)).toEqual({ kind: "join" });
  });

  it("lets someone who cancelled earlier join again", () => {
    expect(waitlistAction(fields({ registration_status: "cancelled" }), NOW)).toEqual({
      kind: "join",
    });
  });

  it("offers nothing to a viewer who already holds a seat", () => {
    expect(
      waitlistAction(fields({ is_registered: true, registration_status: "registered" }), NOW),
    ).toBeNull();
  });

  it("offers nothing when the event has a free spot", () => {
    expect(waitlistAction(fields({ spots_left: 2 }), NOW)).toBeNull();
  });

  it("offers nothing when a full event has no waitlist", () => {
    expect(waitlistAction(fields({ waitlist_enabled: false }), NOW)).toBeNull();
  });

  it("offers nothing on drafts, cancelled events or events that have ended", () => {
    expect(waitlistAction(fields({ status: "draft" }), NOW)).toBeNull();
    expect(waitlistAction(fields({ status: "cancelled" }), NOW)).toBeNull();
    expect(
      waitlistAction(
        fields({ registration_status: "offered", ends_at: "2026-11-04T11:00:00Z" }),
        NOW,
      ),
    ).toBeNull();
  });
});

describe("showsWaitlistStatus", () => {
  it("is true for a waiting viewer and for an offer holder", () => {
    expect(showsWaitlistStatus(fields({ registration_status: "waitlisted" }))).toBe(true);
    expect(showsWaitlistStatus(fields({ registration_status: "offered" }))).toBe(true);
  });

  it("is true for a full event with a waitlist that the viewer has no seat on", () => {
    expect(showsWaitlistStatus(fields())).toBe(true);
  });

  it("is false for a full event without a waitlist, or a seated viewer", () => {
    expect(showsWaitlistStatus(fields({ waitlist_enabled: false }))).toBe(false);
    expect(
      showsWaitlistStatus(fields({ is_registered: true, registration_status: "registered" })),
    ).toBe(false);
  });
});

describe("isViewerRegistered", () => {
  it("counts a seat from either field", () => {
    expect(isViewerRegistered({ is_registered: true, registration_status: null })).toBe(true);
    expect(isViewerRegistered({ is_registered: false, registration_status: "registered" })).toBe(
      true,
    );
  });

  it("does not count a waitlist place or an offer as a seat", () => {
    expect(isViewerRegistered({ is_registered: false, registration_status: "waitlisted" })).toBe(
      false,
    );
    expect(isViewerRegistered({ is_registered: false, registration_status: "offered" })).toBe(
      false,
    );
  });
});

describe("waitlistPositionText", () => {
  it("names the viewer's ordinal place", () => {
    expect(waitlistPositionText(3)).toBe("You're 3rd on the waitlist");
    expect(waitlistPositionText(11)).toBe("You're 11th on the waitlist");
  });

  it("falls back to plain text when the place is missing", () => {
    expect(waitlistPositionText(null)).toBe("You're on the waitlist");
  });
});

describe("offerDeadlineText", () => {
  it("gives the event's day and clock time in the event's zone", () => {
    expect(squash(offerDeadlineText("2026-11-04T18:30:00Z", "UTC", NOW))).toBe(
      "Wed 4 November, 6:30 PM",
    );
  });

  it("reads the day in the event's zone, not UTC", () => {
    // 02:00 UTC on 5 November is still the evening of 4 November in New York.
    expect(squash(offerDeadlineText("2026-11-05T02:00:00Z", "America/New_York", NOW))).toBe(
      "Wed 4 November, 9:00 PM",
    );
  });
});

describe("waitlistWrite", () => {
  it("closes registration by default and sends the waitlist off", () => {
    expect(waitlistWrite("closed", true, 24)).toEqual({
      waitlist_enabled: false,
      waitlist_mode: "auto",
      offer_hours: 24,
    });
  });

  it("turns the waitlist on in automatic mode when there is a capacity", () => {
    expect(waitlistWrite("auto", true, 24)).toEqual({
      waitlist_enabled: true,
      waitlist_mode: "auto",
      offer_hours: 24,
    });
  });

  it("sends the chosen offer hours in offer mode", () => {
    expect(waitlistWrite("offer", true, 6)).toEqual({
      waitlist_enabled: true,
      waitlist_mode: "offer",
      offer_hours: 6,
    });
  });

  it("never enables a waitlist for an event without a capacity", () => {
    expect(waitlistWrite("offer", false, 6)).toEqual({
      waitlist_enabled: false,
      waitlist_mode: "offer",
      offer_hours: 24,
    });
    expect(waitlistWrite("auto", false, 24).waitlist_enabled).toBe(false);
  });
});

describe("offerHoursError", () => {
  it.each(["1", "24", " 168 "])("accepts %j", (raw) => {
    expect(offerHoursError(raw)).toBeNull();
  });

  it.each(["", "   ", "0", "169", "1.5", "-3", "soon"])("rejects %j", (raw) => {
    expect(offerHoursError(raw)).toBe("Enter a whole number of hours from 1 to 168.");
  });
});
