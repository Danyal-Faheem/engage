import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";

/*
 * Course space profile (plan 6.13). The seeded robotics club is turned into a course space here by
 * route interception, because the seed has no connector or course data and the `kind`, `course`
 * and `is_member` fields the screen reads come from the pending backend contract. Membership
 * changes flow through the real leave endpoint's response, mocked to match.
 */

const ORG_DETAIL = /\/api\/v1\/organizations\/(robotics-society|[0-9a-f-]{36})\/$/;
const LEAVE = /\/api\/v1\/organizations\/[0-9a-f-]{36}\/leave\/$/;
const COURSE = {
  id: "7d2c0a1e-5b3f-4a7e-9c1d-2f4e6a8b0c11",
  title: "CS101 Introduction to Computing",
  code: "CS101",
};
const SPACE_NAME = "Robotics & Autonomous Systems Society";

interface SpaceState {
  member: boolean;
  left: boolean;
}

/**
 * Serves the seeded robotics club as a course space whose membership follows `state`.
 *
 * @param page - Page to route.
 * @param state - Shared membership state; a leave request flips it to left.
 */
async function asCourseSpace(page: Page, state: SpaceState): Promise<void> {
  await page.route(ORG_DETAIL, async (route: Route) => {
    if (route.request().method() !== "GET") {
      await route.fallback();
      return;
    }
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown>;
    await route.fulfill({
      response,
      json: {
        ...body,
        kind: "course_space",
        course: COURSE,
        is_member: state.member,
        membership_status: state.left ? "left" : state.member ? "active" : null,
      },
    });
  });
  await page.route(LEAVE, async (route: Route) => {
    state.member = false;
    state.left = true;
    await route.fulfill({ status: 200, json: { detail: "left" } });
  });
}

/**
 * Signs in through the fake Campus edX provider as a seeded persona.
 *
 * @param page - Page to sign in on.
 * @param persona - Seeded persona button label suffix, e.g. "Learner".
 * @param next - Path to land on after sign-in.
 */
async function signInAs(page: Page, persona: "Learner" | "Officer", next: string) {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: `Sign In as ${persona}` }).click();
  await expect(page.getByTestId("user-menu")).toBeVisible();
}

test.describe("course space profile", () => {
  test("a course space names its course and offers no Join control", async ({ page }) => {
    await asCourseSpace(page, { member: false, left: false });
    await signInAs(page, "Learner", "/clubs/robotics-society");

    await expect(page.getByRole("heading", { level: 1, name: SPACE_NAME })).toBeVisible();
    await expect(page.getByText("Course space", { exact: true })).toBeVisible();
    await expect(
      page.getByText(
        `Members come from ${COURSE.title}. Enrolling in the course adds you here automatically.`,
      ),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: /Join|Joined|Leave/ })).toHaveCount(0);
  });

  test("a member leaves with the sticky explanation and loses the Leave control", async ({
    page,
  }) => {
    const state: SpaceState = { member: true, left: false };
    await asCourseSpace(page, state);
    await signInAs(page, "Learner", "/clubs/robotics-society");

    await expect(page.getByText("You are in this space", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Leave space" }).click();

    await expect(
      page.getByText(
        `You left this space. Engage will not add you back while you stay enrolled in ${COURSE.title}.`,
      ),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Leave space" })).toHaveCount(0);
  });

  test("upcoming events are listed and only officers see Create event", async ({ page }) => {
    await asCourseSpace(page, { member: false, left: false });
    await signInAs(page, "Learner", "/clubs/robotics-society");
    await expect(page.getByRole("heading", { level: 2, name: "Upcoming events" })).toBeVisible();
    await expect(page.getByRole("link", { name: /Autonomous Rover Showcase/ })).toBeVisible();
    await expect(page.getByRole("link", { name: "Create event" })).toHaveCount(0);
  });

  test("an officer of the space gets a Create event shortcut for it", async ({ page }) => {
    await asCourseSpace(page, { member: false, left: false });
    await signInAs(page, "Officer", "/clubs/robotics-society");
    const create = page.getByRole("link", { name: "Create event" });
    await expect(create).toBeVisible();
    await expect(create).toHaveAttribute(
      "href",
      /\/manage\/events\/new\?organization=.*&audience=member$/,
    );
    // The shortcut opens the form with this space and the members-only audience chosen.
    await create.click();
    await expect(page.getByLabel("Who can attend")).toHaveValue("member");
  });

  test("officers see per-event attendance counts; learners do not get the section", async ({
    page,
  }) => {
    await asCourseSpace(page, { member: false, left: false });
    await page.route(`**/api/v1/courses/${COURSE.id}/attendance-summary/`, async (route: Route) => {
      await route.fulfill({
        json: [
          {
            event_id: "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b",
            title: "Autonomous Rover Showcase",
            starts_at: "2026-11-05T18:00:00Z",
            ends_at: "2026-11-05T20:00:00Z",
            registered_count: 12,
            attended_count: 9,
          },
        ],
      });
    });

    await signInAs(page, "Officer", "/clubs/robotics-society");
    const table = page.getByRole("table", {
      name: "Registered and attended counts for each event in this course space",
    });
    await expect(table).toBeVisible();
    const row = table.getByRole("row", { name: /Autonomous Rover Showcase/ });
    await expect(row.getByRole("cell").nth(0)).toHaveText("12");
    await expect(row.getByRole("cell").nth(1)).toHaveText("9");
  });

  test("learners do not see the attendance section", async ({ page }) => {
    await asCourseSpace(page, { member: false, left: false });
    await signInAs(page, "Learner", "/clubs/robotics-society");
    await expect(page.getByRole("heading", { level: 2, name: "Upcoming events" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Attendance", exact: true })).toHaveCount(0);
  });

  test("the course space profile has no serious accessibility violations", async ({ page }) => {
    await asCourseSpace(page, { member: true, left: false });
    await signInAs(page, "Officer", "/clubs/robotics-society");
    await expect(page.getByRole("heading", { level: 1, name: SPACE_NAME })).toBeVisible();
    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
  });
});
