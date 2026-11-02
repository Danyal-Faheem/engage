import { expect, test } from "@playwright/test";
import {
  formatEventDetailSchedule,
  formatEventSchedule,
  resolveTimeZone,
} from "../src/lib/eventTime";

// Intl separates time and AM/PM with a narrow no-break space; collapse all whitespace.
const squash = (text: string): string => text.replace(/\s+/g, " ");

test.describe("event time formatting", () => {
  test("renders wall-clock times in the event's own zone", () => {
    const schedule = formatEventSchedule(
      "2026-11-02T21:26:00Z",
      "2026-11-03T00:36:00Z",
      "UTC",
      new Date("2026-06-01T00:00:00Z"),
    );
    expect(squash(schedule)).toBe("Mon, Nov 2 · 9:26 PM – 12:36 AM UTC");
  });

  test("judges Today and Tomorrow by the event's calendar day, not the viewer's", () => {
    // 02:00Z on Nov 2 is 6:00 PM on Nov 1 in Los Angeles (PST after the Nov 1 DST change).
    const start = "2026-11-02T02:00:00Z";
    const end = "2026-11-02T05:00:00Z";
    const nowInLosAngelesEvening = new Date("2026-11-01T20:00:00Z");
    expect(
      squash(formatEventSchedule(start, end, "America/Los_Angeles", nowInLosAngelesEvening)),
    ).toBe("Today · 6:00 PM – 9:00 PM PST");
  });

  test("falls back to the viewer's zone for an invalid timezone instead of throwing", () => {
    expect(resolveTimeZone("Not/A_Zone")).toBeUndefined();
    expect(resolveTimeZone("")).toBeUndefined();
    expect(resolveTimeZone(null)).toBeUndefined();
    expect(resolveTimeZone("America/New_York")).toBe("America/New_York");
    const schedule = formatEventSchedule(
      "2026-11-02T21:26:00Z",
      "2026-11-03T00:36:00Z",
      "Not/A_Zone",
      new Date("2026-06-01T00:00:00Z"),
    );
    expect(schedule).toContain("–");
  });

  test("detail schedule names the event's zone", () => {
    expect(
      squash(formatEventDetailSchedule("2026-11-02T21:26:00Z", "2026-11-03T00:36:00Z", "UTC")),
    ).toBe("Monday, November 2, 2026 • 9:26 PM – 12:36 AM UTC");
  });
});

test.describe("event cards with a browser zone different from the event's", () => {
  // The seeded Rover showcase is in UTC; the viewer's browser is in Los Angeles.
  test.use({ timezoneId: "America/Los_Angeles" });

  test("show the event's own zone abbreviation, not the browser's", async ({ page }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    const card = page.locator("article", { hasText: "Autonomous Rover Showcase" });
    await expect(card).toBeVisible();
    await expect(card).toContainText("UTC");
    await expect(card).not.toContainText(/PST|PDT/);
  });
});
