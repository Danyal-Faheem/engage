import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import {
  CLUB_NAME,
  COURSE_SPACE_NAME,
  launchDeepLinkAsInstructor,
  launchResourceWithTargetAsLearner,
} from "./support/lti";

/*
 * LTI Deep Linking picker (plan 6.11, 6.13). Each test starts a real deep linking request from the
 * test platform, so the session is owned by the instructor and the respond call runs against an
 * elevated launch grant. Respond consumes the session, so every test starts its own launch. The
 * return leg is verified by the test platform, which checks Engage's signature against /lti/jwks/
 * and shows the content items it accepted.
 */

const CULINARY_NAME = "Campus Culinary & Fermentation Guild";
const ROVER_NAME = "Autonomous Rover Showcase";
const UNKNOWN_SESSION = "9b2f6c1e-3d4a-4f5b-8c6d-7e8f9a0b1c2d";

const VERIFIED_HEADING = "Verified deep linking response";
const RETURN_PATH = /\/fake_lms\/deep-link\/return\/\?state=/;

/**
 * Asserts the test platform verified the return and lists the expected content items.
 *
 * @param page - Tab that auto-submitted to the test platform's return endpoint.
 * @param expectedTargets - Engage target prefixes, in the order the items were selected.
 */
async function expectVerifiedReturn(page: Page, expectedTargets: RegExp[]): Promise<void> {
  await expect(page).toHaveURL(RETURN_PATH);
  await expect(page.getByRole("heading", { level: 1, name: VERIFIED_HEADING })).toBeVisible();
  const items = page.locator("ol > li");
  await expect(items).toHaveCount(expectedTargets.length);
  for (const [index, target] of expectedTargets.entries()) {
    await expect(items.nth(index).locator("code")).toHaveText(target);
  }
}

test.describe("deep link picker", () => {
  test("a single choice is added to the course and the platform verifies the return", async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const picker = await launchDeepLinkAsInstructor(context);
    await expect(
      picker.getByRole("heading", { level: 1, name: `Add to ${COURSE_SPACE_NAME}` }),
    ).toBeVisible();

    const robotics = picker.getByRole("option", { name: new RegExp(CLUB_NAME) });
    await robotics.click();
    await expect(robotics).toHaveAttribute("aria-selected", "true");
    await expect(picker.getByText(`1 selected: ${CLUB_NAME}`)).toBeVisible();
    // With one choice allowed, focus moves to the footer button for the next step.
    await expect(picker.getByRole("button", { name: "Add to course" })).toBeFocused();

    await picker.getByRole("button", { name: "Add to course" }).click();
    await expectVerifiedReturn(picker, [/^engage_target=org:[0-9a-f-]{36}$/]);
    await expect(picker.locator("ol > li").first()).toContainText(CLUB_NAME);
    await context.close();
  });

  test("a second choice replaces the first when one item is allowed", async ({ browser }) => {
    const context = await browser.newContext();
    const picker = await launchDeepLinkAsInstructor(context);
    await expect(picker.getByRole("option", { name: new RegExp(CLUB_NAME) })).toBeVisible();

    const robotics = picker.getByRole("option", { name: new RegExp(CLUB_NAME) });
    const culinary = picker.getByRole("option", { name: new RegExp(CULINARY_NAME) });
    await robotics.click();
    await culinary.click();

    await expect(robotics).toHaveAttribute("aria-selected", "false");
    await expect(culinary).toHaveAttribute("aria-selected", "true");
    await expect(picker.getByText(`1 selected: ${CULINARY_NAME}`)).toBeVisible();
    await expect(picker.getByRole("listbox", { name: "Clubs you can add" })).not.toHaveAttribute(
      "aria-multiselectable",
    );
    await context.close();
  });

  test("several choices are kept across Events and sent together", async ({ browser }) => {
    const context = await browser.newContext();
    const picker = await launchDeepLinkAsInstructor(context, true);

    await expect(picker.getByRole("listbox", { name: "Clubs you can add" })).toHaveAttribute(
      "aria-multiselectable",
      "true",
    );
    await picker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    await picker.getByRole("option", { name: new RegExp(CULINARY_NAME) }).click();
    await expect(picker.getByText("2 selected", { exact: true })).toBeVisible();

    await picker.getByRole("button", { name: "Events" }).click();
    await picker.getByRole("option", { name: new RegExp(ROVER_NAME) }).click();
    await expect(picker.getByText("3 selected", { exact: true })).toBeVisible();

    await picker.getByRole("button", { name: "Add to course" }).click();
    await expectVerifiedReturn(picker, [
      /^engage_target=org:[0-9a-f-]{36}$/,
      /^engage_target=org:[0-9a-f-]{36}$/,
      /^engage_target=event:[0-9a-f-]{36}$/,
    ]);
    await context.close();
  });

  test("search narrows the clubs list", async ({ browser }) => {
    const context = await browser.newContext();
    const picker = await launchDeepLinkAsInstructor(context);

    await picker.getByRole("textbox", { name: "Search clubs" }).fill("culinary");
    await expect(picker.getByRole("option", { name: new RegExp(CULINARY_NAME) })).toBeVisible();
    await expect(picker.getByRole("option", { name: new RegExp(CLUB_NAME) })).toHaveCount(0);
    await context.close();
  });

  test("a selection that was already sent cannot be sent again", async ({ browser }) => {
    const context = await browser.newContext();
    const picker = await launchDeepLinkAsInstructor(context);
    await picker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    const pickerUrl = picker.url();

    await picker.getByRole("button", { name: "Add to course" }).click();
    await expectVerifiedReturn(picker, [/^engage_target=org:[0-9a-f-]{36}$/]);

    await picker.goto(pickerUrl);
    await expect(picker.getByRole("heading", { name: "This selection has expired" })).toBeVisible();
    await expect(picker.getByRole("button", { name: "Add to course" })).toHaveCount(0);
    await context.close();
  });

  test("an unknown selection explains how to start again", async ({ page }) => {
    await page.goto(`/login?next=${encodeURIComponent(`/deep-link/${UNKNOWN_SESSION}`)}`);
    await page.getByRole("button", { name: /Sign in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    await expect(page.getByRole("heading", { name: "This selection has expired" })).toBeVisible();
    await expect(page.getByText("Start again from your course", { exact: false })).toBeVisible();
    await expect(page.getByRole("button", { name: "Add to course" })).toHaveCount(0);
  });

  test("the picker has no serious accessibility violations", async ({ browser }) => {
    const context = await browser.newContext();
    const picker = await launchDeepLinkAsInstructor(context);
    await expect(picker.getByRole("option", { name: new RegExp(CLUB_NAME) })).toBeVisible();

    const results = await new AxeBuilder({ page: picker })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
    await context.close();
  });
});

test.describe("deep-linked resource launch", () => {
  const CLUB_SPACE_PATH = /\/c\/[0-9a-f-]{36}\/clubs\/robotics-society$/;

  test("the verified target launches a learner into the club inside the course context", async ({
    browser,
  }) => {
    const pickerContext = await browser.newContext();
    const picker = await launchDeepLinkAsInstructor(pickerContext);
    await picker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    await picker.getByRole("button", { name: "Add to course" }).click();
    await expectVerifiedReturn(picker, [/^engage_target=org:[0-9a-f-]{36}$/]);
    await expect(picker.locator("ol > li").first()).toContainText("type ltiResourceLink");

    // The club id comes from the API, so the verified custom value must name the real club.
    const clubResponse = await picker.request.get("/api/v1/organizations/robotics-society/");
    const club = (await clubResponse.json()) as { id: string; name: string };
    expect(club.name).toBe(CLUB_NAME);
    const verifiedItem = await picker.locator("ol > li code").first().textContent();
    expect(verifiedItem).toBe(`engage_target=org:${club.id}`);
    await pickerContext.close();

    const learnerContext = await browser.newContext();
    const tab = await launchResourceWithTargetAsLearner(
      learnerContext,
      `org:${club.id}`,
      CLUB_SPACE_PATH,
    );
    await expect(tab.getByRole("heading", { level: 1, name: CLUB_NAME })).toBeVisible();
    await expect(tab.getByText("Club not found", { exact: true })).toHaveCount(0);
    await learnerContext.close();
  });
});
