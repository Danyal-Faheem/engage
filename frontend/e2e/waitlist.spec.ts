import { expect, type Page, test } from "@playwright/test";
import { FRONTEND_URL, reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Event waitlists (C1). Each test builds its own full event through the API: the seeded officer
 * creates a one-seat event with a waitlist, publishes it and takes the seat. A learner then joins
 * the waitlist in a second browser context, so the officer and the learner stay signed in
 * separately. The seed is not changed; every event title is unique to its run.
 */

/** The club the seeded officer runs, which hosts the events these tests create. */
const CLUB_NAME = "Campus Culinary & Fermentation Guild";

/** Shape of the fields this spec reads from `GET /api/v1/auth/me/`. */
interface MeResponse {
  manages_organizations?: { id: string; name: string }[];
}

/**
 * A title no other run or test uses, so reruns never find each other's events.
 *
 * @param prefix - Human-readable part of the title.
 * @returns The prefix followed by a time-based suffix.
 */
function uniqueTitle(prefix: string): string {
  return `${prefix} ${Date.now().toString(36)}`;
}

/**
 * Sends a state-changing request as the signed-in session, with the CSRF token the app uses.
 *
 * @param page - A page signed in on the context whose cookies the request uses.
 * @param path - API path, such as `/api/v1/events/`.
 * @param data - JSON body, when the endpoint takes one.
 * @returns The parsed JSON response. A failed request throws with the server's body.
 */
async function apiPost<T>(page: Page, path: string, data?: Record<string, unknown>): Promise<T> {
  const cookies = await page.context().cookies();
  const raw = cookies.find((cookie) => cookie.name === "engage_csrftoken")?.value ?? "";
  const response = await page.request.post(path, {
    headers: { "X-CSRFToken": decodeURIComponent(raw) },
    data,
  });
  if (!response.ok()) {
    throw new Error(`POST ${path} failed with ${response.status()}: ${await response.text()}`);
  }
  return (await response.json()) as T;
}

/**
 * Creates a published event with one seat, takes that seat as the signed-in officer, and returns
 * its id. Anyone who joins afterwards goes onto the waitlist.
 *
 * @param officerPage - Page signed in as the seeded officer.
 * @param title - Unique event title.
 * @returns The event UUID.
 */
async function createFullEvent(officerPage: Page, title: string): Promise<string> {
  const response = await officerPage.request.get("/api/v1/auth/me/");
  expect(response.ok()).toBe(true);
  const me = (await response.json()) as MeResponse;
  const club = me.manages_organizations?.find((organization) => organization.name === CLUB_NAME);
  if (!club) {
    throw new Error(`The seeded officer does not run "${CLUB_NAME}"`);
  }

  const start = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000);
  const end = new Date(start.getTime() + 2 * 60 * 60 * 1000);
  const created = await apiPost<{ id: string }>(officerPage, "/api/v1/events/", {
    organization: club.id,
    title,
    description: "Waitlist end-to-end check.",
    category: "workshop",
    audience: "campus",
    starts_at: start.toISOString(),
    ends_at: end.toISOString(),
    timezone: "UTC",
    location: "Room 1",
    capacity: 1,
    waitlist_enabled: true,
    waitlist_mode: "auto",
    offer_hours: 24,
  });
  await apiPost(officerPage, `/api/v1/events/${created.id}/publish/`);
  await apiPost(officerPage, `/api/v1/events/${created.id}/rsvp/`);
  return created.id;
}

test.describe("event waitlists", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "The waitlist spec runs in Chromium.");

  // Every test starts from the seeded facts, as the events list spec does.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a student joins a full event's waitlist, sees their place and leaves it", async ({
    page,
    browser,
  }) => {
    const title = uniqueTitle("Waitlist join");
    await signInAs(page, "Officer", "/events");
    const eventId = await createFullEvent(page, title);

    const learner = await browser.newContext({ baseURL: FRONTEND_URL });
    try {
      const learnerPage = await learner.newPage();
      await signInAs(learnerPage, "Learner", `/events/${eventId}`);
      await expect(
        learnerPage.getByRole("heading", { level: 1, name: title }).filter({ visible: true }),
      ).toBeVisible();
      await expect(
        learnerPage.getByText("This event is full.", { exact: true }).filter({ visible: true }),
      ).toBeVisible();

      await learnerPage
        .getByRole("button", { name: "Join waitlist", exact: true })
        .filter({ visible: true })
        .click();
      await expect(
        learnerPage
          .getByText("You're 1st on the waitlist", { exact: true })
          .filter({ visible: true }),
      ).toBeVisible();
      // A waitlisted student has no RSVP button to press again.
      await expect(
        learnerPage.getByRole("button", { name: "RSVP", exact: true }).filter({ visible: true }),
      ).toHaveCount(0);

      await learnerPage
        .getByRole("button", { name: "Leave waitlist", exact: true })
        .filter({ visible: true })
        .click();
      await expect(
        learnerPage
          .getByRole("button", { name: "Join waitlist", exact: true })
          .filter({ visible: true }),
      ).toBeVisible();
    } finally {
      await learner.close();
    }
  });

  test("an officer sees a waitlisted student on the roster's Waitlist tab", async ({
    page,
    browser,
  }) => {
    const title = uniqueTitle("Waitlist roster");
    await signInAs(page, "Officer", "/events");
    const eventId = await createFullEvent(page, title);

    const learner = await browser.newContext({ baseURL: FRONTEND_URL });
    try {
      const learnerPage = await learner.newPage();
      await signInAs(learnerPage, "Learner", `/events/${eventId}`);
      await learnerPage
        .getByRole("button", { name: "Join waitlist", exact: true })
        .filter({ visible: true })
        .click();
      await expect(
        learnerPage
          .getByText("You're 1st on the waitlist", { exact: true })
          .filter({ visible: true }),
      ).toBeVisible();
    } finally {
      await learner.close();
    }

    await page.goto(`/events/${eventId}`);
    await expect(
      page.getByRole("heading", { level: 1, name: title }).filter({ visible: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Officer tools" }).filter({ visible: true }).click();
    await page.getByRole("button", { name: "View Full Roster" }).filter({ visible: true }).click();

    await page
      .getByRole("tab", { name: /^Waitlist/ })
      .filter({ visible: true })
      .click();
    const waitlist = page
      .getByRole("table", { name: `Waitlist for ${title}` })
      .filter({ visible: true });
    const row = waitlist.getByRole("row").filter({ hasText: "Jane Student" });
    await expect(row).toBeVisible();
    await expect(row).toContainText("1st");
    await expect(
      row.getByRole("button", { name: "Check in Jane Student" }).filter({ visible: true }),
    ).toBeVisible();
  });
});
