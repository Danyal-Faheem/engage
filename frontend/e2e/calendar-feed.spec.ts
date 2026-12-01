import { expect, type Locator, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/**
 * The monospace box in the My activity calendar section that holds the feed URL.
 *
 * @param page - Page showing My activity.
 * @returns The locator for the feed URL box.
 */
function feedUrlBox(page: Page): Locator {
  return page.getByRole("region", { name: "Calendar" }).locator(".font-mono");
}

test.describe("Calendar feed link on My activity", () => {
  // Turning a link off changes the seeded learner's data, so every test starts from the seed.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("the link URL is shown after reload, and turning it off stops the feed", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/me");
    await expect(page.getByRole("heading", { name: "My activity", exact: true })).toBeVisible();

    const box = feedUrlBox(page);
    await expect(box).toContainText(".ics?token=");
    const feedUrl = (await box.textContent())?.trim() ?? "";

    await page.reload();
    await expect(feedUrlBox(page)).toHaveText(feedUrl);

    await page.getByRole("button", { name: "Turn off link", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Turn off calendar link?" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Turn off link", exact: true }).click();

    await expect(page.getByRole("button", { name: /Subscribe to calendar/ })).toBeVisible();
    await expect(feedUrlBox(page)).toHaveCount(0);

    const revoked = await page.request.get(feedUrl);
    expect(revoked.status()).toBe(401);
  });

  test("a new link can be created after turning the old one off", async ({ page }) => {
    await signInAs(page, "Learner", "/me");
    await expect(feedUrlBox(page)).toContainText(".ics?token=");
    const oldUrl = (await feedUrlBox(page).textContent())?.trim() ?? "";

    await page.getByRole("button", { name: "Turn off link", exact: true }).click();
    await page
      .getByRole("dialog", { name: "Turn off calendar link?" })
      .getByRole("button", { name: "Turn off link", exact: true })
      .click();
    await page.getByRole("button", { name: /Subscribe to calendar/ }).click();

    await expect(feedUrlBox(page)).toContainText(".ics?token=");
    const newUrl = (await feedUrlBox(page).textContent())?.trim() ?? "";
    expect(newUrl).not.toBe(oldUrl);

    await page.reload();
    await expect(feedUrlBox(page)).toHaveText(newUrl);
    expect((await page.request.get(newUrl)).status()).toBe(200);
    expect((await page.request.get(oldUrl)).status()).toBe(401);
  });
});
