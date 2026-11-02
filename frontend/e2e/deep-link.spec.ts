import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type Route, test } from "@playwright/test";

/*
 * LTI Deep Linking picker (plan 6.11, 6.13). A real deep-link session needs an LMS launch with an
 * elevated grant, which the e2e backend cannot produce, so the picker's three endpoints are mocked
 * here: the session, the candidate lists, and the respond call. The return page is mocked too, so
 * the test can check that the browser leaves for the LMS return URL.
 */

const SESSION_ID = "e3a1c5d7-2b4f-4c6e-8a9b-0d1e2f3a4b5c";
const CONTEXT = {
  id: "5f6e7d8c-9b0a-4f1e-8d2c-3b4a5f6e7d8c",
  title: "CS101 Introduction to Computing",
  label: "CS101",
};
const ROBOTICS = {
  id: "1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f",
  type: "org",
  title: "Robotics & Autonomous Systems Society",
  text: "Build machines that move",
  category: "engineering_tech",
  kind: "club",
  slug: "robotics-society",
};
const CULINARY = {
  id: "2d3e4f5a-6b7c-4d8e-9f0a-1b2c3d4e5f6a",
  type: "org",
  title: "Campus Culinary & Fermentation Guild",
  text: "",
  category: "arts_media",
  kind: "course_space",
  slug: "culinary-guild",
};
const ROVER = {
  id: "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b",
  type: "event",
  title: "Autonomous Rover Showcase",
  text: "2026-11-05 18:00 | Engineering Quad Lab 101",
  organization_name: "Robotics & Autonomous Systems Society",
};
const RETURN_URL = `/lti/deep-link/${SESSION_ID}/return/`;

interface PickerOptions {
  acceptMultiple: boolean;
  sessionStatus?: number;
}

/**
 * Serves the deep link session, candidate lists and respond endpoint, and records the respond body.
 *
 * @param page - Page to route.
 * @param options - Whether several items may be picked, and an optional failing session status.
 * @returns Live record of respond request bodies.
 */
async function servePicker(page: Page, options: PickerOptions): Promise<unknown[]> {
  const responds: unknown[] = [];
  await page.route(`**/api/v1/deep-links/${SESSION_ID}/`, async (route: Route) => {
    if (options.sessionStatus) {
      await route.fulfill({ status: options.sessionStatus, json: { detail: "Not found." } });
      return;
    }
    await route.fulfill({
      json: {
        id: SESSION_ID,
        context: CONTEXT,
        accept_multiple: options.acceptMultiple,
        expires_at: new Date(Date.now() + 25 * 60 * 1000).toISOString(),
      },
    });
  });
  await page.route(`**/api/v1/deep-links/${SESSION_ID}/candidates/**`, async (route: Route) => {
    const url = new URL(route.request().url());
    const type = url.searchParams.get("type");
    const search = (url.searchParams.get("search") ?? "").toLowerCase();
    const rows = type === "event" ? [ROVER] : [ROBOTICS, CULINARY];
    const results = rows.filter((row) => row.title.toLowerCase().includes(search));
    await route.fulfill({ json: { count: results.length, next: null, previous: null, results } });
  });
  await page.route(`**/api/v1/deep-links/${SESSION_ID}/respond/`, async (route: Route) => {
    responds.push(route.request().postDataJSON());
    await route.fulfill({
      json: {
        form_action: "https://lms.example.edu/lti/deep-link",
        jwt: "signed.jwt",
        return_url: RETURN_URL,
      },
    });
  });
  await page.route(`**${RETURN_URL}`, async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "text/html",
      body: '<!doctype html><html lang="en"><body><p>Returned to the LMS</p></body></html>',
    });
  });
  return responds;
}

/**
 * Signs in as the seeded learner and opens the picker for the session.
 *
 * @param page - Page to sign in on.
 */
async function openPicker(page: Page): Promise<void> {
  await page.goto(`/login?next=${encodeURIComponent(`/deep-link/${SESSION_ID}`)}`);
  await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
  await page.getByRole("button", { name: "Sign In as Learner" }).click();
  await expect(
    page.getByRole("heading", { level: 1, name: `Add to ${CONTEXT.title}` }),
  ).toBeVisible();
}

test.describe("deep link picker", () => {
  test("a single choice is added to the course and the browser returns to the LMS", async ({
    page,
  }) => {
    const responds = await servePicker(page, { acceptMultiple: false });
    await openPicker(page);

    const robotics = page.getByRole("option", { name: /Robotics & Autonomous Systems Society/ });
    await robotics.click();
    await expect(robotics).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText("1 selected: Robotics & Autonomous Systems Society")).toBeVisible();
    // With one choice allowed, focus moves to the footer button for the next step.
    await expect(page.getByRole("button", { name: "Add to course" })).toBeFocused();

    const responded = page.waitForRequest(
      (request) => request.url().includes("/respond/") && request.method() === "POST",
    );
    await page.getByRole("button", { name: "Add to course" }).click();
    await responded;
    await expect(page).toHaveURL(new RegExp(`${RETURN_URL.replace(/\//g, "\\/")}$`));
    await expect(page.getByText("Returned to the LMS")).toBeVisible();
    expect(responds).toEqual([{ items: [{ type: "org", id: ROBOTICS.id }] }]);
  });

  test("a second choice replaces the first when one item is allowed", async ({ page }) => {
    await servePicker(page, { acceptMultiple: false });
    await openPicker(page);

    const robotics = page.getByRole("option", { name: /Robotics & Autonomous Systems Society/ });
    const culinary = page.getByRole("option", { name: /Campus Culinary & Fermentation Guild/ });
    await robotics.click();
    await culinary.click();

    await expect(robotics).toHaveAttribute("aria-selected", "false");
    await expect(culinary).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText("1 selected: Campus Culinary & Fermentation Guild")).toBeVisible();
    await expect(page.getByRole("listbox", { name: "Clubs you can add" })).not.toHaveAttribute(
      "aria-multiselectable",
    );
  });

  test("several choices are allowed, kept across Events, and sent together", async ({ page }) => {
    const responds = await servePicker(page, { acceptMultiple: true });
    await openPicker(page);

    await expect(page.getByRole("listbox", { name: "Clubs you can add" })).toHaveAttribute(
      "aria-multiselectable",
      "true",
    );
    await page.getByRole("option", { name: /Robotics & Autonomous Systems Society/ }).click();
    await page.getByRole("option", { name: /Campus Culinary & Fermentation Guild/ }).click();
    await expect(page.getByText("2 selected", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Events" }).click();
    await page.getByRole("option", { name: /Autonomous Rover Showcase/ }).click();
    await expect(page.getByText("3 selected", { exact: true })).toBeVisible();

    const responded = page.waitForRequest((request) => request.url().includes("/respond/"));
    await page.getByRole("button", { name: "Add to course" }).click();
    await responded;
    await expect(page.getByText("Returned to the LMS")).toBeVisible();
    expect(responds).toEqual([
      {
        items: [
          { type: "org", id: ROBOTICS.id },
          { type: "org", id: CULINARY.id },
          { type: "event", id: ROVER.id },
        ],
      },
    ]);
  });

  test("search narrows the clubs list", async ({ page }) => {
    await servePicker(page, { acceptMultiple: false });
    await openPicker(page);

    await page.getByRole("textbox", { name: "Search clubs" }).fill("culinary");
    await expect(page.getByRole("option", { name: /Campus Culinary/ })).toBeVisible();
    await expect(page.getByRole("option", { name: /Robotics & Autonomous/ })).toHaveCount(0);
  });

  test("an expired session explains how to start again", async ({ page }) => {
    await servePicker(page, { acceptMultiple: false, sessionStatus: 404 });
    await page.goto(`/login?next=${encodeURIComponent(`/deep-link/${SESSION_ID}`)}`);
    await page.getByRole("button", { name: /Log in with Campus edX/i }).click();
    await page.getByRole("button", { name: "Sign In as Learner" }).click();

    await expect(page.getByRole("heading", { name: "This selection has expired" })).toBeVisible();
    await expect(page.getByText("Start again from your course", { exact: false })).toBeVisible();
    await expect(page.getByRole("button", { name: "Add to course" })).toHaveCount(0);
  });

  test("the picker has no serious accessibility violations", async ({ page }) => {
    await servePicker(page, { acceptMultiple: false });
    await openPicker(page);
    await expect(page.getByRole("option", { name: /Robotics/ })).toBeVisible();

    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    const serious = results.violations.filter(
      (violation) => violation.impact === "critical" || violation.impact === "serious",
    );
    expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
  });
});
