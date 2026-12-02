import { describe, expect, it } from "vitest";
import {
  type EventFormValues,
  formValuesToEventWrite,
  formValuesToSeriesWrite,
  initialValues,
} from "./eventForm";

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
