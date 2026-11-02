import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";

/*
 * Course context home (plan 6.13). The seed has no LTI course context, so the signed-in session is
 * given one by route interception: `auth/me` lists a context whose linked course has the seeded
 * robotics club as its space (the `course_space` link is pending on the backend). The context's
 * club list answers empty, because the seed has no context associations.
 */

const CONTEXT_ID = "ctx-cs101-e2e";
const SPACE_NAME = "Robotics & Autonomous Systems Society";

/**
 * Adds an LTI context to the signed-in user, optionally linked to the robotics course space.
 *
 * @param page - Page to route.
 * @param linkSpace - Whether the context's course has a space.
 */
async function withContext(page: Page, linkSpace: boolean): Promise<void> {
  await page.route("**/api/v1/auth/me/", async (route: Route) => {
    const response = await route.fetch();
    if (!response.ok()) {
      await route.fulfill({ response });
      return;
    }
    const me = (await response.json()) as Record<string, unknown>;
    let courseSpace: { id: string; slug: string; name: string } | null = null;
    if (linkSpace) {
      const org = (await (
        await page.request.get("/api/v1/organizations/robotics-society/")
      ).json()) as { id: string; slug: string; name: string };
      courseSpace = { id: org.id, slug: org.slug, name: org.name };
    }
    me.context_id = CONTEXT_ID;
    me.context_title = "CS101 Introduction to Computing";
    me.contexts = [
      {
        id: CONTEXT_ID,
        title: "CS101 Introduction to Computing",
        label: "CS101",
        elevated_until: null,
        course_space: courseSpace,
      },
    ];
    await route.fulfill({ response, json: me });
  });
  await page.route(/\/api\/v1\/organizations\/\?.*context=/, async (route: Route) => {
    await route.fulfill({ json: { count: 0, next: null, previous: null, results: [] } });
  });
}

/**
 * Signs in as the seeded learner and opens the course context home.
 *
 * @param page - Page to sign in on.
 */
async function openContextAsLearner(page: Page): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(`/c/${CONTEXT_ID}/`)}`);
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Learner" }).click();
  await expect(page.getByTestId("user-menu")).toBeVisible();
}

test.describe("course context home", () => {
  test("a linked course space leads the context with its next event", async ({ page }) => {
    await withContext(page, true);
    await openContextAsLearner(page);

    const hero = page.getByRole("region", { name: SPACE_NAME });
    await expect(hero).toBeVisible();
    await expect(hero.getByText("Course space", { exact: true })).toBeVisible();
    // Which robotics event is next depends on the clock (the seed's events are time-relative), so
    // the test checks that a next event is linked, not which one.
    await expect(hero.getByRole("link", { name: /^Next: / })).toBeVisible();
    await expect(hero.getByRole("link", { name: "Open space" })).toHaveAttribute(
      "href",
      `/c/${CONTEXT_ID}/clubs/robotics-society`,
    );
  });

  test("a context without a linked space shows the plain directory", async ({ page }) => {
    await withContext(page, false);
    await openContextAsLearner(page);

    await expect(
      page.getByRole("heading", { level: 1, name: "Discover Campus Clubs" }),
    ).toBeVisible();
    await expect(page.getByRole("region", { name: SPACE_NAME })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Open space" })).toHaveCount(0);
  });

  test("the course context home with its space has no serious accessibility violations", async ({
    page,
  }) => {
    await withContext(page, true);
    await openContextAsLearner(page);
    await expect(page.getByRole("region", { name: SPACE_NAME })).toBeVisible();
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
