import { expect, type Page } from "@playwright/test";
import { BACKEND_URL } from "./demo";

/*
 * Staff actions on the Django admin for the demo connector. Staff track a course and queue syncs
 * here, through the same admin screens a real operator uses. The admin is served by the backend,
 * not the Vite dev server.
 */

/** Global staff account of the demo seed. Its password is set only by the fake-LMS seed. */
export const ADMIN_EMAIL = "admin@campus.edu";
/** Password the fake-LMS seed sets for the global staff account. */
export const ADMIN_PASSWORD = "admin";
/** Password the fake-LMS seed sets for the learner/student account. */
export const LEARNER_PASSWORD = "student";
/** Title of the demo course row in the Course admin. */
export const DEMO_COURSE_TITLE = "Intro to Robotics";

/**
 * Signs in to the Django admin as the global staff account.
 *
 * @param page - Page to sign in on. Use a fresh browser context, because the admin session is
 *   separate from the Engage session.
 */
export async function signInToAdmin(page: Page): Promise<void> {
  await page.goto(`${BACKEND_URL}/admin/login/?next=/admin/`);
  await page.getByLabel(/email/i).fill(ADMIN_EMAIL);
  // Django renders admin labels with a trailing colon, such as "Password:".
  await page.getByLabel(/^Password/).fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByRole("heading", { name: "Site administration" })).toBeVisible();
}

/**
 * Turns on tracking for the demo course in the Course admin. Saving the change queues a manual
 * sync job, which the next `engage_sync --once` run drains.
 *
 * @param page - Admin page that is already signed in.
 */
export async function trackDemoCourse(page: Page): Promise<void> {
  await page.goto(`${BACKEND_URL}/admin/connectors/course/`);
  await page.getByRole("link", { name: DEMO_COURSE_TITLE, exact: true }).click();
  await page.getByLabel("Tracked", { exact: true }).check();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText(/was changed successfully/)).toBeVisible();
}

/**
 * Queues a manual sync for each tracked course of the demo connector, with the admin's
 * "Sync now" action.
 *
 * @param page - Admin page that is already signed in.
 */
export async function queueSyncNow(page: Page): Promise<void> {
  await page.goto(`${BACKEND_URL}/admin/connectors/connector/`);
  await page.locator('input[name="_selected_action"]').first().check();
  await page.locator('select[name="action"]').selectOption("sync_now");
  await page.getByRole("button", { name: "Go", exact: true }).click();
  await expect(page.getByText("Queued 1 course sync job(s).")).toBeVisible();
}
