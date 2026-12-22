import { expect, type Page, test } from "@playwright/test";
import { upcomingTuesday } from "./support/dates";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Event approval and co-hosting. An officer adds a second club to an event, and an officer's
 * publish waits for a staff decision. The approval test runs only when the backend was started
 * with approval on: `ENGAGE_E2E_EVENT_APPROVAL=all npx playwright test event-approval`.
 */

/** The club the seeded officer runs, which hosts the events these tests create. */
const HOST_CLUB = "Campus Culinary & Fermentation Guild";
/** A second active club for the co-host step. */
const CO_HOST_CLUB = "Robotics & Autonomous Systems Society";
/** A day well in the future, so the event stays upcoming for the whole run. */
const DAY = upcomingTuesday();
const START = `${DAY}T18:00`;
const END = `${DAY}T19:00`;

/**
 * A title no other run or test uses.
 *
 * @param prefix - Human-readable part of the title.
 * @returns The prefix followed by a time-based suffix.
 */
function uniqueTitle(prefix: string): string {
  return `${prefix} ${Date.now().toString(36)}`;
}

/**
 * Creates a one-off event from the officer's event form and returns on its detail page.
 *
 * @param page - Page signed in as the officer.
 * @param title - Title for the new event.
 */
async function createEvent(page: Page, title: string): Promise<void> {
  await page.goto("/manage/events/new");
  await page.getByLabel("Club", { exact: true }).selectOption({ label: HOST_CLUB });
  await page.getByLabel("Title", { exact: true }).fill(title);
  await page.getByLabel("Starts", { exact: true }).fill(START);
  await page.getByLabel("Ends", { exact: true }).fill(END);
  await page.getByRole("button", { name: "Create event", exact: true }).click();
  await expect(page).toHaveURL(/\/events\/[0-9a-f-]+$/);
  await expect(page.getByRole("heading", { name: title })).toBeVisible();
}

test.describe("event approval and co-hosting", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "The approval spec runs in Chromium.");

  // Every test starts from the seeded facts, as the other event specs do.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer adds a co-host club and the event says who hosts it", async ({ page }) => {
    const title = uniqueTitle("Co-hosted mixer");
    await signInAs(page, "Officer", "/manage/events/new");
    await createEvent(page, title);

    // The officer tools open by default for a draft, so the co-host section is already showing.
    await page.getByLabel("Add a club", { exact: true }).fill("Robotics");
    await page.getByRole("button", { name: `Add ${CO_HOST_CLUB} as co-host`, exact: true }).click();

    await expect(
      page.getByText(`Hosted by ${HOST_CLUB} with ${CO_HOST_CLUB}`, { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: `Remove ${CO_HOST_CLUB} as co-host`, exact: true }),
    ).toBeVisible();

    // Taking the club off puts the event back to its own host, and the list says so.
    await page
      .getByRole("button", { name: `Remove ${CO_HOST_CLUB} as co-host`, exact: true })
      .click();
    await expect(
      page.getByText("No other clubs co-host this event.", { exact: true }),
    ).toBeVisible();
  });

  test("a waiting event is hidden until staff approve it", async ({ page, browser }) => {
    test.skip(
      process.env.ENGAGE_E2E_EVENT_APPROVAL !== "all",
      "Run with ENGAGE_E2E_EVENT_APPROVAL=all so officer publishes wait for review.",
    );
    const title = uniqueTitle("Reviewed talk");

    // The officer creates the event and publishes it. It waits for review.
    await signInAs(page, "Officer", "/manage/events/new");
    await createEvent(page, title);
    await page.getByRole("button", { name: "Publish Event", exact: true }).click();
    await expect(page.getByText("Submitted for review", { exact: true })).toBeVisible();

    // A learner cannot see it while it waits.
    const learner = await browser.newContext();
    const learnerPage = await learner.newPage();
    await signInAs(learnerPage, "Learner", "/events");
    // Wait for the list to load, so the absence below means something.
    await expect(learnerPage.getByRole("tabpanel").getByRole("listitem").first()).toBeVisible();
    await expect(
      learnerPage.getByRole("tabpanel").getByRole("listitem").filter({ hasText: title }),
    ).toHaveCount(0);
    await learner.close();

    // Staff approve it from the review queue, which publishes it.
    const staff = await browser.newContext();
    const staffPage = await staff.newPage();
    await signInAs(staffPage, "Admin", "/manage/event-review");
    const row = staffPage.getByRole("row").filter({ hasText: title });
    await row.getByRole("button", { name: "Approve", exact: true }).click();
    await expect(staffPage.getByRole("row").filter({ hasText: title })).toHaveCount(0);
    await staff.close();

    // Now a learner sees it in the events list.
    const later = await browser.newContext();
    const laterPage = await later.newPage();
    await signInAs(laterPage, "Learner", "/events");
    await expect(
      laterPage.getByRole("tabpanel").getByRole("listitem").filter({ hasText: title }),
    ).toBeVisible();
    await later.close();
  });

  test("an officer takes a waiting event back to draft to change it", async ({ page }) => {
    test.skip(
      process.env.ENGAGE_E2E_EVENT_APPROVAL !== "all",
      "Run with ENGAGE_E2E_EVENT_APPROVAL=all so officer publishes wait for review.",
    );
    const title = uniqueTitle("Withdrawn talk");

    await signInAs(page, "Officer", "/manage/events/new");
    await createEvent(page, title);
    await page.getByRole("button", { name: "Publish Event", exact: true }).click();
    await expect(page.getByText("Submitted for review", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Withdraw from review", exact: true }).click();

    await expect(page.getByRole("button", { name: "Publish Event", exact: true })).toBeVisible();
    await expect(page.getByText("Submitted for review", { exact: true })).toHaveCount(0);
  });
});
