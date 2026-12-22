import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, type TestInfo, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Post-event feedback: a learner who checked in rates an event that has ended, then the officer
 * who runs it sees the results so far, without names. The seed's "ROS2 Navigation Workshop" ended
 * five days ago and the learner checked in to it, so the 14-day window is open. The officer is
 * President of the robotics club that hosts it. One response is below the threshold, so only the
 * number of responses shows.
 */

const PAST = "ROS2 Navigation Workshop";
const THANKS = "Thanks. Your feedback was sent.";

/**
 * Waits until the page has stopped moving: its fonts have loaded and no CSS or Web Animation is
 * still running. Axe reads colours and positions, so a scan taken mid-transition can report
 * contrast failures that the settled page does not have.
 *
 * @param page - Page to wait on.
 */
async function waitForUiToSettle(page: Page) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.all(
      document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
    );
  });
}

/**
 * Fails when the page has serious or critical WCAG 2.0/2.1 A or AA violations. The page is
 * settled first, so the scan reads the final state.
 *
 * @param page - Page to audit in its current state.
 * @param screen - Name used in the failure message.
 */
async function expectNoSeriousViolations(page: Page, screen: string) {
  await waitForUiToSettle(page);
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  const serious = results.violations.filter(
    (violation) => violation.impact === "critical" || violation.impact === "serious",
  );
  expect(
    serious,
    `Accessibility violations on ${screen}: ${JSON.stringify(serious, null, 2)}`,
  ).toEqual([]);
}

/**
 * Saves a screenshot at phone and desktop widths, in light and dark mode, into the test output.
 * Screenshots are kept out of git: they go to the Playwright output folder.
 *
 * @param page - Page to capture in its current state.
 * @param testInfo - The running test, for its output folder.
 * @param name - File name prefix, such as "learner".
 */
async function captureSizes(page: Page, testInfo: TestInfo, name: string) {
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    for (const width of [375, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await waitForUiToSettle(page);
      await page.screenshot({
        path: testInfo.outputPath(`${name}-${width}-${colorScheme}.png`),
        fullPage: true,
      });
    }
  }
  await page.emulateMedia({ colorScheme: "light" });
}

test.describe("event feedback", () => {
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("a learner rates an ended event and the officer sees one response", async ({
    page,
  }, testInfo) => {
    await signInAs(page, "Learner", "/events?tab=past");
    await page.getByRole("link", { name: PAST, exact: true }).click();
    const feedback = page.getByRole("heading", { name: "How was it?" });
    await expect(feedback).toBeVisible();
    await expect(page.getByText(/^You can rate this event until /)).toBeVisible();
    // An ended event takes no new Interested marks.
    await expect(page.getByRole("button", { name: "Interested", exact: true })).toHaveCount(0);
    const eventPath = new URL(page.url()).pathname;

    // The rating is a radio group styled as buttons. Click the visible text, not the hidden input.
    await page.getByText("4 · Very good", { exact: true }).click();
    await expect(page.getByRole("radio", { name: "4 · Very good" })).toBeChecked();
    await expect(page.getByText("Not sent yet")).toBeVisible();
    // The form says who can see the answer before it is sent.
    await expect(
      page.getByText(
        "Club officers see your answer without your name, but campus staff can see who sent it. If only a few people answer, officers may be able to guess.",
      ),
    ).toBeVisible();
    await page
      .getByLabel("Anything the club should know? (optional)")
      .fill("The Nav2 demo was the highlight.");
    await page.getByRole("button", { name: "Send feedback" }).click();

    // Focus moves to the confirmation, so a keyboard or screen-reader user hears it.
    await expect(page.getByText(THANKS)).toBeVisible();
    await expect(page.locator(":focus")).toHaveText(THANKS);
    await expect(page.getByText("Not sent yet")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Change my rating" })).toBeVisible();
    await expectNoSeriousViolations(page, "the learner's event page");
    await captureSizes(page, testInfo, "learner");

    // Changing the rating opens the choices again, with focus on the first one.
    await page.getByRole("button", { name: "Change my rating" }).click();
    await expect(page.getByRole("radio", { name: "1 · Poor" })).toBeFocused();
    await page.getByRole("button", { name: "Send feedback" }).click();
    await expect(page.getByText(THANKS)).toBeVisible();

    // A new session for the officer, so the learner's cookie does not carry over.
    await page.context().clearCookies();
    await signInAs(page, "Officer", eventPath);

    await expect(page.getByRole("heading", { name: "Feedback", exact: true })).toBeVisible();
    await expect(
      page.getByText("1 response so far. Ratings and comments show once 5 people have answered."),
    ).toBeVisible();
    await expect(page.getByText("The Nav2 demo was the highlight.")).toHaveCount(0);
    await expectNoSeriousViolations(page, "the officer's event page");
    await captureSizes(page, testInfo, "officer");
  });
});
