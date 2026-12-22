import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData, runManage } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Setup health: staff follow the banner on the home page to the setup page, test the connections
 * to the LMS and tick a manual item. The seeded sign-in provider names a secret that the e2e
 * backend does not have, so one check always fails and the banner shows.
 */

/**
 * Fails the test when the page has serious or critical WCAG A/AA violations.
 *
 * @param page - Browser page to audit in its current state.
 * @param screen - Human-readable name used in the failure message.
 */
async function expectNoSeriousViolations(page: Page, screen: string) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  const serious = results.violations.filter(
    (violation) => violation.impact === "critical" || violation.impact === "serious",
  );
  expect(
    serious,
    `Accessibility violations on ${screen}: ${JSON.stringify(serious, null, 2)}`,
  ).toEqual([]);
}

test.describe("setup health", () => {
  // The connection test and the ticked item are stored, so each test reseeds.
  test.beforeEach(() => {
    reseedDemoData();
  });
  test.afterEach(() => {
    reseedDemoData();
  });

  test("staff follow the banner, test the connections and tick an item", async ({ page }) => {
    await signInAs(page, "Admin", "/");
    await page.getByRole("link", { name: "See what to fix" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Setup health" })).toBeVisible();
    const attention = page.getByRole("region", { name: "Needs attention" });
    await expect(attention.getByText("Problem").first()).toBeVisible();

    await page.getByRole("button", { name: "Check connections" }).click();
    await expect(page.getByText("Checking. This can take a minute.")).toBeVisible();
    // The check is a background job. The e2e backend has no running worker, so run one pass.
    runManage("engage_worker --once");
    await expect(page.getByText(/^Last checked/)).toBeVisible({ timeout: 15_000 });

    await page.getByRole("button", { name: "Check connections" }).click();
    await expect(page.getByRole("alert")).toContainText("Try again in");

    await page.getByRole("button", { name: /^Mark as done: Backups/ }).click();
    const dialog = page.getByRole("dialog", { name: "Mark as done" });
    await dialog.getByLabel("Note").fill("Nightly dump, tested in May");
    await dialog.getByRole("button", { name: "Mark as done" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByText(/Marked by .* Nightly dump, tested in May/)).toBeVisible();
    await page.getByRole("button", { name: /^Undo: Backups/ }).click();
    await expect(page.getByRole("button", { name: /^Mark as done: Backups/ })).toBeVisible();
  });

  test("the page fits a phone and is accessible, and a learner cannot open it", async ({
    page,
  }) => {
    await signInAs(page, "Admin", "/manage/setup");
    await expect(page.getByRole("region", { name: "First-run checklist" })).toBeVisible();

    await page.setViewportSize({ width: 375, height: 800 });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "the setup page should not scroll sideways at 375px").toBeLessThanOrEqual(0);
    await expectNoSeriousViolations(page, "setup health at 375px");
    await page.setViewportSize({ width: 1280, height: 900 });
    await expectNoSeriousViolations(page, "setup health at 1280px");

    await page.context().clearCookies();
    await signInAs(page, "Learner", "/manage/setup");
    await expect(page.getByRole("heading", { name: "Staff access required" })).toBeVisible();
  });
});
