import { describe, expect, it } from "vitest";
import { addDays, formatDay, localToday, presetRange } from "./reportRanges";

describe("addDays", () => {
  it("steps across month and leap-year boundaries", () => {
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
    expect(addDays("2028-03-01", -1)).toBe("2028-02-29");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  });
});

describe("localToday", () => {
  it("reads the local calendar day, not the UTC day", () => {
    const evening = new Date(2026, 9, 4, 23, 30);
    expect(localToday(evening)).toBe("2026-10-04");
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
