import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { COURSE_SPACE_NAME, launchCourseAsLearner } from "./support/lti";

/*
 * App shell (plan 9.1, phase 3): header, course context bar, primary tabs, breadcrumbs, menus.
 */

const PHONE = { width: 375, height: 812 };

/**
 * Signs in through the fake Campus edX provider as the seeded learner.
 *
 * @param page - Page to sign in on.
 * @param next - Path to land on after sign-in.
 */
async function signInAsLearner(page: Page, next = "/"): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Learner" }).click();
  await expect(page.getByTestId("user-menu")).toBeVisible();
}

test.describe("primary tabs", () => {
  test("are labelled, at least 44px tall and fully reachable at 375px", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await signInAsLearner(page);

    const nav = page.getByRole("navigation", { name: "Primary" });
    for (const label of ["Clubs", "Events", "My activity"]) {
      const tab = nav.getByRole("link", { name: label, exact: true });
      await expect(tab).toBeVisible();
      await expect(tab).toHaveText(label);
      const box = await tab.boundingBox();
      expect(box?.height ?? 0, `${label} tab height`).toBeGreaterThanOrEqual(44);
    }
    await expect(nav.getByRole("link", { name: "Clubs", exact: true })).toHaveAttribute(
      "aria-current",
      "page",
    );
    // The page itself never scrolls sideways; the tab strip is the only thing allowed to.
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test("stay reachable at 320px and switch pages", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await signInAsLearner(page);

    const nav = page.getByRole("navigation", { name: "Primary" });
    const last = nav.getByRole("link", { name: "My activity", exact: true });
    await last.scrollIntoViewIfNeeded();
    await last.click();
    await expect(page).toHaveURL(/\/me$/);
    await expect(
      page.getByRole("heading", { level: 1, name: "My activity", exact: true }),
    ).toBeVisible();
    await expect(last).toHaveAttribute("aria-current", "page");
  });

  test("have no serious accessibility violations with the menus closed", async ({ page }) => {
    await signInAsLearner(page);
    const results = await new AxeBuilder({ page })
      .include("header")
      .include('nav[aria-label="Primary"]')
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    expect(
      results.violations.filter((v) => v.impact === "serious" || v.impact === "critical"),
    ).toEqual([]);
  });
});

test.describe("course context bar", () => {
  test("names the course on every page of the context and never disappears on a phone", async ({
    browser,
  }) => {
    const context = await browser.newContext({ viewport: PHONE });
    const tab = await launchCourseAsLearner(context);

    const bar = tab.getByTestId("course-bar");
    await expect(bar).toBeVisible();
    await expect(bar).toContainText(COURSE_SPACE_NAME);
    // A single truncated line, not a wrapped block.
    const box = await bar.boundingBox();
    expect(box?.height ?? 0).toBeLessThan(56);

    // Tabs keep the course context in their links.
    const nav = tab.getByRole("navigation", { name: "Primary" });
    await nav.getByRole("link", { name: "Events", exact: true }).click();
    await expect(tab).toHaveURL(/\/c\/[0-9a-f-]{36}\/events$/);
    await expect(tab.getByTestId("course-bar")).toBeVisible();
    await context.close();
  });

  test("is absent outside a course", async ({ page }) => {
    await signInAsLearner(page);
    await expect(page.getByTestId("course-bar")).toHaveCount(0);
  });

  test("renders Back to course with a 44px tap target at 375px and rejects unsafe schemes", async ({
    browser,
  }) => {
    const context = await browser.newContext({ viewport: PHONE });

    // 1. Valid same-origin launch_presentation.return_url renders Back to course with a 44px target.
    const validTab = await context.newPage();
    const validQuery = new URLSearchParams({
      persona: "learner",
      kind: "resource",
      return_url: "http://localhost:5173/fake_lms/",
    });
    await validTab.goto(`/fake_lms/launch/?${validQuery.toString()}`);
    await validTab.getByRole("button", { name: "Sign In as Learner" }).click();
    await validTab.waitForURL(/\/c\/[0-9a-f-]{36}\/$/);
    await expect(validTab.getByTestId("user-menu")).toBeVisible();

    const bar = validTab.getByTestId("course-bar");
    const backLink = bar.getByRole("link", { name: "Back to course" });
    await expect(backLink).toBeVisible();
    await expect(backLink).toHaveAttribute("href", "http://localhost:5173/fake_lms/");
    const box = await backLink.boundingBox();
    expect(box?.width ?? 0, "mobile back link tap target width").toBeGreaterThanOrEqual(44);
    expect(box?.height ?? 0, "mobile back link tap target height").toBeGreaterThanOrEqual(44);
    await validTab.close();

    // 2. Unsafe schemes and off-origin return_urls are rejected by the backend on real LTI launches.
    for (const unsafeUrl of ["javascript:alert(1)", "https://evil.example.com/course"]) {
      const unsafeTab = await context.newPage();
      const unsafeQuery = new URLSearchParams({
        persona: "learner",
        kind: "resource",
        return_url: unsafeUrl,
      });
      await unsafeTab.goto(`/fake_lms/launch/?${unsafeQuery.toString()}`);
      await unsafeTab.waitForURL(/\/c\/[0-9a-f-]{36}\/$/);

      const unsafeBar = unsafeTab.getByTestId("course-bar");
      await expect(unsafeBar).toBeVisible();
      await expect(unsafeBar).toContainText(COURSE_SPACE_NAME);
      await expect(unsafeBar.getByRole("link", { name: "Back to course" })).toHaveCount(0);
      await unsafeTab.close();
    }
    await context.close();
  });
});

test.describe("breadcrumbs", () => {
  test("appear on detail pages only and lead back to the list", async ({ page }) => {
    await signInAsLearner(page);
    const crumbs = page.getByRole("navigation", { name: "Breadcrumb" });
    await expect(crumbs).toHaveCount(0);

    await page.goto("/events");
    await page.getByText("Autonomous Rover Showcase", { exact: true }).click();
    await expect(crumbs).toBeVisible();
    await expect(crumbs.getByText("Autonomous Rover Showcase")).toHaveAttribute(
      "aria-current",
      "page",
    );
    await crumbs.getByRole("link", { name: "Events", exact: true }).click();
    await expect(page).toHaveURL(/\/events$/);
    await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toHaveCount(0);
  });
});

test.describe("user menu", () => {
  test("shows name, email and role, and supports the keyboard", async ({ page }) => {
    await signInAsLearner(page);
    const trigger = page.getByTestId("user-menu");

    await trigger.focus();
    await page.keyboard.press("Enter");
    const logout = page.getByRole("menuitem", { name: "Log out" });
    await expect(logout).toBeFocused();
    await expect(page.getByText("Student", { exact: true })).toBeVisible();
    await expect(page.getByText(/@/).first()).toBeVisible();
    // Layout height: unaffected by the open animation's scale.
    expect(await logout.evaluate((el) => (el as HTMLElement).offsetHeight)).toBeGreaterThanOrEqual(
      44,
    );

    await page.keyboard.press("ArrowDown");
    await expect(logout).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("menu")).toHaveCount(0);
    await expect(trigger).toBeFocused();
  });

  test("has no theme toggle", async ({ page }) => {
    await signInAsLearner(page);
    await page.getByTestId("user-menu").click();
    await expect(page.getByRole("menuitem")).toHaveCount(1);
    await expect(page.getByRole("button", { name: /theme|dark|light/i })).toHaveCount(0);
  });
});

test.describe("sticky header and keyboard focus", () => {
  test("a Shift+Tab sweep up a long page never leaves focus under the header", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await signInAsLearner(page, "/events");
    await expect(page.getByText("Autonomous Rover Showcase", { exact: true })).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await page.locator("main").locator("a, button").last().focus();

    const headerBottom = await page
      .locator("header")
      .evaluate((el) => el.getBoundingClientRect().bottom);
    let sampled = 0;
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press("Shift+Tab");
      const state = await page.evaluate(() => {
        const el = document.activeElement;
        if (!el || el === document.body) return null;
        return { top: el.getBoundingClientRect().top, inHeader: Boolean(el.closest("header")) };
      });
      if (!state || state.inHeader) break;
      sampled += 1;
      expect(state.top, `focused element ${i} sits below the header`).toBeGreaterThanOrEqual(
        headerBottom - 1,
      );
    }
    expect(sampled).toBeGreaterThan(3);
  });
});
