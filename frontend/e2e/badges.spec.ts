import { expect, test } from "@playwright/test";
import { reseedDemoData, runManage } from "./support/demo";
import { signInAs } from "./support/session";

/** The campus badge the seed adds. It is the name in `DEMO_BADGE_NAME` in the seed command. */
const BADGE_NAME = "Checked in at a club event";

test.describe("Badges on the involvement record", () => {
  // The seed adds the badge class. The evaluator then awards it from the learner's seeded check-in,
  // which is the same path the nightly worker takes.
  test.beforeEach(() => {
    reseedDemoData({ badge: true });
    runManage("engage_evaluate_badges");
  });

  test("a learner sees an earned badge on their record and on the shared record", async ({
    page,
    browser,
  }) => {
    await signInAs(page, "Learner", "/me");
    await page.getByRole("link", { name: "Your involvement record" }).click();
    await expect(
      page.getByRole("heading", { name: "Your involvement record", exact: true }),
    ).toBeVisible();

    const badges = page.getByRole("region", { name: "Badges" });
    await expect(badges.getByText(BADGE_NAME, { exact: true })).toBeVisible();
    await expect(badges.getByText(/^Issued by .+ · /)).toBeVisible();

    const share = page.getByRole("region", { name: "Share your record" });
    await share.getByRole("button", { name: "Make link", exact: true }).click();
    await expect(page.getByText("Your new link", { exact: true })).toBeVisible();
    const shareUrl = (await share.locator(".font-mono").textContent())?.trim() ?? "";

    // A fresh browser context has no session, so the shared record must show the badge without one.
    const visitor = await browser.newContext();
    try {
      const sharedPage = await visitor.newPage();
      await sharedPage.goto(shareUrl);
      await expect(
        sharedPage.getByRole("heading", { name: "Involvement record", exact: true }),
      ).toBeVisible();
      const sharedBadges = sharedPage.getByRole("region", { name: "Badges" });
      await expect(sharedBadges.getByText(BADGE_NAME, { exact: true })).toBeVisible();
    } finally {
      await visitor.close();
    }
  });
});
