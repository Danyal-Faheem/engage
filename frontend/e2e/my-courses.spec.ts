import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { COHORT_SPACE_NAME, COURSE_SPACE_NAME } from "./support/lti";

/*
 * "Your courses" on My Involvement (plan 6.13), backed by the seeded course: the learner is enrolled
 * in the course and its cohort, so both spaces and the mirrored course data come from real rows.
 */

const RECOMMENDATION_SWITCH = "Count me in course recommendations";

/**
 * Signs in as the seeded learner and opens My Involvement.
 *
 * @param page - Page to sign in on.
 */
async function openInvolvementAsLearner(page: Page): Promise<void> {
  await page.goto("/login?next=/me");
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Learner" }).click();
  await expect(page.getByRole("heading", { name: "Your courses" })).toBeVisible();
}

test.describe("my involvement: your courses", () => {
  test("the course and its cohort are listed under Your courses with the course badge", async ({
    page,
  }) => {
    await openInvolvementAsLearner(page);

    const section = page.getByRole("region", { name: "Your courses" });
    await expect(section.getByRole("heading", { name: COURSE_SPACE_NAME })).toBeVisible();
    await expect(section.getByRole("heading", { name: COHORT_SPACE_NAME })).toBeVisible();
    await expect(section.getByText("Course space", { exact: true })).toHaveCount(2);
    await expect(section.getByText("2 spaces", { exact: true })).toBeVisible();
  });

  test("the course data disclosure lists what Engage mirrors, without personal fields", async ({
    page,
  }) => {
    await openInvolvementAsLearner(page);

    await page.getByText("Course data Engage holds", { exact: true }).click();
    await expect(
      page.getByText("It does not keep your email address, name, grades or progress."),
    ).toBeVisible();
    // The course title also heads the space card, so the disclosure is checked inside its group.
    const mirrored = page.getByRole("group").filter({ hasText: "Cohort A (cohort)" });
    await expect(mirrored.getByText(COURSE_SPACE_NAME, { exact: true })).toBeVisible();
    await expect(mirrored.getByText("Cohort A (cohort)", { exact: true })).toBeVisible();
  });

  test.describe("the course-signal switch", () => {
    // The switch changes the learner's preference, which other specs read, so it is reseeded.
    test.afterEach(() => {
      reseedDemoData();
    });

    test("saves its state and survives a reload", async ({ page }) => {
      await openInvolvementAsLearner(page);

      const toggle = page.getByRole("switch", { name: RECOMMENDATION_SWITCH });
      await expect(toggle).toHaveAttribute("aria-checked", "true");

      const saved = page.waitForResponse(
        (response) =>
          response.url().includes("/api/v1/me/preferences/") &&
          response.request().method() === "PATCH" &&
          response.ok(),
      );
      await toggle.click();
      await saved;
      await expect(toggle).toHaveAttribute("aria-checked", "false");

      await page.reload();
      await expect(page.getByRole("switch", { name: RECOMMENDATION_SWITCH })).toHaveAttribute(
        "aria-checked",
        "false",
      );
    });
  });

  test("My Involvement with course spaces has no serious accessibility violations", async ({
    page,
  }) => {
    await openInvolvementAsLearner(page);

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
  });
});
