import { fileURLToPath } from "node:url";
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { signInAs } from "./support/session";

/** A 96 by 96 PNG that is small enough to upload in every browser run. */
const LOGO_FIXTURE = fileURLToPath(new URL("./fixtures/club-logo.png", import.meta.url));

/** Name of the seeded club the Officer persona presides over (slug robotics-society). */
const CLUB_NAME = "Robotics & Autonomous Systems Society";

/** Alt text typed for the cover. Covers must have one before they can be saved. */
const COVER_ALT = "Robotics lab with a team at a workbench";

/**
 * Opens the Edit club dialog for the seeded robotics club from its profile page.
 *
 * @param page - Page signed in as the club's officer.
 * @returns The dialog locator.
 */
async function openEditClub(page: Page) {
  await page.goto("/clubs/robotics-society");
  await expect(page.getByRole("heading", { level: 1, name: CLUB_NAME })).toBeVisible();
  await page.getByRole("button", { name: "Manage club" }).click();
  await page.getByRole("menuitem", { name: "Edit club" }).click();
  const dialog = page.getByRole("dialog", { name: /Edit club/ });
  await expect(dialog).toBeVisible();
  return dialog;
}

test.describe("club logo and cover uploads", () => {
  test("an officer uploads a logo and a cover, and both show on the club profile", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/");
    const dialog = await openEditClub(page);

    const logo = dialog.getByRole("group", { name: "Logo" });
    await logo.locator('input[type="file"]').setInputFiles(LOGO_FIXTURE);
    await expect(logo.getByRole("status")).toContainText("New image");

    const cover = dialog.getByRole("group", { name: "Cover" });
    await cover.locator('input[type="file"]').setInputFiles(LOGO_FIXTURE);
    await dialog.getByRole("button", { name: "Save changes" }).click();
    await expect(dialog.getByRole("alert")).toContainText("Describe the cover image");
    await expect(dialog).toBeVisible();

    await cover.getByLabel("Describe the cover image").fill(COVER_ALT);
    await dialog.getByRole("button", { name: "Save changes" }).click();
    await expect(dialog).toBeHidden();

    await expect(page.getByRole("img", { name: COVER_ALT })).toHaveAttribute(
      "src",
      /^\/media\/[0-9a-f]{64}.*\.webp$/,
    );
    expect(await page.locator('img[src^="/media/"]').count()).toBeGreaterThanOrEqual(2);

    // Put the seeded club back as it was. The visual baselines and later specs read this club, and
    // the seed's own logo and cover URLs show again once the uploads are detached.
    const editAgain = await openEditClub(page);
    await editAgain.getByRole("button", { name: "Remove logo" }).click();
    await editAgain.getByRole("button", { name: "Remove cover" }).click();
    await editAgain.getByRole("button", { name: "Save changes" }).click();
    await expect(editAgain).toBeHidden();
  });

  test("the edit dialog has no serious accessibility violations with a pending upload", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/");
    const dialog = await openEditClub(page);
    await dialog
      .getByRole("group", { name: "Cover" })
      .locator('input[type="file"]')
      .setInputFiles(LOGO_FIXTURE);

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .include('[role="dialog"]')
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(
      serious,
      `Accessibility violations on the club image form: ${JSON.stringify(serious, null, 2)}`,
    ).toEqual([]);
  });

  test("the image form fits a 375px phone without horizontal scrolling", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await signInAs(page, "Officer", "/");
    const dialog = await openEditClub(page);
    await dialog
      .getByRole("group", { name: "Logo" })
      .locator('input[type="file"]')
      .setInputFiles(LOGO_FIXTURE);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
