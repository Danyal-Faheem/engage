import { expect, type Page } from "@playwright/test";
import { BACKEND_URL, FRONTEND_URL, runManage } from "./demo";

/*
 * Files and steps shared by the specs of the import pages. The people are invented, except that
 * the first one has the id of a persona on the fake Campus OIDC provider, so the spec can sign in
 * as an imported person.
 */

/** Name of the other system in every file. */
export const SOURCE = "CampusGroups";

/** One file for each kind, in the order of the import. */
export const FILES = {
  clubs: [
    "source_id,name,category,description,visibility,Founded",
    "club-101,Chess Circle,social_community,Casual games every Tuesday.,listed,1998",
    "club-102,Film Circle,arts_media,,unlisted,2011",
  ],
  people: [
    "source_id,subject,display_name,email_hint",
    "S-0001,sso-campus-student-1001,Jordan C.,",
    "S-0002,sso-invented-2002,Amara Obi,amara.obi@example.edu",
    "S-0003,sso-invented-2003,Ben Castillo,",
  ],
  memberships: [
    "club_source_id,person_source_id,role,officer_title,joined_on",
    "club-101,S-0001,member,,2023-09-04",
    "club-101,S-0002,officer,President,2023-09-11",
    "club-101,S-0003,member,,2023-09-11",
  ],
  events: [
    "source_id,club_source_id,title,starts_at,ends_at,timezone,location,category",
    "event-9001,club-101,Autumn Blitz Tournament,2023-10-17 18:00,2023-10-17 21:00,America/New_York,Student Union 204,competition",
  ],
  attendance: [
    "event_source_id,person_source_id,checked_in_at",
    "event-9001,S-0001,2023-10-17 17:52",
    "event-9001,S-0002,",
  ],
} as const;

/** A kind of file. */
export type FileKind = keyof typeof FILES;

const KIND_NAMES: Record<FileKind, RegExp> = {
  clubs: /Clubs/,
  people: /People/,
  memberships: /Memberships and officers/,
  events: /Past events/,
  attendance: /Attendance/,
};

/** Adds the fake Campus OIDC provider, which has people who never signed in to Engage. */
export function seedCampusOidc(): void {
  runManage(`engage_seed_fake_sso --base-url ${FRONTEND_URL} --backend-url ${BACKEND_URL}`);
}

/** Runs the jobs that wait, because the e2e backend has no running worker. */
export function runWorker(): void {
  runManage("engage_worker --once");
}

/**
 * Fills in the upload page and sends the file. The first file of a run names the other system, and
 * the next ones choose it.
 *
 * @param page - Page at /manage/import/new, signed in as staff.
 * @param kind - What the file holds.
 * @param rows - The lines of the file. The invented file of the kind when left out.
 * @param fileName - The name of the file.
 */
export async function uploadFile(
  page: Page,
  kind: FileKind,
  rows: readonly string[] = FILES[kind],
  fileName = `${kind}.csv`,
): Promise<void> {
  await page.getByRole("radio", { name: KIND_NAMES[kind] }).check();
  if (kind === "people") {
    await page
      .getByLabel("Sign-in", { exact: true })
      .selectOption({ label: "Campus OIDC (OIDC (Institutional))" });
  }
  const name = page.getByLabel("Name of the system");
  if (await name.isVisible()) await name.fill(SOURCE);
  else await page.getByLabel("System").selectOption({ label: `${SOURCE} (campusgroups)` });
  await page.getByLabel("File", { exact: true }).setInputFiles({
    name: fileName,
    mimeType: "text/csv",
    buffer: Buffer.from(`${rows.join("\n")}\n`),
  });
  await page.getByRole("button", { name: "Upload file" }).click();
  await expect(page.getByRole("status").getByText("Reading the file")).toBeVisible();
}

/**
 * Takes an uploaded file through the reading, the suggested columns and the check of its rows.
 *
 * @param page - Page of the import that is being read.
 */
export async function checkRows(page: Page): Promise<void> {
  runWorker();
  await expect(page.getByRole("heading", { name: "Choose the columns" })).toBeVisible();
  await page.getByRole("button", { name: "Check the rows" }).click();
  await expect(page.getByRole("status").getByText("Checking the rows")).toBeVisible();
  runWorker();
  await expect(page.getByRole("heading", { name: "Review the rows" })).toBeVisible();
}

/**
 * Applies a checked import and waits until it is done.
 *
 * @param page - Page of the checked import.
 * @param consequence - Text that the confirmation must have.
 * @param result - What the page says afterwards.
 */
export async function applyImport(
  page: Page,
  consequence: string | RegExp,
  result = "Imported",
): Promise<void> {
  await page.getByRole("button", { name: "Apply import" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(consequence);
  await dialog.getByRole("button", { name: "Apply import" }).click();
  await expect(page.getByRole("status").getByText("Importing", { exact: true })).toBeVisible();
  runWorker();
  await expect(page.getByRole("status").getByText(result, { exact: true })).toBeVisible();
}
