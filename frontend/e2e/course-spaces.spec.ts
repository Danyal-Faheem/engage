import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { COURSE_EVENT_NAME, COURSE_SPACE_NAME } from "./support/lti";
import { signInAs, spacePathByName } from "./support/session";

/*
 * Course space profile (plan 6.13) on the seeded course. The learner is a member of the course
 * space through enrolment, the instructor is its officer, and a user outside the course has no
 * access. Space slugs change on every seed, so each spec looks the space up by name.
 */

test.describe("course space profile", () => {
  test("a member sees its course and offers no Join control", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));

    await expect(page.getByRole("heading", { level: 1, name: COURSE_SPACE_NAME })).toBeVisible();
    await expect(page.getByText(/^Course space · \d+ members?$/)).toBeVisible();
    await expect(page.getByText("You are in this space", { exact: true })).toBeVisible();
    await expect(
      page.getByText(
        `Members come from ${COURSE_SPACE_NAME}. Leaving removes you from this space, and Engage will not add you back while you stay enrolled.`,
      ),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: /^Join/ })).toHaveCount(0);
  });

  test("upcoming events list the course event, and a learner gets no Create event", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));
    await page.getByRole("tab", { name: "Events" }).click();

    await expect(page.getByRole("heading", { level: 2, name: "Upcoming events" })).toBeVisible();
    await expect(page.getByRole("link", { name: new RegExp(COURSE_EVENT_NAME) })).toBeVisible();
    await expect(page.getByRole("link", { name: "Create event" })).toHaveCount(0);
  });

  test("the course officer gets a members-only Create event shortcut", async ({ page }) => {
    await signInAs(page, "Instructor", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));
    await page.getByRole("tab", { name: "Events" }).click();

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

  test("the course officer sees per-event attendance counts", async ({ page }) => {
    await signInAs(page, "Instructor", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));
    await page.getByRole("tab", { name: "Events" }).click();

    const table = page.getByRole("table", {
      name: "Registered and attended counts for each event in this course space",
    });
    await expect(table).toBeVisible();
    // Nobody has registered for the seeded lab, so both counts are zero.
    const row = table.getByRole("row", { name: new RegExp(COURSE_EVENT_NAME) });
    await expect(row.getByRole("cell").nth(0)).toHaveText("0");
    await expect(row.getByRole("cell").nth(1)).toHaveText("0");
  });

  test("learners do not see the attendance section", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));
    await page.getByRole("tab", { name: "Events" }).click();

    await expect(page.getByRole("heading", { level: 2, name: "Upcoming events" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Attendance", exact: true })).toHaveCount(0);
  });

  test("learners do not see the course roster, and the officer does", async ({ page, browser }) => {
    await signInAs(page, "Learner", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));
    await expect(page.getByRole("heading", { level: 1, name: COURSE_SPACE_NAME })).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: "About" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: "Officers" })).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "Members" })).toHaveCount(0);

    const officerContext = await browser.newContext();
    const officer = await officerContext.newPage();
    await signInAs(officer, "Instructor", "/");
    await officer.goto(await spacePathByName(officer, COURSE_SPACE_NAME));
    await expect(officer.getByRole("heading", { level: 2, name: "Officers" })).toBeVisible();
    await officer.getByRole("tab", { name: "Members" }).click();
    await expect(officer.getByRole("heading", { level: 2, name: "Member roster" })).toBeVisible();
    await officerContext.close();
  });

  test("a user outside the course cannot open the space", async ({ browser }) => {
    const learnerContext = await browser.newContext();
    const learner = await learnerContext.newPage();
    await signInAs(learner, "Learner", "/");
    const spacePath = await spacePathByName(learner, COURSE_SPACE_NAME);

    const officerContext = await browser.newContext();
    const officer = await officerContext.newPage();
    await signInAs(officer, "Officer", "/");
    await officer.goto(spacePath);

    await expect(officer.getByText("Club not found", { exact: true })).toBeVisible();
    await expect(officer.getByRole("heading", { level: 1, name: COURSE_SPACE_NAME })).toHaveCount(
      0,
    );
    await learnerContext.close();
    await officerContext.close();
  });

  test("the course space profile has no serious accessibility violations", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));
    await expect(page.getByRole("heading", { level: 1, name: COURSE_SPACE_NAME })).toBeVisible();

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
  });
});

test.describe("leaving a course space", () => {
  // Leaving is permanent until the next seed, so the demo data is restored after the test.
  test.afterEach(() => {
    reseedDemoData();
  });

  test("a member leaves with the sticky explanation and loses the Leave control", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/");
    await page.goto(await spacePathByName(page, COURSE_SPACE_NAME));

    await page.getByRole("button", { name: "Leave space" }).click();

    await expect(
      page.getByText(
        `You left this space. Engage will not add you back while you stay enrolled in ${COURSE_SPACE_NAME}.`,
      ),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Leave space" })).toHaveCount(0);
  });
});
