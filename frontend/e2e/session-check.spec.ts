import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { launchCourseAsLearner } from "./support/lti";
import { signInAs } from "./support/session";

/*
 * The session check when Engage cannot be reached. Only a 401 or 403 means signed out. A network
 * failure or a 5xx keeps the page, the URL and the session, and offers another try.
 */

const SESSION_URL = "**/api/v1/auth/me/";
const TITLE = "Can't reach Engage";
/** Two more tries wait one and then two seconds, so the screen takes about three to appear. */
const AFTER_RETRIES = { timeout: 15_000 };

/**
 * Makes every session check fail and counts them.
 *
 * @param page - Page whose session checks fail.
 * @param failure - "offline" drops the connection; a number answers with that status.
 * @returns A function that gives the number of checks so far.
 */
async function failSessionCheck(page: Page, failure: "offline" | number): Promise<() => number> {
  let checks = 0;
  await page.route(SESSION_URL, (route) => {
    checks += 1;
    return failure === "offline"
      ? route.abort("internetdisconnected")
      : route.fulfill({ status: failure, contentType: "text/html", body: "<h1>Failed</h1>" });
  });
  return () => checks;
}

/**
 * Waits for the unreachable screen and checks that the shell is still there around it.
 *
 * @param page - Page that shows the screen.
 */
async function expectUnreachable(page: Page): Promise<void> {
  await expect(page.getByRole("heading", { level: 1, name: TITLE })).toBeVisible(AFTER_RETRIES);
  await expect(page.getByText("Check your connection and try again.")).toBeVisible(AFTER_RETRIES);
  await expect(page.getByRole("button", { name: "Try again" })).toBeEnabled();
  await expect(page.getByRole("navigation", { name: "Primary" })).toBeVisible();
  // "Sign in" would say the session is over, which nobody knows yet.
  await expect(page.getByRole("link", { name: "Sign in" })).toHaveCount(0);
}

/**
 * Makes the open page check its session again: the cached answer goes stale after five minutes, and
 * a stale answer is checked when the connection returns.
 *
 * @param page - Page with an installed clock.
 */
async function recheckSession(page: Page): Promise<void> {
  await page.clock.fastForward("06:00");
  await page.evaluate(() => {
    window.dispatchEvent(new Event("offline"));
    window.dispatchEvent(new Event("online"));
  });
}

test.describe("opening Engage when it cannot be reached", () => {
  test("a dropped connection keeps the page address, and Try again opens the page", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await signInAs(page, "Learner", "/");
    const checks = await failSessionCheck(page, "offline");
    await page.goto("/events?q=rover");
    await expectUnreachable(page);
    expect(checks()).toBe(3);
    await expect(page).toHaveURL(/\/events\?q=rover$/);

    // Another failed try keeps the screen up the whole time, and the button does not move.
    const retry = page.getByRole("button", { name: "Try again" });
    const top = (await retry.boundingBox())?.y ?? Number.NaN;
    await retry.click();
    await expect(page.getByRole("alert")).toContainText("Trying again...");
    // The press shrinks the button by under a pixel, so allow for that.
    expect(Math.abs(((await retry.boundingBox())?.y ?? Number.NaN) - top)).toBeLessThan(2);
    await expect(page.getByRole("heading", { level: 1, name: TITLE })).toBeVisible();
    await expectUnreachable(page);
    expect(checks()).toBe(6);

    await page.unroute(SESSION_URL);
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Events" })).toBeVisible();
    await expect(page.getByTestId("user-menu")).toBeVisible();
    await expect(page).toHaveURL(/\/events\?q=rover$/);
  });

  test("a 502 on a course page keeps the course", async ({ browser }) => {
    const context = await browser.newContext();
    const tab = await launchCourseAsLearner(context);
    const courseUrl = tab.url();

    await failSessionCheck(tab, 502);
    await tab.reload();
    await expectUnreachable(tab);
    expect(tab.url()).toBe(courseUrl);

    await tab.unroute(SESSION_URL);
    await tab.getByRole("button", { name: "Try again" }).click();
    await expect(tab.getByTestId("user-menu")).toBeVisible();
    await expect(tab.getByTestId("course-bar")).toContainText("Intro to Robotics");
    expect(tab.url()).toBe(courseUrl);
    await context.close();
  });

  test("an app opened offline loads by itself once the browser is back online", async ({
    page,
    context,
    browserName,
  }) => {
    await signInAs(page, "Learner", "/");
    // Firefox opens no page while it is offline, not even one that the test serves. There only the
    // session check fails, and the test sends the event of the returning connection.
    const isFirefox = browserName === "firefox";
    if (isFirefox) {
      await failSessionCheck(page, "offline");
    } else {
      // The dev server has no service worker, so the test serves the app's own files, as the worker
      // does. Requests to the API go to the network, which is off.
      await page.route(
        (url) => !url.pathname.startsWith("/api/"),
        async (route) => route.fulfill({ response: await route.fetch() }),
      );
      await context.setOffline(true);
    }
    await page.goto("/events");
    await expectUnreachable(page);
    await expect(page).toHaveURL(/\/events$/);

    // A reload would also bring the page back, so make sure there is none.
    await page.evaluate(() => {
      document.documentElement.dataset.sameDocument = "yes";
    });
    if (isFirefox) {
      await page.unroute(SESSION_URL);
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
    } else {
      await context.setOffline(false);
    }
    await expect(page.getByTestId("user-menu")).toBeVisible(AFTER_RETRIES);
    await expect(page.getByRole("heading", { level: 1, name: "Events" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-same-document", "yes");
  });

  test("pages that need no session still open", async ({ page }) => {
    await failSessionCheck(page, "offline");

    await page.goto("/accessibility");
    await expect(
      page.getByRole("heading", { level: 1, name: "Accessibility statement" }),
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Back to directory" })).toBeVisible(AFTER_RETRIES);
    await expect(page.getByRole("link", { name: "Sign in" })).toHaveCount(0);

    await page.goto("/record/not-a-real-token");
    await expect(
      page.getByRole("heading", { level: 1, name: "This record link is not available" }),
    ).toBeVisible();

    await page.goto("/login?next=/events");
    await expect(page.getByRole("link", { name: /Sign in with Campus edX/i })).toBeVisible();
  });

  for (const colorScheme of ["light", "dark"] as const) {
    test(`the screen is accessible and fits a phone and a desktop (${colorScheme})`, async ({
      page,
    }) => {
      await page.emulateMedia({ colorScheme });
      await failSessionCheck(page, 503);
      await page.goto("/");
      for (const viewport of [
        { width: 375, height: 812 },
        { width: 1280, height: 800 },
      ]) {
        await page.setViewportSize(viewport);
        await expectUnreachable(page);
        const results = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
          .analyze();
        expect(
          results.violations.filter((v) => v.impact === "serious" || v.impact === "critical"),
        ).toEqual([]);
        const box = await page.getByRole("button", { name: "Try again" }).boundingBox();
        expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        expect(overflow).toBeLessThanOrEqual(0);
      }
    });
  }
});

test.describe("a session check on an open page", () => {
  test("a failed check keeps the page and what was typed in it", async ({ page }) => {
    await page.clock.install();
    await signInAs(page, "Officer", "/manage/events/new");
    const title = page.getByLabel("Title", { exact: true });
    await title.fill("Half-written event");

    const checks = await failSessionCheck(page, 502);
    await recheckSession(page);
    await expect.poll(checks, AFTER_RETRIES).toBe(3);

    await expect(title).toHaveValue("Half-written event");
    await expect(page.getByLabel("Club", { exact: true })).toBeEnabled();
    await expect(page.getByTestId("user-menu")).toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "New event" })).toBeVisible();
  });

  for (const status of [401, 403]) {
    test(`a ${status} leads to sign-in and remembers the page`, async ({ page }) => {
      await page.clock.install();
      await signInAs(page, "Learner", "/me/settings");

      const checks = await failSessionCheck(page, status);
      await recheckSession(page);
      await expect(page).toHaveURL(/\/login\?next=%2Fme%2Fsettings$/);
      await expect(page.getByRole("heading", { name: "Sign in to Engage" })).toBeVisible();
      expect(checks()).toBe(1);
    });
  }

  test("logging out on purpose leads to sign-in and ends the session", async ({ page }) => {
    await signInAs(page, "Learner", "/events");
    await page.getByTestId("user-menu").click();
    await page.getByRole("menuitem", { name: "Log out" }).click();
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole("heading", { name: "Sign in to Engage" })).toBeVisible();

    await page.goto("/events");
    await expect(page).toHaveURL(/\/login\?next=%2Fevents$/);
  });
});
