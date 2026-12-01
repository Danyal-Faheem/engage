import { expect, type Locator, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Discovery for students (C8): a learner searches for an event, marks it Interested, follows a
 * club without joining it, and then filters the events list by Interested and by Following.
 */

const ROVER = "Autonomous Rover Showcase";
const AI_TALK = "Future of AI in Space Robotics";
const CLUB_PATH = "/clubs/robotics-society";

/**
 * Finds one event's row in the events list.
 *
 * @param list - The list locator to search within.
 * @param title - Event title.
 * @returns Locator for the row's list item.
 */
function eventRow(list: Locator, title: string): Locator {
  return list.getByRole("listitem").filter({ hasText: title });
}

test.describe("discovery", () => {
  // Marking, following and filtering change the seeded data, so every test starts from the seed.
  test.beforeEach(() => {
    reseedDemoData();
  });

  test("search an event, mark it interested, follow a club, and filter by Interested", async ({
    page,
  }) => {
    await signInAs(page, "Learner", "/events");

    // Search finds the event by its title, and results are listed without day headings.
    const search = page.getByRole("search").getByRole("textbox", { name: "Search events" });
    await search.fill("rover");
    const results = page.getByRole("list", { name: "Events matching your search" });
    await expect(eventRow(results, ROVER)).toBeVisible();
    await expect(eventRow(results, AI_TALK)).toBeVisible();

    // Mark the event interested from its detail page. The mark is a bookmark, not an RSVP.
    await eventRow(results, ROVER).getByText(ROVER, { exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: ROVER })).toBeVisible();
    const interest = page.getByRole("button", { name: "Interested", exact: true });
    await expect(interest).toHaveAttribute("aria-pressed", "false");
    await interest.click();
    await expect(interest).toHaveAttribute("aria-pressed", "true");

    // Back on the list, the Interested filter keeps only the marked event.
    await page.goto("/events");
    await page.getByRole("button", { name: "Interested", exact: true }).click();
    await expect(page.getByRole("button", { name: "Interested", exact: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect(page.getByRole("listitem").filter({ hasText: AI_TALK })).toHaveCount(0);
    await expect(page.getByRole("listitem").filter({ hasText: ROVER }).first()).toBeVisible();

    // Follow the club without joining it. The toggle is pressed and keeps its state on reload.
    await page.goto(CLUB_PATH);
    const follow = page.getByRole("button", { name: "Follow", exact: true });
    await follow.click();
    const following = page.getByRole("button", { name: "Following", exact: true });
    await expect(following).toHaveAttribute("aria-pressed", "true");
    await page.reload();
    await expect(page.getByRole("button", { name: "Following", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Join club" }).first()).toBeVisible();

    // The Following filter lists the followed club's events.
    await page.goto("/events");
    await page.getByRole("button", { name: "Following", exact: true }).click();
    await expect(page.getByRole("listitem").filter({ hasText: ROVER }).first()).toBeVisible();
  });
});
