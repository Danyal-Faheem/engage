import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Officer positions (D3): campus staff add a position on the club's Members tab and make it the
 * primary contact. The officer who holds the President seat writes its handover notes, and staff
 * see the saved notes. The seeded officer is seated in President, so the notes box is theirs.
 *
 * Staff also appoint a member to a vacant position from a phone, and end that seat again. The run
 * uses the default setting, so the officer sees who holds each seat but cannot change it.
 */

const CLUB_PATH = "/clubs/robotics-society";
const NEW_POSITION = "Treasurer";
/** A seeded classmate who is a plain member of the club. */
const MEMBER = "Priya Shah";
const NOTES = "Keys to the rover bay are with the lab manager. Ask facilities before booking.";

/**
 * Fails on any serious or critical accessibility problem in the open dialog.
 *
 * @param page - Page with a dialog open.
 */
async function expectDialogIsAccessible(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .include('[role="dialog"]')
    .analyze();
  const serious = violations.filter(({ impact }) => impact === "critical" || impact === "serious");
  expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);
}

test.describe("officer positions", () => {
  // Adding positions and saving notes write to the seeded database, so each test reseeds.
  test.beforeEach(() => {
    reseedDemoData();
  });
  test.afterEach(() => {
    reseedDemoData();
  });

  test("staff add a position; the officer seated in President writes its handover notes", async ({
    browser,
  }) => {
    const staffContext = await browser.newContext();
    const staff = await staffContext.newPage();
    await signInAs(staff, "Admin", CLUB_PATH);
    await staff.getByRole("tab", { name: /^Members/ }).click();
    const staffPositions = staff.getByRole("region", { name: "Officer positions" });
    await expect(staffPositions.getByRole("heading", { name: "President" })).toBeVisible();

    await staffPositions.getByLabel("Position title").fill(NEW_POSITION);
    await staffPositions.getByRole("button", { name: "Add position" }).click();
    const treasurer = staffPositions.getByRole("listitem").filter({ hasText: NEW_POSITION });
    await expect(treasurer.getByRole("heading", { name: NEW_POSITION })).toBeVisible();

    // The primary contact moves to the Treasurer, so the President loses the badge.
    await treasurer.getByRole("button", { name: "Set as primary contact" }).click();
    await expect(treasurer.getByText("Primary contact", { exact: true })).toBeVisible();
    const president = staffPositions.getByRole("listitem").filter({ hasText: "President" });
    await expect(president.getByText("Primary contact", { exact: true })).toHaveCount(0);

    const officerContext = await browser.newContext();
    const officer = await officerContext.newPage();
    await signInAs(officer, "Officer", CLUB_PATH);
    await officer.getByRole("tab", { name: /^Members/ }).click();
    const officerPositions = officer.getByRole("region", { name: "Officer positions" });
    // Officers read positions but cannot add or rename them.
    await expect(officerPositions.getByRole("button", { name: "Add position" })).toHaveCount(0);
    await expect(officerPositions.getByRole("button", { name: "Rename President" })).toHaveCount(0);

    const seat = officerPositions
      .getByRole("listitem")
      .filter({ has: officer.getByText("Your seat") });
    await expect(seat.getByRole("heading", { name: "President" })).toBeVisible();
    await seat.getByLabel("Handover notes").fill(NOTES);
    await seat.getByRole("button", { name: "Save notes" }).click();
    await expect(seat.getByRole("status").filter({ hasText: "Saved" })).toBeVisible();

    // The Treasurer is not the officer's seat, so its notes are read-only for them.
    const otherSeat = officerPositions.getByRole("listitem").filter({ hasText: NEW_POSITION });
    await expect(otherSeat.getByText("No handover notes yet.")).toBeVisible();
    await expect(otherSeat.getByLabel("Handover notes")).toHaveCount(0);

    await staff.reload();
    await staff.getByRole("tab", { name: /^Members/ }).click();
    const savedNotes = staff
      .getByRole("region", { name: "Officer positions" })
      .getByRole("listitem")
      .filter({ hasText: "President" })
      .getByLabel("Handover notes");
    await expect(savedNotes).toHaveValue(NOTES);
  });

  test("staff appoint a member from a phone, see who holds the seat, and end it", async ({
    browser,
  }) => {
    const nextYear = new Date().getFullYear() + 1;
    const staffContext = await browser.newContext({
      viewport: { width: 375, height: 812 },
      hasTouch: true,
    });
    const staff = await staffContext.newPage();
    await signInAs(staff, "Admin", CLUB_PATH);
    await staff.getByRole("tab", { name: /^Members/ }).tap();
    const positions = staff.getByRole("region", { name: "Officer positions" });
    await positions.getByLabel("Position title").fill(NEW_POSITION);
    await positions.getByRole("button", { name: "Add position" }).tap();
    const treasurer = positions.getByRole("listitem").filter({ hasText: NEW_POSITION });
    await expect(treasurer.getByText("Vacant")).toBeVisible();

    // Three taps fill the seat: Appoint, the member, Appoint. The last day is optional.
    await treasurer.getByRole("button", { name: `Appoint to ${NEW_POSITION}` }).tap();
    const sheet = staff.getByRole("dialog", { name: "Appoint an officer" });
    await expect(sheet.getByLabel("Position")).toHaveValue(/.+/);
    await sheet.getByRole("button", { name: new RegExp(MEMBER) }).tap();
    await expectDialogIsAccessible(staff);
    await sheet.getByLabel("Last day").fill(`${nextYear}-05-31`);
    await sheet.getByRole("button", { name: "Appoint", exact: true }).tap();

    await expect(sheet).toBeHidden();
    const heldBy = `Held by ${MEMBER} until 31 May ${nextYear}`;
    await expect(treasurer.getByText(heldBy)).toBeVisible();
    await expect(positions.getByText(`${MEMBER} is now ${NEW_POSITION}.`)).toBeVisible();

    const officerContext = await browser.newContext();
    const officer = await officerContext.newPage();
    await signInAs(officer, "Officer", CLUB_PATH);
    await officer.getByRole("tab", { name: /^Members/ }).click();
    const seen = officer.getByRole("region", { name: "Officer positions" });
    await expect(seen.getByText(heldBy)).toBeVisible();
    await expect(seen.getByRole("button", { name: /^(Appoint|End seat)/ })).toHaveCount(0);
    await expect(officer.getByRole("button", { name: /^Make officer/ })).toHaveCount(0);

    await treasurer.getByRole("button", { name: `End seat of ${MEMBER}, ${NEW_POSITION}` }).tap();
    const confirmation = staff.getByRole("dialog", { name: "End this seat?" });
    await expect(confirmation).toContainText(
      `${MEMBER} loses officer access now and stays a member. Their seat history is kept.`,
    );
    await expectDialogIsAccessible(staff);
    await confirmation.getByRole("button", { name: "End seat" }).tap();

    await expect(confirmation).toBeHidden();
    await expect(treasurer.getByText("Vacant")).toBeVisible();
    // Back among the ordinary members, where the same sheet opens with the person filled in.
    await staff.getByRole("button", { name: `Make officer: ${MEMBER}` }).tap();
    await expect(sheet.getByRole("button", { name: `Change ${MEMBER}` })).toBeVisible();
  });
});
