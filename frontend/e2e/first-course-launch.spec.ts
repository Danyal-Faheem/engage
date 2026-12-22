import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { COURSE_EVENT_NAME, COURSE_SPACE_NAME, launchCourseAsLearner } from "./support/lti";

/*
 * The first launch of a course, before the roster sync has added the student. The launch is real.
 * The session and the event are held back in the browser, because no sync worker runs in this suite.
 */

const WAITING = "Adding you to this course";
const NOT_ADDED = "We could not add you to this course yet";

type Access = "waiting" | "unavailable" | null;

/**
 * Shows the course as closed until the test opens it, as the API does before the roster sync.
 *
 * @param page - Page inside a launched course.
 * @param eventId - The course event that stays hidden while the course is closed.
 * @returns A function that sets what the server says from now on. Null opens the course.
 */
async function closeCourse(page: Page, eventId: string): Promise<(next: Access) => void> {
  let access: Access = "waiting";
  await page.route("**/api/v1/auth/me/", async (route) => {
    const response = await route.fetch();
    const session = await response.json();
    if (access !== null) {
      for (const context of session.contexts) {
        context.course_access = access;
        context.course_space = null;
      }
    }
    await route.fulfill({ response, json: session });
  });
  await page.route(`**/api/v1/events/${eventId}/**`, (route) =>
    access === null ? route.continue() : route.fulfill({ status: 404, json: { detail: "" } }),
  );
  return (next) => {
    access = next;
  };
}

/** Checks the page against the WCAG 2.1 A and AA rules, as the other specs do. */
async function expectNoAxeViolations(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  expect(results.violations).toEqual([]);
}

for (const colorScheme of ["light", "dark"] as const) {
  for (const width of [375, 1280]) {
    test(`a first launch waits, then opens the event (${width}, ${colorScheme})`, async ({
      browser,
    }, testInfo) => {
      const context = await browser.newContext({ colorScheme, viewport: { width, height: 812 } });
      const tab = await launchCourseAsLearner(context);
      const courseUrl = tab.url();
      const eventLink = tab.getByRole("link", { name: new RegExp(`^Next: ${COURSE_EVENT_NAME}`) });
      const eventPath = (await eventLink.getAttribute("href")) ?? "";
      const setAccess = await closeCourse(tab, eventPath.split("/").at(-1) ?? "");

      await tab.goto(eventPath);
      await expect(tab.getByRole("heading", { level: 1, name: WAITING })).toBeVisible();
      await expect(tab.getByText("Event not found")).toHaveCount(0);
      await expectNoAxeViolations(tab);
      await tab.screenshot({ path: testInfo.outputPath("waiting.png") });

      setAccess("unavailable");
      await expect(tab.getByRole("heading", { level: 1, name: NOT_ADDED })).toBeVisible({
        timeout: 20_000,
      });
      await expectNoAxeViolations(tab);
      await tab.screenshot({ path: testInfo.outputPath("not-added.png") });

      setAccess("waiting");
      await tab.goto(courseUrl);
      await expect(tab.getByRole("heading", { level: 2, name: WAITING })).toBeVisible();
      await tab.screenshot({ path: testInfo.outputPath("course-home.png") });
      await tab.goto(eventPath);
      await expect(tab.getByRole("heading", { level: 1, name: WAITING })).toBeVisible();

      // Nothing is clicked: the page has to open by itself.
      setAccess(null);
      await expect(tab.getByRole("heading", { level: 1, name: COURSE_EVENT_NAME })).toBeVisible({
        timeout: 20_000,
      });
      await tab.goto(courseUrl);
      await expect(tab.getByRole("region", { name: COURSE_SPACE_NAME })).toBeVisible();
      await context.close();
    });
  }
}
