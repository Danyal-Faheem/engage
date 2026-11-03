import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Events list (plan 4.2): a Next up strip for the student's soonest RSVP, in-page tabs with
 * keyboard support, date-grouped rows with status labels and one action each, and plain empty
 * and error states. The seed gives the learner an RSVP to the Autonomous Rover Showcase (check-in
 * window open) and an attended past workshop; "Future of AI in Space Robotics" is two days out.
 */

const ROVER = "Autonomous Rover Showcase";
const FUTURE = "Future of AI in Space Robotics";
const PAST = "ROS2 Navigation Workshop";

/**
 * Finds one event's row in the date-grouped list.
 *
 * @param page - Page showing the events list.
 * @param title - Event title.
 * @returns Locator for the row's list item.
 */
function eventRow(page: Page, title: string) {
  return page.getByRole("tabpanel").getByRole("listitem").filter({ hasText: title });
}

test.describe("events list", () => {
  // RSVPs change the seeded registrations, so every test starts from the seeded facts.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a registered student sees a Next up strip and a going row with Check in", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/events");

    const strip = page.getByRole("region", { name: "Next up" });
    await expect(strip).toBeVisible();
    await expect(strip.getByRole("link", { name: new RegExp(ROVER) })).toBeVisible();

    const row = eventRow(page, ROVER);
    await expect(row.getByText("You're going", { exact: true })).toBeVisible();
    await expect(row.getByRole("button", { name: /^Check in for/ })).toBeEnabled();
    // One filled action per row: RSVP is not offered to someone already registered.
    await expect(row.getByRole("button", { name: /^RSVP/ })).toHaveCount(0);
    await expect(row.getByRole("button", { name: /^Cancel RSVP/ })).toBeVisible();
  });

  test("a student with no upcoming RSVP sees no Next up strip", async ({ page }) => {
    await signInAs(page, "Officer", "/events");
    await expect(eventRow(page, FUTURE)).toBeVisible();
    await expect(page.getByRole("region", { name: "Next up" })).toHaveCount(0);
  });

  test("rows are grouped under date headings with time, place and a going count", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/events");

    const future = eventRow(page, FUTURE);
    await expect(future).toBeVisible();
    await expect(future.getByText("0 of 100 going")).toBeVisible();
    await expect(future.getByRole("button", { name: /^RSVP/ })).toBeVisible();
    // Time range names the zone once; the place follows.
    await expect(future).toContainText(/\d{1,2}:\d{2}(?:–\d{1,2}:\d{2})? [AP]M UTC/);
    await expect(future).toContainText("Auditorium B");

    const headings = page.getByRole("tabpanel").getByRole("heading", { level: 2 });
    const labels = await headings.allTextContents();
    expect(labels.length).toBeGreaterThan(0);
    for (const label of labels) {
      expect(label).toMatch(/^[A-Z][a-z]{2} \d{1,2} [A-Z][a-z]+( \d{4})?$/);
    }
  });

  test("RSVP shows You're going and a disabled Check in with the reason", async ({ page }) => {
    await signInAs(page, "Learner", "/events");

    const row = eventRow(page, FUTURE);
    await row.getByRole("button", { name: /^RSVP/ }).click();

    await expect(row.getByText("You're going", { exact: true })).toBeVisible();
    const checkIn = row.getByRole("button", { name: /^Check in for/ });
    await expect(checkIn).toBeDisabled();
    await expect(row.getByText(/^Check-in opens \d{1,2}:\d{2} [AP]M$/)).toBeVisible();
  });

  test("a past event the student attended shows Checked in", async ({ page }) => {
    await signInAs(page, "Learner", "/events?tab=past");
    const row = eventRow(page, PAST);
    await expect(row.getByText("Checked in", { exact: true })).toBeVisible();
    await expect(row.getByRole("button")).toHaveCount(0);
  });
});

test.describe("events tabs", () => {
  test("arrow keys, Home and End move between tabs with a roving tab stop", async ({ page }) => {
    await signInAs(page, "Learner", "/events");
    const upcoming = page.getByRole("tab", { name: "Upcoming", exact: true });
    const mine = page.getByRole("tab", { name: "My RSVPs", exact: true });
    const past = page.getByRole("tab", { name: "Past", exact: true });
    await expect(page.getByRole("tablist", { name: "Events" })).toBeVisible();

    await expect(upcoming).toHaveAttribute("aria-selected", "true");
    await expect(upcoming).toHaveAttribute("tabindex", "0");
    await expect(mine).toHaveAttribute("tabindex", "-1");

    await upcoming.focus();
    await page.keyboard.press("ArrowRight");
    await expect(mine).toBeFocused();
    await expect(mine).toHaveAttribute("aria-selected", "true");
    await expect(page).toHaveURL(/[?&]tab=mine/);

    await page.keyboard.press("ArrowRight");
    await expect(past).toBeFocused();
    await expect(past).toHaveAttribute("aria-selected", "true");

    // Wraps around at the end, then Home and End jump to the ends.
    await page.keyboard.press("ArrowRight");
    await expect(upcoming).toBeFocused();
    await page.keyboard.press("End");
    await expect(past).toBeFocused();
    await page.keyboard.press("Home");
    await expect(upcoming).toBeFocused();
    await expect(page).not.toHaveURL(/tab=/);
    await expect(upcoming).toHaveAttribute("aria-selected", "true");
    await expect(upcoming).toHaveAttribute("tabindex", "0");
    await expect(page.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", /tab-upcoming$/);

    // Tab leaves the tablist for the panel it controls.
    await page.keyboard.press("Tab");
    await expect(page.getByRole("tabpanel")).toBeFocused();
  });

  test("the tab in the address is selected on load", async ({ page }) => {
    await signInAs(page, "Learner", "/events?tab=mine");
    await expect(page.getByRole("tab", { name: "My RSVPs", exact: true })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(eventRow(page, ROVER)).toBeVisible();
  });
});

test.describe("events list states", () => {
  const isEvents = (url: URL): boolean => url.pathname === "/api/v1/events/";

  test("an empty tab explains what is empty and what to do", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    const empty = (route: Route): Promise<void> =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ count: 0, next: null, previous: null, results: [] }),
      });
    await page.route(isEvents, empty);
    await page.goto("/events?tab=mine");

    await expect(page.getByText("No RSVPs yet")).toBeVisible();
    await page.getByRole("button", { name: "Browse upcoming events" }).click();
    await expect(page.getByText("No upcoming events")).toBeVisible();
    await expect(
      page.getByText("Events from your clubs appear here once they are published."),
    ).toBeVisible();
  });

  test("a failed load says what to do and Retry recovers", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    const fail = (route: Route): Promise<void> => route.fulfill({ status: 500, body: "{}" });
    await page.route(isEvents, fail);
    await page.goto("/events");

    await expect(
      page.getByText("Events could not be loaded. Check your connection and try again."),
    ).toBeVisible();

    await page.unroute(isEvents, fail);
    await page.getByRole("button", { name: "Retry" }).click();
    await expect(eventRow(page, FUTURE)).toBeVisible();
  });

  test("the events list has no serious accessibility violations", async ({ page }) => {
    await signInAs(page, "Learner", "/events");
    await expect(eventRow(page, ROVER)).toBeVisible();
    await page.waitForLoadState("networkidle");

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
  });
});
