/**
 * Form values for an event, and the pure mapping from them to the API bodies. The create page and
 * the edit page share it, so a field means the same thing on both. Times are wall clock values in
 * the event's own time zone until they are sent, when they become UTC instants.
 */

import type {
  CampusEvent,
  EventAudience,
  EventCategory,
  EventSeriesWrite,
  EventWrite,
} from "../types";
import { toWallClockInput, zonedWallClockToIso } from "./eventTime";
import type { RepeatFrequency } from "./recurrence";
import {
  DEFAULT_OFFER_HOURS,
  offerHoursError,
  type WaitlistChoice,
  waitlistWrite,
} from "./waitlist";

/** Editable event fields. Date and time values are wall clock times in `timezone`. */
export interface EventFormValues {
  organization: string;
  title: string;
  description: string;
  category: EventCategory;
  audience: EventAudience;
  timezone: string;
  starts_at: string;
  ends_at: string;
  location: string;
  /** Join link of an online part, as typed. Blank when there is none. */
  online_url: string;
  /** Plain-text notes on access, as typed. */
  accessibility_notes: string;
  /** Whether food is provided. */
  free_food: boolean;
  /** Blank means no limit. */
  capacity: string;
  /** What happens when the event is full; only asked when a capacity is set. */
  waitlist: WaitlistChoice;
  /** Hours to claim an offered spot, as typed. */
  offer_hours: string;
  /** How the event repeats. `none` creates one event. */
  repeat: RepeatFrequency;
  /** How a repeat ends: after a number of dates, or on a date. */
  repeatEnd: "count" | "date";
  /** Number of dates in the repeat, as typed. */
  repeatCount: string;
  /** Last date of the repeat (`YYYY-MM-DD`), as typed. */
  repeatUntil: string;
}

/** The name of one editable field of the event form. */
export type EventFormKey = keyof EventFormValues;

const TWO_HOURS_MS = 2 * 60 * 60 * 1000;

/**
 * Starting values: tomorrow at 6 PM for two hours, in the given zone.
 *
 * @param zone - Zone the defaults are expressed in.
 * @returns Initial form state.
 */
export function initialValues(zone: string): EventFormValues {
  const start = new Date();
  start.setDate(start.getDate() + 1);
  start.setHours(18, 0, 0, 0);
  return {
    organization: "",
    title: "",
    description: "",
    category: "workshop",
    audience: "campus",
    timezone: zone,
    starts_at: toWallClockInput(start, zone),
    ends_at: toWallClockInput(new Date(start.getTime() + TWO_HOURS_MS), zone),
    location: "",
    online_url: "",
    accessibility_notes: "",
    free_food: false,
    capacity: "",
    waitlist: "closed",
    offer_hours: String(DEFAULT_OFFER_HOURS),
    repeat: "none",
    repeatEnd: "count",
    repeatCount: "4",
    repeatUntil: "",
  };
}

/**
 * The fields an event and a repeating event share, with the times converted to UTC. Call this
 * after the times are checked, because a time that cannot be read is sent as an empty string.
 *
 * @param values - The form's values.
 * @returns The shared body.
 */
function sharedBody(values: EventFormValues) {
  const hasCapacity = values.capacity.trim() !== "";
  return {
    organization: values.organization,
    title: values.title,
    description: values.description,
    category: values.category,
    audience: values.audience,
    starts_at: zonedWallClockToIso(values.starts_at, values.timezone) ?? "",
    ends_at: zonedWallClockToIso(values.ends_at, values.timezone) ?? "",
    timezone: values.timezone,
    location: values.location,
    online_url: values.online_url,
    accessibility_notes: values.accessibility_notes,
    free_food: values.free_food,
    capacity: hasCapacity ? Number(values.capacity) : null,
    ...waitlistWrite(values.waitlist, hasCapacity, Number(values.offer_hours)),
  };
}

/**
 * The body for one event. Questions and the cover are added by the page that sends it.
 *
 * @param values - The form's values, with the times checked.
 * @returns The event body.
 */
export function formValuesToEventWrite(values: EventFormValues): EventWrite {
  return sharedBody(values);
}

/**
 * The body for a repeating event: its shared details under one rule. Its first date takes the
 * form's start and end.
 *
 * @param values - The form's values, with the times checked.
 * @param rrule - The repeat rule the form built.
 * @returns The series body, without a cover.
 */
export function formValuesToSeriesWrite(values: EventFormValues, rrule: string): EventSeriesWrite {
  return { ...sharedBody(values), rrule };
}

/**
 * The form values of an existing event. Its times are read in `zone`, which is the event's own
 * time zone unless the caller says otherwise, so the times show as the organiser set them.
 *
 * @param event - The event as its managers see it.
 * @param zone - The zone the times are read in. Defaults to the event's own time zone.
 * @returns The values the edit form starts from.
 */
export function eventToFormValues(
  event: CampusEvent,
  zone: string = event.timezone,
): EventFormValues {
  const waitlist: WaitlistChoice =
    event.waitlist_enabled && event.capacity !== null
      ? event.waitlist_mode === "offer"
        ? "offer"
        : "auto"
      : "closed";
  return {
    organization: event.organization.id,
    title: event.title,
    description: event.description,
    category: event.category,
    audience: event.audience,
    timezone: zone,
    starts_at: toWallClockInput(new Date(event.starts_at), zone),
    ends_at: toWallClockInput(new Date(event.ends_at), zone),
    location: event.location,
    online_url: event.online_url ?? "",
    accessibility_notes: event.accessibility_notes ?? "",
    free_food: event.free_food ?? false,
    capacity: event.capacity === null ? "" : String(event.capacity),
    waitlist,
    offer_hours: String(event.offer_hours ?? DEFAULT_OFFER_HOURS),
    repeat: "none",
    repeatEnd: "count",
    repeatCount: "4",
    repeatUntil: "",
  };
}

/** The fields a single event, or one date of a repeating event, accepts from the edit form. */
export const EVENT_EDIT_KEYS = [
  "title",
  "description",
  "category",
  "audience",
  "starts_at",
  "ends_at",
  "timezone",
  "location",
  "online_url",
  "accessibility_notes",
  "free_food",
  "capacity",
  "waitlist_enabled",
  "waitlist_mode",
  "offer_hours",
] as const satisfies readonly (keyof EventWrite)[];

/**
 * The shared details a repeating event takes under the "all events" scope. The times and the zone
 * change one date at a time, so they are not here.
 */
export const SERIES_TEMPLATE_EDIT_KEYS = EVENT_EDIT_KEYS.filter(
  (key) => key !== "starts_at" && key !== "ends_at" && key !== "timezone",
);

/**
 * The fields of a body whose values differ between two bodies, with their new values. Only these
 * are sent, so an unchanged field never triggers a change or a notice.
 *
 * @param before - The body built from the values the form started with.
 * @param after - The body built from the values now in the form.
 * @param keys - The fields to compare.
 * @returns The changed fields and their new values.
 */
export function changedFields<T extends object, K extends keyof T>(
  before: T,
  after: T,
  keys: readonly K[],
): Pick<T, K> {
  const changed = {} as Pick<T, K>;
  for (const key of keys) {
    if (JSON.stringify(before[key]) !== JSON.stringify(after[key])) {
      changed[key] = after[key];
    }
  }
  return changed;
}

/**
 * The messages for the schedule and the waitlist fields that the form can check before it sends:
 * both times must read, the end must come after the start, and the offer hours must be a whole
 * number when a full event offers its spots.
 *
 * @param values - The form's values.
 * @returns One message per field that fails, keyed by field. Empty when the values are fine.
 */
export function scheduleProblems(values: EventFormValues): Partial<Record<EventFormKey, string>> {
  const problems: Partial<Record<EventFormKey, string>> = {};
  const startsAt = zonedWallClockToIso(values.starts_at, values.timezone);
  const endsAt = zonedWallClockToIso(values.ends_at, values.timezone);
  if (!startsAt) problems.starts_at = "Enter a start date and time.";
  if (!endsAt) problems.ends_at = "Enter an end date and time.";
  if (startsAt && endsAt && Date.parse(endsAt) <= Date.parse(startsAt)) {
    problems.ends_at = "The event must end after it starts.";
  }
  const hasCapacity = values.capacity.trim() !== "";
  if (hasCapacity && values.waitlist === "offer") {
    const hoursError = offerHoursError(values.offer_hours);
    if (hoursError) problems.offer_hours = hoursError;
  }
  return problems;
}
