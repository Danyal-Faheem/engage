import { describe, expect, it } from "vitest";
import { canEditHandoverNotes, termEndLabel } from "./officerPositions";

describe("canEditHandoverNotes", () => {
  const heldBySomeone = { held_by_me: false };
  const heldByViewer = { held_by_me: true };

  it("lets campus staff edit any position's notes", () => {
    expect(canEditHandoverNotes(heldBySomeone, { isStaff: true })).toBe(true);
  });

  it("lets an officer edit only the seat they hold", () => {
    expect(canEditHandoverNotes(heldByViewer, { isStaff: false })).toBe(true);
    expect(canEditHandoverNotes(heldBySomeone, { isStaff: false })).toBe(false);
  });
});

describe("termEndLabel", () => {
  it("has no label for a seat without an end", () => {
    expect(termEndLabel(null)).toBeNull();
    expect(termEndLabel(undefined)).toBeNull();
    expect(termEndLabel("")).toBeNull();
  });

  it("formats the calendar day without shifting it across time zones", () => {
    expect(termEndLabel("2027-05-14")).toBe("Term ends May 14, 2027");
    expect(termEndLabel("2027-01-01")).toBe("Term ends Jan 1, 2027");
  });

  it("refuses a value that is not a date", () => {
    expect(termEndLabel("14/05/2027")).toBeNull();
  });
});
