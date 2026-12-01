import { describe, expect, it } from "vitest";
import { calendarFeedUrl, calendarSubscribeLinks } from "./calendarLinks";

const FEED = "https://engage.example.edu/api/v1/me/calendar.ics?token=abc-DEF_123";

describe("calendarFeedUrl", () => {
  it("resolves the API feed path against the app origin", () => {
    expect(
      calendarFeedUrl("/api/v1/me/calendar.ics?token=abc-DEF_123", "https://engage.example.edu"),
    ).toBe(FEED);
  });
});

describe("calendarSubscribeLinks", () => {
  it("turns the https feed into a webcal link", () => {
    expect(calendarSubscribeLinks(FEED).webcal).toBe(
      "webcal://engage.example.edu/api/v1/me/calendar.ics?token=abc-DEF_123",
    );
  });

  it("keeps a local http origin as webcal", () => {
    expect(
      calendarSubscribeLinks("http://localhost:5173/api/v1/me/calendar.ics?token=t").webcal,
    ).toBe("webcal://localhost:5173/api/v1/me/calendar.ics?token=t");
  });

  it("percent-encodes the webcal address in the Google Calendar link", () => {
    const { google, webcal } = calendarSubscribeLinks(FEED);
    expect(google.startsWith("https://calendar.google.com/calendar/r?cid=")).toBe(true);
    const cid = new URL(google).searchParams.get("cid");
    expect(cid).toBe(webcal);
    expect(google).toContain(encodeURIComponent(webcal));
    expect(google).not.toContain("token=abc");
  });

  it("passes the https feed to Outlook with the token intact and the name Engage", () => {
    const { outlook } = calendarSubscribeLinks(FEED);
    const url = new URL(outlook);
    expect(url.origin + url.pathname).toBe("https://outlook.live.com/calendar/0/addfromweb");
    expect(url.searchParams.get("url")).toBe(FEED);
    expect(url.searchParams.get("name")).toBe("Engage");
    expect(outlook).toContain(encodeURIComponent(FEED));
  });
});
