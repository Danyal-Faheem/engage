/**
 * Date ranges for the analytics screens. Dates are campus calendar days written as YYYY-MM-DD.
 * Every preset ends yesterday, because the reports count only complete days.
 */

import { resolveTimeZone } from "./eventTime";

/** A report range, inclusive, as YYYY-MM-DD dates. */
export interface ReportRange {
  from: string;
  to: string;
}

/** The presets offered on the report screens. */
export type ReportPreset = "this_term" | "last_30_days" | "last_90_days";

/** The academic term dates a range preset needs. */
export interface TermDates {
  starts_on: string;
  ends_on: string;
}

/**
 * Adds whole days to a YYYY-MM-DD date.
 *
 * @param day - Calendar day as YYYY-MM-DD.
 * @param delta - Days to add; negative goes back.
 * @returns The resulting YYYY-MM-DD date.
 */
export function addDays(day: string, delta: number): string {
  const [year = 1970, month = 1, date = 1] = day.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, date + delta)).toISOString().slice(0, 10);
}

/**
 * Returns the calendar day on campus, which is the day the server counts by, as YYYY-MM-DD.
 *
 * @param timeZone - The campus time zone from the theme. The browser's own zone is used when it is
 *   null, because the campus has not set one, or when the browser does not know it.
 * @param now - The instant to read.
 * @returns The campus calendar day.
 */
export function campusToday(timeZone: string | null, now: Date): string {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: resolveTimeZone(timeZone),
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const field = (type: string): string => parts.find((part) => part.type === type)?.value ?? "";
  return `${field("year")}-${field("month")}-${field("day")}`;
}

/**
 * Works out the range a preset covers. "This term" ends at the term's last day or yesterday,
 * whichever is earlier, and is unavailable when no complete day of the term has passed yet.
 *
 * @param preset - The preset the user picked.
 * @param today - Today as YYYY-MM-DD.
 * @param term - The current academic term, or null when none is current.
 * @returns The range, or null when the preset has no complete days to show.
 */
export function presetRange(
  preset: ReportPreset,
  today: string,
  term: TermDates | null,
): ReportRange | null {
  const yesterday = addDays(today, -1);
  if (preset === "last_30_days") {
    return { from: addDays(yesterday, -29), to: yesterday };
  }
  if (preset === "last_90_days") {
    return { from: addDays(yesterday, -89), to: yesterday };
  }
  if (!term) {
    return null;
  }
  const to = term.ends_on < yesterday ? term.ends_on : yesterday;
  if (term.starts_on > to) {
    return null;
  }
  return { from: term.starts_on, to };
}

/**
 * Formats a YYYY-MM-DD date for people to read, for example "1 Oct 2026".
 *
 * @param day - Calendar day as YYYY-MM-DD.
 * @returns The formatted date.
 */
export function formatDay(day: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${day}T00:00:00Z`));
}
