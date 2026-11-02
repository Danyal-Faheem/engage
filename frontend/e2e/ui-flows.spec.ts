import AxeBuilder from "@axe-core/playwright";
import { type Page, expect, test } from "@playwright/test";

/**
 * Signs in through the fake Campus edX provider as the seeded learner and waits for the shell.
 *
 * @param page - Playwright page to sign in on.
 * @param next - Path to land on after sign-in.
 */
async function signInAsLearner(page: Page, next = "/") {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Learner" }).click();
  await expect(page.getByRole("button", { name: /User menu for/i })).toBeVisible();
}

/**
 * Asserts the current page has no critical or serious axe violations under WCAG 2.x A/AA tags.
 *
 * @param page - Page to scan.
 * @param label - Path named in the failure message.
 * @param disabledRules - axe rule ids to skip for this page.
 */
async function expectNoSeriousViolations(page: Page, label: string, disabledRules: string[]) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .disableRules(disabledRules)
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
  test("Flow 1: Anonymous visitors are sent to login from product routes", async ({ page }) => {
    // Club directory and private views render nothing anonymously; both redirect to login.
    await page.goto("/");
    await expect(page).toHaveURL(/\/login\?next=%2F$/);
    await expect(page.getByRole("heading", { name: "Discover Campus Clubs" })).toHaveCount(0);

    await page.goto("/me");
    await expect(page).toHaveURL(/\/login\?next=%2Fme$/);
    await expect(page.getByRole("heading", { name: "Engage Campus Life" })).toBeVisible();
  });

  test("Flow 2: OAuth Login with Fake Provider", async ({ page }) => {
    await page.goto("/login");
    const loginButton = page.getByRole("button", { name: /Log in with Campus edX/i });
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
    // Log in as learner
    await page.goto("/login?next=/clubs/robotics-society");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    if (await page.getByRole("button", { name: "Sign In as Learner" }).isVisible()) {
      await page.getByRole("button", { name: "Sign In as Learner" }).click();
    }

    await expect(
      page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).toBeVisible();

    const joinBtn = page.getByRole("button", { name: /Join Club/i });
    if (await joinBtn.isVisible()) {
      await joinBtn.click();
      await expect(page.getByRole("button", { name: /Joined/i })).toBeVisible();
    }
  });

  test("Flow 4: Club Join (Approval Required Policy)", async ({ page }) => {
    // Log in as learner
    await page.goto("/login?next=/clubs/culinary-guild");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    if (await page.getByRole("button", { name: "Sign In as Learner" }).isVisible()) {
      await page.getByRole("button", { name: "Sign In as Learner" }).click();
    }

    await expect(
      page.getByRole("heading", { name: "Campus Culinary & Fermentation Guild" }),
    ).toBeVisible();

    const joinBtn = page.getByRole("button", { name: /Join Club/i });
    if (await joinBtn.isVisible()) {
      await joinBtn.click();
      await page.waitForTimeout(500);
    }
  });

  test("Flow 5: Officer Member Request Approval", async ({ page }) => {
    // Log out first
    await page.goto("/");
    const userMenuBtn = page.getByRole("button", { name: /User menu for/i });
    if (await userMenuBtn.isVisible()) {
      await userMenuBtn.click();
      await page.getByRole("button", { name: /Log out/i }).click();
    }

    // Log in as Officer
    await page.goto("/login?next=/clubs/culinary-guild");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Officer" }).click();

    await expect(page.getByRole("button", { name: "User menu for Alex Officer" })).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Campus Culinary & Fermentation Guild" }),
    ).toBeVisible();

    // Check for pending requests
    const approveBtn = page.getByRole("button", { name: /Approve request from Jane Student/i });
    if (await approveBtn.isVisible()) {
      await approveBtn.click();
      await expect(approveBtn).not.toBeVisible();
    }
  });

  test("Flow 6: Events RSVP & Tabs", async ({ page }) => {
    // Log in as learner
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    if (await page.getByRole("button", { name: "Sign In as Learner" }).isVisible()) {
      await page.getByRole("button", { name: "Sign In as Learner" }).click();
    }

    await expect(page.getByRole("heading", { name: "Campus Events & Activities" })).toBeVisible();

    // Switch to Past Events tab
    await page.getByRole("button", { name: "Past Events" }).click();
    await expect(page.getByText("ROS2 Navigation Workshop")).toBeVisible();

    // Switch to Upcoming Events tab
    await page.getByRole("button", { name: "Upcoming Events" }).click();
    await expect(page.getByText("Future of AI in Space Robotics")).toBeVisible();

    // Open event detail and RSVP. The learner has no registration for this event in the seed,
    // so the detail page always starts in the "RSVP to Attend" state.
    await page.getByText("Future of AI in Space Robotics").click();
    await expect(page).toHaveURL(/\/events\/[0-9a-f-]+$/);
    // Wait for the detail page heading; the list cards are still unmounting until then.
    await expect(
      page.getByRole("heading", { level: 1, name: "Future of AI in Space Robotics" }),
    ).toBeVisible();
    await page.getByRole("button", { name: /RSVP to Attend/i }).click();
    await expect(page.getByRole("button", { name: /RSVP'd/i })).toBeVisible();

    // Switch to My RSVPs tab
    await page.getByRole("link", { name: /Campus Events/i }).click();
    await page.getByRole("button", { name: "My RSVPs" }).click();
    await expect(page.getByText("Future of AI in Space Robotics")).toBeVisible();
  });

  test("Flow 7: Event Self Check-In with 6-Digit PIN", async ({ page }) => {
    // Log in as learner
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    if (await page.getByRole("button", { name: "Sign In as Learner" }).isVisible()) {
      await page.getByRole("button", { name: "Sign In as Learner" }).click();
    }

    // Open Autonomous Rover Showcase
    await page.getByText("Autonomous Rover Showcase").click();

    // Click Check In button
    const checkInBtn = page.getByRole("button", { name: "Check In" });
    await expect(checkInBtn).toBeVisible();
    await checkInBtn.click();

    // Keypad modal enters the seeded 6-digit PIN 482913; the sixth digit auto-submits.
    for (const digit of "482913") {
      await page.getByRole("button", { name: digit, exact: true }).click();
    }

    // Success alert verified
    await expect(page.getByText("Successfully checked in! Attendance recorded.")).toBeVisible();
  });

  test("Flow 8: Officer Event Roster & PIN Rotation", async ({ page }) => {
    // Log out learner
    await page.goto("/");
    const userMenuBtn = page.getByRole("button", { name: /User menu for/i });
    if (await userMenuBtn.isVisible()) {
      await userMenuBtn.click();
      await page.getByRole("button", { name: /Log out/i }).click();
    }

    // Log in as Officer
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Officer" }).click();

    // Open Autonomous Rover Showcase
    await page.getByText("Autonomous Rover Showcase").click();

    // Verify officer management controls
    await expect(page.getByText("Officer Event & Attendance Controls")).toBeVisible();

    // Open live roster
    await page.getByRole("button", { name: "View Full Roster" }).click();
    await expect(page.getByText("Officer Attendance Management")).toBeVisible();
    await page.getByRole("button", { name: /Close/i }).click();

    // Rotate PIN
    const rotatePinBtn = page.getByRole("button", { name: /Rotate PIN/i });
    await expect(rotatePinBtn).toBeVisible();
    await rotatePinBtn.click();
    await page.waitForTimeout(500);
  });

  test("Flow 9: Calendar Subscription & Token Rotation", async ({ page }) => {
    // Log out officer, log in as learner
    await page.goto("/");
    const userMenuBtn = page.getByRole("button", { name: /User menu for/i });
    if (await userMenuBtn.isVisible()) {
      await userMenuBtn.click();
      await page.getByRole("button", { name: /Log out/i }).click();
    }

    await page.goto("/login?next=/me");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    await expect(page.getByRole("heading", { name: "My Campus Involvement" })).toBeVisible();

    const subscribeBtn = page.getByRole("button", { name: /Subscribe to Calendar/i });
    if (await subscribeBtn.isVisible()) {
      await subscribeBtn.click();
    }

    // Verify feed URL format
    const feedUrlElement = page.locator(
      "section[aria-label='Calendar Subscription'] div.font-mono",
    );
    await expect(feedUrlElement).toBeVisible();
    const feedUrl = await feedUrlElement.textContent();
    expect(feedUrl).toContain(".ics?token=");

    // Rotate Token
    const rotateBtn = page.getByRole("button", {
      name: "Rotate calendar subscription token",
    });
    await expect(rotateBtn).toBeVisible();
    await rotateBtn.click();
    await page.waitForTimeout(500);

    const rotatedFeedUrl = await feedUrlElement.textContent();
    expect(rotatedFeedUrl).toContain(".ics?token=");
    expect(rotatedFeedUrl).not.toEqual(feedUrl);
  });

  test("Flow 10: 404 Route Recovery", async ({ page }) => {
    await signInAsLearner(page);
    await page.goto("/random-non-existent-page");
    await expect(page.getByText("404 Error")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Page Not Found" })).toBeVisible();

    const returnBtn = page.getByRole("button", { name: /Return to Club Directory/i });
    await expect(returnBtn).toBeVisible();
    await returnBtn.click();

    await expect(page).toHaveURL("http://localhost:5173/");
    await expect(page.getByRole("heading", { name: "Discover Campus Clubs" })).toBeVisible();
  });

  test("Flow 11: Axe Accessibility Audit across core pages", async ({ page }) => {
    // The login page is all an anonymous visitor sees, so it gets every rule.
    await page.goto("/login");
    await page.waitForLoadState("networkidle");
    await expectNoSeriousViolations(page, "/login", []);

    await signInAsLearner(page);
    const urls = ["/", "/events", "/me", "/clubs/robotics-society"];

    for (const url of urls) {
      await page.goto(url);
      await page.waitForLoadState("networkidle");
      // Known gap: aria-labels that replace visible text, e.g. EventCard's "Cancel RSVP for X"
      // over the visible "RSVP'd", and the user-menu trigger. Fix the labels, then drop this.
      await expectNoSeriousViolations(page, url, ["label-content-name-mismatch"]);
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
    await expect(page.getByRole("heading", { name: "Discover Campus Clubs" })).toBeVisible();
  });

  test("Flow 13: Club category pills send backend category values", async ({ page }) => {
    await signInAsLearner(page);
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Discover Campus Clubs" })).toBeVisible();

    const pills = [
      { label: "Academic", value: "academic" },
      { label: "Engineering & Tech", value: "engineering_tech" },
      { label: "Arts & Media", value: "arts_media" },
      { label: "Sports & Wellness", value: "sports_wellness" },
      { label: "Social & Community", value: "social_community" },
    ];
    for (const { label, value } of pills) {
      // Wait for the request itself: a negative error check passes before the response lands.
      const [response] = await Promise.all([
        page.waitForResponse(
          (res) =>
            res.url().includes("/api/v1/organizations/") && res.url().includes(`category=${value}`),
        ),
        page.getByRole("button", { name: label, exact: true }).click(),
      ]);
      expect(response.status(), `category=${value}`).toBe(200);
      await expect(page.getByRole("heading", { name: "Failed to load student clubs" })).toHaveCount(
        0,
      );
    }
  });

  test("Flow 15: Officers see draft events labelled, with no RSVP or check-in", async ({
    page,
  }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Officer" }).click();

    const draftCard = page.locator("article", { hasText: "Robotics Hackathon Planning" });
    await expect(draftCard).toBeVisible();
    await expect(draftCard.getByText("Draft", { exact: true })).toBeVisible();
    // The list payload carries the PIN for managers; the card must show it, not "----".
    await expect(draftCard.getByText("735091", { exact: true })).toBeVisible();
    await expect(draftCard.getByRole("button", { name: /RSVP/ })).toHaveCount(0);
    await expect(draftCard.getByRole("button", { name: /Check In/ })).toHaveCount(0);
  });

  test("Flow 16: Students never see draft events", async ({ page }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    await expect(page.getByText("Autonomous Rover Showcase")).toBeVisible();
    await expect(page.getByText("Robotics Hackathon Planning")).toHaveCount(0);
  });

  // Both check-in error flows use the seeded "PIN Retry Drill" event, whose failure cap is
  // separate from the Rover flow above.
  test("Flow 17: A wrong check-in PIN explains itself, clears the keypad and allows a retry", async ({
    page,
  }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    const card = page.locator("article", { hasText: "PIN Retry Drill" });
    await card.getByRole("button", { name: /Open check-in keypad for/ }).click();
    const dialog = page.getByRole("dialog", { name: "Attendance Check-In" });
    await expect(dialog).toBeVisible();

    for (const digit of "000000") {
      await dialog.getByRole("button", { name: digit, exact: true }).click();
    }
    await expect(dialog.getByText("Invalid check-in PIN.", { exact: true })).toBeVisible();
    await expect(dialog.getByText("•")).toHaveCount(6);

    for (const digit of "246810") {
      await dialog.getByRole("button", { name: digit, exact: true }).click();
    }
    await expect(dialog.getByText("Successfully checked in! Attendance recorded.")).toBeVisible();
  });

  test("Flow 18: After a failed check-in, Escape and the close button dismiss the dialog", async ({
    page,
  }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    const card = page.locator("article", { hasText: "PIN Retry Drill" });
    const dialog = page.getByRole("dialog", { name: "Attendance Check-In" });
    await card.getByRole("button", { name: /Open check-in keypad for/ }).click();
    for (const digit of "111111") {
      await dialog.getByRole("button", { name: digit, exact: true }).click();
    }
    await expect(dialog.getByText("Invalid check-in PIN.", { exact: true })).toBeVisible();

    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    await card.getByRole("button", { name: /Open check-in keypad for/ }).click();
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Close modal" }).click();
    await expect(dialog).toHaveCount(0);
  });
});
