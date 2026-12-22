import { describe, expect, it } from "vitest";
import { formatCount } from "./ReportParts";

describe("formatCount", () => {
  it("does not say that a hidden count is under 5, because a larger one can be hidden too", () => {
    expect(formatCount(null, true)).toBe("Hidden");
  });

  it("tells a zero, a count and a missing count apart", () => {
    expect(formatCount(0)).toBe("0");
    expect(formatCount(1234)).toBe("1,234");
    expect(formatCount(null)).toBe("Not counted yet");
  });
});
