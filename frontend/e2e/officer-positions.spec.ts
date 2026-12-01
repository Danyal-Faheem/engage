import { expect, test } from "@playwright/test";
import { reseedDemoData } from "./support/demo";
import { signInAs } from "./support/session";

/*
 * Officer positions (D3): campus staff add a position on the club's Members tab and make it the
 * primary contact. The officer who holds the President seat writes its handover notes, and staff
 * see the saved notes. The seeded officer is seated in President, so the notes box is theirs.
 */

const CLUB_PATH = "/clubs/robotics-society";
const NEW_POSITION = "Treasurer";
const NOTES = "Keys to the rover bay are with the lab manager. Ask facilities before booking.";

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
});
