import { describe, expect, it } from "vitest";
import { CLUB_SLUG_PATTERN, slugify } from "./utils";

/** Anchored the way browsers anchor the HTML pattern attribute. */
const slugRegExp = (): RegExp => new RegExp(`^(?:${CLUB_SLUG_PATTERN})$`, "v");

describe("CLUB_SLUG_PATTERN", () => {
  it("compiles with the v flag that browsers use for the pattern attribute", () => {
    expect(() => slugRegExp()).not.toThrow();
  });

  it("accepts letters, digits, hyphens and underscores", () => {
    expect(slugRegExp().test("robotics-club_2")).toBe(true);
    expect(slugRegExp().test("-_-")).toBe(true);
  });

  it("rejects spaces and other punctuation", () => {
    expect(slugRegExp().test("robotics club")).toBe(false);
    expect(slugRegExp().test("robotics/club")).toBe(false);
    expect(slugRegExp().test("")).toBe(false);
  });

  it("accepts every slug that slugify produces", () => {
    for (const name of ["Robotics & Autonomous Systems", "Café Club 2026", "  Chess!!  "]) {
      expect(slugRegExp().test(slugify(name))).toBe(true);
    }
  });
});
