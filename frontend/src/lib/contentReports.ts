/**
 * Labels and rules for content reports, shared by the report sheet and the staff queue. Kept free
 * of React so the copy and the action rules can be tested directly.
 */

import type { ContentReportAction, ContentReportReason, ContentReportTargetType } from "../types";

/** A radio or menu option with its visible label. */
export interface ReportChoice<T extends string> {
  /** The API value. */
  value: T;
  /** Full label, shown on the report sheet. */
  label: string;
  /** Short label, used in the staff queue's reason summary. */
  short: string;
}

/** Reasons a member can choose, in the order the sheet shows them. */
export const REPORT_REASONS: readonly ReportChoice<ContentReportReason>[] = [
  { value: "spam", label: "Spam or advertising", short: "spam" },
  { value: "harassment", label: "Harassment or bullying", short: "harassment" },
  { value: "inappropriate", label: "Inappropriate content", short: "inappropriate" },
  { value: "other", label: "Something else", short: "other" },
];

/** Confirmation shown after a report is filed. */
export const REPORT_SENT_MESSAGE = "Thanks. Staff will review this.";

/**
 * Returns the full label for a reason, falling back to "Something else" for an unknown value.
 *
 * @param reason - A reason value from the API.
 * @returns The label to show.
 */
export function reportReasonLabel(reason: string): string {
  return REPORT_REASONS.find((option) => option.value === reason)?.label ?? "Something else";
}

/**
 * Returns the plain word for a kind of item: "update", "event" or "club".
 *
 * @param targetType - What was reported.
 * @returns The noun used in copy about the item.
 */
export function targetNoun(targetType: ContentReportTargetType): string {
  if (targetType === "event") return "event";
  if (targetType === "organization") return "club";
  return "update";
}

/**
 * Lists the staff actions for the open reports on one kind of item. A club is never removed from
 * the queue. Staff mark it actioned after they edit or archive it in admin.
 *
 * @param targetType - What was reported.
 * @returns The actions, in the order the queue shows them.
 */
export function resolveActionsFor(
  targetType: ContentReportTargetType,
): ReportChoice<ContentReportAction>[] {
  const dismiss: ReportChoice<ContentReportAction> = {
    value: "dismiss",
    label: "Dismiss",
    short: "dismiss",
  };
  if (targetType === "organization") {
    return [dismiss, { value: "actioned", label: "Mark actioned", short: "actioned" }];
  }
  return [dismiss, { value: "remove_content", label: "Remove content", short: "remove" }];
}

/**
 * Says whether an action needs a note. Marking a club actioned must say what was done; the note
 * is optional for the other actions.
 *
 * @param action - The chosen action.
 * @returns True when the note is required.
 */
export function resolveNeedsNote(action: ContentReportAction): boolean {
  return action === "actioned";
}

/**
 * Summarizes open reports by reason, in the sheet's order, for example "2 spam, 1 harassment".
 *
 * @param counts - Open report count for each reason value.
 * @returns The summary, or an empty string when there are no reports.
 */
export function reasonSummary(counts: Readonly<Record<string, number>>): string {
  return REPORT_REASONS.flatMap((option) => {
    const count = counts[option.value] ?? 0;
    return count > 0 ? [`${count} ${option.short}`] : [];
  }).join(", ");
}

/**
 * Returns the visible status text for a reported item, so the state is not shown by colour alone.
 *
 * @param state - The state the queue reports: live, hidden, removed, cancelled, archived or
 *   unavailable.
 * @returns The status text.
 */
export function targetStateLabel(state: string): string {
  switch (state) {
    case "hidden":
      return "Hidden while staff review";
    case "removed":
      return "Removed";
    case "cancelled":
      return "Cancelled";
    case "archived":
      return "Archived";
    case "unavailable":
      return "No longer available";
    default:
      return "Live";
  }
}

/**
 * Explains what an action does, in plain words, before staff confirm it.
 *
 * @param targetType - What was reported.
 * @param action - The chosen action.
 * @returns One or two sentences for the confirmation sheet.
 */
export function resolveConsequence(
  targetType: ContentReportTargetType,
  action: ContentReportAction,
): string {
  if (action === "dismiss") {
    return "The reports close. An update hidden for review is shown to members again.";
  }
  if (action === "actioned") {
    return "The reports close as actioned. Say what you changed in admin, for example that you renamed or archived the club. The club stays as it is.";
  }
  if (targetType === "event") {
    return "The event is cancelled, and everyone registered is told. The reporters are told it was cancelled.";
  }
  return "Members can no longer see this update, and it leaves their inboxes. The reporters are told it was removed.";
}
