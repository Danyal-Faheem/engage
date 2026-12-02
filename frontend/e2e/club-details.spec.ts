import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { FRONTEND_URL, reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/** Name and path of the seeded robotics club, which the Officer persona presides over. */
const CLUB_NAME = "Robotics & Autonomous Systems Society";
const CLUB_PATH = "/clubs/robotics-society";

/** Details the Officer saves. Each is distinct text the assertions can find on the page. */
const MEETING = "Tuesdays, 6–8 pm, Engineering 204";
const LINK_NAME = "Build log";
const LINK_URL = "https://robotics.example.org/build-log";
const CHAT_URL = "https://chat.example.org/robotics-society";

/**
 * Fails the test when the page has a serious or critical accessibility problem.
 *
 * @param page - The page to scan.
 * @param include - CSS selector to limit the scan to, such as an open dialog.
 */
async function expectNoSeriousViolations(page: Page, include?: string): Promise<void> {
  let builder = new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]);
  if (include) builder = builder.include(include);
  const results = await builder.analyze();
  const serious = results.violations.filter(
    (violation) => violation.impact === "critical" || violation.impact === "serious",
  );
  expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
}

/**
 * Opens the robotics profile and waits for its heading.
 *
 * @param page - Page signed in to any persona.
 */
async function openClub(page: Page): Promise<void> {
  await page.goto(CLUB_PATH);
  await expect(page.getByRole("heading", { level: 1, name: CLUB_NAME })).toBeVisible();
}

/**
 * The officer checklist, found by its heading.
 *
 * @param page - The club profile page.
 * @returns The checklist region.
 */
function checklist(page: Page) {
  return page.getByRole("region", { name: "Get your club page ready" });
}

/**
 * Saves the meeting time, one link and the group chat link from the Manage club menu.
 *
 * @param page - Page signed in as the robotics officer, on the club profile.
 */
async function saveClubDetails(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Manage club" }).click();
  await page.getByRole("menuitem", { name: "Edit club" }).click();
  const dialog = page.getByRole("dialog", { name: /Edit club/ });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("When you meet (optional)").fill(MEETING);
  await dialog.getByRole("button", { name: "Add link" }).click();
  await dialog.getByLabel("Link name").fill(LINK_NAME);
  await dialog.getByLabel("Link", { exact: true }).fill(LINK_URL);
  await dialog.getByLabel("Group chat link (optional)").fill(CHAT_URL);
  await dialog.getByRole("button", { name: "Save changes" }).click();
  await expect(dialog).toBeHidden();
}

test.describe("club details and the officer checklist", () => {
  // Saving changes the seeded robotics club, so every test starts from the seed and the last
  // test leaves it as the seed made it.
  test.beforeEach(() => {
    reseedDemoData();
  });
  test.afterAll(() => {
    reseedDemoData();
  });

  test("an officer finishes the club page from the checklist, and the profile shows the details", async ({
    page,
  }) => {
    await signInAs(page, "Officer", CLUB_PATH);
    await openClub(page);
    // The seeded club has a logo, cover, description, contact and an upcoming event. Only the
    // meeting time is missing.
    await expect(checklist(page).getByText("5 of 6 done")).toBeVisible();

    await checklist(page).getByRole("button", { name: "Edit club" }).click();
    const dialog = page.getByRole("dialog", { name: /Edit club/ });
    await expect(dialog).toBeVisible();
    await dialog.getByLabel("When you meet (optional)").fill(MEETING);
    await dialog.getByRole("button", { name: "Add link" }).click();
    await dialog.getByLabel("Link name").fill(LINK_NAME);
    await dialog.getByLabel("Link", { exact: true }).fill(LINK_URL);
    await dialog.getByLabel("Group chat link (optional)").fill(CHAT_URL);
    await expectNoSeriousViolations(page, '[role="dialog"]');
    await dialog.getByRole("button", { name: "Save changes" }).click();
    await expect(dialog).toBeHidden();

    // Saving the meeting time completes the page, so the checklist goes.
    await expect(checklist(page)).toBeHidden();
    await expect(page.getByText(MEETING, { exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: LINK_NAME })).toHaveAttribute("href", LINK_URL);
    await expect(page.getByRole("link", { name: "Group chat" })).toHaveAttribute("href", CHAT_URL);
    await expectNoSeriousViolations(page);
  });

  test("an officer can hide the checklist for good, and a student never sees it", async ({
    page,
    browser,
  }) => {
    await signInAs(page, "Officer", CLUB_PATH);
    await openClub(page);
    await expect(checklist(page).getByText("5 of 6 done")).toBeVisible();
    await expectNoSeriousViolations(page);

    await checklist(page).getByRole("button", { name: "Hide" }).click();
    await expect(checklist(page)).toBeHidden();
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: CLUB_NAME })).toBeVisible();
    await expect(checklist(page)).toBeHidden();

    const studentContext = await browser.newContext({ baseURL: FRONTEND_URL });
    try {
      const student = await studentContext.newPage();
      await signInAs(student, "Learner", CLUB_PATH);
      await openClub(student);
      await expect(student.getByText("Get your club page ready")).toHaveCount(0);
    } finally {
      await studentContext.close();
    }
  });

  test("a student sees the group chat link only after joining, and the directory shows the meeting time", async ({
    page,
    browser,
  }) => {
    const officerContext = await browser.newContext({ baseURL: FRONTEND_URL });
    try {
      const officer = await officerContext.newPage();
      await signInAs(officer, "Officer", CLUB_PATH);
      await openClub(officer);
      await saveClubDetails(officer);
    } finally {
      await officerContext.close();
    }

    await signInAs(page, "Learner", CLUB_PATH);
    await openClub(page);
    await expect(page.getByText(MEETING, { exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: LINK_NAME })).toBeVisible();
    // Before joining, the student gets no hint that a chat link exists.
    await expect(page.getByRole("link", { name: "Group chat" })).toHaveCount(0);
    await expect(page.getByText("Only members see this link.")).toHaveCount(0);

    await page.getByRole("button", { name: "Join club" }).click();
    await expect(page.getByRole("link", { name: "Group chat" })).toHaveAttribute("href", CHAT_URL);
    await expect(page.getByText("Only members see this link.")).toBeVisible();
    await expectNoSeriousViolations(page);

    // The clubs directory is the home page.
    await page.goto("/");
    await expect(page.getByText(MEETING, { exact: true })).toBeVisible();
  });

  test("the edit form says what to fix before it saves", async ({ page }) => {
    await signInAs(page, "Officer", CLUB_PATH);
    await openClub(page);
    await checklist(page).getByRole("button", { name: "Edit club" }).click();
    const dialog = page.getByRole("dialog", { name: /Edit club/ });
    await expect(dialog).toBeVisible();

    await dialog.getByRole("button", { name: "Add link" }).click();
    await dialog.getByLabel("Link", { exact: true }).fill("https://example.org/sign-up");
    await dialog.getByRole("button", { name: "Save changes" }).click();
    await expect(
      dialog.getByText("Fill in both the name and the link, or remove the row.", { exact: true }),
    ).toBeVisible();

    await dialog.getByLabel("Link name").fill("Sign up");
    await dialog.getByLabel("Link", { exact: true }).fill("http://example.org/sign-up");
    await dialog.getByLabel("Group chat link (optional)").fill("http://chat.example.org");
    await dialog.getByRole("button", { name: "Save changes" }).click();
    // One message under the link row and one under the chat link. The chat hint is not an error.
    await expect(
      dialog.getByText("Check this link. It must be a full https:// address with no spaces.", {
        exact: true,
      }),
    ).toHaveCount(2);
    await expect(dialog).toBeVisible();

    await dialog.getByRole("button", { name: /^Remove link/ }).click();
    await expect(dialog.getByLabel("Link name")).toHaveCount(0);
    await expect(dialog.getByRole("button", { name: "Add link" })).toBeFocused();
    await dialog.getByLabel("Group chat link (optional)").fill("");
    await dialog.getByRole("button", { name: "Save changes" }).click();
    await expect(dialog).toBeHidden();
  });
});
