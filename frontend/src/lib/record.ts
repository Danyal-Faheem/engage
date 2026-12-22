/**
 * Labels for the involvement record and its share links. The server sends calendar days as
 * "YYYY-MM-DD". They are read as local dates here, because `new Date("2026-11-03")` is UTC midnight
 * and shows the day before in time zones west of UTC.
 */

import type {
  InvolvementBadge,
  PublicInvolvementClub,
  PublicInvolvementOfficerRole,
  PublicInvolvementTerm,
  RecordShareExpiry,
} from "../types";
import { pluralize } from "./utils";

/** The lengths offered for a new share link, shortest first. */
export const SHARE_EXPIRY_CHOICES: readonly { days: RecordShareExpiry; label: string }[] = [
  { days: 30, label: "30 days" },
  { days: 90, label: "90 days" },
  { days: 365, label: "1 year" },
];

/**
 * Reads a calendar day as a local date at midnight.
 *
 * @param value - Date-only string, "YYYY-MM-DD".
 * @returns The local date.
 */
export function parseRecordDay(value: string): Date {
  const [year = 0, month = 1, day = 1] = value.split("-").map(Number);
  return new Date(year, month - 1, day);
}

/**
 * Formats a calendar day, such as "3 Nov 2026".
 *
 * @param value - Date-only string, "YYYY-MM-DD".
 * @param locale - Locale for the month name. Defaults to the browser's.
 * @returns The formatted day.
 */
export function formatRecordDay(value: string, locale?: string): string {
  return parseRecordDay(value).toLocaleDateString(locale, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/**
 * Describes who issued a badge and when, such as "Issued by Robotics · 1 Sep 2026".
 *
 * @param badge - The badge on the record. The issuer is a club, or the campus name.
 * @param locale - Locale for the month name. Defaults to the browser's.
 * @returns The issuer and date line.
 */
export function badgeIssuedLabel(
  badge: Pick<InvolvementBadge, "issuer_name" | "awarded_on">,
  locale?: string,
): string {
  return `Issued by ${badge.issuer_name} · ${formatRecordDay(badge.awarded_on, locale)}`;
}

/**
 * Describes a term's dates, such as "24 Aug 2026 to 18 Dec 2026".
 *
 * @param term - The term group. Its dates are null for "Other".
 * @param locale - Locale for the month name. Defaults to the browser's.
 * @returns The date range, or null when the group has no dates.
 */
export function formatTermRange(
  term: Pick<PublicInvolvementTerm, "starts_on" | "ends_on">,
  locale?: string,
): string | null {
  if (!term.starts_on || !term.ends_on) return null;
  return `${formatRecordDay(term.starts_on, locale)} to ${formatRecordDay(term.ends_on, locale)}`;
}

/**
 * Describes a club row's role, such as "Member" or "Officer · Treasurer".
 *
 * @param club - The club row. `position_title` is set for an active officer only.
 * @returns The role label. An officer whose seat has no title reads "Officer".
 */
export function clubRoleLabel(
  club: Pick<PublicInvolvementClub, "role" | "position_title">,
): string {
  if (club.role !== "officer") return "Member";
  const title = club.position_title.trim();
  return title ? `Officer · ${title}` : "Officer";
}

/**
 * Describes when the student joined a club, and whether they have left it.
 *
 * @param club - The club row.
 * @param locale - Locale for the month name. Defaults to the browser's.
 * @returns A label such as "Joined 10 Sep 2026" or "Joined 10 Sep 2026 · Left".
 */
export function clubSpanLabel(
  club: Pick<PublicInvolvementClub, "status" | "joined_on">,
  locale?: string,
): string {
  const joined = `Joined ${formatRecordDay(club.joined_on, locale)}`;
  return club.status === "left" ? `${joined} · Left` : joined;
}

/**
 * Summarises a term's contents for its heading, such as "2 clubs · 1 event". Parts that are
 * zero are left out, so a term that holds only a past officer role reads "1 past officer role".
 *
 * @param term - The term group.
 * @returns The summary line.
 */
export function termSummaryLabel(
  term: Pick<PublicInvolvementTerm, "clubs" | "events" | "officer_roles">,
): string {
  const parts: string[] = [];
  const clubs = term.clubs.length;
  const events = term.events.length;
  const roles = term.officer_roles.length;
  if (clubs > 0) parts.push(`${clubs} ${pluralize(clubs, "club")}`);
  if (events > 0) parts.push(`${events} ${pluralize(events, "event")}`);
  if (roles > 0) parts.push(`${roles} past ${pluralize(roles, "officer role")}`);
  return parts.join(" · ");
}

/**
 * The line on a shared record that says who shared it and when the link stops working.
 *
 * @param displayName - The student's display name.
 * @param expiresOn - The day the link stops working, "YYYY-MM-DD".
 * @param locale - Locale for the month name. Defaults to the browser's.
 * @returns A line such as "Shared by Ada · expires 2 Jan 2027".
 */
export function sharedByLabel(displayName: string, expiresOn: string, locale?: string): string {
  return `Shared by ${displayName} · expires ${formatRecordDay(expiresOn, locale)}`;
}

/**
 * The expiry text on a share link in the list, such as "Expires 2 Jan 2027".
 *
 * @param expiresOn - The day the link stops working, "YYYY-MM-DD".
 * @param locale - Locale for the month name. Defaults to the browser's.
 * @returns The expiry label.
 */
export function shareExpiryLabel(expiresOn: string, locale?: string): string {
  return `Expires ${formatRecordDay(expiresOn, locale)}`;
}

/**
 * Says whether a share link shows unlisted clubs and members-only events.
 *
 * @param includeUnlisted - The choice stored with the link.
 * @returns The line shown with the link.
 */
export function shareContentsLabel(includeUnlisted: boolean): string {
  return `${includeUnlisted ? "Includes" : "Leaves out"} unlisted clubs and members-only events`;
}

/**
 * Builds the full share URL from the path the server returned.
 *
 * @param path - The path, "/record/<token>".
 * @param origin - The page's own origin, such as "https://engage.example.edu".
 * @returns The absolute URL.
 */
export function shareUrlFor(path: string, origin: string): string {
  return `${origin}${path}`;
}

/**
 * Describes a past officer role, such as "Officer · Treasurer".
 *
 * @param role - The past seat. Its title may be blank.
 * @returns The role label. A seat with no title reads "Officer".
 */
export function officerRoleLabel(
  role: Pick<PublicInvolvementOfficerRole, "position_title">,
): string {
  const title = role.position_title.trim();
  return title ? `Officer · ${title}` : "Officer";
}

/**
 * Describes the span a past officer seat was held, such as "Served 1 Sep 2026 to 18 Dec 2026".
 *
 * @param role - The past seat.
 * @param locale - Locale for the month name. Defaults to the browser's.
 * @returns The span label.
 */
export function officerRoleSpanLabel(
  role: Pick<PublicInvolvementOfficerRole, "started_on" | "ended_on">,
  locale?: string,
): string {
  return `Served ${formatRecordDay(role.started_on, locale)} to ${formatRecordDay(role.ended_on, locale)}`;
}
