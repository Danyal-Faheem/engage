import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import {
  COURSE_EVENT_NAME,
  COURSE_SPACE_NAME,
  launchCourseAsLearner,
  launchUnmirroredCourseAsLearner,
} from "./support/lti";

/*
 * Course context home (plan 6.13), reached through a real LTI launch from the test platform. The
 * launch validates a signed id_token, so the session carries a real LaunchGrant for the context.
 */

test.describe("course context home", () => {
  test("a linked course space leads the context with its next event", async ({ browser }) => {
    const context = await browser.newContext();
    const tab = await launchCourseAsLearner(context);

    const hero = tab.getByRole("region", { name: COURSE_SPACE_NAME });
    await expect(hero).toBeVisible();
    await expect(hero.getByText("Course space", { exact: true })).toBeVisible();
    // The course has one upcoming event in the seed, so it is the next one.
    await expect(
      hero.getByRole("link", { name: new RegExp(`^Next: ${COURSE_EVENT_NAME}`) }),
    ).toBeVisible();
    await expect(hero.getByRole("link", { name: "Open space" })).toHaveAttribute(
      "href",
      /\/c\/[0-9a-f-]{36}\/clubs\/[^/]+$/,
    );
    await context.close();
  });

  test("a course without a mirrored course space shows the plain directory", async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const tab = await launchUnmirroredCourseAsLearner(context);

    await expect(
      tab.getByRole("heading", { level: 1, name: "Discover Campus Clubs" }),
    ).toBeVisible();
    await expect(tab.getByRole("region", { name: COURSE_SPACE_NAME })).toHaveCount(0);
    await expect(tab.getByRole("link", { name: "Open space" })).toHaveCount(0);
    await context.close();
  });

  test("the course context home with its space has no serious accessibility violations", async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const tab = await launchCourseAsLearner(context);
    await expect(tab.getByRole("region", { name: COURSE_SPACE_NAME })).toBeVisible();
    await tab.waitForLoadState("networkidle");

    const results = await new AxeBuilder({ page: tab })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
    await context.close();
  });
});
