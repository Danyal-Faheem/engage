/**
 * Pure helper for the officer's club page checklist: which parts of the club page are still
 * empty, in the order an officer should fill them in.
 */

import type { Organization } from "../types";

/** Where an unfinished checklist item sends the officer. */
export type ClubChecklistAction = "edit" | "create-event";

/** One item on the checklist. */
export interface ClubChecklistItem {
  /** Stable key for the item. */
  id: "logo" | "cover" | "description" | "meeting" | "contact" | "event";
  /** Short instruction in sentence case. */
  label: string;
  /** Whether the club page already has this. */
  done: boolean;
  /** The action that finishes the item. */
  action: ClubChecklistAction;
}

/** The checklist for one club, with its count. */
export interface ClubChecklist {
  /** The six items, in the order an officer should fill them in. */
  items: ClubChecklistItem[];
  /** How many items are done. */
  done: number;
  /** How many items there are in all. */
  total: number;
}

/**
 * Whether a text field has anything in it besides spaces.
 *
 * @param value - The saved text, or null or undefined when there is none.
 * @returns True when the text is not blank.
 */
function hasText(value: string | null | undefined): boolean {
  return (value ?? "").trim() !== "";
}

/**
 * Works out which parts of a club's page are still empty.
 *
 * @param org - The club to check.
 * @param hasUpcomingEvent - Whether the club has a published event that has not started yet.
 * @returns The six items in order, with the done and total counts.
 */
export function clubChecklist(org: Organization, hasUpcomingEvent: boolean): ClubChecklist {
  const items: ClubChecklistItem[] = [
    { id: "logo", label: "Add a logo", done: hasText(org.logo_url), action: "edit" },
    {
      id: "cover",
      label: "Add a cover picture",
      done: hasText(org.cover_image_url),
      action: "edit",
    },
    {
      id: "description",
      label: "Describe what the club does",
      done: hasText(org.description),
      action: "edit",
    },
    { id: "meeting", label: "Say when you meet", done: hasText(org.meeting_info), action: "edit" },
    {
      id: "contact",
      label: "Add a contact email",
      done: hasText(org.contact_email),
      action: "edit",
    },
    {
      id: "event",
      label: "Schedule an upcoming event",
      done: hasUpcomingEvent,
      action: "create-event",
    },
  ];
  return { items, done: items.filter((item) => item.done).length, total: items.length };
}
