import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Editing and duplicating events, the online join link, accessibility notes and free food. The
 * seeded officer of the robotics society runs "Future of AI in Space Robotics", which the seed
 * publishes with a location, so each test starts from the same facts.
 */

/** The seeded event every test in this file changes. */
const EVENT_TITLE = "Future of AI in Space Robotics";

/** The club the seeded officer runs, which hosts the seeded event. */
const CLUB_NAME = "Robotics & Autonomous Systems Society";

/**
 * Opens the seeded event from the events list, with the officer's tools collapsed as they are for
 * a published event.
 *
 * @param page - The page, signed in as the seeded officer.
 */
async function openSeededEvent(page: Page): Promise<void> {
  await page.goto("/events");
  await page.getByRole("link", { name: EVENT_TITLE, exact: true }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: EVENT_TITLE })).toBeVisible();
}

/**
 * Opens the officer tools on the event page, if they are collapsed.
 *
 * @param page - The event page, signed in as the seeded officer.
 */
async function openOfficerTools(page: Page): Promise<void> {
  const toggle = page.getByRole("button", { name: "Officer tools", exact: true });
  if ((await toggle.getAttribute("aria-expanded")) !== "true") {
    await toggle.click();
  }
}

/**
 * Fails the test on any serious or critical axe violation.
 *
 * @param page - The page to check.
 * @param what - What the page is, for the failure message.
 */
async function expectNoSeriousA11yViolations(page: Page, what: string): Promise<void> {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  const serious = results.violations.filter(
    (violation) => violation.impact === "critical" || violation.impact === "serious",
  );
  expect(
    serious,
    `Accessibility violations on ${what}: ${JSON.stringify(serious, null, 2)}`,
  ).toEqual([]);
}

test.describe("edit an event", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "The event edit spec runs in Chromium.",
  );

  // Every test starts from the seeded facts, as the other event specs do.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer changes the location from officer tools and sees it on the event page", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openSeededEvent(page);
    await openOfficerTools(page);
    await page.getByRole("button", { name: "Edit event", exact: true }).click();

    await expect(page).toHaveURL(/\/manage\/events\/[0-9a-f-]{36}\/edit$/);
    await expect(page.getByRole("heading", { level: 1, name: "Edit event" })).toBeVisible();
    await expect(page.getByText(`Club: ${CLUB_NAME}`)).toBeVisible();
    await expectNoSeriousA11yViolations(page, "the edit event page");
    // The time or place notice is explained on every upcoming published event, RSVPs or not. It
    // sits under both Starts and Location, so the first match is enough.
    await expect(
      page
        .getByText("People who RSVP'd or marked Interested get a notice when the time or place")
        .first(),
    ).toBeVisible();

    // The field is labelled "Location (optional)", so the name is matched by its start.
    await page.getByRole("textbox", { name: /^Location/ }).fill("Auditorium C");
    await page.getByRole("button", { name: "Save changes", exact: true }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByText("Auditorium C")).toBeVisible();
  });

  test("the app's own messages explain a link that is not https and a blank title", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openSeededEvent(page);
    await openOfficerTools(page);
    await page.getByRole("button", { name: "Edit event", exact: true }).click();

    // The browser's own checks are off, so the server's link message is what the officer sees. The
    // field's error element is checked, because the hint under the field repeats the same sentence.
    const link = page.getByRole("textbox", { name: /^Online link/ });
    await link.fill("meet example");
    await page.getByRole("button", { name: "Save changes", exact: true }).click();
    await expect(link).toHaveAttribute("aria-invalid", "true");
    await expect(page.locator("#event-online-url-error")).toHaveText(
      "Use a link that starts with https://.",
    );
    await expect(page).toHaveURL(/\/manage\/events\/[0-9a-f-]{36}\/edit$/);

    // A blank title is refused by the app before anything is sent, and the old link message goes.
    await link.fill("");
    const title = page.getByRole("textbox", { name: "Title", exact: true });
    await title.fill("");
    await page.getByRole("button", { name: "Save changes", exact: true }).click();
    await expect(title).toHaveAttribute("aria-invalid", "true");
    await expect(page.locator("#event-title-error")).toHaveText("Enter a title for the event.");
    await expect(page.locator("#event-online-url-error")).toHaveCount(0);
    await expect(page).toHaveURL(/\/manage\/events\/[0-9a-f-]{36}\/edit$/);
  });
});

test.describe("duplicate an event", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "The event copy spec runs in Chromium.",
  );

  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer copies the seeded event, and the copy is saved as a draft with the same title and place", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openSeededEvent(page);
    await openOfficerTools(page);
    await page.getByRole("button", { name: "Duplicate", exact: true }).click();

    await expect(page).toHaveURL(/\/manage\/events\/new\?copy=[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();
    await expect(page.getByText(`Copied from “${EVENT_TITLE}”.`)).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Title", exact: true })).toHaveValue(
      EVENT_TITLE,
    );
    await expect(page.getByRole("textbox", { name: /^Location/ })).toHaveValue("Auditorium B");
    // The copy is moved at least a week after the seeded event, onto a date that is still to come.
    const starts = await page.getByLabel("Starts", { exact: true }).inputValue();
    expect(Date.parse(starts)).toBeGreaterThan(Date.now());

    await page.getByRole("button", { name: "Create event", exact: true }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { level: 1, name: EVENT_TITLE })).toBeVisible();
    await expect(page.getByText("Draft", { exact: true }).first()).toBeVisible();
  });
});

test.describe("online link and accessibility notes", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "The online link spec runs in Chromium.",
  );

  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer adds a join link and notes, and a learner sees the link only after they RSVP", async ({
    page,
    browser,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openSeededEvent(page);
    await openOfficerTools(page);
    await page.getByRole("button", { name: "Edit event", exact: true }).click();
    await page
      .getByRole("textbox", { name: /^Online link/ })
      .fill("https://meet.example.org/space-robotics");
    await page
      .getByRole("textbox", { name: /^Accessibility/ })
      .fill("Step-free entrance from the east doors.");
    await page.getByRole("button", { name: "Save changes", exact: true }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    // The officer runs the event, so the link is shown to them with a note about who sees it.
    await expect(page.getByRole("link", { name: /^Join online/ })).toBeVisible();
    await expect(page.getByText("Only people who RSVP see this link.")).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: "Accessibility" })).toBeVisible();
    // The share row comes before the notes, so a jump to the next heading does not land on it.
    const copyLinkBox = await page
      .getByRole("button", { name: "Copy link", exact: true })
      .boundingBox();
    const notesHeadingBox = await page
      .getByRole("heading", { level: 2, name: "Accessibility" })
      .boundingBox();
    expect(copyLinkBox?.y).toBeLessThan(notesHeadingBox?.y ?? 0);

    // A learner in a fresh browser sees that a link exists, but not the link, until they RSVP.
    const learnerContext = await browser.newContext();
    try {
      const learner = await learnerContext.newPage();
      await signInAs(learner, "Learner", "/events");
      await learner.getByRole("link", { name: EVENT_TITLE, exact: true }).first().click();
      await expect(learner.getByText("Online link shared after you RSVP")).toBeVisible();
      await expect(learner.getByRole("link", { name: /^Join online/ })).toHaveCount(0);

      await learner.getByRole("button", { name: "RSVP", exact: true }).click();
      await expect(learner.getByRole("link", { name: /^Join online/ })).toBeVisible();
      await expect(learner.getByRole("heading", { level: 2, name: "Accessibility" })).toBeVisible();
      await expect(learner.getByText("Step-free entrance from the east doors.")).toBeVisible();
    } finally {
      await learnerContext.close();
    }
  });
});

test.describe("free food", () => {
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "The free food spec runs in Chromium.",
  );

  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer marks an event as providing food, and a learner finds it with the Free food filter", async ({
    page,
    browser,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openSeededEvent(page);
    await openOfficerTools(page);
    await page.getByRole("button", { name: "Edit event", exact: true }).click();
    await page.getByRole("checkbox", { name: /^Free food/ }).check();
    await page.getByRole("button", { name: "Save changes", exact: true }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByText("Free food", { exact: true })).toBeVisible();

    const learnerContext = await browser.newContext();
    try {
      const learner = await learnerContext.newPage();
      await signInAs(learner, "Learner", "/events");
      await learner.getByRole("button", { name: "Free food", exact: true }).click();

      await expect(learner.getByRole("link", { name: EVENT_TITLE, exact: true })).toBeVisible();
      await expect(
        learner.getByRole("link", { name: "ROS2 Navigation Workshop", exact: true }),
      ).toHaveCount(0);
    } finally {
      await learnerContext.close();
    }
  });
});
