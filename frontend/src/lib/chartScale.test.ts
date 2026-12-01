import { describe, expect, it } from "vitest";
import { axisTicks, linearScale, linePath, niceMax } from "./chartScale";

describe("linearScale", () => {
  it("maps the domain onto the range, inverted for SVG y axes", () => {
    const y = linearScale([0, 10], [100, 0]);
    expect(y(0)).toBe(100);
    expect(y(10)).toBe(0);
    expect(y(5)).toBe(50);
  });

  it("puts a flat domain in the middle of the range", () => {
    expect(linearScale([4, 4], [100, 0])(4)).toBe(50);
  });
});

describe("niceMax", () => {
  it("rounds up to 1, 2 or 5 times a power of ten, never below 1", () => {
    expect(niceMax(0)).toBe(1);
    expect(niceMax(1)).toBe(1);
    expect(niceMax(3)).toBe(5);
    expect(niceMax(12)).toBe(20);
    expect(niceMax(100)).toBe(100);
    expect(niceMax(101)).toBe(200);
    expect(niceMax(Number.NaN)).toBe(1);
  });
});

describe("axisTicks", () => {
  it("starts at zero, ends at the maximum, and keeps at most five intervals", () => {
    expect(axisTicks(20)).toEqual([0, 5, 10, 15, 20]);
    expect(axisTicks(5)).toEqual([0, 1, 2, 3, 4, 5]);
    expect(axisTicks(1)).toEqual([0, 1]);
    expect(axisTicks(100)).toEqual([0, 20, 40, 60, 80, 100]);
  });
});

describe("linePath", () => {
  it("draws one continuous line when every value is present", () => {
    const path = linePath([
      { x: 0, y: 10 },
      { x: 10, y: 5 },
    ]);
    expect(path).toBe("M0 10 L10 5");
  });

  it("starts a new segment after a missing value instead of dropping to zero", () => {
    const path = linePath([
      { x: 0, y: 10 },
      { x: 10, y: null },
      { x: 20, y: 4 },
    ]);
    expect(path).toBe("M0 10 M20 4");
  });

  it("is empty when no point has a value", () => {
    expect(linePath([{ x: 0, y: null }])).toBe("");
    expect(linePath([])).toBe("");
  });
});
