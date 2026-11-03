import { readFileSync } from "node:fs";
import { expect, type Page, type Route, test } from "@playwright/test";

/*
 * Officer attendance export (plan 6.8, 6.13). The success path downloads the real CSV from the
 * seeded event. The failure path stays a route mock on purpose: the seed has no officer whose
 * export the server refuses, and the officer who can see the button is allowed to download it. The
 * server's refusal is covered by the backend's attendance tests. This test checks that the dialog
 * shows the refusal and starts no download.
 */

/**
 * Signs in as the seeded officer and opens the roster of the seeded rover showcase.
 *
 * @param page - Page to sign in on.
 */
async function openRosterAsOfficer(page: Page): Promise<void> {
  await page.goto("/login?next=/events");
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Officer" }).click();
  await expect(page.getByTestId("user-menu")).toBeVisible();

  await page.getByText("Autonomous Rover Showcase", { exact: true }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: "Autonomous Rover Showcase" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Officer tools" }).click();
  await page.getByRole("button", { name: "View Full Roster" }).click();
  await expect(page.getByRole("button", { name: "Download attendance (CSV)" })).toBeVisible();
}

test.describe("officer attendance export", () => {
  test("the roster downloads as a CSV with the attendance columns", async ({ page }) => {
    await openRosterAsOfficer(page);

    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download attendance (CSV)" }).click();
    const file = await download;

    expect(file.suggestedFilename()).toMatch(/^attendance-.+\.csv$/);
    const path = await file.path();
    expect(path).not.toBeNull();
    const body = readFileSync(path as string, "utf8");
    expect(body.split(/\r?\n/)[0]).toBe("display_name,registration_status,checked_in_at,voided");
  });

  test("a refused export explains itself and starts no download", async ({ page }) => {
    await page.route(/\/api\/v1\/events\/[0-9a-f-]{36}\/attendance\.csv$/, async (route: Route) => {
      await route.fulfill({ status: 403, json: { detail: "Forbidden." } });
    });
    let downloaded = false;
    page.on("download", () => {
      downloaded = true;
    });

    await openRosterAsOfficer(page);
    await page.getByRole("button", { name: "Download attendance (CSV)" }).click();

    await expect(
      page.getByRole("alert").filter({
        hasText: "You do not have permission to download this attendance roster.",
      }),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Download attendance (CSV)" })).toBeEnabled();
    expect(downloaded).toBe(false);

    await page.getByRole("button", { name: "Dismiss download error" }).click();
    await expect(
      page.getByText("You do not have permission to download this attendance roster."),
    ).toHaveCount(0);
  });
});
