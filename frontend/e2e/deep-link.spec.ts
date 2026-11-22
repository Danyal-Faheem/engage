import AxeBuilder from "@axe-core/playwright";
import { type BrowserContext, expect, type Page, test } from "@playwright/test";
import {
  CLUB_NAME,
  COURSE_SPACE_NAME,
  launchDeepLinkAsInstructor,
  launchResourceWithTargetAsLearner,
} from "./support/lti";

/*
 * LTI Deep Linking picker (plan 6.11, 6.13, 8.4). Each test starts a real deep linking request from
 * the test platform, so the session is owned by the instructor and the respond call runs against an
 * elevated launch grant. Respond consumes the session, so every test starts its own launch. The
 * return leg is verified by the test platform, which checks Engage's signature against /lti/jwks/
 * and shows the content items it accepted.
 */

const CULINARY_NAME = "Campus Culinary & Fermentation Guild";
const ROVER_NAME = "Autonomous Rover Showcase";
const UNKNOWN_SESSION = "9b2f6c1e-3d4a-4f5b-8c6d-7e8f9a0b1c2d";
const LINE_ITEM_LABEL = "Create gradebook column for attendance";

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

interface DeepLinkRespondPayload {
  items: Array<{ type: string; id: string }>;
  create_line_item?: boolean;
}

/**
 * Intercepts deep link session metadata and respond submissions in the given browser context.
 * Sets `can_create_lineitem` on `GET /api/v1/deep-links/<id>/` and records every payload posted
 * to `POST /api/v1/deep-links/<id>/respond/`. When `create_line_item` is true, stubs the respond
 * and return legs so tests can verify the flag even when the test platform lacks AGS scopes.
 *
 * @param context - Browser context whose deep link requests are intercepted.
 * @param canCreateLineitem - Value to expose for `can_create_lineitem`.
 * @returns Recorded respond payloads in submission order.
 */
async function interceptDeepLinkLineItem(
  context: BrowserContext,
  canCreateLineitem: boolean,
): Promise<DeepLinkRespondPayload[]> {
  const postedPayloads: DeepLinkRespondPayload[] = [];

  await context.route(/\/api\/v1\/deep-links\/[0-9a-f-]{36}\/$/, async (route) => {
    const response = await route.fetch();
    const data = (await response.json()) as { can_create_lineitem?: boolean };
    data.can_create_lineitem = canCreateLineitem;
    await route.fulfill({ response, body: JSON.stringify(data) });
  });

  await context.route(/\/api\/v1\/deep-links\/[0-9a-f-]{36}\/respond\/$/, async (route) => {
    const payload = route.request().postDataJSON() as DeepLinkRespondPayload;
    postedPayloads.push(payload);
    if (payload.create_line_item) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          form_action: "http://localhost:5173/fake_lms/",
          jwt: "stub-signed-jwt",
        }),
      });
      return;
    }
    await route.continue();
  });

  await context.route(/\/lti\/deep-link\/[0-9a-f-]{36}\/return\/$/, async (route) => {
    if (postedPayloads.some((entry) => entry.create_line_item)) {
      await route.fulfill({
        status: 200,
        contentType: "text/html",
        body: "<!doctype html><html><body><h1>Stub deep link return</h1></body></html>",
      });
      return;
    }
    await route.continue();
  });

  return postedPayloads;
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

test.describe("deep link gradebook column toggle", () => {
  test("renders only when can_create_lineitem is true and a single event is selected", async ({
    browser,
  }) => {
    // 1. Hidden when can_create_lineitem is false, even with a single event selected.
    const disabledContext = await browser.newContext();
    await interceptDeepLinkLineItem(disabledContext, false);
    const disabledPicker = await launchDeepLinkAsInstructor(disabledContext);
    await disabledPicker.getByRole("button", { name: "Events" }).click();
    await disabledPicker.getByRole("option", { name: new RegExp(ROVER_NAME) }).click();
    await expect(disabledPicker.getByRole("checkbox", { name: LINE_ITEM_LABEL })).toHaveCount(0);
    await disabledContext.close();

    // 2. Shown only for a single event when can_create_lineitem is true.
    const enabledContext = await browser.newContext();
    await interceptDeepLinkLineItem(enabledContext, true);
    const picker = await launchDeepLinkAsInstructor(enabledContext, true);

    // Nothing selected.
    await expect(picker.getByRole("checkbox", { name: LINE_ITEM_LABEL })).toHaveCount(0);

    // Single club selected.
    const clubOption = picker.getByRole("option", { name: new RegExp(CLUB_NAME) });
    await clubOption.click();
    await expect(picker.getByRole("checkbox", { name: LINE_ITEM_LABEL })).toHaveCount(0);

    // Deselect club, switch to Events, select one event -> toggle appears.
    await clubOption.click();
    await picker.getByRole("button", { name: "Events" }).click();
    const eventOption = picker.getByRole("option", { name: new RegExp(ROVER_NAME) });
    await eventOption.click();
    await expect(picker.getByRole("checkbox", { name: LINE_ITEM_LABEL })).toBeVisible();

    // Add a club so 2 items are selected -> toggle disappears.
    await picker.getByRole("button", { name: "Clubs" }).click();
    await picker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    await expect(picker.getByText("2 selected", { exact: true })).toBeVisible();
    await expect(picker.getByRole("checkbox", { name: LINE_ITEM_LABEL })).toHaveCount(0);

    // Unpick the club -> back to a single event, toggle returns.
    await picker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    await expect(picker.getByRole("checkbox", { name: LINE_ITEM_LABEL })).toBeVisible();
    await enabledContext.close();
  });

  test("resets create_line_item to false when switching away from a single event", async ({
    browser,
  }) => {
    // Single-select mode: switching to a club clears the prior toggle state.
    const singleContext = await browser.newContext();
    await interceptDeepLinkLineItem(singleContext, true);
    const singlePicker = await launchDeepLinkAsInstructor(singleContext);

    await singlePicker.getByRole("button", { name: "Events" }).click();
    await singlePicker.getByRole("option", { name: new RegExp(ROVER_NAME) }).click();
    const singleCheckbox = singlePicker.getByRole("checkbox", { name: LINE_ITEM_LABEL });
    await singleCheckbox.check();
    await expect(singleCheckbox).toBeChecked();

    await singlePicker.getByRole("button", { name: "Clubs" }).click();
    await singlePicker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    await expect(singleCheckbox).toHaveCount(0);

    await singlePicker.getByRole("button", { name: "Events" }).click();
    await singlePicker.getByRole("option", { name: new RegExp(ROVER_NAME) }).click();
    await expect(singleCheckbox).toBeVisible();
    await expect(singleCheckbox).not.toBeChecked();
    await singleContext.close();

    // Multi-select mode: adding a second item resets create_line_item to false and submits false.
    const multiContext = await browser.newContext();
    const postedPayloads = await interceptDeepLinkLineItem(multiContext, true);
    const multiPicker = await launchDeepLinkAsInstructor(multiContext, true);

    await multiPicker.getByRole("button", { name: "Events" }).click();
    await multiPicker.getByRole("option", { name: new RegExp(ROVER_NAME) }).click();
    const multiCheckbox = multiPicker.getByRole("checkbox", { name: LINE_ITEM_LABEL });
    await multiCheckbox.check();
    await expect(multiCheckbox).toBeChecked();

    await multiPicker.getByRole("button", { name: "Clubs" }).click();
    await multiPicker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    await expect(multiCheckbox).toHaveCount(0);

    await multiPicker.getByRole("option", { name: new RegExp(CLUB_NAME) }).click();
    await expect(multiCheckbox).toBeVisible();
    await expect(multiCheckbox).not.toBeChecked();

    await multiPicker.getByRole("button", { name: "Add to course" }).click();
    await expectVerifiedReturn(multiPicker, [/^engage_target=event:[0-9a-f-]{36}$/]);
    expect(postedPayloads).toEqual([
      {
        items: [{ type: "event", id: expect.stringMatching(/^[0-9a-f-]{36}$/) }],
        create_line_item: false,
      },
    ]);
    await multiContext.close();
  });

  test("meets 44px touch target at 375x812 in light and dark mode", async ({ browser }) => {
    for (const colorScheme of ["light", "dark"] as const) {
      const context = await browser.newContext({
        viewport: { width: 375, height: 812 },
        colorScheme,
        reducedMotion: "reduce",
      });
      await interceptDeepLinkLineItem(context, true);
      const picker = await launchDeepLinkAsInstructor(context);

      await picker.getByRole("button", { name: "Events" }).click();
      await picker.getByRole("option", { name: new RegExp(ROVER_NAME) }).click();

      const toggleLabel = picker.locator("label", { hasText: LINE_ITEM_LABEL });
      const checkbox = picker.getByRole("checkbox", { name: LINE_ITEM_LABEL });

      await expect(toggleLabel).toBeVisible();
      await expect(checkbox).toBeVisible();

      const box = await toggleLabel.boundingBox();
      expect(box?.height ?? 0, `toggle height in ${colorScheme} mode`).toBeGreaterThanOrEqual(44);

      const overflow = await picker.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, `horizontal overflow in ${colorScheme} mode`).toBeLessThanOrEqual(0);

      await toggleLabel.click();
      await expect(checkbox).toBeChecked();

      const results = await new AxeBuilder({ page: picker })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
        .analyze();
      const serious = results.violations.filter(
        (violation) => violation.impact === "critical" || violation.impact === "serious",
      );
      expect(serious, `a11y violations in ${colorScheme} mode`).toEqual([]);

      await toggleLabel.click();
      await expect(checkbox).not.toBeChecked();
      await context.close();
    }
  });

  test("sends create_line_item: true when checked at 1280x800 desktop viewport", async ({
    browser,
  }) => {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const postedPayloads = await interceptDeepLinkLineItem(context, true);
    const picker = await launchDeepLinkAsInstructor(context);

    await picker.getByRole("button", { name: "Events" }).click();
    await picker.getByRole("option", { name: new RegExp(ROVER_NAME) }).click();

    const checkbox = picker.getByRole("checkbox", { name: LINE_ITEM_LABEL });
    await expect(checkbox).toBeVisible();
    await checkbox.check();
    await expect(checkbox).toBeChecked();

    await picker.getByRole("button", { name: "Add to course" }).click();
    await expect(
      picker.getByRole("heading", { level: 1, name: "Stub deep link return" }),
    ).toBeVisible();
    expect(postedPayloads).toEqual([
      {
        items: [{ type: "event", id: expect.stringMatching(/^[0-9a-f-]{36}$/) }],
        create_line_item: true,
      },
    ]);
    await context.close();
  });
});
