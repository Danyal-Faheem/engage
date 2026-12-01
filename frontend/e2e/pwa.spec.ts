import { expect, test } from "@playwright/test";
import { signInAs } from "./support/session";

/*
 * Installable web app (F1): the page links a web app manifest, the manifest and the service worker
 * are served from the site root, and My settings offers push on this device with copy that matches
 * the browser. The dev server has no service worker registered, so the worker is checked as a
 * response, not as an active registration.
 */

const IPHONE_USER_AGENT =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1";
const PUSH_SWITCH = "Push notifications on this device";

test.describe("installable web app", () => {
  test("the page links the manifest, and the manifest and worker are served from the root", async ({
    page,
    request,
  }) => {
    await page.goto("/login");
    await expect(page.locator('link[rel="manifest"]')).toHaveAttribute(
      "href",
      "/manifest.webmanifest",
    );

    const manifestResponse = await request.get("/manifest.webmanifest");
    expect(manifestResponse.status()).toBe(200);
    expect(manifestResponse.headers()["content-type"]).toContain("application/manifest+json");
    const manifest = await manifestResponse.json();
    expect(manifest).toMatchObject({ display: "standalone", start_url: "/", scope: "/" });
    expect(manifest.icons.length).toBeGreaterThan(0);

    const worker = await request.get("/sw.js");
    expect(worker.status()).toBe(200);
    expect(worker.headers()["content-type"]).toContain("javascript");
    expect(worker.headers()["service-worker-allowed"]).toBe("/");
  });
});

test.describe("push on this device", () => {
  // Push support depends on the browser engine, so the copy checks run on Chromium only.
  test.skip(
    ({ browserName }) => browserName !== "chromium",
    "push copy is checked on Chromium; other engines differ in what they expose",
  );

  test("My settings offers the push switch on a browser that supports it", async ({ page }) => {
    await signInAs(page, "Learner", "/me/settings");
    const toggle = page.getByRole("switch", { name: PUSH_SWITCH });
    await expect(toggle).toBeVisible();
    await expect(toggle).toHaveAttribute("aria-checked", "false");
  });

  test("on iPhone, My settings explains the Home Screen step instead of showing a switch", async ({
    browser,
  }) => {
    const context = await browser.newContext({ userAgent: IPHONE_USER_AGENT });
    const page = await context.newPage();
    await signInAs(page, "Learner", "/me/settings");
    await expect(
      page.getByText(
        "On iPhone and iPad, add Engage to your Home Screen first (iOS 16.4 or later).",
      ),
    ).toBeVisible();
    await expect(page.getByRole("switch", { name: PUSH_SWITCH })).toHaveCount(0);
    await context.close();
  });

  test("a browser without the push API says so, and offers no switch", async ({ browser }) => {
    const context = await browser.newContext();
    await context.addInitScript(() => {
      Object.defineProperty(window, "PushManager", { value: undefined, configurable: true });
    });
    const page = await context.newPage();
    await signInAs(page, "Learner", "/me/settings");
    await expect(
      page.getByText("This browser cannot show push notifications. Engage still lists them"),
    ).toBeVisible();
    await expect(page.getByRole("switch", { name: PUSH_SWITCH })).toHaveCount(0);
    await context.close();
  });
});
