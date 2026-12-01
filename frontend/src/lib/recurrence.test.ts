import { describe, expect, it } from "vitest";
import { buildRepeatRule, MAX_REPEAT_COUNT, repeatLabel, startParts } from "./recurrence";

const TUESDAY = "2027-03-02";
const MONDAY = "2027-03-01";
const by = (count: string) => ({ kind: "count" as const, count });
const until = (date: string) => ({ kind: "date" as const, date });

describe("buildRepeatRule", () => {
  it("builds a weekly rule on the weekday of the first date", () => {
    expect(buildRepeatRule("weekly", TUESDAY, by("4"))).toEqual({
      rrule: "FREQ=WEEKLY;BYDAY=TU;COUNT=4",
      problem: null,
    });
  });

  it("builds every-two-weeks and daily rules", () => {
    expect(buildRepeatRule("biweekly", MONDAY, by("3")).rrule).toBe(
      "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO;COUNT=3",
    );
    expect(buildRepeatRule("daily", TUESDAY, by("10")).rrule).toBe("FREQ=DAILY;COUNT=10");
  });

  it("builds a monthly rule that keeps the day of the first date", () => {
    expect(buildRepeatRule("monthly", "2027-03-03", by("6")).rrule).toBe(
      "FREQ=MONTHLY;COUNT=6",
    );
  });

  it("ends on a date as the last local second of that day", () => {
    expect(buildRepeatRule("weekly", TUESDAY, until("2027-03-30")).rrule).toBe(
      "FREQ=WEEKLY;BYDAY=TU;UNTIL=20270330T235959",
    );
    expect(buildRepeatRule("daily", TUESDAY, until(TUESDAY)).rrule).toBe(
      "FREQ=DAILY;UNTIL=20270302T235959",
    );
  });

  it("builds nothing when the event does not repeat", () => {
    expect(buildRepeatRule("none", TUESDAY, by("4"))).toEqual({ rrule: null, problem: null });
  });

  it("explains a count that is blank, zero, too large or not a whole number", () => {
    for (const count of ["", "0", `${MAX_REPEAT_COUNT + 1}`, "2.5", "many"]) {
      const result = buildRepeatRule("weekly", TUESDAY, by(count));
      expect(result.rrule).toBeNull();
      expect(result.problem?.target).toBe("count");
    }
    expect(buildRepeatRule("weekly", TUESDAY, by(`${MAX_REPEAT_COUNT}`)).rrule).toBe(
      "FREQ=WEEKLY;BYDAY=TU;COUNT=200",
    );
  });

  it("refuses an end date before the first date, or one that is not a date", () => {
    expect(buildRepeatRule("weekly", TUESDAY, until("2027-02-01")).problem?.target).toBe(
      "until",
    );
    expect(buildRepeatRule("weekly", TUESDAY, until("2027-02-31")).problem?.target).toBe(
      "until",
    );
  });

  it("refuses monthly repeats that start after day 28, where the server would skip months", () => {
    const result = buildRepeatRule("monthly", "2027-01-29", by("3"));

    expect(result.rrule).toBeNull();
    expect(result.problem?.target).toBe("frequency");
  });

  it("asks for a first date before building any repeat", () => {
    expect(buildRepeatRule("weekly", "", by("4")).problem?.target).toBe("frequency");
  });
});

describe("repeat labels", () => {
  it("names the weekday and day of the first date", () => {
    expect(repeatLabel("weekly", TUESDAY)).toBe("Weekly on Tuesday");
    expect(repeatLabel("biweekly", MONDAY)).toBe("Every 2 weeks on Monday");
    expect(repeatLabel("monthly", "2027-03-03")).toBe("Monthly on day 3");
    expect(repeatLabel("daily", TUESDAY)).toBe("Daily");
    expect(repeatLabel("none", TUESDAY)).toBe("Doesn't repeat");
  });

  it("falls back to plain frequency words before a first date is chosen", () => {
    expect(repeatLabel("weekly", "")).toBe("Weekly");
    expect(repeatLabel("monthly", "")).toBe("Monthly");
  });

  it("reads weekdays from the calendar date, not the viewer's zone", () => {
    expect(startParts(TUESDAY)).toEqual({ weekday: "TU", weekdayIndex: 2, dayOfMonth: 2 });
    expect(startParts("not-a-date")).toBeNull();
  });
});
