import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Happening soon (B3): a student who lands on the Clubs home sees this week's events with their
 * pictures, and taps straight into one. Typing in the club search hides the row.
 */

const ROVER = "Autonomous Rover Showcase";
const AI_TALK = "Future of AI in Space Robotics";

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
});
