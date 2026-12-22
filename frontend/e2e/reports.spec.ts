import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { runManage } from "./support/demo";
import { COURSE_SPACE_NAME, launchCourseAsInstructor, launchCourseAsLearner } from "./support/lti";

/**
 * Signs in through the fake OAuth provider as one of the seeded personas.
 *
 * @param page - Browser page to drive.
 * @param persona - Seeded user button label suffix.
 * @param next - Path the app should return to after sign-in.
 */
async function signInAs(page: Page, persona: "Learner" | "Officer" | "Admin", next: string) {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("link", { name: /Sign in with Campus edX/i }).click();
  await page.getByRole("button", { name: `Sign In as ${persona}` }).click();
}

/**
 * Fails the test when the page has serious or critical WCAG A/AA violations. Running transitions
 * finish first: axe reads colours, and a scan taken while the colour scheme changes sees a mix of
 * the light and dark tokens.
 *
 * @param page - Browser page to audit in its current state.
 * @param screen - Human-readable name used in the failure message.
 */
async function expectNoSeriousViolations(page: Page, screen: string) {
  await page.evaluate(() =>
    Promise.all(document.getAnimations().map((a) => a.finished.catch(() => undefined))),
  );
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
 * Returns the inclusive date range the rollup backfill covers: the last 90 complete days.
 *
 * @returns The first and last day as YYYY-MM-DD.
 */
function recentRange(): { from: string; to: string } {
  const to = new Date();
  to.setUTCDate(to.getUTCDate() - 1);
  const from = new Date(to);
  from.setUTCDate(from.getUTCDate() - 89);
  const iso = (day: Date) => day.toISOString().slice(0, 10);
  return { from: iso(from), to: iso(to) };
}

test.beforeAll(() => {
  const range = recentRange();
  runManage(`engage_rollup_stats --from ${range.from} --to ${range.to}`);
});

test.describe("analytics reports", () => {
  test("staff read the campus report at phone and desktop widths", async ({ page }) => {
    await signInAs(page, "Admin", "/manage/reports");
    await expect(page.getByRole("heading", { level: 1, name: "Reports" })).toBeVisible();
    await expect(page.getByText(/events by category are exact/)).toBeVisible();
    await expect(page.getByText(/hides counts of 1 to 4/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Last 90 days" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    await page.getByRole("button", { name: "Last 90 days" }).click();
    await expect(page.getByRole("button", { name: "Last 90 days" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect(page.getByRole("img", { name: /Check-ins per/ })).toBeVisible();
    await expect(page.getByRole("img", { name: "Events by category" })).toBeVisible();
    await expect(page.getByRole("table", { name: /Figures by/ })).toBeVisible();

    await page.setViewportSize({ width: 375, height: 800 });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, "the report should not scroll sideways at 375px").toBeLessThanOrEqual(0);
    await expectNoSeriousViolations(page, "staff reports at 375px");

    await page.setViewportSize({ width: 1280, height: 900 });
    await expectNoSeriousViolations(page, "staff reports at 1280px");
  });

  test("staff download the daily figures as CSV", async ({ page }) => {
    await signInAs(page, "Admin", "/manage/reports");
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Daily figures (CSV)" }).click();
    expect((await download).suggestedFilename()).toMatch(
      /^campus-series-\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}\.csv$/,
    );
  });

  test("an officer reads their club's report and a learner does not", async ({ page }) => {
    await signInAs(page, "Officer", "/clubs/robotics-society/reports");
    await expect(page.getByRole("heading", { level: 1, name: /Reports for/ })).toBeVisible();
    await expect(page.getByRole("img", { name: /Club members per/ })).toBeVisible();
    await expect(page.getByRole("table", { name: "Attendance per event" })).toBeVisible();
    await expectNoSeriousViolations(page, "club reports for an officer");

    await page.context().clearCookies();
    await signInAs(page, "Learner", "/clubs/robotics-society/reports");
    await expect(page.getByRole("heading", { name: "Officer access required" })).toBeVisible();
  });

  test("the instructor reads the course space's report and a learner does not", async ({
    browser,
  }, testInfo) => {
    const context = await browser.newContext();
    const page = await launchCourseAsInstructor(context);
    await page.getByRole("link", { name: "Open space" }).click();
    await page.getByRole("button", { name: "Manage club" }).click();
    await page.getByRole("menuitem", { name: "Reports" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: `Course space report for ${COURSE_SPACE_NAME}` }),
    ).toBeVisible();
    await expect(page.getByText(/not counted, so figures can be lower/)).toBeVisible();
    await expect(page.getByRole("img", { name: /People in this space per/ })).toBeVisible();
    await expect(page.getByRole("table", { name: "Attendance per event" })).toBeVisible();

    for (const width of [375, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, `the report should not scroll sideways at ${width}px`).toBeLessThanOrEqual(
        0,
      );
      for (const colorScheme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme });
        await expectNoSeriousViolations(page, `course report at ${width}px, ${colorScheme}`);
        await page.screenshot({
          path: testInfo.outputPath(`course-report-${width}-${colorScheme}.png`),
          fullPage: true,
        });
      }
    }

    const reportPath = new URL(page.url()).pathname.replace(/^\/c\/[^/]+/, "");
    await context.close();

    const learnerContext = await browser.newContext();
    const learner = await launchCourseAsLearner(learnerContext);
    await learner.goto(reportPath);
    await expect(learner.getByRole("heading", { name: "Officer access required" })).toBeVisible();
    await expect(learner.getByText(/Only officers of this course space/)).toBeVisible();
    await learnerContext.close();
  });
});
