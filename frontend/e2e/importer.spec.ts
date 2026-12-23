import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import {
  applyImport,
  checkRows,
  FILES,
  type FileKind,
  SOURCE,
  seedCampusOidc,
  uploadFile,
} from "./support/imports";
import { signInAs } from "./support/session";

/*
 * Bringing data over from another system: staff import a file of each kind and approve an officer,
 * and an imported person signs in for the first time and finds their club and history.
 */

/** Fails on serious or critical axe violations, and on a page that scrolls sideways. */
async function expectPageIsSound(page: Page, screen: string): Promise<void> {
  for (const size of [
    { width: 375, height: 800 },
    { width: 1280, height: 900 },
  ]) {
    await page.setViewportSize(size);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, `${screen} scrolls sideways at ${size.width}px`).toBeLessThanOrEqual(0);
    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, `${screen} at ${size.width}px: ${JSON.stringify(serious, null, 2)}`).toEqual(
      [],
    );
  }
}

/** Imports the invented file of a kind, from the upload page to the result. */
async function importFile(page: Page, kind: FileKind, consequence: string | RegExp) {
  await page.goto("/manage/import/new");
  await uploadFile(page, kind);
  await checkRows(page);
  await applyImport(page, consequence);
}

test.describe("imports", () => {
  test.beforeEach(() => {
    reseedDemoData();
    seedCampusOidc();
  });
  test.afterEach(() => {
    reseedDemoData();
  });

  test("staff import every kind of file, and an imported person finds their history", async ({
    page,
    browser,
  }) => {
    test.setTimeout(240_000);
    await signInAs(page, "Admin", "/");
    await page.getByRole("button", { name: "Manage" }).click();
    await page.getByRole("menuitem", { name: /Import data/ }).click();
    await expect(page.getByText("No imports yet")).toBeVisible();
    await page.getByRole("link", { name: "Upload a file" }).click();

    // Clubs, with a row that Engage refuses and a column that it does not know.
    await expectPageIsSound(page, "the upload page");
    await uploadFile(
      page,
      "clubs",
      [...FILES.clubs, "club-103,,arts_media,,listed,2015"],
      "campusgroups_organizations_export_autumn_2026_final_v3_with_alumni.csv",
    );
    await expectPageIsSound(page, "an import that is being read");
    await checkRows(page);
    await expect(page.getByText("2 to create, 1 error. Nothing is imported yet.")).toBeVisible();
    await expect(page.getByLabel("Show", { exact: true })).toHaveValue("error");
    const rows = page.getByRole("list", { name: "Rows of the file" });
    await expect(rows.getByText("Row 4")).toBeVisible();
    await expect(rows.getByText("name:")).toBeVisible();
    await expectPageIsSound(page, "the review");
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download errors" }).click();
    expect((await download).suggestedFilename()).toContain(".csv");
    await applyImport(page, "This creates 2 clubs.", "Imported with errors");
    await expect(page.getByText("2 created, 1 error")).toBeVisible();

    await importFile(
      page,
      "people",
      "This creates 3 accounts. These people appear in clubs when you import the memberships.",
    );
    await page.goto("/manage/import/new");
    await uploadFile(page, "memberships");
    await checkRows(page);
    // The names show a file that was uploaded under the wrong system.
    await expect(rows.getByText("S-0002, Amara Obi in club-101, Chess Circle")).toBeVisible();
    await applyImport(page, "1 officer seat waits for your approval afterwards.");

    // Nobody is an officer because of a file, so the seat waits here and on the list of imports.
    await expect(
      page.getByRole("checkbox", { name: /Amara Obi.*President, Chess Circle/ }),
    ).toBeVisible();
    await page.goto("/manage/import");
    await expect(page.getByText("1 officer seat waits for approval")).toBeVisible();
    await expectPageIsSound(page, "the list of imports");
    await page.getByRole("link", { name: "Review", exact: true }).click();
    await page.getByRole("checkbox", { name: /Amara Obi/ }).check();
    await expectPageIsSound(page, "the officer seats");
    await page.getByRole("button", { name: "Approve 1 officer" }).click();
    await expect(page.getByText("1 officer seat approved")).toBeVisible();
    await expect(page.getByText("No officer seats wait")).toBeVisible();

    await importFile(page, "events", "This creates 1 past event.");
    await importFile(page, "attendance", "This creates 2 attendance records.");

    // Managers see who has not signed in, for members and for officers.
    await page.goto("/clubs/chess-circle");
    const officers = page.getByRole("region", { name: "Officers" });
    await expect(officers.getByText("Amara Obi")).toBeVisible();
    await expect(officers.getByText("Not signed in yet")).toBeVisible();
    await page.getByRole("tab", { name: /Members/ }).click();
    const roster = page.getByRole("region", { name: "Member roster" });
    await expect(roster.getByRole("listitem").filter({ hasText: "Jordan C." })).toContainText(
      "Not signed in yet",
    );

    // An imported person signs in for the first time. Their name now comes from the sign-in.
    const context = await browser.newContext();
    const student = await context.newPage();
    await student.goto("/login?next=/clubs/chess-circle");
    await student.getByRole("link", { name: "Sign in with Campus OIDC" }).click();
    await student.getByRole("button", { name: /Campus Student/ }).click();
    await expect(student.getByRole("heading", { level: 1, name: "Chess Circle" })).toBeVisible();
    const studentOfficers = student.getByRole("region", { name: "Officers" });
    await expect(studentOfficers.getByText("President")).toBeVisible();
    await expect(student.getByText("Not signed in yet")).toHaveCount(0);

    await student.goto("/me");
    const attendance = student.getByRole("region", { name: "Attendance" });
    await expect(attendance.getByText("Attendance imported")).toBeVisible();
    await expect(attendance.getByText("Checked in")).toHaveCount(0);
    await attendance.getByRole("link", { name: "Autumn Blitz Tournament" }).click();
    await expect(student.getByText(/Tue.* · Imported$/)).toBeVisible();
    await expect(student.getByText("Attendance imported")).toBeVisible();

    await student.goto("/me/record");
    const imported = student.getByRole("region", { name: `Imported from ${SOURCE}` });
    await expect(imported.getByText("Chess Circle", { exact: true })).toBeVisible();
    await expect(imported.getByText("Autumn Blitz Tournament")).toBeVisible();
    await expect(imported.getByText("Engage did not verify it.")).toBeVisible();
    await expectPageIsSound(student, "a record with only imported history");
    await context.close();

    // The roster has the name from the sign-in, and the note is gone.
    await page.reload();
    await page.getByRole("tab", { name: /Members/ }).click();
    const jordan = roster.getByRole("listitem").filter({ hasText: "Jordan Campus" });
    await expect(jordan).toBeVisible();
    await expect(jordan).not.toContainText("Not signed in yet");
  });

  test("rows that a colleague checked again are not imported without a review", async ({
    page,
    context,
  }) => {
    await signInAs(page, "Admin", "/");
    await page.goto("/manage/import/new");
    await uploadFile(page, "clubs");
    await checkRows(page);
    await page.getByRole("button", { name: "Apply import" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("clubs.csv");

    const colleague = await context.newPage();
    await colleague.goto(page.url());
    await colleague.getByRole("button", { name: "Change the columns" }).click();
    await colleague.getByLabel("category", { exact: true }).selectOption("");
    await checkRows(colleague);

    await dialog.getByRole("button", { name: "Apply import" }).click();
    await expect(page.getByText("This import was checked again. Review it first.")).toBeVisible();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Review the rows" })).toBeVisible();
    await applyImport(page, "This creates 2 clubs.");
  });

  test("a student cannot open the import pages", async ({ page }) => {
    const scripts: string[] = [];
    page.on("request", (request) => scripts.push(request.url()));
    await signInAs(page, "Learner", "/");
    await expect(page.getByRole("button", { name: "Manage" })).toHaveCount(0);
    for (const path of ["/manage/import", "/manage/import/new", "/manage/import/officers"]) {
      await page.goto(path);
      await expect(page.getByRole("heading", { name: "Staff access required" })).toBeVisible();
    }
    expect((await page.request.get("/api/v1/imports/")).status()).toBe(403);
    expect(scripts.filter((url) => url.includes("/import/ImportPages"))).toEqual([]);
  });
});
