import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { CLUB_NAME } from "./support/lti";

/*
 * Course-peer recommendations on the club directory (plan 6.9, 6.13). The seeded course has four
 * classmates in the robotics club, which is above the three-peer threshold, so the learner sees a
 * "3+" bucket for it. The officer is not enrolled in the course, so the rail stays hidden.
 *
 * The switch that stops a user counting toward peers only changes what peers see, so it is tested
 * in my-courses (preference saved) and in the backend suite (the opt-out is not counted as a peer).
 */

const RAIL = "Popular with people in your courses";

/**
 * Signs in as a seeded persona and opens the club directory.
 *
 * @param page - Page to sign in on.
 * @param persona - Persona button label suffix, e.g. "Learner".
 */
async function openDirectoryAs(page: Page, persona: "Learner" | "Officer"): Promise<void> {
  await page.goto("/login?next=/");
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: `Sign In as ${persona}` }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Discover Campus Clubs" }),
  ).toBeVisible();
}

test.describe("course peer recommendations", () => {
  test("the robotics club that course peers joined appears with its peer bucket", async ({
    page,
  }) => {
    await openDirectoryAs(page, "Learner");

    const rail = page.getByRole("region", { name: RAIL });
    await expect(rail).toBeVisible();
    await expect(rail.getByText("3+ people in your courses", { exact: true })).toBeVisible();
    await expect(rail.getByRole("link", { name: new RegExp(CLUB_NAME) })).toBeVisible();
  });

  test("a user with no course enrolment sees no rail", async ({ page }) => {
    await openDirectoryAs(page, "Officer");

    await expect(page.getByRole("heading", { name: RAIL })).toHaveCount(0);
    await expect(
      page.getByRole("heading", { level: 1, name: "Discover Campus Clubs" }),
    ).toBeVisible();
  });

  test("the directory with a recommendation rail has no serious accessibility violations", async ({
    page,
  }) => {
    await openDirectoryAs(page, "Learner");
    await expect(page.getByRole("region", { name: RAIL })).toBeVisible();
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
