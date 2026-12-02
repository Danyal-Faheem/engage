import { describe, expect, it } from "vitest";
import type { CampusEvent, EventQuestion } from "../types";
import {
  CAPACITY_PROBLEM,
  canOfferEventEdit,
  capacityProblem,
  changedFields,
  DETACHED_DATE_REASON,
  duplicateFormValues,
  EVENT_EDIT_KEYS,
  type EventFormValues,
  eventToFormValues,
  formValuesToEventWrite,
  formValuesToSeriesWrite,
  initialValues,
  nextWeeklySlot,
  questionDraftsFromEvent,
  requiredTextProblems,
  SERIES_TEMPLATE_EDIT_KEYS,
  STARTED_DATE_REASON,
  scheduleProblems,
  singleDateReason,
  timeZoneOptions,
} from "./eventForm";
import { toWallClockInput } from "./eventTime";

/** A published event in Tokyo: 18:00 JST on 2 March 2027, two hours long. */
function tokyoEvent(overrides: Partial<CampusEvent> = {}): CampusEvent {
  return {
    id: "event-1",
    organization: { id: "club-1", name: "Robotics Society" } as CampusEvent["organization"],
    title: "Rover lab",
    description: "Bring a laptop.",
    category: "workshop",
    status: "published",
    audience: "campus",
    starts_at: "2027-03-02T09:00:00Z",
    ends_at: "2027-03-02T11:00:00Z",
    timezone: "Asia/Tokyo",
    location: "Lab 101",
    capacity: null,
    active_registrations_count: 0,
    waitlist_enabled: false,
    waitlist_count: 0,
    ...overrides,
  };
}

/** Form values for an event in New York, starting at 18:00 on a day in March 2027. */
function newYorkValues(overrides: Partial<EventFormValues> = {}): EventFormValues {
  return {
    ...initialValues("America/New_York"),
    organization: "club-1",
    title: "Rover lab",
    description: "Bring a laptop.",
    starts_at: "2027-03-02T18:00",
    ends_at: "2027-03-02T19:30",
    location: "Lab 101",
    ...overrides,
  };
}

describe("formValuesToEventWrite", () => {
  it("reads the wall clock times in the form's zone and sends them as UTC instants", () => {
    // New York is on standard time in early March, five hours behind UTC.
    const body = formValuesToEventWrite(newYorkValues());

    expect(body.starts_at).toBe("2027-03-02T23:00:00.000Z");
    expect(body.ends_at).toBe("2027-03-03T00:30:00.000Z");
    expect(body.timezone).toBe("America/New_York");
  });

  it("sends no capacity or waitlist until a capacity is set", () => {
    const body = formValuesToEventWrite(newYorkValues({ capacity: "", waitlist: "offer" }));

    expect(body.capacity).toBeNull();
    expect(body.waitlist_enabled).toBe(false);
    expect(body.offer_hours).toBe(24);
  });

  it("sends the offer hours only for an offered waitlist on a capped event", () => {
    const body = formValuesToEventWrite(
      newYorkValues({ capacity: "40", waitlist: "offer", offer_hours: "6" }),
    );

    expect(body.capacity).toBe(40);
    expect(body.waitlist_enabled).toBe(true);
    expect(body.waitlist_mode).toBe("offer");
    expect(body.offer_hours).toBe(6);
  });

  it("sends the link, the notes and the food flag as the form holds them", () => {
    const body = formValuesToEventWrite(
      newYorkValues({
        online_url: "https://meet.example.org/lab",
        accessibility_notes: "Step-free entrance.",
        free_food: true,
      }),
    );

    expect(body.online_url).toBe("https://meet.example.org/lab");
    expect(body.accessibility_notes).toBe("Step-free entrance.");
    expect(body.free_food).toBe(true);
  });
});

describe("formValuesToSeriesWrite", () => {
  it("adds the repeat rule to the same shared details as a single event", () => {
    const values = newYorkValues({ capacity: "12", waitlist: "auto", free_food: true });
    const rule = "FREQ=WEEKLY;BYDAY=TU;COUNT=4";

    const series = formValuesToSeriesWrite(values, rule);

    expect(series).toEqual({ ...formValuesToEventWrite(values), rrule: rule });
    expect(series.rrule).toBe(rule);
    expect(series.free_food).toBe(true);
  });
});

describe("eventToFormValues", () => {
  it("reads an event's times in its own zone, so a Tokyo event shows Tokyo wall clock times", () => {
    // The browser may be in any zone; the event's own zone decides what the form shows.
    const values = eventToFormValues(tokyoEvent());

    expect(values.timezone).toBe("Asia/Tokyo");
    expect(values.starts_at).toBe("2027-03-02T18:00");
    expect(values.ends_at).toBe("2027-03-02T20:00");
  });

  it("round-trips back to the instants the event was saved with", () => {
    const body = formValuesToEventWrite(eventToFormValues(tokyoEvent()));

    expect(body.starts_at).toBe("2027-03-02T09:00:00.000Z");
    expect(body.ends_at).toBe("2027-03-02T11:00:00.000Z");
  });

  it("starts a waitlist from the saved settings, and closed when there is no capacity", () => {
    const uncapped = eventToFormValues(tokyoEvent({ waitlist_enabled: true }));
    expect(uncapped.waitlist).toBe("closed");
    expect(uncapped.capacity).toBe("");

    const offered = eventToFormValues(
      tokyoEvent({
        capacity: 30,
        waitlist_enabled: true,
        waitlist_mode: "offer",
        offer_hours: 12,
      }),
    );
    expect(offered.waitlist).toBe("offer");
    expect(offered.capacity).toBe("30");
    expect(offered.offer_hours).toBe("12");
  });
});

describe("changedFields", () => {
  it("sends only the fields that changed, so an unchanged field is never resent", () => {
    const start = eventToFormValues(tokyoEvent());
    const edited = { ...start, location: "Room 9" };

    const changed = changedFields(
      formValuesToEventWrite(start),
      formValuesToEventWrite(edited),
      EVENT_EDIT_KEYS,
    );

    expect(changed).toEqual({ location: "Room 9" });
  });

  it("sends nothing when the form was saved without a change", () => {
    const start = eventToFormValues(tokyoEvent());
    const body = formValuesToEventWrite(start);

    expect(changedFields(body, formValuesToEventWrite(start), EVENT_EDIT_KEYS)).toEqual({});
  });

  it("leaves the times out of an all-events change, which never moves dates", () => {
    expect(SERIES_TEMPLATE_EDIT_KEYS).not.toContain("starts_at");
    expect(SERIES_TEMPLATE_EDIT_KEYS).not.toContain("ends_at");
    expect(SERIES_TEMPLATE_EDIT_KEYS).not.toContain("timezone");
    expect(SERIES_TEMPLATE_EDIT_KEYS).toContain("free_food");
    expect(SERIES_TEMPLATE_EDIT_KEYS).toContain("online_url");
  });
});

describe("nextWeeklySlot", () => {
  const NEW_YORK = "America/New_York";

  it("moves a past event forward in whole weeks until it starts in the future", () => {
    // 18:00 on 2 March 2027 in New York is 23:00 UTC; it is 10 March when the copy is made.
    const slot = nextWeeklySlot(
      "2027-03-02T23:00:00Z",
      "2027-03-03T01:00:00Z",
      NEW_YORK,
      new Date("2027-03-10T12:00:00Z"),
    );

    // 9 March is still past. 16 March is after the clocks change, so 18:00 is 22:00 UTC.
    expect(slot).toEqual({
      startsAt: "2027-03-16T22:00:00.000Z",
      endsAt: "2027-03-17T00:00:00.000Z",
    });
  });

  it("keeps the wall clock time across a daylight-saving change", () => {
    const slot = nextWeeklySlot(
      "2027-03-07T23:00:00Z",
      "2027-03-08T01:00:00Z",
      NEW_YORK,
      new Date("2027-03-09T00:00:00Z"),
    );

    expect(slot?.startsAt).toBe("2027-03-14T22:00:00.000Z");
    expect(toWallClockInput(new Date(slot?.startsAt ?? ""), NEW_YORK)).toBe("2027-03-14T18:00");
  });

  it("moves an event that is still to come a whole week later, never onto its own time", () => {
    // Even a future source is moved: the copy is always at least one week after its start.
    const slot = nextWeeklySlot(
      "2027-03-20T23:00:00Z",
      "2027-03-21T01:00:00Z",
      NEW_YORK,
      new Date("2027-03-10T12:00:00Z"),
    );

    expect(slot).toEqual({
      startsAt: "2027-03-27T23:00:00.000Z",
      endsAt: "2027-03-28T01:00:00.000Z",
    });
  });

  it("never returns the source's own start, even when that start is still in the future", () => {
    const sourceStart = "2027-03-20T23:00:00.000Z";
    const slot = nextWeeklySlot(
      sourceStart,
      "2027-03-21T01:00:00Z",
      NEW_YORK,
      new Date("2027-03-01T00:00:00Z"),
    );

    expect(slot?.startsAt).not.toBe(sourceStart);
    expect(Date.parse(slot?.startsAt ?? "") - Date.parse(sourceStart)).toBe(
      7 * 24 * 60 * 60 * 1000,
    );
  });

  it("returns nothing for times it cannot read", () => {
    expect(nextWeeklySlot("not a time", "2027-03-03T01:00:00Z", NEW_YORK, new Date())).toBeNull();
  });
});

describe("duplicateFormValues and questionDraftsFromEvent", () => {
  it("copies the details onto the next date, as a single event, and keeps the club only when it is still open", () => {
    const source = tokyoEvent({
      starts_at: "2027-03-02T09:00:00Z",
      ends_at: "2027-03-02T11:00:00Z",
      location: "Lab 101",
      capacity: 25,
      waitlist_enabled: true,
      waitlist_mode: "auto",
    });
    const now = new Date("2027-03-01T00:00:00Z");

    const kept = duplicateFormValues(source, ["club-1"], now);
    expect(kept.organization).toBe("club-1");
    expect(kept.title).toBe("Rover lab");
    expect(kept.location).toBe("Lab 101");
    expect(kept.capacity).toBe("25");
    expect(kept.waitlist).toBe("auto");
    expect(kept.repeat).toBe("none");
    expect(kept.timezone).toBe("Asia/Tokyo");
    // The copy is a week after the source's 18:00 on 2 March, never on that same day.
    expect(kept.starts_at).toBe("2027-03-09T18:00");
    expect(kept.ends_at).toBe("2027-03-09T20:00");

    const elsewhere = duplicateFormValues(source, ["club-2"], now);
    expect(elsewhere.organization).toBe("");
  });

  it("maps each question to a draft, with its options one per line and no answers", () => {
    const drafts = questionDraftsFromEvent([
      {
        id: "q1",
        kind: "single_choice",
        label: "Dietary needs",
        help_text: "Optional.",
        options: ["Vegan", "Halal"],
        required: true,
        sort: 0,
      },
    ] as EventQuestion[]);

    expect(drafts).toEqual([
      {
        kind: "single_choice",
        label: "Dietary needs",
        helpText: "Optional.",
        options: "Vegan\nHalal",
        required: true,
      },
    ]);
  });
});

describe("scheduleProblems", () => {
  it("names the end when it is not after the start, and both times when they do not read", () => {
    const backwards = scheduleProblems({
      ...eventToFormValues(tokyoEvent()),
      ends_at: "2027-03-02T17:00",
    });
    expect(backwards).toEqual({ ends_at: "The event must end after it starts." });

    const unreadable = scheduleProblems({ ...eventToFormValues(tokyoEvent()), starts_at: "" });
    expect(unreadable.starts_at).toBe("Enter a start date and time.");
  });

  it("checks the offer hours only when a full event offers its spots", () => {
    const base = eventToFormValues(tokyoEvent());
    expect(
      scheduleProblems({ ...base, capacity: "10", waitlist: "offer", offer_hours: "0" }),
    ).toEqual({ offer_hours: "Enter a whole number of hours from 1 to 168." });
    expect(
      scheduleProblems({ ...base, capacity: "", waitlist: "offer", offer_hours: "0" }),
    ).toEqual({});
  });
});

describe("requiredTextProblems", () => {
  it("names a blank title and a missing club, and reports nothing for a filled form", () => {
    expect(requiredTextProblems(newYorkValues({ title: "   ", organization: "" }))).toEqual({
      title: "Enter a title for the event.",
      organization: "Choose the club that hosts this event.",
    });
    expect(requiredTextProblems(newYorkValues())).toEqual({});
  });
});

describe("singleDateReason", () => {
  const NOW = new Date("2027-03-10T12:00:00Z");
  const series = { id: "series-1", summary: "Every Tuesday", published: true };

  it("offers the all-dates change for a date of a series that is still to come", () => {
    const upcoming = tokyoEvent({ series, starts_at: "2027-03-20T09:00:00Z" });
    expect(singleDateReason(upcoming, NOW)).toBeNull();
  });

  it("gives no reason for a single event, which has no series to change", () => {
    expect(singleDateReason(tokyoEvent({ series: null }), NOW)).toBeNull();
  });

  it("explains that a date changed on its own is left out of the all-dates change", () => {
    const detached = tokyoEvent({
      series,
      series_detached: true,
      starts_at: "2027-03-20T09:00:00Z",
    });
    expect(singleDateReason(detached, NOW)).toBe(DETACHED_DATE_REASON);
    expect(DETACHED_DATE_REASON).toBe(
      "This date was changed on its own, so changes here apply to this date only.",
    );
  });

  it("explains that a date which has started is left out of the all-dates change", () => {
    const started = tokyoEvent({ series, starts_at: "2027-03-09T09:00:00Z" });
    expect(singleDateReason(started, NOW)).toBe(STARTED_DATE_REASON);
  });
});

describe("canOfferEventEdit", () => {
  const series = { id: "series-1", summary: "Every Tuesday", published: true };
  const host = { can_manage: true, is_host_manager: true };
  const coHost = { can_manage: true, is_host_manager: false };

  it("offers the edit to the hosting club's officers for any live or draft event", () => {
    expect(canOfferEventEdit({ ...host, status: "published", series: null })).toBe(true);
    expect(canOfferEventEdit({ ...host, status: "draft", series })).toBe(true);
  });

  it("offers a co-host's officers the edit of a single event, but not of a repeating date", () => {
    expect(canOfferEventEdit({ ...coHost, status: "published", series: null })).toBe(true);
    expect(canOfferEventEdit({ ...coHost, status: "published", series })).toBe(false);
  });

  it("offers nothing to people who cannot manage the event, or for a cancelled event", () => {
    expect(canOfferEventEdit({ can_manage: false, status: "published", series: null })).toBe(false);
    expect(canOfferEventEdit({ ...host, status: "cancelled", series: null })).toBe(false);
  });
});

describe("timeZoneOptions", () => {
  it("keeps the event's own zone in the list when the runtime does not supply it", () => {
    const zones = timeZoneOptions("Example/Harbour");

    expect(zones).toContain("Example/Harbour");
    expect(zones).toContain("UTC");
    expect(new Set(zones).size).toBe(zones.length);
    expect([...zones].sort()).toEqual(zones);
  });

  it("returns the supported zones unchanged for an event zone that is already listed", () => {
    expect(timeZoneOptions("UTC")).toEqual(timeZoneOptions(""));
    expect(timeZoneOptions("Asia/Tokyo")).toContain("Asia/Tokyo");
    expect(timeZoneOptions("")).not.toContain("");
  });

  it("keeps the saved zone in the list after the officer picks another zone", () => {
    const zones = timeZoneOptions("Example/Harbour", "Asia/Tokyo");

    expect(zones).toContain("Example/Harbour");
    expect(zones).toContain("Asia/Tokyo");
  });
});

describe("capacityProblem", () => {
  it("accepts a blank capacity and any whole number of 1 or more", () => {
    expect(capacityProblem("")).toBeUndefined();
    expect(capacityProblem("  ")).toBeUndefined();
    expect(capacityProblem("1")).toBeUndefined();
    expect(capacityProblem("250")).toBeUndefined();
  });

  it("refuses zero, fractions, negatives and text the browser would have stopped", () => {
    for (const typed of ["0", "2.5", "-3", "5e", "ten"]) {
      expect(capacityProblem(typed)).toBe(CAPACITY_PROBLEM);
    }
    expect(scheduleProblems(newYorkValues({ capacity: "0" })).capacity).toBe(CAPACITY_PROBLEM);
  });
});
