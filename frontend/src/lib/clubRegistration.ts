/**
 * Plain rules for club applications and renewals: status wording, whether an application can be
 * sent for review, and which renewal message an officer sees. Components call these, so the
 * rules can be tested without rendering.
 */

import type {
  ClubApplication,
  ClubApplicationFounder,
  ClubApplicationReview,
  ClubApplicationStatus,
  ClubRenewalReview,
  ClubRenewalStatus,
} from "../types";
import { pluralize } from "./utils";

/** Sentence-case status names shown on application screens. */
export const APPLICATION_STATUS_LABELS: Record<ClubApplicationStatus, string> = {
  draft: "Draft",
  submitted: "Sent for review",
  changes_requested: "Changes requested",
  approved: "Approved",
  declined: "Not approved",
};

/**
 * Name an application's status in plain words.
 *
 * @param status - The application status from the API.
 * @returns The label for that status.
 */
export function applicationStatusLabel(status: ClubApplicationStatus): string {
  return APPLICATION_STATUS_LABELS[status];
}

/** Whether an application can be sent, and the plain reasons it cannot yet. */
export interface SendReadiness {
  /** True when every requirement is met. */
  ready: boolean;
  /** One sentence per unmet requirement, in the order a student should fix them. */
  reasons: string[];
}

/**
 * Work out what still stops an application being sent for review.
 *
 * The purpose is taken from the form, so a student who has typed one but not yet saved sees the
 * button enable. The founder count comes from the saved application.
 *
 * @param application - The saved founder counts and minimum.
 * @param purpose - The purpose as currently typed in the form.
 * @returns Whether it is ready, and why not when it is not.
 */
export function sendReadiness(
  application: Pick<ClubApplication, "confirmed_founder_count" | "minimum_founders">,
  purpose: string,
): SendReadiness {
  const reasons: string[] = [];
  if (!purpose.trim()) {
    reasons.push("Describe what the club does.");
  }
  const missing = Math.max(0, application.minimum_founders - application.confirmed_founder_count);
  if (missing > 0) {
    reasons.push(
      `Waiting for ${missing} more ${pluralize(missing, "founder")} to confirm. ` +
        `A club needs ${application.minimum_founders} confirmed founders, including you.`,
    );
  }
  return { ready: reasons.length === 0, reasons };
}

/**
 * Say whether a founder has confirmed, in words rather than colour.
 *
 * @param founder - One founder row.
 * @returns "Confirmed" or "Waiting to confirm".
 */
export function founderStatusText(founder: Pick<ClubApplicationFounder, "confirmed_at">): string {
  return founder.confirmed_at ? "Confirmed" : "Waiting to confirm";
}

/**
 * Format a campus day written as YYYY-MM-DD for a notice, such as "January 30, 2027".
 *
 * @param isoDay - The day from the API, or null.
 * @returns The day spelled out, or null when there is no day.
 */
export function formatLongDate(isoDay: string | null): string | null {
  if (!isoDay) {
    return null;
  }
  const day = new Date(`${isoDay}T00:00:00`);
  if (Number.isNaN(day.getTime())) {
    return null;
  }
  return day.toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" });
}

/**
 * Tell whether a staff decision must carry a comment. Changes and declines need one, so the
 * club knows what to fix or why it was refused.
 *
 * @param decision - The decision the reviewer picked.
 * @returns True when a comment is required.
 */
export function reviewNeedsComment(
  decision: ClubApplicationReview["decision"] | ClubRenewalReview["decision"],
): boolean {
  return decision !== "approve";
}

/** What an officer sees in the renewal banner, decided from the renewal position. */
export type RenewalBanner =
  | { kind: "none" }
  | { kind: "inactive" }
  | { kind: "open_waiting"; termName: string }
  | { kind: "ask"; termName: string; deadline: string | null; lapsed: boolean }
  | { kind: "submitted"; termName: string }
  | { kind: "approved"; termName: string }
  | { kind: "declined"; termName: string; comment: string; canSubmit: boolean };

/**
 * Choose the renewal message for a club's current position.
 *
 * @param status - The renewal position from the API.
 * @returns The banner to show, or none when there is nothing to say.
 */
export function renewalBanner(status: ClubRenewalStatus): RenewalBanner {
  const termName = status.term?.name ?? null;
  const renewal = status.renewal;
  const lapsed = status.club_status === "inactive";
  if (termName && renewal?.status === "approved") {
    return { kind: "approved", termName };
  }
  if (termName && renewal?.status === "submitted") {
    return { kind: "submitted", termName };
  }
  if (termName && renewal?.status === "declined") {
    return {
      kind: "declined",
      termName,
      comment: renewal.comment,
      canSubmit: status.can_submit,
    };
  }
  if (termName && status.can_submit) {
    return {
      kind: "ask",
      termName,
      deadline: formatLongDate(status.grace_ends_on),
      lapsed,
    };
  }
  if (termName && status.window_open) {
    return { kind: "open_waiting", termName };
  }
  if (lapsed) {
    return { kind: "inactive" };
  }
  return { kind: "none" };
}

/**
 * Name the renewal a banner asks for, in the form "Renew for Spring 2027".
 *
 * @param termName - The term's name.
 * @returns The heading text.
 */
export function renewalHeading(termName: string): string {
  return `Renew for ${termName}`;
}
