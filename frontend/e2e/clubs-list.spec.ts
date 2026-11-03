import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Club directory as a list (plan 4.1): status labels are visible text, the Join action appears
 * only where the student can join, search and category filter the list, and a failed load says
 * what to do.
 */

const ROBOTICS = "Robotics & Autonomous Systems Society";
const CULINARY = "Campus Culinary & Fermentation Guild";

/**
 * Finds one club's row in the directory list.
 *
 * @param page - Page showing the directory.
 * @param name - Club name.
 * @returns Locator for the row's list item.
 */
function clubRow(page: Page, name: string) {
  return page
    .getByRole("list", { name: "Clubs", exact: true })
    .getByRole("listitem")
    .filter({ hasText: name });
}

test.describe("club directory list", () => {
  // Joining changes the seeded memberships, so every test starts from the seeded facts.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a club the student can join offers one Join club action and no status", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/");
    const row = clubRow(page, ROBOTICS);
    await expect(row).toBeVisible();
    await expect(row.getByRole("button", { name: /^Join club/ })).toBeVisible();
    await expect(row.getByText("Member", { exact: true })).toHaveCount(0);
    await expect(row.getByText("Request pending", { exact: true })).toHaveCount(0);
    // Category and member count are one meta line under the title.
    await expect(row).toContainText(/Engineering & Tech · \d+ members?/);
  });

  test("a member sees the Member label as text and no Join action", async ({ page }) => {
    await signInAs(page, "Officer", "/");
    const row = clubRow(page, ROBOTICS);
    await expect(row.getByText("Member", { exact: true })).toBeVisible();
    await expect(row.getByRole("button")).toHaveCount(0);
  });

  test("joining an open club shows Member, and an approval club shows Request pending", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/");

    const robotics = clubRow(page, ROBOTICS);
    await robotics.getByRole("button", { name: /^Join club/ }).click();
    await expect(robotics.getByText("Member", { exact: true })).toBeVisible();
    await expect(robotics.getByRole("button")).toHaveCount(0);

    const culinary = clubRow(page, CULINARY);
    await culinary.getByRole("button", { name: /^Join club/ }).click();
    await expect(culinary.getByText("Request pending", { exact: true })).toBeVisible();
    await expect(culinary.getByRole("button")).toHaveCount(0);
  });

  test("search filters the list and clears", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    const search = page.getByRole("search").getByRole("textbox", { name: "Search clubs" });
    await expect(search).toHaveCSS("font-size", "16px");

    await search.fill("culinary");
    await expect(clubRow(page, CULINARY)).toBeVisible();
    await expect(clubRow(page, ROBOTICS)).toHaveCount(0);

    await page.getByRole("button", { name: "Clear" }).click();
    await expect(clubRow(page, ROBOTICS)).toBeVisible();
  });

  test("an empty search explains itself and offers to clear it", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    await page.getByRole("textbox", { name: "Search clubs" }).fill("zzzz no such club");
    await expect(page.getByText("No clubs match")).toBeVisible();
    await page.getByRole("button", { name: "Clear search and filter" }).click();
    await expect(clubRow(page, ROBOTICS)).toBeVisible();
  });

  test("a failed load says what to do and Retry recovers", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    const isDirectory = (url: URL): boolean => url.pathname === "/api/v1/organizations/";
    const fail = (route: Route): Promise<void> => route.fulfill({ status: 500, body: "{}" });
    await page.route(isDirectory, fail);
    await page.reload();

    await expect(
      page.getByText("Clubs could not be loaded. Check your connection and try again."),
    ).toBeVisible();

    await page.unroute(isDirectory, fail);
    await page.getByRole("button", { name: "Retry" }).click();
    await expect(clubRow(page, ROBOTICS)).toBeVisible();
  });

  test("the directory list has no serious accessibility violations", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    await expect(clubRow(page, ROBOTICS)).toBeVisible();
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
