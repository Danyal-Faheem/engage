import { expect, test } from "@playwright/test";
import { reseedDemoData, runManage } from "./support/demo";
import { COHORT_SPACE_NAME, COURSE_EVENT_NAME, COURSE_SPACE_NAME } from "./support/lti";
import { queueSyncNow, signInToAdmin, trackDemoCourse } from "./support/roster";
import { signInAs, spacePathByName } from "./support/session";

/*
 * Roster sync (plan 6.15, flows 1 and 6). The course is mirrored by the real sync: `engage_sync`
 * reads the Open edX roster that engage.fake_lms serves, and the test-only `engage_fake_roster`
 * command changes that roster. Staff use the Django admin for tracking and "Sync now", as an
 * operator would. Each spec reseeds afterwards, because the roster and tracking state change.
 */

const COURSE_SPACES = "Course spaces";

/**
 * Runs `engage_sync --once` and checks that the queued job succeeded. The command exits 0 even when
 * a job fails, so the output is what proves the sync worked.
 */
function syncOnce(): void {
  const output = runManage("engage_sync --once");
  expect(output).toMatch(/Drained 1 job\(s\)/);
  expect(output).toContain("succeeded:");
}

test.describe("roster sync", () => {
  test.afterEach(() => {
    reseedDemoData();
  });

  test("staff track the demo course, the sync imports it, and the learner sees both spaces", async ({
    browser,
  }) => {
    reseedDemoData({ untrackedCourse: true });
    const learnerContext = await browser.newContext();
    const learner = await learnerContext.newPage();
    await signInAs(learner, "Learner", "/me");
    const courses = learner.getByRole("region", { name: COURSE_SPACES });
    await expect(courses.getByText("You are not in any course spaces yet.")).toBeVisible();

    const staffContext = await browser.newContext();
    const staff = await staffContext.newPage();
    await signInToAdmin(staff);
    await trackDemoCourse(staff);
    await staffContext.close();

    syncOnce();

    await learner.reload();
    await expect(courses.getByRole("link", { name: COURSE_SPACE_NAME })).toBeVisible();
    await expect(courses.getByRole("link", { name: COHORT_SPACE_NAME })).toBeVisible();
    await expect(courses.getByRole("listitem")).toHaveCount(2);
    await learnerContext.close();
  });

  test("a learner removed from the roster loses both spaces and the course event after the next sync", async ({
    browser,
  }) => {
    // The default seed has the course tracked and mirrored, so the learner starts as a member.
    const learnerContext = await browser.newContext();
    const learner = await learnerContext.newPage();
    await signInAs(learner, "Learner", "/me");
    const courses = learner.getByRole("region", { name: COURSE_SPACES });
    await expect(courses.getByRole("link", { name: COURSE_SPACE_NAME })).toBeVisible();
    await expect(courses.getByRole("link", { name: COHORT_SPACE_NAME })).toBeVisible();

    const spacePath = await spacePathByName(learner, COURSE_SPACE_NAME);
    await learner.goto(spacePath);
    await learner.getByRole("tab", { name: "Events" }).click();
    const eventLink = learner.getByRole("link", { name: new RegExp(COURSE_EVENT_NAME) });
    await expect(eventLink).toBeVisible();
    const eventPath = await eventLink.getAttribute("href");
    expect(eventPath).toMatch(/\/events\/[0-9a-f-]{36}$/);

    // The LMS drops the learner from the roster. Staff queue a sync, and the sync runs.
    runManage("engage_fake_roster --remove learner");
    const staffContext = await browser.newContext();
    const staff = await staffContext.newPage();
    await signInToAdmin(staff);
    await queueSyncNow(staff);
    await staffContext.close();

    syncOnce();

    await learner.goto("/me");
    const removedCourses = learner.getByRole("region", { name: COURSE_SPACES });
    // The summary line only renders once the page has loaded, so the checks below are not vacuous.
    await expect(learner.getByText(/ attended$/)).toBeVisible();
    await expect(
      removedCourses.getByRole("link", { name: COURSE_SPACE_NAME, exact: true }),
    ).toHaveCount(0);

    await learner.goto(spacePath);
    await expect(learner.getByText("Club not found", { exact: true })).toBeVisible();
    await expect(learner.getByRole("heading", { level: 1, name: COURSE_SPACE_NAME })).toHaveCount(
      0,
    );

    await learner.goto(eventPath as string);
    await expect(learner.getByText("Event not found", { exact: true })).toBeVisible();
    await learnerContext.close();
  });

  test("staff on the LMS roster become officers of the course space after the sync", async ({
    browser,
  }) => {
    // The fake roster lists the instructor as enrolled staff, and the officer as staff who is not
    // enrolled. The sync must make both of them officers. Each one gets the officer-only sections.
    reseedDemoData({ untrackedCourse: true });
    const staffContext = await browser.newContext();
    const staff = await staffContext.newPage();
    await signInToAdmin(staff);
    await trackDemoCourse(staff);
    await staffContext.close();

    syncOnce();

    for (const persona of ["Instructor", "Officer"] as const) {
      const context = await browser.newContext();
      const page = await context.newPage();
      await signInAs(page, persona, "/");
      await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));
      await expect(page.getByRole("heading", { level: 1, name: COURSE_SPACE_NAME })).toBeVisible();
      await expect(page.getByRole("heading", { level: 2, name: "Officers" })).toBeVisible();
      await page.getByRole("tab", { name: "Members" }).click();
      await expect(page.getByRole("heading", { level: 2, name: "Member roster" })).toBeVisible();
      await context.close();
    }
  });
});
