import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { BACKEND_URL, FRONTEND_URL, reseedDemoData, runManage } from "./support/demo";
import { SECOND_COURSE_KEY } from "./support/lti";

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

test.describe("institutional SSO (OIDC + SAML 2.0)", () => {
  test.beforeAll(() => {
    reseedDemoData({ multiContextCourse: true });
    runManage(`engage_seed_fake_sso --base-url ${FRONTEND_URL} --backend-url ${BACKEND_URL}`);
  });

  test.afterAll(() => {
    reseedDemoData();
  });

  test("LoginPage fallback copy, institutional SSO buttons, and zero axe violations", async ({
    browser,
  }) => {
    // 1. When no active login providers are configured, LoginPage renders the neutral fallback copy.
    const emptyContext = await browser.newContext();
    const emptyPage = await emptyContext.newPage();
    await emptyPage.route("**/auth/providers/", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
    );
    await emptyPage.goto("/login");
    await expect(emptyPage.getByText("Use your institution or LMS account.")).toBeVisible();
    await expect(emptyPage.getByText("Sign-in is not available")).toBeVisible();
    await emptyContext.close();

    // 2. With OIDC + SAML seeded, /login renders all enabled buttons and passes axe at 375 & 1280.
    for (const viewport of VIEWPORTS) {
      for (const colorScheme of SCHEMES) {
        const context = await browser.newContext({ viewport, colorScheme });
        const page = await context.newPage();
        await page.goto("/login");
        await expect(page.getByText("Choose how you want to sign in.")).toBeVisible();
        await expect(page.getByRole("button", { name: /Sign in with Campus OIDC/i })).toBeVisible();
        await expect(page.getByRole("button", { name: /Sign in with Campus SAML/i })).toBeVisible();
        await expectZeroAxeViolations(
          page,
          `login sso (${viewport.width}x${viewport.height}, ${colorScheme})`,
        );
        await context.close();
      }
    }
  });

  test("direct OIDC login through fake_sso signs in Campus Student", async ({ browser }) => {
    const context = await browser.newContext();
    const page = await context.newPage();

    await page.goto("/login");
    await page.getByRole("button", { name: /Sign in with Campus OIDC/i }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Sign In with Campus OIDC" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Campus Student" }).click();

    await expect(page.getByTestId("user-menu")).toBeVisible();
    const me = await page.evaluate(async () => {
      const response = await fetch("/api/v1/auth/me/");
      return (await response.json()) as { email: string; display_name: string };
    });
    expect(me).toMatchObject({
      email: "campus.student@campus.edu",
      display_name: "Jordan Campus",
    });
    await context.close();
  });

  test("direct SAML 2.0 login through fake_sso 2-hop ACS signs in Campus Faculty", async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const page = await context.newPage();

    await page.goto("/login");
    await page.getByRole("button", { name: /Sign in with Campus SAML/i }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Sign In with Campus SAML" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Campus Faculty" }).click();

    await expect(page.getByTestId("user-menu")).toBeVisible();
    const me = await page.evaluate(async () => {
      const response = await fetch("/api/v1/auth/me/");
      return (await response.json()) as { email: string; display_name: string };
    });
    expect(me).toMatchObject({
      email: "campus.faculty@campus.edu",
      display_name: "Dr. Morgan Faculty",
    });
    await context.close();
  });

  test("LTI launch -> institutional SAML adoption and 2-hop SAML preserving multi-context LaunchGrants", async ({
    browser,
  }) => {
    reseedDemoData({ multiContextCourse: true });

    // 1. Launch ROBO101 as an unlinked LTI-only learner to create an orphan LTIIdentity + club membership.
    runManage(
      `engage_seed_fake_sso --base-url ${FRONTEND_URL} --backend-url ${BACKEND_URL} --link-lti-provider unlink`,
    );
    const orphanContext = await browser.newContext();
    const orphanPage = await orphanContext.newPage();
    await orphanPage.goto("/fake_lms/launch/?persona=learner&kind=resource");
    await orphanPage.waitForURL(/\/c\/[0-9a-f-]{36}\/$/);
    await expect(orphanPage.getByTestId("user-menu")).toBeVisible();
    await orphanPage.goto("/clubs/robotics-society");
    await orphanPage.getByRole("button", { name: "Join club" }).click();
    await expect(orphanPage.getByRole("button", { name: "Leave club" })).toBeVisible();
    await orphanContext.close();

    // 2. Link the demo LTI registration to institutional Campus SAML.
    runManage(
      `engage_seed_fake_sso --base-url ${FRONTEND_URL} --backend-url ${BACKEND_URL} --link-lti-provider saml`,
    );

    // 3. Fresh browser context launches ROBO101 -> authenticates via Campus SAML -> confirms orphan adoption & membership.
    const ssoContext = await browser.newContext();
    const page = await ssoContext.newPage();
    await page.goto("/fake_lms/launch/?persona=learner&kind=resource");
    await expect(
      page.getByRole("heading", { level: 1, name: "Sign In with Campus SAML" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Campus Student" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Confirm account link" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Continue and link account" }).click();
    await page.waitForURL(/\/c\/[0-9a-f-]{36}\/$/);
    await expect(page.getByTestId("user-menu")).toBeVisible();

    const firstContextId = new URL(page.url()).pathname.match(/^\/c\/([0-9a-f-]{36})\/$/)?.[1];
    expect(firstContextId).toBeTruthy();

    const involvement = await page.evaluate(async () => {
      const response = await fetch("/api/v1/me/involvement/");
      return (await response.json()) as {
        memberships: { organization: { slug: string } }[];
      };
    });
    expect(involvement.memberships.map((m) => m.organization.slug)).toContain("robotics-society");

    // 4. Trigger a second LTI launch (DATA101) that routes through 2-hop SAML while preserving the first LaunchGrant.
    const secondLaunchQuery = new URLSearchParams({
      persona: "instructor",
      kind: "resource",
      course: SECOND_COURSE_KEY,
    });
    await page.goto(`/fake_lms/launch/?${secondLaunchQuery.toString()}`);
    await expect(
      page.getByRole("heading", { level: 1, name: "Sign In with Campus SAML" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Campus Student" }).click();
    await expect(
      page.getByRole("heading", { level: 1, name: "Confirm account link" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Continue and link account" }).click();
    await page.waitForURL(/\/c\/[0-9a-f-]{36}\/$/);
    await expect(page.getByTestId("user-menu")).toBeVisible();

    const secondContextId = new URL(page.url()).pathname.match(/^\/c\/([0-9a-f-]{36})\/$/)?.[1];
    expect(secondContextId).toBeTruthy();
    expect(secondContextId).not.toBe(firstContextId);

    const meAfterSecondLaunch = await page.evaluate(async () => {
      const response = await fetch("/api/v1/auth/me/");
      return (await response.json()) as {
        email: string;
        contexts: { id: string; title: string }[];
      };
    });
    expect(meAfterSecondLaunch.email).toBe("campus.student@campus.edu");
    expect(meAfterSecondLaunch.contexts).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ id: firstContextId, title: "Intro to Robotics" }),
        expect.objectContaining({ id: secondContextId, title: "Introduction to Data Science" }),
      ]),
    );

    await ssoContext.close();
  });
});
