import { describe, expect, it, vi } from "vitest";
import { sanitizeNextPath } from "./nextPath";

const ORIGIN = "https://engage.example.edu";

describe("sanitizeNextPath", () => {
  it("keeps a plain path on the same origin, with its query and fragment", () => {
    expect(sanitizeNextPath("/", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("/events", ORIGIN)).toBe("/events");
    expect(sanitizeNextPath("/events/abc?tab=list#top", ORIGIN)).toBe("/events/abc?tab=list#top");
  });

  it("falls back to / for a missing or relative destination", () => {
    expect(sanitizeNextPath(null, ORIGIN)).toBe("/");
    expect(sanitizeNextPath("", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("events", ORIGIN)).toBe("/");
  });

  it("refuses other origins, protocol-relative and backslash paths", () => {
    expect(sanitizeNextPath("https://evil.example", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("//evil.example", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("/\\evil.example", ORIGIN)).toBe("/");
  });

  it("refuses the login page", () => {
    expect(sanitizeNextPath("/login", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("/login?next=/events", ORIGIN)).toBe("/");
  });

  it("refuses a tab, which a browser strips before it reads the URL", () => {
    expect(sanitizeNextPath("/\t/evil.example", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("/\t//evil.example", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("/events\t", ORIGIN)).toBe("/");
  });

  it("refuses a newline or carriage return", () => {
    expect(sanitizeNextPath("/\n/evil.example", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("/\r/evil.example", ORIGIN)).toBe("/");
  });

  it("refuses other control characters, including NUL and DEL", () => {
    expect(sanitizeNextPath("/\x00/evil.example", ORIGIN)).toBe("/");
    expect(sanitizeNextPath("/events\x7f", ORIGIN)).toBe("/");
  });

  it("keeps an encoded tab, which stays a path on the same origin", () => {
    expect(sanitizeNextPath("/%09/evil.example", ORIGIN)).toBe("/%09/evil.example");
  });

  it("uses the page origin when none is given", () => {
    vi.stubGlobal("window", { location: { origin: ORIGIN } });
    try {
      expect(sanitizeNextPath("/events")).toBe("/events");
      expect(sanitizeNextPath("/\t/evil.example")).toBe("/");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
