import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Club registration (D2): a student starts a club and names two founders. Each founder confirms
 * on their own account. The student sends the application, a staff member approves it, and the
 * club then appears in the directory. Each person signs in through their own browser context.
 */

const CLUB = "Lantern Makers Club";
const PURPOSE = "We build paper lanterns for the winter festival and teach the craft.";
const APPLICATION_URL = /\/club-applications\/[0-9a-f-]{36}$/;

test.describe("club registration", () => {
  // Starting, confirming and approving write to the seeded database, so the spec reseeds before
  // and after, and later specs start from the demo data.
  test.beforeAll(() => {
    reseedDemoData();
  });
  test.afterAll(() => {
    reseedDemoData();
  });

  test("a student starts a club, founders confirm, staff approve, and the club is listed", async ({
    browser,
  }) => {
    const studentContext = await browser.newContext();
    const student = await studentContext.newPage();
    await signInAs(student, "Learner", "/club-applications/new");

    await expect(student.getByRole("heading", { name: "Start a club" })).toBeVisible();
    await student.getByLabel("Club name").fill(CLUB);
    await expect(student.getByLabel("Web address")).toHaveValue("lantern-makers-club");
    await student.getByLabel("What the club does").fill(PURPOSE);
    await student.getByRole("button", { name: "Save draft" }).click();
    await expect(student).toHaveURL(APPLICATION_URL);
    const applicationPath = new URL(student.url()).pathname;

    await student.getByLabel("Founder's email").fill("officer@campus.edu");
    await student.getByRole("button", { name: "Add founder" }).click();
    await expect(student.getByText("Waiting to confirm").first()).toBeVisible();
    await student.getByLabel("Founder's email").fill("instructor@campus.edu");
    await student.getByRole("button", { name: "Add founder" }).click();
    await expect(
      student.getByRole("listitem").filter({ hasText: "Riley Instructor" }),
    ).toBeVisible();

    // Two founders have not confirmed yet, so the send action stays off and says why.
    await expect(student.getByRole("button", { name: "Send for review" })).toBeDisabled();
    await expect(student.getByText("Waiting for 2 more founders to confirm.")).toBeVisible();

    const formResults = await new AxeBuilder({ page: student })
      .include("main")
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(formResults.violations).toEqual([]);

    for (const persona of ["Officer", "Instructor"] as const) {
      const founderContext = await browser.newContext();
      const founder = await founderContext.newPage();
      await signInAs(founder, persona, applicationPath);
      const confirmButton = founder.getByRole("button", { name: "Confirm you're a founder" });
      await expect(confirmButton).toBeVisible();
      await confirmButton.click();
      await expect(founder.getByText("Confirmed").first()).toBeVisible();
      await founderContext.close();
    }

    await student.reload();
    await expect(student.getByRole("button", { name: "Send for review" })).toBeEnabled();
    await student.getByRole("button", { name: "Send for review" }).click();
    await expect(student.getByText("Sent for review").first()).toBeVisible();
    await studentContext.close();

    const staffContext = await browser.newContext();
    const staff = await staffContext.newPage();
    await signInAs(staff, "Admin", "/manage/club-reviews");
    await expect(
      staff.getByRole("heading", { name: "Club applications and renewals" }),
    ).toBeVisible();
    await expect(staff.getByRole("cell", { name: CLUB })).toBeVisible();

    const results = await new AxeBuilder({ page: staff })
      .include("main")
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(results.violations).toEqual([]);

    await staff.getByRole("button", { name: `Approve ${CLUB}` }).click();
    await expect(staff.getByRole("cell", { name: CLUB })).toHaveCount(0);
    await staffContext.close();

    const directoryContext = await browser.newContext();
    const directory = await directoryContext.newPage();
    await signInAs(directory, "Learner", "/");
    await expect(directory.getByText(CLUB).first()).toBeVisible();
    await directoryContext.close();
  });
});
