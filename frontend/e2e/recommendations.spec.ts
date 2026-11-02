import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";

/*
 * Course-peer recommendations on the club directory (plan 6.9, 6.13). The threshold that decides
 * what the API returns lives on the backend and needs three or more peers, which the seed does not
 * provide, so the endpoint's answer is mocked here. The screen only renders what it is given.
 */

const RECOMMENDATIONS = /\/api\/v1\/me\/recommendations\/$/;

/**
 * Answers the recommendations endpoint with a fixed list.
 *
 * @param page - Page to route.
 * @param items - Recommendation rows to return.
 */
async function serveRecommendations(page: Page, items: unknown[]): Promise<void> {
  await page.route(RECOMMENDATIONS, async (route: Route) => {
    await route.fulfill({ json: items });
  });
}

const ROBOTICS = {
  id: "1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f",
  slug: "robotics-society",
  name: "Robotics & Autonomous Systems Society",
  category: "engineering_tech",
  logo_url: "",
};

const CULINARY = {
  id: "2d3e4f5a-6b7c-4d8e-9f0a-1b2c3d4e5f6a",
  slug: "culinary-guild",
  name: "Campus Culinary & Fermentation Guild",
  category: "arts_media",
  logo_url: "",
};

/**
 * Signs in as the seeded learner and opens the club directory.
 *
 * @param page - Page to sign in on.
 */
async function openDirectoryAsLearner(page: Page): Promise<void> {
  await page.goto("/login?next=/");
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Learner" }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Discover Campus Clubs" }),
  ).toBeVisible();
}

test.describe("course peer recommendations", () => {
  test("clubs that course peers joined appear with their peer bucket", async ({ page }) => {
    await serveRecommendations(page, [
      { organization: ROBOTICS, peer_bucket: "5+", reason: "course" },
      { organization: CULINARY, peer_bucket: "3+", reason: "course" },
    ]);
    await openDirectoryAsLearner(page);

    const rail = page.getByRole("region", { name: "Popular with people in your courses" });
    await expect(rail).toBeVisible();
    await expect(rail.getByText("5+ people in your courses", { exact: true })).toBeVisible();
    await expect(rail.getByText("3+ people in your courses", { exact: true })).toBeVisible();
    await expect(
      rail.getByRole("link", { name: /Robotics & Autonomous Systems Society/ }),
    ).toBeVisible();
  });

  test("an empty recommendation list renders no rail", async ({ page }) => {
    await serveRecommendations(page, []);
    await openDirectoryAsLearner(page);

    await expect(
      page.getByRole("heading", { name: "Popular with people in your courses" }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("heading", { level: 1, name: "Discover Campus Clubs" }),
    ).toBeVisible();
  });

  test("the directory with a recommendation rail has no serious accessibility violations", async ({
    page,
  }) => {
    await serveRecommendations(page, [
      { organization: ROBOTICS, peer_bucket: "10+", reason: "course" },
    ]);
    await openDirectoryAsLearner(page);
    await expect(page.getByText("10+ people in your courses", { exact: true })).toBeVisible();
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
