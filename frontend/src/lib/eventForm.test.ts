import { describe, expect, it } from "vitest";
import type { CampusEvent } from "../types";
import {
  changedFields,
  EVENT_EDIT_KEYS,
  type EventFormValues,
  eventToFormValues,
  formValuesToEventWrite,
  formValuesToSeriesWrite,
  initialValues,
  SERIES_TEMPLATE_EDIT_KEYS,
  scheduleProblems,
} from "./eventForm";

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
