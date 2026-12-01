import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/**
 * The Share section of the record page. It is a labelled region, so it is found by its name.
 *
 * @param page - Page showing the record.
 * @returns The locator for the share section.
 */
function shareSection(page: Page) {
  return page.getByRole("region", { name: "Share your record" });
}

test.describe("Involvement record and share links", () => {
  // Creating and revoking links changes the seeded learner's data, so every test starts from the seed.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a learner shares the record, the link opens without signing in, and revoking it ends access", async ({
    page,
    browser,
  }) => {
    await signInAs(page, "Learner", "/me");
    await page.getByRole("link", { name: "Your involvement record" }).click();
    await expect(
      page.getByRole("heading", { name: "Your involvement record", exact: true }),
    ).toBeVisible();

    const share = shareSection(page);
    await share.getByRole("button", { name: "Make link", exact: true }).click();
    await expect(page.getByText("Your new link", { exact: true })).toBeVisible();
    const shareUrl = (await share.locator(".font-mono").textContent())?.trim() ?? "";
    expect(shareUrl).toMatch(/\/record\/[A-Za-z0-9_-]{20,}$/);
    const token = new URL(shareUrl).pathname.replace("/record/", "");

    // The token is shown once: after a reload only the live link remains, not its URL.
    await page.reload();
    await expect(
      page.getByRole("heading", { name: "Your involvement record", exact: true }),
    ).toBeVisible();
    await expect(page.getByText("Your new link", { exact: true })).toHaveCount(0);
    await expect(share.getByRole("button", { name: /Revoke link/ })).toHaveCount(1);
    await expect(share.locator(".font-mono")).toHaveCount(0);

    // Printed, the student's page keeps the record and hides the navigation and every control.
    await page.emulateMedia({ media: "print" });
    await expect(page.getByRole("button", { name: "Print or save as PDF" })).toBeHidden();
    await expect(shareSection(page)).toBeHidden();
    await expect(page.getByRole("navigation", { name: "Primary" })).toBeHidden();
    await expect(
      page.getByRole("heading", { name: "Your involvement record", exact: true }),
    ).toBeVisible();
    await page.emulateMedia({ media: "screen" });

    // A fresh browser context has no session, so the shared page must open without signing in.
    const visitor = await browser.newContext();
    try {
      const sharedPage = await visitor.newPage();
      await sharedPage.goto(shareUrl);
      await expect(
        sharedPage.getByRole("heading", { name: "Involvement record", exact: true }),
      ).toBeVisible();
      await expect(sharedPage.getByText(/^Shared by .+ · expires /)).toBeVisible();

      // Printed, the shared record must still carry its "Shared by" line.
      await sharedPage.emulateMedia({ media: "print" });
      await expect(sharedPage.getByText(/^Shared by .+ · expires /)).toBeVisible();
      await sharedPage.emulateMedia({ media: "screen" });
      await expect(sharedPage.getByRole("button", { name: "Print or save as PDF" })).toHaveCount(0);
      await expect(sharedPage.getByRole("region", { name: "Share your record" })).toHaveCount(0);

      await share.getByRole("button", { name: /Revoke link/ }).click();
      const dialog = page.getByRole("dialog", { name: "Turn off this link?" });
      await expect(dialog).toBeVisible();
      await dialog.getByRole("button", { name: "Turn off link", exact: true }).click();
      await expect(dialog).not.toBeVisible();
      await expect(share.getByText("You have no live links.")).toBeVisible();

      await sharedPage.reload();
      await expect(
        sharedPage.getByRole("heading", { name: "This record link is not available" }),
      ).toBeVisible();
      const api = await visitor.request.get(new URL(`/api/v1/record/${token}/`, shareUrl).href);
      expect(api.status()).toBe(404);
    } finally {
      await visitor.close();
    }
  });
});
