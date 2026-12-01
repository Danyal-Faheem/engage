import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Content reports (F6): a member reports an update they can see, campus staff find it in the
 * flagged content queue and remove it. The update leaves the member's feed, and the member is told
 * the outcome in the bell without anyone's name on it.
 */

const CLUB_PATH = "/clubs/robotics-society";
const TITLE = "Lab cleanup moved to Friday";
const BODY = "Bring gloves. Ignore the spam link in the old notice.";
const DETAILS = "Old notice with a spam link.";
const OUTCOME = "Campus staff reviewed the update you reported and removed it.";

test.describe("content reports", () => {
  // Posting, joining and reporting write to the seeded database, so each test reseeds.
  test.beforeEach(() => {
    reseedDemoData();
  });
  test.afterEach(() => {
    reseedDemoData();
  });

  test("a member reports an update, staff remove it, and the member is told the outcome", async ({
    browser,
  }) => {
    const memberContext = await browser.newContext();
    const member = await memberContext.newPage();
    await signInAs(member, "Learner", CLUB_PATH);
    const join = member.getByRole("button", { name: "Join club" });
    const leave = member.getByRole("button", { name: "Leave club" });
    await expect(join.or(leave)).toBeVisible();
    if (await join.isVisible()) {
      await join.click();
    }
    await expect(leave).toBeVisible();

    const officerContext = await browser.newContext();
    const officer = await officerContext.newPage();
    await signInAs(officer, "Officer", CLUB_PATH);
    await officer.getByRole("button", { name: "Post update" }).click();
    const compose = officer.getByRole("dialog", { name: "Post update" });
    await compose.getByLabel("Title").fill(TITLE);
    await compose.getByLabel("Update").fill(BODY);
    await compose.getByRole("button", { name: "Post update" }).click();
    await expect(compose).toHaveCount(0);
    await expect(officer.getByRole("heading", { name: TITLE })).toBeVisible();

    // The member reports the update from the club page.
    await member.reload();
    await expect(member.getByRole("heading", { name: TITLE })).toBeVisible();
    await member.getByRole("button", { name: "Report this update" }).click();
    const sheet = member.getByRole("dialog", { name: "Report this update" });
    await sheet.getByRole("radio", { name: "Spam or advertising" }).check();
    await sheet.getByLabel(/Details/).fill(DETAILS);
    await sheet.getByRole("button", { name: "Send report" }).click();
    await expect(sheet.getByText("Thanks. Staff will review this.")).toBeVisible();
    await sheet.getByRole("button", { name: "Done" }).click();
    await expect(sheet).toHaveCount(0);

    // Campus staff see the report in the queue and remove the update.
    const adminContext = await browser.newContext();
    const admin = await adminContext.newPage();
    await signInAs(admin, "Admin", "/manage/flagged-content");
    await expect(admin.getByRole("heading", { name: "Flagged content" })).toBeVisible();
    const row = admin.getByRole("row").filter({ hasText: TITLE });
    await expect(row).toContainText("1 spam");
    await expect(row).toContainText(DETAILS);
    await row.getByRole("button", { name: "Remove content" }).click();
    const confirm = admin.getByRole("dialog", { name: "Remove content" });
    await confirm.getByLabel(/Note for the record/).fill("Spam link in the body.");
    await confirm.getByRole("button", { name: "Remove content" }).click();
    await expect(confirm).toHaveCount(0);
    await expect(admin.getByText("No open reports")).toBeVisible();

    // The update is gone from the member's feed, and the member hears the outcome.
    await member.reload();
    await expect(member.getByRole("heading", { name: TITLE })).toHaveCount(0);
    await member.getByTestId("notification-bell").click();
    const inbox = member.getByRole("dialog", { name: "Notifications" });
    await expect(inbox.getByText(OUTCOME)).toBeVisible();
    await expect(inbox).not.toContainText("Dean Smith");
    await expect(inbox).not.toContainText("Spam link in the body.");
  });
});
