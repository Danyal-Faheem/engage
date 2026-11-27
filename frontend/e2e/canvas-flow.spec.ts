import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { BACKEND_URL, FRONTEND_URL, reseedDemoData, runManage } from "./support/demo";

const VIEWPORTS = [
  { width: 375, height: 812 },
  { width: 1280, height: 800 },
] as const;

const SCHEMES = ["light", "dark"] as const;

/**
 * Waits for DOM load, pending aria-busy indicators, web fonts, and CSS/motion animations before
 * running an axe audit.
 *
 * @param page - Playwright page to settle.
 */
async function settle(page: Page): Promise<void> {
  await page.waitForLoadState("domcontentloaded");
  await expect(page.locator('[aria-busy="true"]')).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  await page.evaluate(() =>
    Promise.all(document.getAnimations().map((anim) => anim.finished.catch(() => undefined))),
  );
}

/**
 * Runs an axe WCAG 2.0/2.1 A/AA audit and asserts zero violations.
 *
 * @param page - Playwright page to audit.
 * @param label - Context label included in assertion messages.
 */
async function expectZeroAxeViolations(page: Page, label: string): Promise<void> {
  await settle(page);
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  expect(
    results.violations,
    `Accessibility violations on ${label}: ${JSON.stringify(results.violations, null, 2)}`,
  ).toEqual([]);
}

test.describe("canvas flow", () => {
  test.beforeAll(() => {
    reseedDemoData();
    runManage(`engage_seed_fake_canvas --base-url ${FRONTEND_URL} --backend-url ${BACKEND_URL}`);
  });

  test.afterAll(() => {
    reseedDemoData();
  });

  test("canvas theme preset resolves on initial HTML and passes accessibility across viewports and schemes", async ({
    browser,
    request,
  }) => {
    for (const path of ["/", "/login"]) {
      const initialHtmlResponse = await request.get(`${BACKEND_URL}${path}`);
      expect(initialHtmlResponse.ok()).toBe(true);
      const initialHtml = await initialHtmlResponse.text();
      expect(initialHtml).toContain('data-theme="canvas"');
      expect(initialHtml).toContain('"preset": "canvas"');
    }

    const themeResponse = await request.get("/api/v1/theme/");
    expect(themeResponse.ok()).toBe(true);
    expect(await themeResponse.json()).toMatchObject({ preset: "canvas" });

    for (const viewport of VIEWPORTS) {
      for (const colorScheme of SCHEMES) {
        const context = await browser.newContext({ viewport, colorScheme });
        const page = await context.newPage();
        await page.goto("/login");
        await expect(
          page.getByRole("button", { name: /Sign in with Campus Canvas/i }),
        ).toBeVisible();
        await expectZeroAxeViolations(
          page,
          `login (${viewport.width}x${viewport.height}, ${colorScheme})`,
        );
        await context.close();
      }
    }
  });

  test("Canvas OAuth login, space sync, observer exclusion, and responsive canvas theme", async ({
    browser,
  }) => {
    const learnerContext = await browser.newContext({
      viewport: { width: 1280, height: 800 },
      colorScheme: "light",
    });
    const learner = await learnerContext.newPage();

    await learner.goto("/login");
    await learner.getByRole("button", { name: /Sign in with Campus Canvas/i }).click();
    await expect(
      learner.getByRole("heading", { level: 1, name: "Sign In with Campus Canvas" }),
    ).toBeVisible();
    await learner.getByRole("button", { name: "Sign In as Canvas Learner" }).click();

    await expect(learner.getByTestId("user-menu")).toBeVisible();
    await expect(learner.locator("html")).toHaveAttribute("data-theme", "canvas");

    const syncOutput = runManage("engage_sync --once");
    expect(syncOutput).toMatch(/Drained 1 job\(s\)/);
    expect(syncOutput).toContain("succeeded:");

    await learner.goto("/me");
    const courses = learner.getByRole("region", { name: "Course spaces" });
    await expect(courses.getByRole("link", { name: "Canvas Foundations" })).toBeVisible();
    await expect(courses.getByRole("link", { name: "CANV-101 · Section A" })).toBeVisible();

    await courses.getByRole("link", { name: "Canvas Foundations" }).click();
    await expect(learner).toHaveURL(/\/clubs\/[^/]+$/);
    await expect(
      learner.getByRole("heading", { level: 1, name: "Canvas Foundations" }),
    ).toBeVisible();
    const spacePath = new URL(learner.url()).pathname;

    const storageState = await learnerContext.storageState();
    for (const viewport of VIEWPORTS) {
      for (const colorScheme of SCHEMES) {
        const auditContext = await browser.newContext({
          viewport,
          colorScheme,
          storageState,
        });
        const auditPage = await auditContext.newPage();
        await auditPage.goto(spacePath);
        await expect(auditPage.locator("html")).toHaveAttribute("data-theme", "canvas");
        await expect(
          auditPage.getByRole("heading", { level: 1, name: "Canvas Foundations" }),
        ).toBeVisible();
        await expectZeroAxeViolations(
          auditPage,
          `canvas space (${viewport.width}x${viewport.height}, ${colorScheme})`,
        );
        await auditContext.close();
      }
    }
    await learnerContext.close();

    // ObserverEnrollment (user 2005) must never be synced or enrolled in the Canvas course space.
    const observerContext = await browser.newContext();
    const observer = await observerContext.newPage();
    await observer.goto("/login");
    await observer.getByRole("button", { name: /Sign in with Campus Canvas/i }).click();
    await observer.getByRole("button", { name: "Sign In as Canvas Observer" }).click();
    await expect(observer.getByTestId("user-menu")).toBeVisible();

    await observer.goto("/me");
    const observerCourses = observer.getByRole("region", { name: "Course spaces" });
    await expect(observerCourses.getByText("You are not in any course spaces yet.")).toBeVisible();
    await expect(observerCourses.getByRole("link", { name: "Canvas Foundations" })).toHaveCount(0);

    await observer.goto(spacePath);
    await expect(observer.getByText("Club not found", { exact: true })).toBeVisible();
    await expect(
      observer.getByRole("heading", { level: 1, name: "Canvas Foundations" }),
    ).toHaveCount(0);
    await observerContext.close();
  });
});
