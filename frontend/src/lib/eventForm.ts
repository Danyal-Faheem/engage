/**
 * Form values for an event, and the pure mapping from them to the API bodies. The create page and
 * the edit page share it, so a field means the same thing on both. Times are wall clock values in
 * the event's own time zone until they are sent, when they become UTC instants.
 */

import type {
  CampusEvent,
  EventAudience,
  EventCategory,
  EventQuestion,
  EventSeriesWrite,
  EventWrite,
} from "../types";
import { hasEventStarted } from "./eventList";
import type { QuestionDraft } from "./eventQuestions";
import { listTimeZones, toWallClockInput, zonedWallClockToIso } from "./eventTime";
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
  const capacityError = capacityProblem(values.capacity);
  if (capacityError) problems.capacity = capacityError;
  const hasCapacity = values.capacity.trim() !== "";
  if (hasCapacity && values.waitlist === "offer") {
    const hoursError = offerHoursError(values.offer_hours);
    if (hoursError) problems.offer_hours = hoursError;
  }
  return problems;
}

/** The copy for a capacity that is not a whole number of at least 1. */
export const CAPACITY_PROBLEM =
  "Enter a whole number of 1 or more, or leave it blank for no limit.";

/**
 * Checks a typed capacity. The forms skip the browser's number checks (noValidate), so a value the
 * browser would have refused, such as "0", "2.5" or "5e", must be refused here instead of being
 * saved as no limit.
 *
 * @param value - The capacity as typed. Blank means no limit.
 * @returns The message to show, or undefined when the capacity is acceptable.
 */
export function capacityProblem(value: string): string | undefined {
  const typed = value.trim();
  if (typed === "") return undefined;
  return /^\d+$/.test(typed) && Number(typed) >= 1 ? undefined : CAPACITY_PROBLEM;
}

/**
 * The problems with the text an event must have. The event forms skip the browser's required
 * checks (noValidate), so the app's own messages say what to fill in instead.
 *
 * @param values - The form's values.
 * @returns One message per blank field: the title and the hosting club.
 */
export function requiredTextProblems(
  values: EventFormValues,
): Partial<Record<EventFormKey, string>> {
  const problems: Partial<Record<EventFormKey, string>> = {};
  if (values.title.trim() === "") problems.title = "Enter a title for the event.";
  if (values.organization === "") problems.organization = "Choose the club that hosts this event.";
  return problems;
}

/** The most weeks a copied date is moved forward. Ten years covers any real event. */
const MAX_WEEKLY_STEPS = 520;

/**
 * The first date that is at least one whole week after the source and starts in the future, so a
 * copy never lands on the source's own time. The steps are taken on the wall clock in the event's
 * zone, so the start stays at the same local time across a daylight-saving change. The duration is
 * kept as it was.
 *
 * @param startIso - The source's start instant.
 * @param endIso - The source's end instant.
 * @param zone - The source's IANA time zone.
 * @param now - The reference instant: a date is in the future when it starts after this.
 * @returns The new start and end instants, or null when the source times cannot be read.
 */
export function nextWeeklySlot(
  startIso: string,
  endIso: string,
  zone: string,
  now: Date,
): { startsAt: string; endsAt: string } | null {
  const startMs = Date.parse(startIso);
  const endMs = Date.parse(endIso);
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) return null;
  // The source's wall clock, as "YYYY-MM-DDTHH:mm", then its date and time parts as numbers.
  const [datePart = "", timePart = ""] = toWallClockInput(new Date(startMs), zone).split("T");
  const [year = 0, month = 0, day = 0] = datePart.split("-").map(Number);
  const [hour = 0, minute = 0] = timePart.split(":").map(Number);
  // Week 0 is the source's own date, which a copy must never take, so the search starts at week 1.
  for (let weeks = 1; weeks < MAX_WEEKLY_STEPS; weeks += 1) {
    // Date.UTC carries days over month ends, and the UTC string is the wall clock we want.
    const wall = new Date(Date.UTC(year, month - 1, day + 7 * weeks, hour, minute))
      .toISOString()
      .slice(0, 16);
    const startsAt = zonedWallClockToIso(wall, zone);
    if (startsAt && Date.parse(startsAt) > now.getTime()) {
      return {
        startsAt,
        endsAt: new Date(Date.parse(startsAt) + (endMs - startMs)).toISOString(),
      };
    }
  }
  return null;
}

/**
 * The questions of an event as drafts for a new event. The answers and the sign-ups never come
 * with them: a copy starts with no one registered.
 *
 * @param questions - The source event's RSVP questions, in display order.
 * @returns One draft per question, with its options one per line.
 */
export function questionDraftsFromEvent(questions: readonly EventQuestion[]): QuestionDraft[] {
  return questions.map((question) => ({
    kind: question.kind,
    label: question.label,
    helpText: question.help_text,
    options: question.options.join("\n"),
    required: question.required,
  }));
}

/**
 * The create form's starting values for a copy of an event: the same details, on the next date
 * the event could run, and a single event rather than a series. The club is kept only when the
 * person may still create events for it. The title is kept as it is.
 *
 * @param source - The event being copied, as its managers see it.
 * @param clubIds - The clubs the person may create events for.
 * @param now - The reference instant for the next date.
 * @returns The form's values. The page adds the questions and the picture.
 */
export function duplicateFormValues(
  source: CampusEvent,
  clubIds: readonly string[],
  now: Date,
): EventFormValues {
  const values = eventToFormValues(source);
  const slot = nextWeeklySlot(source.starts_at, source.ends_at, source.timezone, now);
  if (slot) {
    values.starts_at = toWallClockInput(new Date(slot.startsAt), source.timezone);
    values.ends_at = toWallClockInput(new Date(slot.endsAt), source.timezone);
  }
  return {
    ...values,
    organization: clubIds.includes(source.organization.id) ? source.organization.id : "",
    repeat: "none",
  };
}

/** Why a date of a repeating event changes only itself, when it has been changed on its own. */
export const DETACHED_DATE_REASON =
  "This date was changed on its own, so changes here apply to this date only.";

/** Why a date of a repeating event changes only itself, when it has already started. */
export const STARTED_DATE_REASON =
  "This date has already started, so changes here apply to this date only.";

/**
 * The plain reason a repeating event's date can change only itself, or null when its shared
 * details can change for every upcoming date too. A date changed on its own has left the series'
 * shared changes, and a date that has started is not reached by them.
 *
 * @param event - The date being edited.
 * @param now - The reference instant for "already started".
 * @returns The explanation to show instead of "All events in this series", or null to offer it.
 */
export function singleDateReason(
  event: Pick<CampusEvent, "series" | "series_detached" | "starts_at">,
  now: Date,
): string | null {
  if (!event.series) return null;
  if (event.series_detached) return DETACHED_DATE_REASON;
  if (hasEventStarted(event.starts_at, now)) return STARTED_DATE_REASON;
  return null;
}

/**
 * Whether the officer tools offer "Edit event". A cancelled event cannot change. A date of a
 * repeating event changes only for the hosting club's officers, so a co-host's officers get no
 * entry for it. The edit page still explains the same rule to anyone who opens it directly.
 *
 * @param event - The event as its managers see it.
 * @returns True when the viewer may edit the event from the officer tools.
 */
export function canOfferEventEdit(
  event: Pick<CampusEvent, "can_manage" | "status" | "series" | "is_host_manager">,
): boolean {
  if (event.can_manage !== true || event.status === "cancelled") return false;
  return !event.series || event.is_host_manager === true;
}

/**
 * The zones a time zone select offers: every supported zone, plus each given zone the runtime does
 * not list. Pass the event's saved zone and its current choice, so editing an event never drops
 * its own zone from the select, even after the officer picks another one.
 *
 * @param zones - IANA zone names to keep in the list; blank names are ignored.
 * @returns Unique zone names in alphabetical order.
 */
export function timeZoneOptions(...zones: string[]): string[] {
  const listed = listTimeZones();
  const extra = zones.filter((zone) => zone !== "" && !listed.includes(zone));
  return [...new Set([...listed, ...extra])].sort();
}
