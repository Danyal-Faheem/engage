import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { FRONTEND_URL, reseedDemoData } from "./support/demo";

/** Seeded event whose check-in window is open now. Its PIN is 482913 (shown as 482 913). */
const ROVER_TITLE = "Autonomous Rover Showcase";
const ROVER_PIN = "482 913";
/** A room code as the present view prints it: two groups of four. */
const CODE_TEXT = /^[A-Z2-7]{4} [A-Z2-7]{4}$/;
const EXPIRED_COPY = "This code has expired or is not valid. Scan the screen again.";

// Check-ins and failed codes change the Rover registrations and the attempt counters that other
// specs read, so every test starts from the seeded facts and the suite leaves them that way.
test.beforeEach(() => {
  reseedDemoData();
});

test.afterAll(() => {
  reseedDemoData();
});

/**
 * Signs in through the fake OAuth provider as one of the seeded personas.
 *
 * @param page - Browser page to drive.
 * @param persona - Seeded user button label suffix.
 * @param next - Path the app should return to after sign-in.
 */
async function signInAs(page: Page, persona: "Learner" | "Officer", next: string) {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("link", { name: /Sign in with Campus edX/i }).click();
  await page.getByRole("button", { name: `Sign In as ${persona}` }).click();
}

/**
 * Looks up the seeded Rover event through the signed-in session's API access.
 *
 * @param page - A page signed in as someone who can see the event.
 * @returns The event UUID.
 */
async function roverEventId(page: Page): Promise<string> {
  const response = await page.request.get("/api/v1/events/?search=Autonomous%20Rover");
  expect(response.ok()).toBe(true);
  const body = (await response.json()) as { results: { id: string; title: string }[] };
  const event = body.results.find((item) => item.title === ROVER_TITLE);
  if (!event) throw new Error(`Seeded event "${ROVER_TITLE}" was not found`);
  return event.id;
}

/**
 * Reads the room code the present view is showing right now.
 *
 * @param page - The officer's present view.
 * @returns The code without its separating space.
 */
async function presentedCode(page: Page): Promise<string> {
  const code = page.getByText(CODE_TEXT);
  await expect(code).toBeVisible();
  return (await code.innerText()).replace(" ", "");
}

/**
 * Fails when the page has serious or critical WCAG 2.0/2.1 A or AA violations.
 *
 * @param page - Page to audit in its current state.
 * @param screen - Name used in the failure message.
 */
async function expectNoSeriousViolations(page: Page, screen: string) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  const serious = results.violations.filter(
    (violation) => violation.impact === "critical" || violation.impact === "serious",
  );
  expect(
    serious,
    `Accessibility violations on ${screen}: ${JSON.stringify(serious, null, 2)}`,
  ).toEqual([]);
}

test("officers can present a rotating QR code, its countdown and the PIN", async ({
  page,
}, testInfo) => {
  await signInAs(page, "Officer", "/");
  const eventId = await roverEventId(page);
  await page.goto(`/events/${eventId}/check-in/present`);

  await expect(page.getByRole("heading", { level: 1, name: ROVER_TITLE })).toBeVisible();
  await expect(page.getByRole("img", { name: "Check-in code" })).toBeVisible();
  await expect(page.getByText(/^Code changes in \d+ seconds?$/)).toBeVisible();
  // The static PIN stays hidden beside the rotating code until the officer asks for it.
  await expect(page.getByText(ROVER_PIN)).toHaveCount(0);
  await page.getByRole("button", { name: "Show PIN" }).click();
  await expect(page.getByText(ROVER_PIN)).toBeVisible();
  expect(await presentedCode(page)).toMatch(/^[A-Z2-7]{8}$/);
  await expectNoSeriousViolations(page, "present check-in");

  // Screenshots for review at phone and laptop widths, in both colour schemes.
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    for (const viewport of [
      { width: 375, height: 812 },
      { width: 1280, height: 800 },
    ]) {
      await page.setViewportSize(viewport);
      await testInfo.attach(`present-${colorScheme}-${viewport.width}.png`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    }
  }
});

test("a signed-out phone is returned to the scanned code and checks in with one tap", async ({
  browser,
  page,
}) => {
  await signInAs(page, "Officer", "/");
  const eventId = await roverEventId(page);
  await page.goto(`/events/${eventId}/check-in/present`);
  const code = await presentedCode(page);

  const phone = await browser.newContext({
    baseURL: FRONTEND_URL,
    viewport: { width: 375, height: 812 },
  });
  const student = await phone.newPage();
  await student.goto(`/events/${eventId}/check-in?code=${code}`);
  await student.getByRole("link", { name: /Sign in with Campus edX/i }).click();
  await student.getByRole("button", { name: "Sign In as Learner" }).click();

  await expect(student).toHaveURL(new RegExp(`/events/${eventId}/check-in\\?code=${code}`));
  await expect(student.getByRole("button", { name: "Check in", exact: true })).toBeVisible();
  await expectNoSeriousViolations(student, "student check-in");
  await student.getByRole("button", { name: "Check in", exact: true }).click();
  await expect(student.getByRole("heading", { name: "You're checked in." })).toBeVisible();
  await phone.close();
});

test("officers can open the pass scanner and search for an attendee", async ({ page }) => {
  await signInAs(page, "Officer", "/");
  const eventId = await roverEventId(page);
  await page.goto(`/events/${eventId}`);
  // Officer tools start collapsed for a published event, so open them first.
  const tools = page.getByRole("button", { name: "Officer tools" });
  await tools.click();
  await expect(tools).toHaveAttribute("aria-expanded", "true");
  await page.getByRole("button", { name: "Scan passes" }).click();
  const sheet = page.getByRole("dialog", { name: "Scan passes" });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByRole("searchbox", { name: "Search attendee" })).toBeVisible();
  await sheet.getByRole("searchbox", { name: "Search attendee" }).fill("no such attendee");
  await expect(sheet.getByText("No registered attendees match that search.")).toBeVisible();
  await expect(sheet.getByRole("heading", { name: "Last scans" })).toBeVisible();
});

test("an expired code gets plain copy, the no-code page explains itself, and officers only see the present view", async ({
  page,
}) => {
  await signInAs(page, "Learner", "/");
  const eventId = await roverEventId(page);

  await page.goto(`/events/${eventId}/check-in?code=AAAAAAAA`);
  await page.getByRole("button", { name: "Check in", exact: true }).click();
  await expect(page.getByRole("alert")).toHaveText(EXPIRED_COPY);

  await page.goto(`/events/${eventId}/check-in`);
  await expect(
    page.getByText("Scan the code on the event screen to check in.", { exact: false }),
  ).toBeVisible();

  await page.goto(`/events/${eventId}/check-in/present`);
  await expect(page.getByRole("alert")).toHaveText(
    "Only event officers can show the check-in code.",
  );
});
