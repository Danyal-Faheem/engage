import { describe, expect, it } from "vitest";
import { qrPath } from "./qr";

describe("qrPath", () => {
  it("draws one unit square per dark module of a version that fits the text", () => {
    const { size, d } = qrPath("https://engage.example.edu/events/e-1/check-in?code=ABCD2345");
    expect(size).toBeGreaterThanOrEqual(21);
    expect(d.startsWith("M")).toBe(true);
    const squares = d.split("M").length - 1;
    expect(squares).toBeGreaterThan(size);
    expect(d).not.toMatch(/NaN|undefined/);
  });

  it("is deterministic for the same text", () => {
    expect(qrPath("ABCD2345")).toEqual(qrPath("ABCD2345"));
  });

  it("fails loudly for text too long to encode", () => {
    expect(() => qrPath("x".repeat(5_000))).toThrow();
  });
});
