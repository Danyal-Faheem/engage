import { expect, test } from "@playwright/test";

test.describe("login gate", () => {
  test("anonymous visit to /events redirects to /login", async ({ page }) => {
    await page.goto("/events");
    await expect(page).toHaveURL(/\/login\?next=%2Fevents$/);
    await expect(page.getByRole("heading", { name: "Engage Campus Life" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Campus Events & Activities" })).toHaveCount(0);
  });

  test("login stays reachable anonymously and returns to next after sign-in", async ({ page }) => {
    await page.goto("/login?next=/events");
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    await expect(page).toHaveURL(/\/events$/);
    await expect(page.getByRole("heading", { name: "Campus Events & Activities" })).toBeVisible();
  });
});
