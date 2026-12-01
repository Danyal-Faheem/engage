/**
 * Pure rules for officer positions: who may edit handover notes, and how a seat's end is shown.
 */

import type { OfficerPosition } from "../types";

/**
 * Decides whether the viewer may edit a position's handover notes. Campus staff may edit any
 * position's notes. An officer may edit only the position they hold, so the notes box appears on
 * their own seat. Everyone else reads the notes.
 *
 * @param position - The position, with `held_by_me` from the API.
 * @param viewer - Whether the viewer is campus staff.
 * @returns True when the notes box should be editable.
 */
export function canEditHandoverNotes(
  position: Pick<OfficerPosition, "held_by_me">,
  viewer: { isStaff: boolean },
): boolean {
  return viewer.isStaff || position.held_by_me;
}

/**
 * Formats the last day of an officer's seat for display, such as "Term ends May 14, 2027".
 *
 * The API sends a date only (YYYY-MM-DD). It is read as a calendar day, not as a moment, so the
 * day does not shift with the viewer's time zone.
 *
 * @param endsOn - The API date, or null or undefined for a seat with no end.
 * @returns The label, or null when the seat has no end date.
 */
export function termEndLabel(endsOn: string | null | undefined): string | null {
  if (!endsOn) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(endsOn);
  if (!match) return null;
  const [, year, month, dayOfMonth] = match;
  const date = new Date(Number(year), Number(month) - 1, Number(dayOfMonth));
  const formatted = date.toLocaleDateString("en-US", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
  return `Term ends ${formatted}`;
}
