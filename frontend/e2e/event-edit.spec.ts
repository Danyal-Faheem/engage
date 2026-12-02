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

    // The field is labelled "Location (optional)", so the name is matched by its start.
    await page.getByRole("textbox", { name: /^Location/ }).fill("Auditorium C");
    await page.getByRole("button", { name: "Save changes", exact: true }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByText("Auditorium C")).toBeVisible();
  });
});
