import { expect, test } from "@playwright/test";

test.describe("Engage UI Flows & Fluid Interactions", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("header")).toBeVisible();
  });

  test("renders header, navigation tabs, and default officer persona", async ({ page }) => {
    // Brand & Student Life subtitle
    await expect(page.getByText("Engage", { exact: false }).first()).toBeVisible();
    await expect(page.getByText("Student Life")).toBeVisible();

    // Nav Tabs
    await expect(page.getByRole("button", { name: /Clubs Directory/i })).toBeVisible();
    await expect(page.getByRole("button", { name: /Campus Events/i })).toBeVisible();
    await expect(page.getByRole("button", { name: /My Involvement/i })).toBeVisible();

    // Default persona is Alex Chen (Robotics Club President)
    await expect(page.getByText("Alex Chen").first()).toBeVisible();
    await expect(page.getByText("Robotics Club President").first()).toBeVisible();

    // Capture initial directory screenshot
    await page.screenshot({ path: "test-results/screenshots/01-club-directory.png", fullPage: true });
  });

  test("filters clubs by category and real-time search input", async ({ page }) => {
    // Initial clubs should be visible
    await expect(
      page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Association for Computing Machinery (ACM)" }),
    ).toBeVisible();

    // Test real-time search
    const searchInput = page.getByPlaceholder(/Search clubs, tags, or topics/i);
    await searchInput.fill("Robotics");

    // Only Robotics Society should remain visible
    await expect(
      page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Association for Computing Machinery (ACM)" }),
    ).not.toBeVisible();

    // Clear search
    await searchInput.fill("");
    await expect(
      page.getByRole("heading", { name: "Association for Computing Machinery (ACM)" }),
    ).toBeVisible();

    // Test category filter chip: Arts & Culture
    await page.getByRole("button", { name: /Arts & Culture/i }).click();
    await expect(
      page.getByRole("heading", { name: "Campus Culinary & Fermentation Guild" }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).not.toBeVisible();

    // Return to All Clubs
    await page.getByRole("button", { name: /All Clubs/i }).click();
    await expect(
      page.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).toBeVisible();
  });

  test("opens club profile modal and displays details and officer roster", async ({ page }) => {
    // Click on Robotics Society card to open details modal
    const roboticsHeading = page.getByRole("heading", {
      name: "Robotics & Autonomous Systems Society",
    });
    await roboticsHeading.click();

    // Modal dialog should open with spring physics
    const modal = page.locator("div[role='dialog']");
    await expect(modal).toBeVisible();
    await expect(
      modal.getByRole("heading", { name: "Robotics & Autonomous Systems Society" }),
    ).toBeVisible();
    await expect(modal.getByText("Leadership & Officers")).toBeVisible();

    // Capture profile modal screenshot
    await page.screenshot({ path: "test-results/screenshots/02-club-profile-modal.png" });

    // Close modal via close button
    await modal.getByRole("button", { name: /Close modal/i }).click();
    await expect(modal).not.toBeVisible();
  });

  test("navigates to Campus Events, verifies Officer PIN, toggles RSVPs, and checks in", async ({
    page,
  }) => {
    // Switch tab to Campus Events
    await page.getByRole("button", { name: /Campus Events/i }).click();
    await expect(page.getByRole("heading", { name: "Campus Events & Activities" })).toBeVisible();

    // Check Upcoming Rover Event is listed
    const eventCard = page
      .locator("article")
      .filter({ hasText: "Autonomous Rover Hardware Showcase & Live Demo" });
    await expect(eventCard).toBeVisible();

    // Direct Officer PIN Display on card face for Alex Chen (officer of Robotics Society)
    await expect(eventCard.getByText("Event PIN:")).toBeVisible();
    await expect(eventCard.getByText("4829")).toBeVisible();

    // Test 1-tap Copy PIN button with instant feedback
    const copyPinBtn = eventCard.getByRole("button", { name: /Copy PIN/i });
    await expect(copyPinBtn).toBeVisible();
    await copyPinBtn.click();
    await expect(eventCard.getByText("Copied")).toBeVisible();

    // Capture events feed screenshot
    await page.screenshot({ path: "test-results/screenshots/03-events-feed.png", fullPage: true });

    // Click Check In on the event
    await eventCard.getByRole("button", { name: /Check In/i }).click();

    // Check-in modal should appear with numeric keypad
    const checkInModal = page.locator("div[role='dialog']");
    await expect(checkInModal).toBeVisible();
    await expect(checkInModal.getByText("Attendance Check-In")).toBeVisible();

    // Type 4-digit PIN: 4, 8, 2, 9
    await checkInModal.getByRole("button", { name: "4" }).click();
    await checkInModal.getByRole("button", { name: "8" }).click();
    await checkInModal.getByRole("button", { name: "2" }).click();
    await checkInModal.getByRole("button", { name: "9" }).click();

    // Verify success confirmation
    await expect(checkInModal.getByText(/Check-in verified/i)).toBeVisible();

    // Capture check-in success screenshot
    await page.screenshot({ path: "test-results/screenshots/04-checkin-keypad-success.png" });
  });

  test("switches personas using top-right UserMenu popover", async ({ page }) => {
    const getUserMenuTrigger = () => page.getByRole("button", { name: /User menu for/i });
    await expect(getUserMenuTrigger()).toBeVisible();

    // Open top-right UserMenu popover
    await getUserMenuTrigger().click();
    const menu = page.locator("div[role='menu']");
    await expect(menu).toBeVisible();

    // Switch to Student: Jane Doe
    await menu.getByRole("button", { name: /Jane Doe/i }).click();
    await expect(page.getByText("Jane Doe").first()).toBeVisible();
    await expect(page.getByText("Undergraduate Student").first()).toBeVisible();

    // Reopen menu and switch to Campus Admin: Dean Smith
    await getUserMenuTrigger().click();
    await expect(menu).toBeVisible();
    await menu.getByRole("button", { name: /Dean Smith/i }).click();
    await expect(page.getByText("Dean Smith").first()).toBeVisible();
    await expect(page.getByText("Dean of Student Life").first()).toBeVisible();

    // Capture admin persona screenshot
    await page.screenshot({ path: "test-results/screenshots/05-admin-persona.png" });

    // Restore to default officer persona Alex Chen
    await getUserMenuTrigger().click();
    await expect(menu).toBeVisible();
    await menu.getByRole("button", { name: /Alex Chen/i }).click();
    await expect(page.getByText("Alex Chen").first()).toBeVisible();
    await expect(page.getByText("Robotics Club President").first()).toBeVisible();
  });

  test("navigates to My Involvement and displays Student Involvement Pass", async ({ page }) => {
    // Switch to My Involvement tab
    await page.getByRole("button", { name: /My Involvement/i }).click();
    await expect(page.getByRole("heading", { name: "My Campus Involvement" })).toBeVisible();

    // Verify Student Involvement Pass and metrics
    await expect(page.getByText("Official Pass")).toBeVisible();
    await expect(page.getByText("Enrolled Clubs")).toBeVisible();
    await expect(page.getByText("Event RSVPs")).toBeVisible();
    await expect(page.getByText("Verified Attendances")).toBeVisible();

    // Verify Active Memberships and Verified Attendance Ledger
    await expect(page.getByRole("heading", { name: "Active Memberships" })).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Verified Attendance Ledger" }),
    ).toBeVisible();
    await expect(page.getByText("Verified via PIN").first()).toBeVisible();

    // Capture involvement dashboard screenshot
    await page.screenshot({ path: "test-results/screenshots/06-my-involvement.png", fullPage: true });
  });
});
