import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Happening soon (B3): a student who lands on the Clubs home sees this week's events with their
 * pictures, and taps straight into one. The row is hidden while it loads, when no event is coming
 * up, and while the club search or a category filter is set.
 */

const ROVER = "Autonomous Rover Showcase";
const AI_TALK = "Future of AI in Space Robotics";

/**
 * Whether a request is the Clubs home's list of this week's events, which carries a `from` bound.
 *
 * @param url - The requested URL.
 * @returns True for that request only.
 */
function isThisWeekRequest(url: URL): boolean {
  return url.pathname === "/api/v1/events/" && url.searchParams.has("from");
}

test.describe("happening soon", () => {
  // Going to an event and searching change nothing here, but another spec may have, so start clean.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a learner sees this week's events on the Clubs home, with their status", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/");

    const rail = page.getByRole("region", { name: "Happening soon" });
    await expect(rail.getByRole("heading", { level: 2, name: "Happening soon" })).toBeVisible();
    const cards = rail.getByRole("list", { name: "Happening soon" }).getByRole("link");
    await expect(cards.filter({ hasText: ROVER })).toContainText("You're going");
    await expect(cards.filter({ hasText: AI_TALK })).toBeVisible();
    await expect(rail.getByRole("link", { name: "See all events" })).toHaveAttribute(
      "href",
      "/events",
    );

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(results.violations).toEqual([]);
  });

  test("tapping a card opens its event page", async ({ page }) => {
    await signInAs(page, "Learner", "/");

    await page
      .getByRole("region", { name: "Happening soon" })
      .getByRole("link")
      .filter({ hasText: ROVER })
      .click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { level: 1, name: ROVER })).toBeVisible();
  });

  test("typing in the club search hides the row", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    const rail = page.getByRole("region", { name: "Happening soon" });
    await expect(rail).toBeVisible();

    await page.getByRole("textbox", { name: "Search clubs" }).fill("robot");

    await expect(rail).toHaveCount(0);
  });

  test("choosing a category hides the row", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    const rail = page.getByRole("region", { name: "Happening soon" });
    await expect(rail).toBeVisible();

    await page.getByRole("combobox", { name: "Category" }).selectOption({ index: 1 });

    await expect(rail).toHaveCount(0);
  });

  test("the rail stays hidden while this week's events load, then appears", async ({ page }) => {
    let release: () => void = () => undefined;
    const released = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(isThisWeekRequest, async (route) => {
      await released;
      await route.continue();
    });
    const requested = page.waitForRequest((request) => isThisWeekRequest(new URL(request.url())));

    await signInAs(page, "Learner", "/");
    await requested;
    await expect(page.getByRole("heading", { level: 1, name: "Clubs" })).toBeVisible();
    // The answer is still held, so the rail is loading: it shows nothing, not even a placeholder.
    await expect(page.getByRole("region", { name: "Happening soon" })).toHaveCount(0);
    await expect(page.getByText("Loading events")).toHaveCount(0);

    release();
    await expect(page.getByRole("region", { name: "Happening soon" })).toBeVisible();
  });

  test("the rail is hidden when no event is coming up this week", async ({ page }) => {
    await page.route(isThisWeekRequest, (route) =>
      route.fulfill({ json: { count: 0, next: null, previous: null, results: [] } }),
    );
    const answered = page.waitForResponse((response) => isThisWeekRequest(new URL(response.url())));

    await signInAs(page, "Learner", "/");
    await answered;
    await expect(page.getByRole("heading", { level: 1, name: "Clubs" })).toBeVisible();
    // Let the empty answer reach the page before asserting that nothing shows.
    await page.waitForLoadState("networkidle");
    await expect(page.getByRole("region", { name: "Happening soon" })).toHaveCount(0);
  });
});
