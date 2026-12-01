import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Notifications (C5): the header bell shows the unread count as text, the inbox lists what
 * happened and marks rows read when opened, and My settings holds the per-kind email and in-app
 * switches. RSVPing to a future event writes a registration confirmation to the learner's inbox.
 */

const FUTURE = "Future of AI in Space Robotics";
const PREFERENCE_SWITCH = "Email for New events from clubs you belong to or follow";

test.describe("notifications", () => {
  // RSVPs and preference changes write to the seeded database, so each test reseeds.
  test.beforeEach(() => {
    reseedDemoData();
  });
  test.afterEach(() => {
    reseedDemoData();
  });

  test("an RSVP adds an unread notification that the bell counts and the inbox marks read", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/events");
    const bell = page.getByTestId("notification-bell");

    // The seed publishes events for club members, so clear anything already unread first.
    await bell.click();
    const inbox = page.getByRole("dialog", { name: "Notifications" });
    await expect(inbox).toBeVisible();
    // Wait for the inbox to load before deciding whether anything is unread.
    await expect(inbox.getByText("Loading notifications")).toHaveCount(0);
    const markAll = inbox.getByRole("button", { name: "Mark all as read" });
    if (await markAll.isVisible()) {
      await markAll.click();
      await expect(markAll).toHaveCount(0);
    }
    await expect(bell).toHaveAccessibleName("Notifications");
    await page.keyboard.press("Escape");
    await expect(inbox).toHaveCount(0);

    const row = page.getByRole("tabpanel").getByRole("listitem").filter({ hasText: FUTURE });
    await row.getByRole("button", { name: /^RSVP/ }).click();
    await expect(row.getByRole("button", { name: /^Cancel RSVP/ })).toBeVisible();

    await expect(bell).toHaveAccessibleName("Notifications, 1 new");
    await expect(bell.getByText("1 new", { exact: true })).toBeVisible();

    await bell.click();
    const confirmation = inbox.getByRole("link", { name: /You are registered for/ });
    await expect(confirmation).toBeVisible();
    await expect(confirmation.getByText("New", { exact: true })).toBeVisible();
    await confirmation.click();

    await expect(bell).toHaveAccessibleName("Notifications");
    await expect(page).toHaveURL(/\/events\//);
  });

  test("the bell fits a 375px header beside the menus, with a 44px touch target", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 375, height: 667 });
    // The Officer persona has the Manage menu as well, so the header carries three controls.
    await signInAs(page, "Officer", "/events");

    const bell = page.getByTestId("notification-bell");
    await expect(bell).toBeVisible();
    const box = await bell.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test("the preference switches save, survive a reload, and leave required emails on", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/me/settings");

    const toggle = page.getByRole("switch", { name: PREFERENCE_SWITCH });
    await expect(toggle).toHaveAttribute("aria-checked", "true");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-checked", "false");

    await page.reload();
    await expect(page.getByRole("switch", { name: PREFERENCE_SWITCH })).toHaveAttribute(
      "aria-checked",
      "false",
    );

    const required = page
      .getByRole("listitem")
      .filter({ hasText: "Event registration confirmations" });
    await expect(required.getByText("Always on", { exact: true })).toBeVisible();

    const results = await new AxeBuilder({ page })
      .include('section[aria-labelledby="notification-settings-heading"]')
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(results.violations).toEqual([]);
  });
});
