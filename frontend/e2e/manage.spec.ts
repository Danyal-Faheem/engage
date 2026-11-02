import { expect, type Page, test } from "@playwright/test";

/**
 * Signs in through the fake OAuth provider as one of the seeded personas.
 *
 * @param page - Browser page to drive.
 * @param persona - Seeded user button label suffix (Learner, Officer or Admin).
 * @param next - Path the app should return to after sign-in.
 */
async function signInAs(page: Page, persona: "Learner" | "Officer" | "Admin", next: string) {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: `Sign In as ${persona}` }).click();
}

test.describe("staff manage screens", () => {
  test("staff create a club and land on its profile", async ({ page }) => {
    await signInAs(page, "Admin", "/manage/clubs/new");
    await expect(page.getByRole("heading", { level: 1, name: "New club" })).toBeVisible();

    const stamp = Date.now().toString(36);
    const name = `Quantum Circuits ${stamp}`;
    const slug = `quantum-circuits-${stamp}`;
    await page.getByLabel("Club name").fill(name);
    await expect(page.getByLabel("Web address")).toHaveValue(slug);

    await page.getByRole("button", { name: "Create club" }).click();
    await expect(page).toHaveURL(new RegExp(`/clubs/${slug}$`));
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
  });

  test("a web address that is already taken is reported on that field", async ({ page }) => {
    await signInAs(page, "Admin", "/manage/clubs/new");
    await expect(page.getByRole("heading", { level: 1, name: "New club" })).toBeVisible();

    // "Robotics Society" slugifies to "robotics-society", which the seeded robotics club owns.
    await page.getByLabel("Club name", { exact: true }).fill("Robotics Society");
    await expect(page.getByLabel("Web address", { exact: true })).toHaveValue("robotics-society");
    await page.getByRole("button", { name: "Create club" }).click();

    await expect(page.getByLabel("Web address", { exact: true })).toHaveAttribute(
      "aria-invalid",
      "true",
    );
    await expect(page.getByText(/already exists/i)).toBeVisible();
    await expect(page).toHaveURL(/\/manage\/clubs\/new$/);
  });

  test("staff schedule an event in its own time zone and publish it", async ({ page }) => {
    await signInAs(page, "Admin", "/manage/events/new");
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();

    const stamp = Date.now().toString(36);
    const title = `Rover Night ${stamp}`;
    await page
      .getByLabel("Club", { exact: true })
      .selectOption({ label: "Robotics & Autonomous Systems Society" });
    await page.getByLabel("Title", { exact: true }).fill(title);
    await page.getByLabel("Time zone", { exact: true }).selectOption("America/New_York");
    await page.getByLabel("Starts", { exact: true }).fill("2026-12-01T10:00");
    await page.getByLabel("Ends", { exact: true }).fill("2026-12-01T12:00");
    await page.getByRole("button", { name: "Create event" }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
    await expect(page.getByText("Draft", { exact: true })).toBeVisible();
    // 10:00 in New York on 1 December is 15:00 UTC; the detail page shows it in the event's zone.
    await expect(page.getByText(/10:00\s?AM/)).toBeVisible();

    const eventId = new URL(page.url()).pathname.split("/").pop() ?? "";
    const stored = await page.request.get(`/api/v1/events/${eventId}/`);
    expect(Date.parse(((await stored.json()) as { starts_at: string }).starts_at)).toBe(
      Date.parse("2026-12-01T15:00:00Z"),
    );

    await page.getByRole("button", { name: "Publish Event" }).click();
    await expect(page.getByText("Draft", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /RSVP to Attend/i })).toBeVisible();
  });

  test("an officer sees only their own clubs and can schedule under one", async ({ page }) => {
    await signInAs(page, "Officer", "/manage/events/new");
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();
    // The seeded officer runs exactly two clubs; the placeholder option makes three.
    const club = page.getByLabel("Club", { exact: true });
    await expect(club.locator("option")).toHaveCount(3);

    const title = `Culinary Tasting ${Date.now().toString(36)}`;
    await club.selectOption({ label: "Campus Culinary & Fermentation Guild" });
    await page.getByLabel("Title", { exact: true }).fill(title);
    await page.getByLabel("Starts", { exact: true }).fill("2026-12-02T18:00");
    await page.getByLabel("Ends", { exact: true }).fill("2026-12-02T19:00");
    await page.getByRole("button", { name: "Create event" }).click();

    await expect(page).toHaveURL(/\/events\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
    await expect(page.getByText("Officer Access")).toBeVisible();
    await expect(page.getByRole("button", { name: "Publish Event" })).toBeVisible();
  });

  test("the event form rejects an end time before the start", async ({ page }) => {
    await signInAs(page, "Admin", "/manage/events/new");
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();

    await page
      .getByLabel("Club", { exact: true })
      .selectOption({ label: "Robotics & Autonomous Systems Society" });
    await page.getByLabel("Title", { exact: true }).fill("Backwards Clock");
    await page.getByLabel("Starts", { exact: true }).fill("2026-12-03T18:00");
    await page.getByLabel("Ends", { exact: true }).fill("2026-12-03T17:00");
    await page.getByRole("button", { name: "Create event" }).click();

    await expect(page.getByText("The event must end after it starts.")).toBeVisible();
    await expect(page.getByLabel("Ends", { exact: true })).toHaveAttribute("aria-invalid", "true");
    await expect(page).toHaveURL(/\/manage\/events\/new$/);
  });

  test("the event form cannot be submitted while the club list is unavailable", async ({
    page,
  }) => {
    await signInAs(page, "Admin", "/");
    await expect(page.getByRole("button", { name: "User menu for Dean Smith" })).toBeVisible();
    await page.route(/\/api\/v1\/organizations\/\?/, (route) =>
      route.fulfill({
        status: 500,
        contentType: "application/json",
        body: '{"detail":"Server error"}',
      }),
    );

    await page.goto("/manage/events/new");
    await expect(page.getByText("Could not load your clubs.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Create event" })).toBeDisabled();
  });

  test("a learner gets the access-denied screen on both manage URLs", async ({ page }) => {
    await signInAs(page, "Learner", "/");
    await expect(page.getByRole("button", { name: "User menu for Jane Student" })).toBeVisible();

    await page.goto("/manage/clubs/new");
    await expect(
      page.getByRole("heading", { level: 1, name: "Staff access required" }),
    ).toBeVisible();

    await page.goto("/manage/events/new");
    await expect(
      page.getByRole("heading", { level: 1, name: "Officer access required" }),
    ).toBeVisible();
  });
});

test.describe("manage menu", () => {
  test("staff reach both creation screens from the Manage menu", async ({ page }) => {
    await signInAs(page, "Admin", "/");
    await expect(page.getByRole("button", { name: "User menu for Dean Smith" })).toBeVisible();

    const trigger = page.getByRole("button", { name: "Manage", exact: true });
    await trigger.click();
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    await page.getByRole("menuitem", { name: /New event/ }).click();
    await expect(page).toHaveURL(/\/manage\/events\/new$/);
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();

    await page.getByRole("button", { name: "Manage", exact: true }).click();
    await page.getByRole("menuitem", { name: /New club/ }).click();
    await expect(page).toHaveURL(/\/manage\/clubs\/new$/);
    await expect(page.getByRole("heading", { level: 1, name: "New club" })).toBeVisible();
  });

  test("Escape closes the menu and returns focus to its trigger", async ({ page }) => {
    await signInAs(page, "Admin", "/");
    await expect(page.getByRole("button", { name: "User menu for Dean Smith" })).toBeVisible();

    const trigger = page.getByRole("button", { name: "Manage", exact: true });
    await trigger.click();
    await expect(page.getByRole("menuitem", { name: /New club/ })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("menu")).toHaveCount(0);
    await expect(trigger).toBeFocused();
  });

  test("an officer's menu offers only the event entry", async ({ page }) => {
    await signInAs(page, "Officer", "/");
    await expect(page.getByRole("button", { name: "User menu for Alex Officer" })).toBeVisible();

    await page.getByRole("button", { name: "Manage", exact: true }).click();
    await expect(page.getByRole("menuitem", { name: /New event/ })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: /New club/ })).toHaveCount(0);
  });

  test("learners never see the Manage trigger", async ({ page }) => {
    const involvementLoaded = page.waitForResponse(
      (response) => response.url().includes("/api/v1/me/involvement/") && response.ok(),
    );
    await signInAs(page, "Learner", "/");
    await expect(page.getByRole("button", { name: "User menu for Jane Student" })).toBeVisible();
    // The trigger depends on the involvement lookup, so wait for it before asserting absence.
    await involvementLoaded;
    await expect(page.getByRole("button", { name: "Manage", exact: true })).toHaveCount(0);
  });
});
