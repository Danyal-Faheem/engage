import { expect, test } from "@playwright/test";
import { reseedDemoData, runManage } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Club updates (C6): an officer posts an update on the club page, the background worker delivers
 * it, and a member sees it on the club page and in the notification bell. The member joins before
 * the worker runs, because the fan-out reads the membership when it runs.
 */

const CLUB = "Robotics & Autonomous Systems Society";
const CLUB_PATH = "/clubs/robotics-society";
const TITLE = "Rover field day moved to Saturday";
const LINK = "https://campus.edu/rover-map";
const BODY = `Bring boots and a charged battery. Map: ${LINK}`;

test.describe("club updates", () => {
  // Posting and joining write to the seeded database, so each test reseeds.
  test.beforeEach(() => {
    reseedDemoData();
  });
  test.afterEach(() => {
    reseedDemoData();
  });

  test("an officer posts an update that a member sees on the club page and in the bell", async ({
    browser,
  }) => {
    const memberContext = await browser.newContext();
    const member = await memberContext.newPage();
    await signInAs(member, "Learner", CLUB_PATH);
    // Wait for the profile to load, so the join control is known before deciding to join.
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
    await expect(officer.getByRole("heading", { name: "Updates" })).toBeVisible();
    await officer.getByRole("button", { name: "Post update" }).click();

    const compose = officer.getByRole("dialog", { name: "Post update" });
    await compose.getByLabel("Title").fill(TITLE);
    await compose.getByLabel("Update").fill(BODY);
    await expect(compose.getByText(`Preview`)).toBeVisible();
    await compose.getByRole("button", { name: "Post update" }).click();
    await expect(compose).toHaveCount(0);
    await expect(officer.getByRole("heading", { name: TITLE })).toBeVisible();
    await expect(officer.getByRole("link", { name: LINK })).toBeVisible();

    // The fan-out is a background job. The e2e backend has no running worker, so run one pass.
    runManage("engage_worker --once");

    await member.reload();
    await expect(member.getByRole("heading", { name: TITLE })).toBeVisible();
    await expect(member.getByRole("link", { name: LINK })).toBeVisible();

    const bell = member.getByTestId("notification-bell");
    await bell.click();
    const inbox = member.getByRole("dialog", { name: "Notifications" });
    await expect(inbox).toBeVisible();
    const row = inbox.getByRole("link", { name: new RegExp(`New update from ${CLUB}: ${TITLE}`) });
    await expect(row).toBeVisible();
    await row.click();
    await expect(member).toHaveURL(new RegExp(`${CLUB_PATH}$`));
  });
});
