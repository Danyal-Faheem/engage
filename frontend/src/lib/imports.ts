/**
 * Pure helpers for the import pages: where an import stands, what its counts mean in words, which
 * columns are missing, and how a row of the file reads.
 */

import type { ImportBatch, ImportColumn, ImportKind, ImportRow, ImportRowAction } from "../types";
import { pluralize } from "./utils";

/** Largest file the server takes, in bytes. The server checks it again. */
export const MAX_IMPORT_BYTES = 5 * 1024 * 1024;
/** What to do about a file over {@link MAX_IMPORT_BYTES}. The server says the same. */
export const FILE_TOO_LARGE = "This file is over 5 MB. Split it into smaller files.";
/** Longest short name of another system. */
export const SOURCE_KEY_MAX = 64;

/**
 * Where an import stands, as staff need to know it. The API has one `failed` status, but what can
 * be done next depends on when it failed. `expired` is an import that stopped and whose rows were
 * deleted since, so it cannot go on.
 */
export type ImportStage =
  | "reading"
  | "mapping"
  | "checking"
  | "review"
  | "applying"
  | "applied"
  | "read_failed"
  | "check_failed"
  | "apply_failed"
  | "expired"
  | "cancelled";

/**
 * Works out where an import stands.
 *
 * @param batch - The import.
 * @returns The stage. A failed check whose data was deleted looks like a file that was not read.
 */
export function importStage(
  batch: Pick<ImportBatch, "status" | "headers" | "validated_at">,
): ImportStage {
  switch (batch.status) {
    case "uploaded":
      return "mapping";
    case "validating":
      return "checking";
    case "validated":
      return "review";
    case "failed":
      if (batch.validated_at) return batch.headers.length > 0 ? "apply_failed" : "expired";
      return batch.headers.length > 0 ? "check_failed" : "read_failed";
    default:
      return batch.status;
  }
}

/** The stage in words. The documentation of imports explains each one. */
const STAGE_LABELS: Record<ImportStage, string> = {
  reading: "Reading the file",
  mapping: "Waiting for the columns",
  checking: "Checking the rows",
  review: "Ready to import",
  applying: "Importing",
  applied: "Imported",
  read_failed: "File not read",
  check_failed: "Rows not checked",
  apply_failed: "Stopped while importing",
  expired: "Stopped while importing",
  cancelled: "Cancelled",
};

/** The tone of a finished import, for its colour and icon. */
export type ResultTone = "success" | "warning" | "danger";

/**
 * Says how well a finished import went.
 *
 * @param counts - Rows by result.
 * @returns A success only when no row has an error, and `danger` when errors left nothing to write.
 */
export function resultTone(counts: ImportBatch["counts"]): ResultTone {
  if (!counts.error) return "success";
  return counts.written ? "warning" : "danger";
}

/** What a finished import is called. */
const RESULT_LABELS: Record<ResultTone, string> = {
  success: STAGE_LABELS.applied,
  warning: "Imported with errors",
  danger: "Nothing imported",
};

/**
 * Names where an import stands.
 *
 * @param batch - The import.
 * @returns For example "Ready to import", or "Imported with errors" once it is done.
 */
export function stageLabel(batch: ImportBatch): string {
  const stage = importStage(batch);
  return stage === "applied" ? RESULT_LABELS[resultTone(batch.counts)] : STAGE_LABELS[stage];
}

/**
 * Whether a background job works on an import, so its page has to ask again.
 *
 * @param batch - The import.
 * @returns True while the file is read, checked or applied.
 */
export function isImportRunning(batch: Pick<ImportBatch, "status">): boolean {
  return ["reading", "validating", "applying"].includes(batch.status);
}

/**
 * Whether a cancelled import had written rows. Cancelling does not undo them.
 *
 * @param batch - The import.
 * @returns True when an import was cancelled after it stopped while importing.
 */
export function cancelledHalfway(batch: Pick<ImportBatch, "status" | "counts">): boolean {
  return batch.status === "cancelled" && (batch.counts.written ?? 0) > 0;
}

/**
 * Says how many rows an import wrote, and that they stay.
 *
 * @param counts - Rows by result. It is empty until the rows were checked.
 * @returns One sentence.
 */
export function writtenText(counts: ImportBatch["counts"]): string {
  const written = counts.written ?? 0;
  if (written === 0) return "No row was imported.";
  return `${written.toLocaleString("en-US")} ${pluralize(written, "row was", "rows were")} imported, and ${pluralize(written, "it stays", "they stay")}.`;
}

/** Names and one-line explanations of the kinds of file. */
export const KIND_INFO: Record<ImportKind, { label: string; about: string }> = {
  clubs: { label: "Clubs", about: "Names, categories and settings. Start with these." },
  people: { label: "People", about: "Names and sign-in IDs. Each person gets an account." },
  memberships: {
    label: "Memberships and officers",
    about: "Who is in which club. Import the clubs and people first.",
  },
  events: { label: "Past events", about: "Events that have ended. Import the clubs first." },
  attendance: {
    label: "Attendance",
    about: "Who was at which event. Import the events and people first.",
  },
};

/**
 * Says which time zone the dates of a file are read in. With a wrong one everything is imported at
 * the wrong time.
 *
 * @param kind - What the file holds.
 * @param zone - The campus time zone.
 * @returns What to check before the upload, or null for a file without dates.
 */
export function timeZoneAdvice(kind: ImportKind, zone: string): string | null {
  const rules: Partial<Record<ImportKind, string>> = {
    memberships: `Days are read in the campus time zone, ${zone}.`,
    events: `Dates and times without an offset are read in the campus time zone, ${zone}, unless the row has its own time zone.`,
    attendance: `Times without an offset are read in the time zone of the event. Imported events without one have the campus time zone, ${zone}.`,
  };
  const rule = rules[kind];
  return rule
    ? `${rule} Check first that this is the right one. If not, ask whoever runs Engage to change it before you import.`
    : null;
}

/** Plain names of the fields. The name in the template is always shown beside it. */
const FIELD_LABELS: Record<string, string> = {
  source_id: "ID in the other system",
  name: "Name",
  slug: "Web address",
  category: "Category",
  description: "Description",
  membership_policy: "Who can join",
  visibility: "Visibility",
  status: "Status",
  contact_email: "Contact email",
  website_url: "Website",
  subject: "Sign-in ID",
  display_name: "Name",
  email_hint: "Email address",
  club_source_id: "ID of the club",
  person_source_id: "ID of the person",
  event_source_id: "ID of the event",
  role: "Role",
  officer_title: "Officer title",
  position: "Officer position",
  term: "Term",
  joined_on: "Joined on",
  left_on: "Left on",
  title: "Title",
  starts_at: "Start",
  ends_at: "End",
  timezone: "Time zone",
  location: "Location",
  checked_in_at: "Arrived at",
};

/**
 * Names a field for people, with its name in the template.
 *
 * @param field - Field name from the API.
 * @returns For example "ID of the club (club_source_id)".
 */
export function fieldLabel(field: string): string {
  const label = FIELD_LABELS[field];
  return label ? `${label} (${field})` : field;
}

/** What each result of a row is called before and after the row is imported. */
const RESULTS: Record<ImportRowAction, { planned: string; done: string }> = {
  create: { planned: "Create", done: "Created" },
  update: { planned: "Update", done: "Updated" },
  unchanged: { planned: "No change", done: "No change" },
  skip: { planned: "Skip", done: "Skipped" },
  error: { planned: "Error", done: "Error" },
};

/** The results in the order the pages list them. */
export const ROW_ACTIONS = Object.keys(RESULTS) as ImportRowAction[];

/**
 * Names the result of a row.
 *
 * @param action - The result.
 * @param isDone - Whether the row is imported already.
 * @returns For example "Create", or "Created" once it is done.
 */
export function resultLabel(action: ImportRowAction, isDone: boolean): string {
  return isDone ? RESULTS[action].done : RESULTS[action].planned;
}

/**
 * Says what the rows of a file do, such as "120 to create, 4 to update, 3 errors".
 *
 * @param counts - Rows by result, from the API. It is empty until the rows were checked.
 * @param isDone - Whether the import is finished, so the counts say what happened.
 * @returns The counts that are not zero, or an empty string when there are none.
 */
export function countsText(counts: ImportBatch["counts"], isDone: boolean): string {
  const words: Record<ImportRowAction, (n: number) => string> = {
    create: () => (isDone ? "created" : "to create"),
    update: () => (isDone ? "updated" : "to update"),
    unchanged: () => "with no change",
    skip: () => (isDone ? "skipped" : "to skip"),
    error: (n) => pluralize(n, "error"),
  };
  return ROW_ACTIONS.flatMap((action) => {
    const n = counts[action] ?? 0;
    return n > 0 ? [`${n.toLocaleString("en-US")} ${words[action](n)}`] : [];
  }).join(", ");
}

/**
 * Whether an import has a row that can be applied. When every row is an error, nothing can.
 *
 * @param counts - Rows by result.
 * @returns True when at least one row is not an error.
 */
export function hasRowsToApply(counts: ImportBatch["counts"]): boolean {
  return ROW_ACTIONS.some((action) => action !== "error" && (counts[action] ?? 0) > 0);
}

/**
 * Asks staff to compare the names of the people who have an account already. An ID of the wrong
 * column can belong to somebody else, and those rows have no error.
 *
 * @param batch - A checked import.
 * @returns One or two sentences, or null when the file has no such people.
 */
export function existingPeopleText(batch: Pick<ImportBatch, "kind" | "counts">): string | null {
  const known = batch.kind === "people" ? (batch.counts.unchanged ?? 0) : 0;
  if (known === 0) return null;
  return `${known.toLocaleString("en-US")} ${pluralize(known, "person has", "people have")} an account already. Compare the ${pluralize(known, "name")}, because a later file cannot correct a wrong sign-in ID.`;
}

/**
 * Says how many rows are skipped, and where the reasons are.
 *
 * @param counts - Rows by result.
 * @returns Two sentences, or null when no row is skipped.
 */
export function skippedText(counts: ImportBatch["counts"]): string | null {
  const skipped = counts.skip ?? 0;
  if (skipped === 0) return null;
  return `${skipped.toLocaleString("en-US")} ${pluralize(skipped, "row is", "rows are")} skipped, because Engage keeps what it has. ${pluralize(skipped, "It says", "Each one says")} why.`;
}

/**
 * Says what applying an import does, for the confirmation.
 *
 * @param batch - A checked import.
 * @returns One or two sentences for each consequence.
 */
export function applyConsequences(batch: Pick<ImportBatch, "kind" | "counts">): string[] {
  const created = batch.counts.create ?? 0;
  const updated = batch.counts.update ?? 0;
  const seats = batch.counts.officer_pending ?? 0;
  const errors = batch.counts.error ?? 0;
  const remarks = batch.counts.remarks ?? 0;
  const count = (n: number, one: string) => `${n.toLocaleString("en-US")} ${pluralize(n, one)}`;
  const changes = (noun: string) =>
    [
      created > 0 && `creates ${count(created, noun)}`,
      updated > 0 && `updates ${count(updated, noun)}`,
    ]
      .filter(Boolean)
      .join(" and ");
  const lines: string[] = [];
  const known = existingPeopleText(batch);
  const skipped = skippedText(batch.counts);
  if (created + updated === 0 && known) {
    lines.push(
      "No account is created. Engage connects the IDs in this file with the accounts that these people have, and the memberships need that.",
    );
  } else if (created + updated === 0) {
    lines.push(
      "Nothing is created or updated. Engage has these rows already, or keeps what it has.",
    );
  } else if (batch.kind === "clubs") {
    lines.push(`This ${changes("club")}. Listed clubs are in the club directory at once.`);
  } else if (batch.kind === "people") {
    lines.push(
      `This ${changes("account")}. ${
        created + updated === 1 ? "This person appears" : "These people appear"
      } in clubs when you import the memberships.`,
    );
  } else if (batch.kind === "memberships") {
    lines.push(
      `This ${changes("membership")}. Everyone who has not left is in the club's member list at once.`,
    );
  } else if (batch.kind === "events") {
    lines.push(`This ${changes("past event")}. People who can see the club see its past events.`);
  } else {
    lines.push(
      `This ${changes("attendance record")}. The person's involvement record shows it as imported.`,
    );
  }
  if (known) lines.push(known);
  if (seats > 0) {
    lines.push(
      `${count(seats, "officer seat")} ${pluralize(seats, "waits", "wait")} for your approval afterwards.`,
    );
  }
  lines.push("Nobody gets a message.");
  if (errors > 0) {
    lines.push(`${count(errors, "row")} with an error ${pluralize(errors, "is", "are")} left out.`);
  }
  if (skipped) lines.push(skipped);
  if (remarks > 0) {
    lines.push(
      `${count(remarks, "row")} ${pluralize(remarks, "has a remark. Read it", "have a remark. Read them")} before you apply.`,
    );
  }
  lines.push("An import cannot be undone.");
  return lines;
}

/**
 * The needed fields that no column is set to.
 *
 * @param columns - The fields of this kind of file.
 * @param mapping - Column name to field. An empty field leaves the column out.
 * @returns Field names, in the order of the template.
 */
export function missingFields(
  columns: readonly ImportColumn[],
  mapping: Readonly<Record<string, string>>,
): string[] {
  const chosen = new Set(Object.values(mapping));
  return columns.filter(({ name, required }) => required && !chosen.has(name)).map((c) => c.name);
}

/**
 * The columns that are set to a field which an earlier column has already.
 *
 * @param headers - The columns, in the order of the file.
 * @param mapping - Column name to field. An empty field leaves the column out.
 * @returns For each such column, the earlier column with the same field.
 */
export function repeatedColumns(
  headers: readonly string[],
  mapping: Readonly<Record<string, string>>,
): Map<string, string> {
  const first = new Map<string, string>();
  const repeated = new Map<string, string>();
  for (const header of headers) {
    const field = mapping[header];
    if (!field) continue;
    const earlier = first.get(field);
    if (earlier === undefined) first.set(field, header);
    else repeated.set(header, earlier);
  }
  return repeated;
}

/**
 * Finds the column of the file that holds a field, because staff know their own column names.
 *
 * @param mapping - Column name to field.
 * @param field - Field name from the API.
 * @returns The column's name, or null when no column holds the field.
 */
export function columnOf(mapping: Readonly<Record<string, string>>, field: string): string | null {
  return Object.keys(mapping).find((header) => mapping[header] === field) ?? null;
}

/** Longest value that a row shows. A description can be very long. */
const VALUE_MAX = 120;

/** A date and time as the server stores it: the minutes, then seconds, then the offset if any. */
const MOMENT = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::[\d.]+)?(Z|[+-]\d{2}:\d{2})?$/;

/**
 * Writes a value of a row. The server stores the time of an event in UTC, so it is shown in the
 * time zone of the row, with the name of the zone. A time without a zone stays as the file has it.
 *
 * @param value - The stored value.
 * @param timeZone - The zone of the row, if it has one.
 * @returns The value, shortened when it is long.
 */
export function rowValueText(value: unknown, timeZone?: string): string {
  const text = String(value ?? "");
  const [, day, time, offset] = MOMENT.exec(text) ?? [];
  if (day && offset && timeZone) {
    try {
      const local = new Date(text).toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
        timeZone,
      });
      return `${local} (${timeZone})`;
    } catch {
      return text; // A row with an error keeps what the file says, also a zone that does not exist.
    }
  }
  if (day) return [day, time, offset === "Z" ? "UTC" : offset].filter(Boolean).join(" ");
  return text.length > VALUE_MAX ? `${text.slice(0, VALUE_MAX)}…` : text;
}

/**
 * Names what a value of a row became, and the column it comes from.
 *
 * @param mapping - Column name to field.
 * @param field - Field name from the API.
 * @returns For example "Sign-in ID (column: Login)", or "Time zone (timezone)" without a column.
 */
export function valueLabel(mapping: Readonly<Record<string, string>>, field: string): string {
  const column = columnOf(mapping, field);
  return column === null
    ? fieldLabel(field)
    : `${FIELD_LABELS[field] ?? field} (column: ${column})`;
}

/**
 * Names a row by the most telling value it has.
 *
 * @param row - The row.
 * @returns A name. For a row about a person at a club or an event, their IDs and the names that
 *   Engage has for them. Empty when the row has none, for example because the person was erased.
 */
export function rowTitle({ values, matches }: Pick<ImportRow, "values" | "matches">): string {
  const text = (field: string) => rowValueText(values[field]);
  const named = (id: string, name?: string) => (id && name ? `${id}, ${name}` : id);
  const own = text("name") || text("display_name") || text("title");
  if (own) return own;
  const person = named(text("person_source_id"), matches.person);
  const club = named(text("club_source_id"), matches.club);
  const event = named(text("event_source_id"), matches.event);
  if (person && club) return `${person} in ${club}`;
  if (person && event) return `${person} at ${event}`;
  return person || text("source_id");
}

/**
 * Says which records of Engage a row is about, when its title does not. IDs of the wrong system can
 * exist too, and then only the names show the mistake.
 *
 * @param kind - What the file holds.
 * @param row - The row.
 * @returns One line for each record.
 */
export function rowMatches(kind: ImportKind, row: ImportRow): string[] {
  const { values, matches } = row;
  const lines: string[] = [];
  if (kind === "people" && matches.person && matches.person !== values.display_name) {
    lines.push(`This sign-in ID belongs to ${matches.person} in Engage.`);
  }
  if (kind === "clubs" || kind === "events") {
    const now = kind === "clubs" ? matches.club : matches.event;
    const isUpdate = row.action === "update" && row.applied_at === null;
    if (now && (isUpdate || now !== rowTitle(row))) lines.push(`Now in Engage: ${now}`);
  }
  if (kind === "events" && matches.club) {
    lines.push(`Club: ${rowValueText(values.club_source_id)}, ${matches.club}`);
  }
  return lines;
}
