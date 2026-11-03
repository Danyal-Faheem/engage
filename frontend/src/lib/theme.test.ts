import { describe, expect, it } from "vitest";
import {
  contrastRatio,
  darkenOklch,
  deriveBrandColours,
  ensureContrast,
  lightenOklch,
  pickOnColour,
  TEXT_CONTRAST,
} from "./theme";

describe("contrastRatio", () => {
  it("is 21 for black on white and 1 for identical colours", () => {
    expect(contrastRatio("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrastRatio("#1d5fa6", "#1d5fa6")).toBeCloseTo(1, 5);
  });

  it("matches the ratios recorded in the plan (primary on white 6.48)", () => {
    expect(contrastRatio("#1d5fa6", "#ffffff")).toBeCloseTo(6.48, 1);
  });

  it("rejects malformed colours", () => {
    expect(() => contrastRatio("blue", "#ffffff")).toThrow();
  });
});

describe("OKLCH helpers", () => {
  it("darkens and lightens without leaving the gamut", () => {
    expect(contrastRatio(darkenOklch("#2b7abc", 0.2), "#ffffff")).toBeGreaterThan(
      contrastRatio("#2b7abc", "#ffffff"),
    );
    expect(contrastRatio(lightenOklch("#1d5fa6", 0.4), "#000000")).toBeGreaterThan(
      contrastRatio("#1d5fa6", "#000000"),
    );
  });

  it("returns the colour untouched when it already passes", () => {
    expect(ensureContrast("#0b5cad", "#ffffff", TEXT_CONTRAST, "darken")).toBe("#0b5cad");
  });

  it("darkens a light brand colour until it is readable as link text", () => {
    const link = ensureContrast("#f2c14e", "#ffffff", TEXT_CONTRAST, "darken");
    expect(contrastRatio(link, "#ffffff")).toBeGreaterThanOrEqual(TEXT_CONTRAST);
  });
});

describe("pickOnColour", () => {
  it("uses white on dark brands and near-black on light ones", () => {
    expect(pickOnColour("#15376d").colour).toBe("#FFFFFF");
    expect(pickOnColour("#f2c14e").colour).not.toBe("#FFFFFF");
    expect(pickOnColour("#f2c14e").passes).toBe(true);
  });
});

describe("deriveBrandColours", () => {
  it("does not lighten a passing brand colour for its link", () => {
    const derived = deriveBrandColours("#2b7abc");
    expect(contrastRatio(derived.link, "#ffffff")).toBeGreaterThanOrEqual(TEXT_CONTRAST);
    expect(derived.warnings).toEqual([]);
  });
});
