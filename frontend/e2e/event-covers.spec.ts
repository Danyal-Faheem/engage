import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Event covers. The seeded officer of the robotics society creates an event with a picture in the
 * create form, sees the picture on the event page, and removes it from the officer tools. The seed
 * is reset before each test, so the draft this spec creates never reaches another spec.
 */

/** A small WebP picture the browser uploads as the event cover. */
const COVER_FIXTURE = fileURLToPath(new URL("./fixtures/event-cover.webp", import.meta.url));

/** The club the seeded officer runs, which hosts the event this spec creates. */
const CLUB_NAME = "Robotics & Autonomous Systems Society";

/**
 * A title no other run or test uses, so reruns never find each other's events.
 *
 * @param prefix - Human-readable part of the title.
 * @returns The prefix followed by a time-based suffix.
 */
function uniqueTitle(prefix: string): string {
  return `${prefix} ${Date.now().toString(36)}`;
}

test.describe("event covers", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "The cover spec runs in Chromium.");

  // Every test starts from the seeded facts, as the other event specs do.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer adds a picture in the create form, sees it on the event page, and removes it", async ({
    page,
  }) => {
    const title = uniqueTitle("Rover picnic");

    await signInAs(page, "Officer", "/manage/events/new");
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();
    await page.getByLabel("Club", { exact: true }).selectOption({ label: CLUB_NAME });
    await page.getByLabel("Title", { exact: true }).fill(title);

    const picture = page.getByRole("group", { name: "Cover image" });
    await picture.locator('input[type="file"]').setInputFiles(COVER_FIXTURE);
    await expect(picture.getByRole("status")).toContainText("New image");

    await page.getByRole("button", { name: "Create event", exact: true }).click();
    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();

    // The picture is decorative (the title above it describes it), so it has no accessible name.
    // It is the first picture on the page; the club logo comes after it. Its stored URL is kept.
    const cover = page.locator('img[src^="/media/"]').first();
    await expect(cover).toHaveAttribute("src", /^\/media\/[0-9a-f]{64}.*\.webp$/);
    // The header picture is at the top of the page, so it loads eagerly.
    await expect(cover).toHaveAttribute("loading", "eager");
    await expect
      .poll(() => cover.evaluate((image: HTMLImageElement) => image.naturalWidth))
      .toBeGreaterThan(0);
    const coverSrc = await cover.getAttribute("src");

    // The officer tools are open for a draft; removing the picture puts the fallback back.
    await page.getByRole("button", { name: "Remove image", exact: true }).click();
    await expect(page.locator(`img[src="${coverSrc}"]`)).toHaveCount(0);
    await expect(page.getByText("No picture yet.", { exact: false })).toBeVisible();
  });
});
