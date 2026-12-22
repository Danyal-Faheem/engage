/**
 * Pure helpers for the setup page and its banner: which findings need attention, when a
 * connection check is stuck, and how long the banner stays hidden.
 */

import type { SetupCheck, SetupChecklistItem, SetupHealth } from "../types";

/** How long the page waits for a connection check before it says that the worker may be down. */
export const CHECK_PATIENCE_MS = 5 * 60 * 1000;
/** How long the banner stays away after somebody hides it. */
export const BANNER_HIDDEN_MS = 7 * 24 * 60 * 60 * 1000;

const SEVERITY: Record<SetupCheck["level"], number> = { fail: 0, warn: 1, info: 2, ok: 3 };

/** The findings of the page, split by whether somebody has to act. */
export interface SetupFindings {
  /** Failures first, then warnings. */
  attention: SetupCheck[];
  /** Notes first, then what is right. */
  fine: SetupCheck[];
}

/**
 * A stable React key for a finding. One check can report several findings, so its id is not
 * enough.
 *
 * @param finding - The finding.
 * @returns The key.
 */
export function findingKey(finding: SetupCheck): string {
  return `${finding.check}:${finding.message}`;
}

/**
 * Joins the findings of this page load with those of the last connection check. A finding that
 * both report shows once.
 *
 * @param health - The page's data.
 * @returns The findings that need attention and the others.
 */
export function setupFindings(health: SetupHealth): SetupFindings {
  const all = new Map<string, SetupCheck>();
  for (const finding of [...health.checks, ...(health.latest_network_run?.results ?? [])]) {
    all.set(findingKey(finding), finding);
  }
  const sorted = [...all.values()].sort((a, b) => SEVERITY[a.level] - SEVERITY[b.level]);
  const needsAttention = (finding: SetupCheck) => SEVERITY[finding.level] < SEVERITY.info;
  return {
    attention: sorted.filter(needsAttention),
    fine: sorted.filter((finding) => !needsAttention(finding)),
  };
}

/**
 * Whether every checklist item is done. An item that Engage could not check is not.
 *
 * @param items - The checklist.
 * @returns True when nothing is left to do.
 */
export function checklistIsComplete(items: readonly SetupChecklistItem[]): boolean {
  return items.every((item) => item.state === "done");
}

/** Where the last connection check stands. */
export type ConnectionState = "never" | "checking" | "stuck" | "finished";

/**
 * Works out where the last connection check stands. Its age comes from two times of the server,
 * so a wrong clock on this computer does not matter.
 *
 * @param health - The page's data.
 * @returns `stuck` when the background worker has not finished it in five minutes.
 */
export function connectionState(health: SetupHealth): ConnectionState {
  const run = health.latest_network_run;
  if (!run) return "never";
  if (run.state === "finished") return "finished";
  // A run far in the future is from before a correction of the server's clock.
  const age = Math.abs(Date.parse(health.generated_at) - Date.parse(run.created_at));
  return age >= CHECK_PATIENCE_MS ? "stuck" : "checking";
}

/**
 * The key that remembers when a staff member hid the banner. The choice belongs to one user.
 *
 * @param userId - The signed-in user's id.
 * @returns The localStorage key.
 */
export function bannerHiddenKey(userId: string): string {
  return `engage.setup-banner-hidden.${userId}`;
}
