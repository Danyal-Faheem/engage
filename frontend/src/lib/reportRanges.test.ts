import { describe, expect, it } from "vitest";
import { addDays, campusToday, formatDay, presetRange } from "./reportRanges";

describe("addDays", () => {
  it("steps across month and leap-year boundaries", () => {
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
    expect(addDays("2028-03-01", -1)).toBe("2028-02-29");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  });
});

describe("campusToday", () => {
  // No browser zone can agree with both of these campuses: they are 25 hours apart.
  const instant = new Date("2026-10-05T10:30:00Z");

  it("reads the campus calendar day, not the browser's day", () => {
    expect(campusToday("Pacific/Kiritimati", instant)).toBe("2026-10-06");
    expect(campusToday("Pacific/Pago_Pago", instant)).toBe("2026-10-04");
  });

  it("ends the presets on the campus's yesterday", () => {
    const lastDay = (zone: string) =>
      presetRange("last_30_days", campusToday(zone, instant), null)?.to;
    expect(lastDay("Pacific/Kiritimati")).toBe("2026-10-05");
    expect(lastDay("Pacific/Pago_Pago")).toBe("2026-10-03");
  });

  it("follows the campus clock across a daylight saving change", () => {
    // London's clocks go forward at 01:00 UTC on 29 March 2026 and back at 01:00 UTC on 25 October.
    const london = (utc: string) => campusToday("Europe/London", new Date(utc));
    expect(london("2026-03-28T23:30:00Z")).toBe("2026-03-28");
    expect(london("2026-03-29T22:59:00Z")).toBe("2026-03-29");
    expect(london("2026-03-29T23:00:00Z")).toBe("2026-03-30");
    expect(london("2026-10-24T23:00:00Z")).toBe("2026-10-25");
    expect(london("2026-10-25T23:59:00Z")).toBe("2026-10-25");
    expect(london("2026-10-26T00:00:00Z")).toBe("2026-10-26");
  });

  it("reads the browser's day when the campus zone is not set or not known", () => {
    const evening = new Date(2026, 9, 4, 23, 30);
    const morning = new Date(2026, 9, 5, 0, 30);
    expect(campusToday(null, evening)).toBe("2026-10-04");
    expect(campusToday(null, morning)).toBe("2026-10-05");
    expect(campusToday("Not/AZone", evening)).toBe("2026-10-04");
  });
});

describe("presetRange", () => {
  const today = "2026-10-10";

  it("ends the last 30 and 90 day presets yesterday", () => {
    expect(presetRange("last_30_days", today, null)).toEqual({
      from: "2026-09-10",
      to: "2026-10-09",
    });
    expect(presetRange("last_90_days", today, null)).toEqual({
      from: "2026-07-12",
      to: "2026-10-09",
    });
  });

  it("covers the current term up to yesterday when the term is still running", () => {
    const term = { starts_on: "2026-09-01", ends_on: "2026-12-18" };
    expect(presetRange("this_term", today, term)).toEqual({
      from: "2026-09-01",
      to: "2026-10-09",
    });
  });

  it("stops at the term's last day when the term has ended", () => {
    const term = { starts_on: "2026-01-12", ends_on: "2026-05-15" };
    expect(presetRange("this_term", today, term)).toEqual({
      from: "2026-01-12",
      to: "2026-05-15",
    });
  });

  it("has no this-term range without a current term or before its first complete day", () => {
    expect(presetRange("this_term", today, null)).toBeNull();
    const starting = { starts_on: "2026-10-10", ends_on: "2026-12-18" };
    expect(presetRange("this_term", today, starting)).toBeNull();
  });
});

describe("formatDay", () => {
  it("formats a calendar day without shifting it by time zone", () => {
    expect(formatDay("2026-10-01")).toBe("1 Oct 2026");
  });
});
