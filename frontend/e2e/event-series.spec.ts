import { expect, type Page, test } from "@playwright/test";
import { upcomingTuesday } from "./support/dates";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Repeating events (C2). An officer creates a weekly series from the event form, sees its four
 * dates in the events list, and sees the series summary on one of them. Each title is unique to
 * its run, so reruns never find each other's dates.
 */

/** The club the seeded officer runs, which hosts the series these tests create. */
const CLUB_NAME = "Campus Culinary & Fermentation Guild";

/** A first date on a Tuesday, so the summary never depends on the day the test runs. */
const FIRST_DAY = upcomingTuesday();
const FIRST_START = `${FIRST_DAY}T18:00`;
const FIRST_END = `${FIRST_DAY}T19:00`;

/**
 * A title no other run or test uses.
 *
 * @param prefix - Human-readable part of the title.
 * @returns The prefix followed by a time-based suffix.
 */
function uniqueTitle(prefix: string): string {
  return `${prefix} ${Date.now().toString(36)}`;
}

/**
 * Finds the dates of a series in the events list by their title.
 *
 * @param page - Page showing the events list.
 * @param title - Shared title of the series.
 * @returns Locator for the rows whose text includes the title.
 */
function seriesRows(page: Page, title: string) {
  return page.getByRole("tabpanel").getByRole("listitem").filter({ hasText: title });
}

test.describe("repeating events", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "The series spec runs in Chromium.");

  // Every test starts from the seeded facts, as the other event specs do.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer creates a weekly series and sees its dates and summary", async ({ page }) => {
    const title = uniqueTitle("Weekly series");
    await signInAs(page, "Officer", "/manage/events/new");

    await page.getByLabel("Club", { exact: true }).selectOption({ label: CLUB_NAME });
    await page.getByLabel("Title", { exact: true }).fill(title);
    await page.getByLabel("Starts", { exact: true }).fill(FIRST_START);
    await page.getByLabel("Ends", { exact: true }).fill(FIRST_END);
    await page.getByLabel("Repeats", { exact: true }).selectOption("weekly");
    await page.getByLabel("Number of times", { exact: true }).fill("4");
    await page.getByRole("button", { name: "Create event", exact: true }).click();

    // A repeating event goes to the list rather than one date's page.
    await expect(page).toHaveURL(/\/events$/);
    await expect(seriesRows(page, title)).toHaveCount(4);

    const listed = await page.request.get(`/api/v1/events/?search=${encodeURIComponent(title)}`);
    expect(listed.ok()).toBe(true);
    const body = (await listed.json()) as { results?: { id: string; starts_at: string }[] };
    const dates = body.results ?? [];
    expect(dates).toHaveLength(4);
    const first = [...dates].sort((a, b) => a.starts_at.localeCompare(b.starts_at))[0];
    expect(first).toBeDefined();

    await page.goto(`/events/${first?.id}`);
    await expect(
      page.getByText("Part of a series: Every Tuesday, 6–7 pm", { exact: true }).filter({
        visible: true,
      }),
    ).toBeVisible();
  });
});
