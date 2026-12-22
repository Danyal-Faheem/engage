import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import {
  CLUB_NAME,
  COURSE_EVENT_NAME,
  COURSE_SPACE_NAME,
  launchCourseAsInstructor,
  launchCourseAsLearner,
  launchCourseAsSignedInLearner,
  launchUnmirroredCourseAsLearner,
  SECOND_COURSE_KEY,
  SECOND_COURSE_NAME,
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

  test("Open space opens the course space under the context", async ({ browser }) => {
    const context = await browser.newContext();
    const tab = await launchCourseAsLearner(context);

    const hero = tab.getByRole("region", { name: COURSE_SPACE_NAME });
    await hero.getByRole("link", { name: "Open space" }).click();
    await expect(tab).toHaveURL(/\/c\/[0-9a-f-]{36}\/clubs\/[^/]+$/);
    await expect(tab.getByRole("heading", { level: 1, name: COURSE_SPACE_NAME })).toBeVisible();
    await expect(tab.getByText("Club not found", { exact: true })).toHaveCount(0);
    await context.close();
  });

  test("the instructor's report stays in the course, and so do its links", async ({ browser }) => {
    const context = await browser.newContext();
    const tab = await launchCourseAsInstructor(context);

    const hero = tab.getByRole("region", { name: COURSE_SPACE_NAME });
    await hero.getByRole("link", { name: "Open space" }).click();
    await tab.getByRole("button", { name: "Manage club" }).click();
    await tab.getByRole("menuitem", { name: "Reports" }).click();
    await expect(tab).toHaveURL(/\/c\/[0-9a-f-]{36}\/clubs\/[^/]+\/reports$/);
    await expect(
      tab.getByRole("heading", { level: 1, name: `Course space report for ${COURSE_SPACE_NAME}` }),
    ).toBeVisible();
    await expect(tab.getByTestId("course-bar")).toContainText(COURSE_SPACE_NAME);

    await tab.getByRole("link", { name: "See attendance for every event in this space" }).click();
    await expect(tab).toHaveURL(/\/c\/[0-9a-f-]{36}\/clubs\/[^/?]+\?tab=events$/);
    await expect(
      tab.getByRole("table", {
        name: "Registered and attended counts for each event in this course space",
      }),
    ).toBeVisible();
    await context.close();
  });

  test("the next event in the course space opens under the context", async ({ browser }) => {
    const context = await browser.newContext();
    const tab = await launchCourseAsLearner(context);

    const hero = tab.getByRole("region", { name: COURSE_SPACE_NAME });
    await hero.getByRole("link", { name: new RegExp(`^Next: ${COURSE_EVENT_NAME}`) }).click();
    await expect(tab).toHaveURL(/\/c\/[0-9a-f-]{36}\/events\/[0-9a-f-]{36}$/);
    await expect(tab.getByRole("heading", { level: 1, name: COURSE_EVENT_NAME })).toBeVisible();
    await expect(tab.getByText("Event not found", { exact: true })).toHaveCount(0);
    await context.close();
  });

  test("a recommended club opens under the context", async ({ browser }) => {
    const context = await browser.newContext();
    const tab = await launchCourseAsLearner(context);

    const rail = tab.getByRole("region", { name: "Popular with people in your courses" });
    await rail.getByRole("link", { name: new RegExp(CLUB_NAME) }).click();
    await expect(tab).toHaveURL(/\/c\/[0-9a-f-]{36}\/clubs\/[^/]+$/);
    await expect(tab.getByRole("heading", { level: 1, name: CLUB_NAME })).toBeVisible();
    await expect(tab.getByText("Club not found", { exact: true })).toHaveCount(0);
    await context.close();
  });

  test("a course without a mirrored course space shows the plain directory", async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const tab = await launchUnmirroredCourseAsLearner(context);

    await expect(tab.getByRole("heading", { level: 1, name: "Clubs", exact: true })).toBeVisible();
    await expect(tab.getByRole("region", { name: COURSE_SPACE_NAME })).toHaveCount(0);
    await expect(tab.getByRole("link", { name: "Open space" })).toHaveCount(0);
    await context.close();
  });

  test("a course with no linked clubs says so and browses to all clubs", async ({ browser }) => {
    const context = await browser.newContext();
    const tab = await launchUnmirroredCourseAsLearner(context);

    await expect(tab.getByText("No clubs are linked to this course yet.")).toBeVisible();
    await tab.getByRole("link", { name: "Browse all clubs" }).click();
    await expect(tab.getByText("No clubs are linked to this course yet.")).toHaveCount(0);
    await expect(tab).toHaveURL(/\/$/);
    await context.close();
  });

  test.describe("multi-context", () => {
    test.beforeAll(() => {
      reseedDemoData({ multiContextCourse: true });
    });

    test.afterAll(() => {
      reseedDemoData();
    });

    test("sequential course launches preserve both contexts and switch course navigation", async ({
      browser,
    }) => {
      const context = await browser.newContext();
      const first = await launchCourseAsLearner(context);
      const firstId = new URL(first.url()).pathname.match(/^\/c\/([0-9a-f-]{36})\/$/)?.[1];
      expect(firstId).toBeTruthy();
      await expect(first.getByTestId("course-bar")).toContainText(COURSE_SPACE_NAME);

      const second = await launchCourseAsSignedInLearner(context, SECOND_COURSE_KEY);
      const secondId = new URL(second.url()).pathname.match(/^\/c\/([0-9a-f-]{36})\/$/)?.[1];
      expect(secondId).toBeTruthy();
      expect(secondId).not.toBe(firstId);
      await expect(second.getByTestId("course-bar")).toContainText(SECOND_COURSE_NAME);
      await expect(second.getByRole("region", { name: SECOND_COURSE_NAME })).toBeVisible();

      await first.reload();
      await expect(first.getByRole("heading", { level: 2, name: COURSE_SPACE_NAME })).toBeVisible();
      await expect(first.getByRole("region", { name: COURSE_SPACE_NAME })).toBeVisible();

      const contexts = await second.evaluate(async () => {
        const response = await fetch("/api/v1/auth/me/");
        return (await response.json()).contexts as { id: string; title: string }[];
      });
      expect(contexts).toEqual(
        expect.arrayContaining([
          expect.objectContaining({ id: firstId, title: COURSE_SPACE_NAME }),
          expect.objectContaining({ id: secondId, title: SECOND_COURSE_NAME }),
        ]),
      );

      await second.getByRole("link", { name: "Events" }).click();
      await expect(second).toHaveURL(`/c/${secondId}/events`);
      await expect(second.getByTestId("course-bar")).toContainText(SECOND_COURSE_NAME);
      await second.goto(`/c/${firstId}/`);
      await expect(second).toHaveURL(`/c/${firstId}/`);
      await expect(second.getByTestId("course-bar")).toContainText(COURSE_SPACE_NAME);

      const preservedContexts = await second.evaluate(async () => {
        const response = await fetch("/api/v1/auth/me/");
        return (await response.json()).contexts as { id: string }[];
      });
      expect(preservedContexts.map((course) => course.id)).toEqual(
        expect.arrayContaining([firstId, secondId]),
      );
      await context.close();
    });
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
