import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Event poster (B2): an officer prints a poster whose QR code opens the event page, where students
 * RSVP. The poster never shows the check-in code, the room code, counts or the online link.
 */

const AI_TALK = "Future of AI in Space Robotics";
const CANCELLED = "Cancelled Quad Social";

/**
 * Opens an event from the events list by searching for its title.
 *
 * @param page - The signed-in page.
 * @param title - Exact event title.
 */
async function openEvent(page: Page, title: string): Promise<void> {
  await page.goto("/events");
  const search = page.getByRole("search").getByRole("textbox", { name: "Search events" });
  await search.fill(title);
  const results = page.getByRole("list", { name: "Events matching your search" });
  const row: Locator = results.getByRole("listitem").filter({ hasText: title });
  await row.getByText(title, { exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
}

test.describe("event poster", () => {
  // Opening and printing change nothing, but another spec may have, so every test starts clean.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("an officer prints a poster whose QR code opens the event page, and nothing secret", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openEvent(page, AI_TALK);
    await page.getByRole("link", { name: "Poster", exact: true }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}\/poster$/);
    const eventId = new URL(page.url()).pathname.split("/")[2];
    const eventUrl = `${new URL(page.url()).origin}/events/${eventId}`;
    // The officer's own payload carries the check-in PIN. The poster must not print it.
    const detail = await page.request.get(`/api/v1/events/${eventId}/`);
    expect(detail.ok()).toBeTruthy();
    const { checkin_pin: checkInPin } = (await detail.json()) as { checkin_pin: string };
    expect(checkInPin).toMatch(/^\d{6}$/);

    const sheet = page.getByRole("article", { name: "Event poster" });
    await expect(sheet.getByRole("heading", { level: 1, name: AI_TALK })).toBeVisible();
    await expect(sheet.getByRole("img", { name: "Link to the event page" })).toBeVisible();
    await expect(sheet.getByText(eventUrl, { exact: true })).toBeVisible();
    await expect(sheet.getByText("Scan to see details and RSVP")).toBeVisible();
    await expect(page.getByRole("button", { name: "Print poster" })).toBeVisible();

    const sheetText = await sheet.innerText();
    const mainText = await page.getByRole("main").innerText();
    expect(sheetText).not.toContain(checkInPin);
    expect(mainText.toLowerCase()).not.toContain("check-in");

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(results.violations).toEqual([]);
  });

  test("a cancelled event's poster warns against putting it up, and still has its QR code", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openEvent(page, CANCELLED);
    await page.getByRole("link", { name: "Poster", exact: true }).click();

    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: "This event is cancelled. Don't put up posters for it." }),
    ).toBeVisible();
    await expect(
      page.getByRole("article", { name: "Event poster" }).getByRole("img", {
        name: "Link to the event page",
      }),
    ).toBeVisible();
  });

  test("a learner does not see the Poster link on an event page", async ({ page }) => {
    await signInAs(page, "Learner", "/events");
    await openEvent(page, AI_TALK);

    await expect(page.getByRole("link", { name: "Poster", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Copy link" })).toBeVisible();
  });

  test("printed, the poster keeps its QR code and leaves out the check-in codes", async ({
    page,
  }) => {
    await signInAs(page, "Officer", "/events");
    await openEvent(page, AI_TALK);
    await page.getByRole("link", { name: "Poster", exact: true }).click();
    const eventId = new URL(page.url()).pathname.split("/")[2];

    // The officer's payloads carry the check-in PIN and the rotating room code. Neither may print,
    // so check the whole of main's text: print CSS hides controls, but it does not remove them.
    const detail = await page.request.get(`/api/v1/events/${eventId}/`);
    const { checkin_pin: checkInPin } = (await detail.json()) as { checkin_pin: string };
    const display = await page.request.get(`/api/v1/events/${eventId}/checkin-display/`);
    expect(display.ok()).toBeTruthy();
    const { code: roomCode } = (await display.json()) as { code: string };
    expect(checkInPin).toMatch(/^\d{6}$/);
    expect(roomCode).not.toBe("");

    await page.emulateMedia({ media: "print" });

    await expect(page.getByRole("button", { name: "Print poster" })).toBeHidden();
    const sheet = page.getByRole("article", { name: "Event poster" });
    await expect(sheet.getByRole("img", { name: "Link to the event page" })).toBeVisible();
    await expect(sheet.getByText("Scan to see details and RSVP")).toBeVisible();
    const mainText = await page.getByRole("main").textContent();
    expect(mainText).not.toContain(checkInPin);
    expect(mainText).not.toContain(roomCode);
  });

  test("printed on A4, the poster is one page", async ({ page, browserName }) => {
    test.skip(browserName !== "chromium", "page.pdf renders only in Chromium");
    await signInAs(page, "Officer", "/events");
    await openEvent(page, AI_TALK);
    await page.getByRole("link", { name: "Poster", exact: true }).click();
    await expect(page.getByRole("img", { name: "Link to the event page" })).toBeVisible();

    const pdf = await page.pdf({
      format: "A4",
      margin: { top: "12mm", right: "12mm", bottom: "12mm", left: "12mm" },
    });
    // Each page object is written as `/Type /Page`. The page tree is `/Type /Pages`, not counted.
    const pages = pdf.toString("latin1").match(/\/Type\s*\/Page(?![a-zA-Z])/g) ?? [];
    expect(pages).toHaveLength(1);
  });

  test("on a phone, the breadcrumb keeps the word Poster whole and cuts the event title", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 375, height: 800 });
    await signInAs(page, "Officer", "/events");
    await openEvent(page, AI_TALK);
    await page.getByRole("link", { name: "Poster", exact: true }).click();

    const trail = page.getByRole("navigation", { name: "Breadcrumb" });
    const current = trail.getByText("Poster", { exact: true });
    await expect(current).toBeVisible();
    // A truncated box holds less than its text, so its scroll width is larger than its width.
    expect(await current.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    expect(await trail.locator("ol").evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    const title = trail.getByRole("link", { name: AI_TALK }).locator("span");
    expect(await title.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
  });
});
