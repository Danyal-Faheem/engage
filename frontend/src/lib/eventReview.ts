/**
 * Plain-language copy and small rules for event review and co-hosting: what an officer is told
 * about a waiting event, how co-hosts are named, and which clubs can still be added.
 */

import type { CampusEvent, EventReviewRequest, OrganizationShort } from "../types";

/** A notice shown above an event's officer tools. */
export interface ReviewNotice {
  /** Tone of the notice. */
  variant: "info" | "warning";
  /** Short lead line. */
  title: string;
  /** One or two plain sentences saying what happens next or what to change. */
  body: string;
}

/** Labels for the two staff decisions, as the queue and the history show them. */
export const REVIEW_DECISION_LABEL: Record<EventReviewRequest["decision"], string> = {
  approved: "Approved",
  changes_requested: "Changes requested",
};

/**
 * Says where a waiting event stands, for the officers who run it. A waiting event is explained,
 * and a draft sent back by a reviewer shows the reviewer's comment.
 *
 * @param event - The event, with its latest review when it is the detail view.
 * @returns The notice to show, or null when there is nothing to say.
 */
export function reviewNotice(
  event: Pick<CampusEvent, "status" | "latest_review">,
): ReviewNotice | null {
  if (event.status === "pending_review") {
    return {
      variant: "info",
      title: "Submitted for review",
      body: "Staff will publish it once they approve it. Members cannot see it until then.",
    };
  }
  const review = event.latest_review;
  if (event.status === "draft" && review?.decision === "changes_requested") {
    return { variant: "warning", title: "Changes requested", body: review.comment };
  }
  return null;
}

/**
 * Chooses the publish action the officer tools offer a draft. Publishing all dates does nothing
 * once the series is live, so a date then goes on its own: one sent back for changes, or one
 * withdrawn from review.
 *
 * @param event - The event, with its series and latest review when it is the detail view.
 * @returns `all-dates` for a draft date of a series that is not live and was not sent back,
 *   `this-date` for any other draft, or null when the event is not a draft.
 */
export function draftPublishAction(
  event: Pick<CampusEvent, "status" | "series" | "latest_review">,
): "all-dates" | "this-date" | null {
  if (event.status !== "draft") return null;
  if (
    event.series &&
    !event.series.published &&
    event.latest_review?.decision !== "changes_requested"
  ) {
    return "all-dates";
  }
  return "this-date";
}

/**
 * Joins names into one plain sentence fragment: "A", "A and B", "A, B and C".
 *
 * @param names - Names to join, in order.
 * @returns The joined text, or an empty string for no names.
 */
export function joinNames(names: string[]): string {
  if (names.length <= 1) return names.join("");
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/**
 * Names the clubs behind an event: "Hosted by A" alone, or "Hosted by A with B and C".
 *
 * @param host - The hosting club.
 * @param coHosts - Co-hosting clubs, in the order they were added.
 * @returns The sentence shown on the event detail.
 */
export function hostedByLine(host: OrganizationShort, coHosts: OrganizationShort[]): string {
  if (coHosts.length === 0) return `Hosted by ${host.name}`;
  return `Hosted by ${host.name} with ${joinNames(coHosts.map((club) => club.name))}`;
}

/**
 * Lists the clubs an officer may add as co-host: active clubs, but not the host and not a club
 * that already co-hosts. Course spaces are not clubs, so they are left out.
 *
 * @param clubs - Clubs from the directory search.
 * @param hostId - The hosting club's id.
 * @param coHostIds - Ids of clubs that already co-host the event.
 * @returns The clubs still available, in the order given.
 */
export function coHostCandidates(
  clubs: (OrganizationShort & { kind?: string })[],
  hostId: string,
  coHostIds: string[],
): OrganizationShort[] {
  const taken = new Set([hostId, ...coHostIds]);
  return clubs.filter((club) => club.kind !== "course_space" && !taken.has(club.id));
}
