import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";

/*
 * "Your courses" on My Involvement (plan 6.13). The seed has no course spaces, so the involvement
 * payload gets one added by route interception. The course data endpoint (plan 6.12) is not
 * deployed on main yet, so its responses are mocked here. The privacy switch uses the real
 * preferences endpoint.
 */

const COURSE_SPACE_NAME = "Robotics & Autonomous Systems Society";

/**
 * Adds one course space membership to the learner's involvement payload.
 *
 * @param page - Page to route.
 */
async function withCourseSpace(page: Page): Promise<void> {
  await page.route("**/api/v1/me/involvement/", async (route: Route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { memberships: unknown[] };
    body.memberships.push({
      id: "5b1f3c2a-9d4e-4f6a-8b7c-1e2d3f4a5b6c",
      organization: {
        id: "1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f",
        slug: "robotics-society",
        name: COURSE_SPACE_NAME,
        category: "engineering_tech",
        logo_url: "",
        kind: "course_space",
      },
      role: "member",
      state: "active",
      created_at: "2026-09-01T10:00:00Z",
    });
    await route.fulfill({ response, json: body });
  });
}

/**
 * Serves the course data endpoint with the given status and payload.
 *
 * @param page - Page to route.
 * @param status - HTTP status to answer with.
 * @param json - Body for a 200 response.
 */
async function serveCourseData(page: Page, status: number, json?: unknown): Promise<void> {
  await page.route("**/api/v1/me/course-data/", async (route: Route) => {
    await route.fulfill({ status, json: json ?? { detail: "Not found." } });
  });
}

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
  test("course spaces are listed under Your courses with their badge", async ({ page }) => {
    await withCourseSpace(page);
    await serveCourseData(page, 404);
    await openInvolvementAsLearner(page);

    const section = page.getByRole("region", { name: "Your courses" });
    await expect(section.getByRole("heading", { name: COURSE_SPACE_NAME })).toBeVisible();
    await expect(section.getByText("Course space", { exact: true })).toBeVisible();
    await expect(section.getByText("1 space", { exact: true })).toBeVisible();
  });

  test("the course data disclosure is hidden while the endpoint is not deployed", async ({
    page,
  }) => {
    await serveCourseData(page, 404);
    await openInvolvementAsLearner(page);

    await expect(page.getByText("Course privacy", { exact: true })).toBeVisible();
    await expect(page.getByText("Course data Engage holds")).toHaveCount(0);
    await expect(page.getByText("Course data could not be loaded.")).toHaveCount(0);
  });

  test("the course data disclosure lists what Engage mirrors, without personal fields", async ({
    page,
  }) => {
    await serveCourseData(page, 200, {
      last_synced_at: "2026-11-02T06:00:00Z",
      courses: [
        {
          id: "7d2c0a1e-5b3f-4a7e-9c1d-2f4e6a8b0c11",
          title: "CS101 Introduction to Computing",
          code: "CS101",
          role: "student",
          last_synced_at: "2026-11-02T06:00:00Z",
        },
      ],
      groups: [
        {
          id: "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
          name: "Team Blue",
          course_title: "CS101 Introduction to Computing",
          last_synced_at: "2026-11-02T06:00:00Z",
        },
      ],
    });
    await openInvolvementAsLearner(page);

    await page.getByText("Course data Engage holds", { exact: true }).click();
    await expect(
      page.getByText("It does not keep your email address, name, grades or progress."),
    ).toBeVisible();
    await expect(
      page.getByText("CS101 Introduction to Computing", { exact: false }).first(),
    ).toBeVisible();
    await expect(page.getByText("Team Blue in CS101 Introduction to Computing")).toBeVisible();
  });

  test("the course-signal switch saves its state and survives a reload", async ({ page }) => {
    await serveCourseData(page, 404);
    await openInvolvementAsLearner(page);

    const toggle = page.getByRole("switch", { name: "Count me in course recommendations" });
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
    await expect(
      page.getByRole("switch", { name: "Count me in course recommendations" }),
    ).toHaveAttribute("aria-checked", "false");

    // Restore the seeded default so later tests see the normal recommendation behaviour.
    await page.getByRole("switch", { name: "Count me in course recommendations" }).click();
    await expect(
      page.getByRole("switch", { name: "Count me in course recommendations" }),
    ).toHaveAttribute("aria-checked", "true");
  });

  test("My Involvement with course spaces has no serious accessibility violations", async ({
    page,
  }) => {
    await withCourseSpace(page);
    await serveCourseData(page, 200, {
      last_synced_at: null,
      courses: [],
      groups: [],
    });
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
