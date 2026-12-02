import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type TestInfo, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Post-event feedback: a learner who checked in rates an event that has ended, then the officer
 * who runs it sees the anonymous summary. The seed's "ROS2 Navigation Workshop" ended five days
 * ago and the learner checked in to it, so the 14-day window is open. The officer is President of
 * the robotics club that hosts it. One response is below the threshold, so no results show yet.
 */

const PAST = "ROS2 Navigation Workshop";

/**
 * Fails when the page has serious or critical WCAG 2.0/2.1 A or AA violations.
 *
 * @param page - Page to audit in its current state.
 * @param screen - Name used in the failure message.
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

/**
 * Saves a screenshot at phone and desktop widths, in light and dark mode, into the test output.
 * Screenshots are kept out of git: they go to the Playwright output folder.
 *
 * @param page - Page to capture in its current state.
 * @param testInfo - The running test, for its output folder.
 * @param name - File name prefix, such as "learner".
 */
async function captureSizes(page: Page, testInfo: TestInfo, name: string) {
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    for (const width of [375, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await page.screenshot({
        path: testInfo.outputPath(`${name}-${width}-${colorScheme}.png`),
        fullPage: true,
      });
    }
  }
  await page.emulateMedia({ colorScheme: "light" });
}

test.describe("event feedback", () => {
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a learner rates an ended event and the officer sees one response", async ({
    page,
  }, testInfo) => {
    await signInAs(page, "Learner", "/events?tab=past");
    await page.getByRole("link", { name: PAST, exact: true }).click();
    const feedback = page.getByRole("heading", { name: "How was it?" });
    await expect(feedback).toBeVisible();
    const eventPath = new URL(page.url()).pathname;

    // The rating is a radio group styled as buttons. Click the visible text, not the hidden input.
    await page.getByText("4 · Very good", { exact: true }).click();
    await expect(page.getByRole("radio", { name: "4 · Very good" })).toBeChecked();
    await page
      .getByLabel("Anything the club should know? (optional)")
      .fill("The Nav2 demo was the highlight.");
    await page.getByRole("button", { name: "Send feedback" }).click();

    await expect(page.getByText("Thanks. Your feedback was sent.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Change it" })).toBeVisible();
    await expectNoSeriousViolations(page, "the learner's event page");
    await captureSizes(page, testInfo, "learner");

    // A new session for the officer, so the learner's cookie does not carry over.
    await page.context().clearCookies();
    await signInAs(page, "Officer", eventPath);

    await expect(page.getByRole("heading", { name: "Feedback", exact: true })).toBeVisible();
    await expect(
      page.getByText("1 response so far. Ratings and comments show once 5 people have answered."),
    ).toBeVisible();
    await expect(page.getByText("The Nav2 demo was the highlight.")).toHaveCount(0);
    await expectNoSeriousViolations(page, "the officer's event page");
    await captureSizes(page, testInfo, "officer");
  });
});
