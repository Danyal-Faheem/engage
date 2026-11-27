import fs from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

const VIEWPORTS = [
  { name: "mobile-375", width: 375, height: 812 },
  { name: "desktop-1280", width: 1280, height: 720 },
] as const;

async function expectZeroAxeViolations(page: Page): Promise<void> {
  for (const vp of VIEWPORTS) {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(results.violations, `axe violations at ${vp.name}`).toEqual([]);
  }
}

test.describe("accessibility statement", () => {
  test("is reachable signed-out from login footer and passes axe", async ({ page }) => {
    await page.goto("/login");
    const link = page.getByRole("link", { name: "Accessibility" });
    await expect(link).toBeVisible();
    await link.click();

    await expect(page).toHaveURL(/\/accessibility$/);
    await expect(
      page.getByRole("heading", { level: 1, name: "Accessibility statement" }),
    ).toBeVisible();
    await expect(page.getByText("(WCAG) 2.2")).toBeVisible();

    await expectZeroAxeViolations(page);
  });

  test("is reachable signed-in from shell footer and passes axe", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    const link = page.getByRole("link", { name: "Accessibility" });
    await expect(link).toBeVisible();
    await link.click();

    await expect(page).toHaveURL(/\/accessibility$/);
    await expect(
      page.getByRole("heading", { level: 1, name: "Accessibility statement" }),
    ).toBeVisible();
    await expect(page.getByTestId("user-menu")).toBeVisible();

    await expectZeroAxeViolations(page);
  });
});

test.describe("privacy & account settings", () => {
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("downloads personal data export, enforces DELETE confirmation, and erases account", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/me");
    await page.getByRole("link", { name: "Privacy & account" }).click();

    await expect(page).toHaveURL(/\/me\/settings$/);
    await expect(page.getByRole("heading", { level: 1, name: "Privacy & account" })).toBeVisible();

    // Verify zero axe violations across mobile (375px) and desktop (1280px)
    await expectZeroAxeViolations(page);

    // Download personal data JSON export
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Download my data" }).click(),
    ]);
    expect(download.suggestedFilename()).toBe("engage-data-export.json");
    const filePath = await download.path();
    expect(filePath).toBeTruthy();
    if (filePath) {
      const payload = JSON.parse(fs.readFileSync(filePath, "utf-8")) as Record<string, unknown>;
      expect(payload).toHaveProperty("profile");
      expect(payload).toHaveProperty("memberships");
      expect(JSON.stringify(payload)).not.toContain("token_hash");
      expect(JSON.stringify(payload)).not.toContain("ip_hash");
    }
    await expect(page.getByText("Export downloaded")).toBeVisible();

    // Typed "DELETE" confirmation guard
    const deleteInput = page.getByLabel("Type DELETE to confirm");
    const deleteButton = page.getByRole("button", { name: "Delete my account" });
    await expect(deleteButton).toBeDisabled();
    await deleteInput.fill("delete");
    await expect(deleteButton).toBeDisabled();

    // Exact "DELETE" enables submission, erases account, and navigates to /login
    await deleteInput.fill("DELETE");
    await expect(deleteButton).toBeEnabled();
    await deleteButton.click();

    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole("heading", { name: "Sign in to Engage" })).toBeVisible();

    // Re-restore seeded demo state for subsequent tests
    reseedDemoData();
  });
});
