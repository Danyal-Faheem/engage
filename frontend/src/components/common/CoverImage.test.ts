import { describe, expect, it } from "vitest";
import { coverImageToShow } from "./CoverImage";

describe("coverImageToShow", () => {
  it("draws the picture while it has not failed", () => {
    expect(coverImageToShow("/media/a.webp", null)).toBe("/media/a.webp");
  });

  it("falls back to the tile once that exact picture failed to load", () => {
    expect(coverImageToShow("/media/a.webp", "/media/a.webp")).toBeNull();
  });

  it("tries a different picture again after an earlier one failed", () => {
    expect(coverImageToShow("/media/b.webp", "/media/a.webp")).toBe("/media/b.webp");
  });

  it("draws the fallback when there is no safe picture", () => {
    expect(coverImageToShow(null, null)).toBeNull();
    expect(coverImageToShow(null, "/media/a.webp")).toBeNull();
  });
});
