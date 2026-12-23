import { readFileSync } from "node:fs";
import { expect, type Page, type Route, test } from "@playwright/test";
import { signInAs } from "./support/session";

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
  await page.getByRole("link", { name: /Sign in with Campus edX/i }).click();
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

test.describe("officer roster table", () => {
  test("sorts by a header and exposes aria-sort", async ({ page }) => {
    await openRosterAsOfficer(page);
    const table = page.getByRole("table", {
      name: "Registered attendees for Autonomous Rover Showcase",
    });
    const header = table.getByRole("columnheader", { name: "Attendee" });
    await expect(header).toHaveAttribute("aria-sort", "none");
    await header.getByRole("button").click();
    await expect(header).toHaveAttribute("aria-sort", "ascending");
    await header.getByRole("button").click();
    await expect(header).toHaveAttribute("aria-sort", "descending");
  });

  test("stacks into blocks under 640px without sideways scroll", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await openRosterAsOfficer(page);
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("table")).toHaveCount(0);
    await expect(dialog.getByRole("button", { name: /^Check in / }).first()).toBeVisible();
    const overflow = await dialog.evaluate((el) => {
      const scrollers = [el, ...Array.from(el.querySelectorAll("*"))];
      return scrollers
        .filter(
          (node) =>
            !node.classList.contains("sr-only") &&
            node.scrollWidth > node.clientWidth + 1 &&
            getComputedStyle(node).overflowX !== "visible",
        )
        .map((node) => `${node.tagName}.${node.className}`);
    });
    expect(overflow).toEqual([]);
  });
});

test.describe("officer attendance corrections", () => {
  // The refusal is a route mock: the e2e backend raises every write limit, because the specs share
  // a few seeded people. The limit itself is covered by the backend's tests.
  test("a refused void says why and when to try again", async ({ page }, testInfo) => {
    const refusal = "Too many attempts. Try again in 12 minutes.";
    await page.route(/\/api\/v1\/events\/[0-9a-f-]{36}\/void-attendance\/$/, (route: Route) =>
      route.fulfill({ status: 429, json: { detail: refusal } }),
    );
    await signInAs(page, "Officer", "/events?tab=past");
    await page.getByRole("link", { name: "ROS2 Navigation Workshop", exact: true }).click();
    await page.getByRole("button", { name: "Officer tools" }).click();
    await page.getByRole("button", { name: "View Full Roster" }).click();

    await page
      .getByRole("button", { name: /^Void attendance for / })
      .first()
      .click();

    await expect(page.getByRole("alert").filter({ hasText: refusal })).toBeVisible();
    for (const colorScheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme });
      for (const width of [375, 1280]) {
        await page.setViewportSize({ width, height: 900 });
        await page.screenshot({ path: testInfo.outputPath(`void-${width}-${colorScheme}.png`) });
      }
    }

    await page.getByRole("button", { name: "Dismiss attendance error" }).click();
    await expect(page.getByText(refusal)).toHaveCount(0);
  });
});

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
    expect(body.split(/\r?\n/)[0]).toBe(
      "display_name,registration_status,checked_in_at,voided,source",
    );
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
