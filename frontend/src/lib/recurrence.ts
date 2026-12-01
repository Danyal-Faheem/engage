/**
 * Turns the Repeats answers on the event form into the rule text the server expects, such as
 * `FREQ=WEEKLY;BYDAY=TU;COUNT=4`. The server checks the rule again; this module only builds it and
 * explains the answers it cannot use.
 */

/** Repeat choices on the event form. `none` creates a single event. */
export type RepeatFrequency = "none" | "daily" | "weekly" | "biweekly" | "monthly";

/** How a repeat ends: after a number of dates, or on a date (inclusive). */
export type RepeatEnd = { kind: "count"; count: string } | { kind: "date"; date: string };

/** Form control a problem belongs to, so the page can show it next to the right field. */
export type RepeatProblemTarget = "frequency" | "count" | "until";

/** Result of building a rule: the text, or the problem that stops it. */
export interface RepeatRuleResult {
  /** The rule text, or null when the event does not repeat or the answers are unusable. */
  rrule: string | null;
  /** The problem to show, or null when the rule is usable (or the event does not repeat). */
  problem: { target: RepeatProblemTarget; message: string } | null;
}

/** The most dates one series may create. Mirrors the server cap. */
export const MAX_REPEAT_COUNT = 200;

/** Monthly repeats use days that exist in every month. Mirrors the server rule. */
export const MAX_MONTHLY_DAY = 28;

const WEEKDAY_CODES = ["SU", "MO", "TU", "WE", "TH", "FR", "SA"] as const;
const WEEKDAY_NAMES = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
] as const;
const DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

/**
 * Reads a `YYYY-MM-DD` date as a calendar date, independent of the viewer's zone.
 *
 * @param date - Calendar date text.
 * @returns The UTC midnight of that date, or null when the text is not a real date.
 */
function calendarDate(date: string): Date | null {
  const match = DATE_PATTERN.exec(date);
  if (!match) return null;
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const parsed = new Date(Date.UTC(year, month - 1, day));
  if (parsed.getUTCFullYear() !== year || parsed.getUTCMonth() !== month - 1) return null;
  if (parsed.getUTCDate() !== day) return null;
  return parsed;
}

/** Weekday and day of month of a first date. */
interface StartParts {
  /** Two-letter weekday code, `MO` to `SU`. */
  weekday: string;
  /** Index into the Sunday-first weekday names. */
  weekdayIndex: number;
  /** Day of the month, 1 to 31. */
  dayOfMonth: number;
}

/**
 * Weekday and day of month of the first date.
 *
 * @param startDate - First date as `YYYY-MM-DD`.
 * @returns The parts, or null for an unreadable date.
 */
export function startParts(startDate: string): StartParts | null {
  const parsed = calendarDate(startDate);
  if (!parsed) return null;
  const weekdayIndex = parsed.getUTCDay();
  return {
    weekday: WEEKDAY_CODES[weekdayIndex] ?? "MO",
    weekdayIndex,
    dayOfMonth: parsed.getUTCDate(),
  };
}

/**
 * Plain-language label for a repeat choice, using the first date for the weekday or day.
 *
 * @param frequency - The repeat choice.
 * @param startDate - First date as `YYYY-MM-DD`, or blank when not yet chosen.
 * @returns The option label shown in the Repeats select.
 */
export function repeatLabel(frequency: RepeatFrequency, startDate: string): string {
  const parts = startParts(startDate);
  const weekdayName = parts ? (WEEKDAY_NAMES[parts.weekdayIndex] ?? null) : null;
  switch (frequency) {
    case "none":
      return "Doesn't repeat";
    case "daily":
      return "Daily";
    case "weekly":
      return weekdayName ? `Weekly on ${weekdayName}` : "Weekly";
    case "biweekly":
      return weekdayName ? `Every 2 weeks on ${weekdayName}` : "Every 2 weeks";
    case "monthly":
      return parts ? `Monthly on day ${parts.dayOfMonth}` : "Monthly";
  }
}

/**
 * Builds the rule for the Repeats answers.
 *
 * @param frequency - The repeat choice.
 * @param startDate - First date as `YYYY-MM-DD`, in the event's own time zone.
 * @param end - How the repeat ends.
 * @returns The rule text, or the problem to show next to the control that caused it.
 */
export function buildRepeatRule(
  frequency: RepeatFrequency,
  startDate: string,
  end: RepeatEnd,
): RepeatRuleResult {
  if (frequency === "none") return { rrule: null, problem: null };
  const parts = startParts(startDate);
  if (!parts) {
    return { rrule: null, problem: { target: "frequency", message: "Choose a start date first." } };
  }

  let rule: string;
  switch (frequency) {
    case "daily":
      rule = "FREQ=DAILY";
      break;
    case "weekly":
      rule = `FREQ=WEEKLY;BYDAY=${parts.weekday}`;
      break;
    case "biweekly":
      rule = `FREQ=WEEKLY;INTERVAL=2;BYDAY=${parts.weekday}`;
      break;
    case "monthly":
      if (parts.dayOfMonth > MAX_MONTHLY_DAY) {
        return {
          rrule: null,
          problem: {
            target: "frequency",
            message: `Monthly repeats need a first date from day 1 to ${MAX_MONTHLY_DAY} of the month.`,
          },
        };
      }
      rule = "FREQ=MONTHLY";
      break;
  }

  if (end.kind === "count") {
    const trimmed = end.count.trim();
    const count = Number(trimmed);
    if (!/^[0-9]+$/.test(trimmed) || count < 1 || count > MAX_REPEAT_COUNT) {
      return {
        rrule: null,
        problem: {
          target: "count",
          message: `Enter how many times it repeats, from 1 to ${MAX_REPEAT_COUNT}.`,
        },
      };
    }
    return { rrule: `${rule};COUNT=${count}`, problem: null };
  }

  const until = calendarDate(end.date);
  const first = calendarDate(startDate);
  if (!until || !first) {
    return { rrule: null, problem: { target: "until", message: "Enter the last date." } };
  }
  if (until.getTime() < first.getTime()) {
    return {
      rrule: null,
      problem: { target: "until", message: "The last date must be on or after the first date." },
    };
  }
  const compact = end.date.replace(/-/g, "");
  return { rrule: `${rule};UNTIL=${compact}T235959`, problem: null };
}
