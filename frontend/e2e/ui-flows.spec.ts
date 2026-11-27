import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";

const WRONG_CODE = "That code isn't right. Check it with the event officer and try again.";

/**
 * Signs in through the fake Campus edX provider as the seeded learner and waits for the shell.
 *
 * @param page - Playwright page to sign in on.
 * @param next - Path to land on after sign-in.
 */
async function signInAsLearner(page: Page, next = "/") {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Learner" }).click();
  await expect(page.getByTestId("user-menu")).toBeVisible();
}

/**
 * Asserts the current page has no critical or serious axe violations under WCAG 2.x A/AA tags.
 *
 * @param page - Page to scan.
 * @param label - Path named in the failure message.
 */
async function expectNoSeriousViolations(page: Page, label: string) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  const serious = results.violations.filter(
    (v) => v.impact === "critical" || v.impact === "serious",
  );
  expect(
    serious,
    `Accessibility violations found on ${label}: ${JSON.stringify(serious, null, 2)}`,
  ).toEqual([]);
}

test.describe("Engage E2E Automation Suite", () => {
  // Joins, requests, RSVPs, check-ins and token rotations change the demo data. Every flow starts
  // from the seeded facts, so the result does not depend on test order, projects or retries.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("Flow 1: Anonymous visitors are sent to login from product routes", async ({ page }) => {
    // Club directory and private views render nothing anonymously; both redirect to login.
    await page.goto("/");
    await expect(page).toHaveURL(/\/login\?next=%2F$/);
    await expect(page.getByRole("heading", { name: "Clubs", exact: true })).toHaveCount(0);

    await page.goto("/me");
    await expect(page).toHaveURL(/\/login\?next=%2Fme$/);
    await expect(page.getByRole("heading", { name: "Sign in to Engage" })).toBeVisible();
  });

  test("Flow 2: OAuth Login with Fake Provider", async ({ page }) => {
    await page.goto("/login");
    const loginButton = page.getByRole("button", { name: /Sign in with Campus edX/i });
    await expect(loginButton).toBeVisible();
    await loginButton.click();

    // Browser arrives at fake OAuth authorize page
    await expect(page.getByRole("button", { name: "Sign In as Learner" })).toBeVisible();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    // Redirects back to home with active session
    await expect(page).toHaveURL("http://localhost:5173/");
    await expect(page.getByText("Jane Student")).toBeVisible();
  });

  test("Flow 3: Club Join (Open Policy)", async ({ page }) => {
    await signInAsLearner(page, "/clubs/robotics-society");
    await expect(
      page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).toBeVisible();

    await page.getByRole("button", { name: /Join club/i }).click();
    await expect(page.getByText("Member", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Leave club" })).toBeVisible();
  });

  test("Flow 4: Club Join (Approval Required Policy) leaves the request pending", async ({
    page,
  }) => {
    await signInAsLearner(page, "/clubs/culinary-guild");
    await expect(
      page.getByRole("heading", { name: "Campus Culinary & Fermentation Guild" }),
    ).toBeVisible();

    await page.getByRole("button", { name: /Join club/i }).click();
    await expect(page.getByText("Request pending", { exact: true })).toBeVisible();
    await expect(page.getByText("An officer will review your request.")).toBeVisible();
    await expect(page.getByRole("button", { name: /Join club/i })).toHaveCount(0);
  });

  test("Flow 5: Officer approves a member request", async ({ browser }) => {
    // The request is made in this flow, so the approval never depends on another flow's state.
    const learnerContext = await browser.newContext();
    const learner = await learnerContext.newPage();
    await signInAsLearner(learner, "/clubs/culinary-guild");
    await learner.getByRole("button", { name: /Join club/i }).click();
    await expect(learner.getByText("Request pending", { exact: true })).toBeVisible();

    const officerContext = await browser.newContext();
    const officer = await officerContext.newPage();
    await officer.goto("/login?next=/clubs/culinary-guild");
    await officer.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await officer.getByRole("button", { name: "Sign In as Officer" }).click();

    await expect(officer.getByTestId("user-menu")).toContainText("Alex Officer");
    await expect(
      officer.getByRole("heading", { name: "Campus Culinary & Fermentation Guild" }),
    ).toBeVisible();
    await officer.getByRole("tab", { name: /^Requests/ }).click();
    const approve = officer.getByRole("button", { name: "Approve request from Jane Student" });
    await approve.click();
    await expect(approve).toHaveCount(0);

    await learner.reload();
    await expect(learner.getByText("Member", { exact: true })).toBeVisible();
    await learnerContext.close();
    await officerContext.close();
  });

  test("Flow 6: Events RSVP & Tabs", async ({ page }) => {
    // Log in as learner
    await signInAsLearner(page, "/events");

    await expect(page.getByRole("heading", { name: "Events", exact: true })).toBeVisible();

    // Switch to Past tab
    await page.getByRole("tab", { name: "Past", exact: true }).click();
    await expect(page.getByText("ROS2 Navigation Workshop", { exact: true })).toBeVisible();

    // Switch to Upcoming tab
    await page.getByRole("tab", { name: "Upcoming", exact: true }).click();
    await expect(page.getByText("Future of AI in Space Robotics", { exact: true })).toBeVisible();

    // Open event detail and RSVP. The learner has no registration for this event in the seed,
    // so the detail page always starts in the "RSVP" state.
    await page.getByText("Future of AI in Space Robotics", { exact: true }).click();
    await expect(page).toHaveURL(/\/events\/[0-9a-f-]+$/);
    // Wait for the detail page heading; the list cards are still unmounting until then.
    await expect(
      page.getByRole("heading", { level: 1, name: "Future of AI in Space Robotics" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "RSVP", exact: true }).click();
    await expect(page.getByText("You're going", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Cancel RSVP" })).toBeVisible();

    // Switch to My RSVPs tab
    await page
      .getByRole("navigation", { name: "Primary" })
      .getByRole("link", { name: "Events", exact: true })
      .click();
    await page.getByRole("tab", { name: "My RSVPs", exact: true }).click();
    await expect(page.getByText("Future of AI in Space Robotics", { exact: true })).toBeVisible();
  });

  test("Flow 7: Event Self Check-In with 6-Digit PIN", async ({ page }) => {
    await signInAsLearner(page, "/events");

    // Open Autonomous Rover Showcase
    await page.getByText("Autonomous Rover Showcase", { exact: true }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Autonomous Rover Showcase" }),
    ).toBeVisible();

    // Click Check In button on the detail page
    const checkInBtn = page.getByRole("button", { name: "Check in", exact: true });
    await expect(checkInBtn).toBeVisible();
    await checkInBtn.click();

    // The dialog has one real code input; type the seeded 6-digit PIN and submit.
    const dialog = page.getByRole("dialog", { name: "Check in to Autonomous Rover Showcase" });
    await dialog.getByRole("textbox", { name: "Check-in code" }).fill("482913");
    await dialog.getByRole("button", { name: "Check in", exact: true }).click();

    // Success state names the event and offers Done
    await expect(dialog.getByText("You're checked in.", { exact: true })).toBeVisible();
    await dialog.getByRole("button", { name: "Done" }).click();
    await expect(dialog).toHaveCount(0);
  });

  test("Flow 8: Officer Event Roster & PIN Rotation", async ({ page }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Officer" }).click();

    // Open Autonomous Rover Showcase
    await page.getByText("Autonomous Rover Showcase", { exact: true }).click();

    // Officer tools start collapsed; open them to reach the seeded PIN the officer can read
    const tools = page.getByRole("button", { name: "Officer tools" });
    await expect(tools).toHaveAttribute("aria-expanded", "false");
    await tools.click();
    await expect(page.getByText("482913", { exact: true })).toBeVisible();

    // Open live roster
    await page.getByRole("button", { name: "View Full Roster" }).click();
    await expect(page.getByText("Roster and attendance", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: /Close/i }).click();
    await expect(page.getByText("Roster and attendance", { exact: true })).toHaveCount(0);

    // Rotating replaces the seeded PIN, so the old value is no longer shown
    await page.getByRole("button", { name: "Rotate PIN code" }).click();
    await expect(page.getByText("482913", { exact: true })).toHaveCount(0);
  });

  test("Flow 9: Calendar Subscription & Token Rotation", async ({ page }) => {
    await page.goto("/login?next=/me");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    await expect(page.getByRole("heading", { name: "My activity", exact: true })).toBeVisible();

    // The server keeps only a hash of the feed token, so the feed URL appears on subscribing.
    await page.getByRole("button", { name: /Subscribe to calendar/i }).click();

    // Verify feed URL format
    const feedUrlElement = page.getByRole("region", { name: "Calendar" }).locator(".font-mono");
    await expect(feedUrlElement).toBeVisible();
    const feedUrl = await feedUrlElement.textContent();
    expect(feedUrl).toContain(".ics?token=");

    // Reset the link
    const rotateBtn = page.getByRole("button", { name: /Reset link/ });
    await expect(rotateBtn).toBeVisible();
    await rotateBtn.click();
    await expect(feedUrlElement).not.toHaveText(feedUrl ?? "");
    await expect(feedUrlElement).toContainText(".ics?token=");
  });

  test("Flow 10: 404 Route Recovery", async ({ page }) => {
    await signInAsLearner(page);
    await page.goto("/random-non-existent-page");
    await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();

    const returnBtn = page.getByRole("link", { name: "Go to clubs" });
    await expect(returnBtn).toBeVisible();
    await returnBtn.click();

    await expect(page).toHaveURL("http://localhost:5173/");
    await expect(page.getByRole("heading", { name: "Clubs", exact: true })).toBeVisible();
  });

  test("Flow 11: Axe Accessibility Audit across core pages", async ({ page }) => {
    // The login page is all an anonymous visitor sees, so it gets every rule.
    await page.goto("/login");
    await page.waitForLoadState("networkidle");
    await expectNoSeriousViolations(page, "/login");

    await signInAsLearner(page);
    const urls = ["/", "/events", "/me", "/clubs/robotics-society"];

    for (const url of urls) {
      await page.goto(url);
      await page.waitForLoadState("networkidle");
      await expectNoSeriousViolations(page, url);
    }
  });

  test("Flow 12: Legacy URL redirect compatibility", async ({ page }) => {
    await signInAsLearner(page);
    // Global legacy URL redirects to canonical /clubs equivalent
    await page.goto("/organizations/robotics-society");
    await expect(page).toHaveURL(/\/clubs\/robotics-society/);
    await expect(
      page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).toBeVisible();

    // Global directory legacy URL redirects to home
    await page.goto("/organizations");
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole("heading", { name: "Clubs", exact: true })).toBeVisible();
  });

  test("Flow 13: The club category select sends backend category values", async ({ page }) => {
    await signInAsLearner(page);
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Clubs", exact: true })).toBeVisible();

    const categories = [
      { label: "Academic", value: "academic" },
      { label: "Engineering & Tech", value: "engineering_tech" },
      { label: "Arts & Media", value: "arts_media" },
      { label: "Sports & Wellness", value: "sports_wellness" },
      { label: "Social & Community", value: "social_community" },
    ];
    for (const { label, value } of categories) {
      // Wait for the request itself: a negative error check passes before the response lands.
      const [response] = await Promise.all([
        page.waitForResponse(
          (res) =>
            res.url().includes("/api/v1/organizations/") && res.url().includes(`category=${value}`),
        ),
        page.getByRole("combobox", { name: "Category" }).selectOption({ label }),
      ]);
      expect(response.status(), `category=${value}`).toBe(200);
      await expect(page.getByText("Clubs could not be loaded.")).toHaveCount(0);
    }
  });

  test("Flow 15: Officers see draft events labelled, with no RSVP or check-in", async ({
    page,
  }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Officer" }).click();

    const draftCard = page.getByRole("listitem").filter({ hasText: "Robotics Hackathon Planning" });
    await expect(draftCard).toBeVisible();
    await expect(draftCard.getByText("Draft", { exact: true })).toBeVisible();
    // The list payload carries the PIN for managers; the card must show it, not "----".
    await expect(draftCard.getByText("735091", { exact: true })).toBeVisible();
    await expect(draftCard.getByRole("button", { name: /RSVP/ })).toHaveCount(0);
    await expect(draftCard.getByRole("button", { name: /Check in/ })).toHaveCount(0);
  });

  test("Flow 16: Students never see draft events", async ({ page }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    await expect(page.getByText("Autonomous Rover Showcase", { exact: true })).toBeVisible();
    await expect(page.getByText("Robotics Hackathon Planning", { exact: true })).toHaveCount(0);
  });

  // Both check-in error flows use the seeded "PIN Retry Drill" event, whose failure cap is
  // separate from the Rover flow above.
  test("Flow 17: A wrong check-in code explains itself, keeps the code and allows a retry", async ({
    page,
  }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    const card = page.getByRole("listitem").filter({ hasText: "PIN Retry Drill" });
    await card.getByRole("button", { name: /Check in for/ }).click();
    const dialog = page.getByRole("dialog", { name: "Check in to PIN Retry Drill" });
    await expect(dialog).toBeVisible();

    const code = dialog.getByRole("textbox", { name: "Check-in code" });
    await code.fill("000000");
    await dialog.getByRole("button", { name: "Check in", exact: true }).click();
    await expect(dialog.getByRole("alert")).toHaveText(WRONG_CODE);
    // The code stays so it can be corrected.
    await expect(code).toHaveValue("000000");

    await code.fill("246810");
    await dialog.getByRole("button", { name: "Check in", exact: true }).click();
    await expect(dialog.getByText("You're checked in.", { exact: true })).toBeVisible();
  });

  test("Flow 18: After a failed check-in, Escape and the close button dismiss the dialog", async ({
    page,
  }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    const card = page.getByRole("listitem").filter({ hasText: "PIN Retry Drill" });
    const dialog = page.getByRole("dialog", { name: "Check in to PIN Retry Drill" });
    await card.getByRole("button", { name: /Check in for/ }).click();
    await dialog.getByRole("textbox", { name: "Check-in code" }).fill("111111");
    await dialog.getByRole("button", { name: "Check in", exact: true }).click();
    await expect(dialog.getByRole("alert")).toHaveText(WRONG_CODE);

    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    await card.getByRole("button", { name: /Check in for/ }).click();
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Close modal" }).click();
    await expect(dialog).toHaveCount(0);
  });
  test("Flow 20: on a touch device the keypad fills the same code input", async ({ browser }) => {
    const context = await browser.newContext({
      viewport: { width: 375, height: 812 },
      hasTouch: true,
      isMobile: true,
    });
    const page = await context.newPage();
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    const card = page.getByRole("listitem").filter({ hasText: "PIN Retry Drill" });
    await card.getByRole("button", { name: /Check in for/ }).click();
    const dialog = page.getByRole("dialog", { name: "Check in to PIN Retry Drill" });
    for (const digit of "2468") {
      await dialog.getByRole("button", { name: digit, exact: true }).tap();
    }
    await dialog.getByRole("button", { name: "Delete last digit" }).tap();
    await expect(dialog.getByRole("textbox", { name: "Check-in code" })).toHaveValue("246");
    await context.close();
  });

  test("Flow 19: on a phone the check-in dialog is a bottom sheet with a Close button", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    const card = page.getByRole("listitem").filter({ hasText: "PIN Retry Drill" });
    const dialog = page.getByRole("dialog", { name: "Check in to PIN Retry Drill" });
    await card.getByRole("button", { name: /Check in for/ }).click();
    await expect(dialog).toBeVisible();

    // Sheet: flush with the bottom edge and the full width of the viewport.
    await expect
      .poll(async () => {
        const box = await dialog.boundingBox();
        return box ? Math.round(box.y + box.height) : 0;
      })
      .toBe(812);
    const box = await dialog.boundingBox();
    expect(box?.width).toBe(375);

    // Dragging the handle down dismisses the sheet.
    if (!box) throw new Error("sheet has no bounding box");
    await page.mouse.move(box.x + box.width / 2, box.y + 10);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2, box.y + 120, { steps: 6 });
    await page.mouse.move(box.x + box.width / 2, box.y + 260, { steps: 6 });
    await page.mouse.up();
    await expect(dialog).toHaveCount(0);

    // Dragging is never the only way out: Close is visible and closes the sheet.
    await card.getByRole("button", { name: /Check in for/ }).click();
    const close = dialog.getByRole("button", { name: "Close modal" });
    await expect(close).toBeVisible();
    await close.click();
    await expect(dialog).toHaveCount(0);
  });

  test("Flow 21: Add to calendar button downloads valid ICS and surfaces errors", async ({
    page,
  }) => {
    await signInAsLearner(page, "/events");

    await page.getByText("Autonomous Rover Showcase", { exact: true }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Autonomous Rover Showcase" }),
    ).toBeVisible();

    const calButton = page.getByRole("button", { name: "Add to calendar" });
    await expect(calButton).toBeVisible();

    const downloadPromise = page.waitForEvent("download");
    await calButton.click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toMatch(/^event-[0-9a-f-]+\.ics$/);

    const stream = await download.createReadStream();
    const chunks: Buffer[] = [];
    for await (const chunk of stream) {
      chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    }
    const body = Buffer.concat(chunks).toString("utf-8");
    expect(body).toContain("BEGIN:VCALENDAR");
    expect(body).toContain("BEGIN:VEVENT");
    expect(body).toContain("UID:");
    expect(body).toContain("DTSTART");
    expect(body).toContain("SUMMARY:Autonomous Rover Showcase");
    expect(body).toContain("END:VCALENDAR");

    await page.route("**/api/v1/events/*/calendar.ics", (route) =>
      route.fulfill({
        status: 404,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Not found" }),
      }),
    );
    await calButton.click();
    await expect(page.getByRole("alert")).toContainText(
      "This calendar file is not available right now.",
    );
  });

  test("Flow 22: Clipboard failure shows an alert on Copy link", async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: {
          writeText: () => Promise.reject(new Error("Clipboard access denied")),
        },
      });
    });

    await signInAsLearner(page, "/events");
    await page.getByText("Autonomous Rover Showcase", { exact: true }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Autonomous Rover Showcase" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Copy link" }).click();
    await expect(page.getByRole("alert")).toHaveText("Could not copy to clipboard.");
  });
});
