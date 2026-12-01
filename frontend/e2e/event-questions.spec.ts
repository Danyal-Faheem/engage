import { expect, test } from "@playwright/test";
import { FRONTEND_URL, reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Event questions and agreements (D4). The seeded officer creates a published event through the
 * create form, with a required one-choice question and a required agreement. A learner in a second
 * browser context must answer before the RSVP is sent, and the officer then sees the answers on the
 * roster. The seed is not changed; the event title is unique to this run.
 */

/** The club the seeded officer runs, which hosts the event this spec creates. */
const CLUB_NAME = "Campus Culinary & Fermentation Guild";

/** The agreement the learner must tick, as the officer types it into the create form. */
const AGREEMENT_LABEL = "I agree to the kitchen safety rules";

/**
 * A title no other run or test uses, so reruns never find each other's events.
 *
 * @param prefix - Human-readable part of the title.
 * @returns The prefix followed by a time-based suffix.
 */
function uniqueTitle(prefix: string): string {
  return `${prefix} ${Date.now().toString(36)}`;
}

test.describe("event questions", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "The questions spec runs in Chromium.",
  );

  // Every test starts from the seeded facts, as the waitlist spec does.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a learner answers before they RSVP, and the officer sees the answers on the roster", async ({
    page,
    browser,
  }) => {
    const title = uniqueTitle("Kitchen tasting");

    // The officer schedules the event. The form starts with one short answer; the first question
    // becomes a required one-choice question and the second a required agreement.
    await signInAs(page, "Officer", "/manage/events/new");
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();
    await page.getByLabel("Club", { exact: true }).selectOption({ label: CLUB_NAME });
    await page.getByLabel("Title", { exact: true }).fill(title);

    await page.getByRole("button", { name: "Add question", exact: true }).click();
    const choice = page.getByRole("group", { name: "Question 1", exact: true });
    await choice.getByLabel("Answer type", { exact: true }).selectOption({ label: "One choice" });
    await choice.getByLabel("Question", { exact: true }).fill("Dietary needs");
    await choice.getByLabel("Options", { exact: true }).fill("Vegetarian\nVegan\nNone");
    await choice.getByLabel("Required to RSVP", { exact: true }).check();

    await page.getByRole("button", { name: "Add question", exact: true }).click();
    const agreement = page.getByRole("group", { name: "Question 2", exact: true });
    await agreement
      .getByLabel("Answer type", { exact: true })
      .selectOption({ label: "Agreement checkbox" });
    await agreement.getByLabel("Checkbox label", { exact: true }).fill(AGREEMENT_LABEL);
    await agreement
      .getByLabel("Agreement text")
      .fill("Wash your hands before you start. Tell an officer about any allergy.");
    await agreement.getByLabel("Required to RSVP", { exact: true }).check();

    await page.getByRole("button", { name: "Create event", exact: true }).click();
    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    const eventId = new URL(page.url()).pathname.split("/").pop() ?? "";
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
    await expect(page.getByText("Draft", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Publish Event", exact: true }).click();
    await expect(page.getByText("Draft", { exact: true })).toHaveCount(0);

    const learner = await browser.newContext({ baseURL: FRONTEND_URL });
    try {
      const learnerPage = await learner.newPage();
      await signInAs(learnerPage, "Learner", `/events/${eventId}`);
      await expect(
        learnerPage.getByRole("heading", { level: 1, name: title }).filter({ visible: true }),
      ).toBeVisible();

      // Sending without answers opens the questions and refuses the RSVP.
      await learnerPage
        .getByRole("button", { name: "RSVP", exact: true })
        .filter({ visible: true })
        .click();
      const sheet = learnerPage.getByRole("dialog", { name: "Before you RSVP" });
      await expect(sheet).toBeVisible();
      await sheet.getByRole("button", { name: "RSVP", exact: true }).click();
      await expect(sheet.getByText("This question is required.", { exact: true })).toBeVisible();
      await expect(sheet).toBeVisible();

      const beforeAnswers = await learnerPage.request.get(`/api/v1/events/${eventId}/`);
      expect(((await beforeAnswers.json()) as { is_registered?: boolean }).is_registered).toBe(
        false,
      );

      // Answering and ticking the agreement sends the RSVP and closes the sheet.
      await sheet.getByRole("radio", { name: "Vegan", exact: true }).check();
      await sheet.getByRole("checkbox", { name: AGREEMENT_LABEL, exact: true }).check();
      await sheet.getByRole("button", { name: "RSVP", exact: true }).click();
      await expect(sheet).toBeHidden();
      await expect(
        learnerPage.getByText("You're going", { exact: true }).filter({ visible: true }),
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

    const row = page.getByRole("row").filter({ hasText: "Jane Student" }).filter({ visible: true });
    await expect(row).toBeVisible();
    const answers = row.getByRole("button", { name: /^Answers/ });
    await expect(answers).toHaveAttribute("aria-expanded", "false");
    await answers.click();
    await expect(answers).toHaveAttribute("aria-expanded", "true");
    await expect(row.getByText("Vegan", { exact: true })).toBeVisible();
    await expect(row.getByText("Yes", { exact: true })).toBeVisible();
  });
});
