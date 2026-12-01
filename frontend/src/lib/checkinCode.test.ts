import { describe, expect, it } from "vitest";
import {
  buildCheckInUrl,
  countdownFraction,
  formatCheckInCode,
  MIN_REFRESH_MS,
  normaliseCheckInCode,
  refreshDelayMs,
  secondsLeft,
} from "./checkinCode";

describe("normaliseCheckInCode", () => {
  it("accepts a canonical code and tolerates case, spaces and hyphens", () => {
    expect(normaliseCheckInCode("ABCD2345")).toBe("ABCD2345");
    expect(normaliseCheckInCode("abcd2345")).toBe("ABCD2345");
    expect(normaliseCheckInCode(" ABCD 2345 ")).toBe("ABCD2345");
    expect(normaliseCheckInCode("abcd-2345")).toBe("ABCD2345");
  });

  it("rejects anything that cannot be a room code", () => {
    expect(normaliseCheckInCode(null)).toBe("");
    expect(normaliseCheckInCode("")).toBe("");
    expect(normaliseCheckInCode("ABCD234")).toBe("");
    expect(normaliseCheckInCode("ABCD23456")).toBe("");
    expect(normaliseCheckInCode("ABCD2340")).toBe("");
    expect(normaliseCheckInCode("ABCD234!")).toBe("");
  });
});

describe("formatCheckInCode", () => {
  it("splits a full code into two halves", () => {
    expect(formatCheckInCode("ABCD2345")).toBe("ABCD 2345");
  });

  it("leaves a partial code untouched", () => {
    expect(formatCheckInCode("ABC")).toBe("ABC");
  });
});

describe("buildCheckInUrl", () => {
  it("builds the event check-in URL with the code as a query parameter", () => {
    expect(buildCheckInUrl("https://engage.example.edu", "e-1", "ABCD2345")).toBe(
      "https://engage.example.edu/events/e-1/check-in?code=ABCD2345",
    );
  });

  it("encodes values that would otherwise change the URL structure", () => {
    expect(buildCheckInUrl("https://engage.example.edu", "a/b", "AB&CD")).toBe(
      "https://engage.example.edu/events/a%2Fb/check-in?code=AB%26CD",
    );
  });
});

describe("refreshDelayMs", () => {
  it("waits until just after the current window ends", () => {
    expect(refreshDelayMs(23)).toBe(23_250);
  });

  it("never asks again sooner than the minimum, even at a window edge", () => {
    expect(refreshDelayMs(0)).toBe(MIN_REFRESH_MS);
    expect(refreshDelayMs(-3)).toBe(MIN_REFRESH_MS);
  });
});

describe("secondsLeft", () => {
  const fetchedAt = 1_000_000;

  it("counts down from the server's answer on this device's clock", () => {
    expect(secondsLeft(23, fetchedAt, fetchedAt)).toBe(23);
    expect(secondsLeft(23, fetchedAt, fetchedAt + 1_000)).toBe(22);
    expect(secondsLeft(23, fetchedAt, fetchedAt + 22_500)).toBe(1);
  });

  it("stops at zero and never goes negative", () => {
    expect(secondsLeft(5, fetchedAt, fetchedAt + 60_000)).toBe(0);
  });

  it("treats a clock that moved backwards as no time passed", () => {
    expect(secondsLeft(10, fetchedAt, fetchedAt - 5_000)).toBe(10);
  });
});

describe("countdownFraction", () => {
  it("fills the ring in proportion to the seconds left", () => {
    expect(countdownFraction(30)).toBe(1);
    expect(countdownFraction(15)).toBe(0.5);
    expect(countdownFraction(0)).toBe(0);
  });

  it("clamps out-of-range values", () => {
    expect(countdownFraction(99)).toBe(1);
    expect(countdownFraction(-1)).toBe(0);
  });
});
