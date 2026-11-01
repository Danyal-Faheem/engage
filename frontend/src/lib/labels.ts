/**
 * Display labels for backend choice values. Each map is typed over the generated schema enum,
 * so a choice added or removed by the backend fails `tsc` until its label is updated here.
 */

import type { EventCategory, OrganizationCategory } from "../types";

/** Labels for backend Organization.Category values, in display order. */
export const ORGANIZATION_CATEGORY_LABELS: Record<OrganizationCategory, string> = {
  academic: "Academic",
  engineering_tech: "Engineering & Tech",
  arts_media: "Arts & Media",
  sports_wellness: "Sports & Wellness",
  social_community: "Social & Community",
};

/** Labels for backend Event.Category values. */
export const EVENT_CATEGORY_LABELS: Record<EventCategory, string> = {
  workshop: "Workshop",
  social: "Social",
  speaker: "Speaker",
  competition: "Competition",
  meeting: "Meeting",
};

/**
 * Returns the label for an organization category. Falls back to the raw value because the API
 * accepts a blank category on write, so the read value is not always a known choice.
 *
 * @param category - Category value from the API.
 * @returns Human-readable label, or the raw value when it is not a known choice.
 */
export function organizationCategoryLabel(category: string): string {
  const labels: Record<string, string> = ORGANIZATION_CATEGORY_LABELS;
  return labels[category] ?? category;
}

/**
 * Returns the label for an event category. Falls back to the raw value for blank or unknown input.
 *
 * @param category - Category value from the API.
 * @returns Human-readable label, or the raw value when it is not a known choice.
 */
export function eventCategoryLabel(category: string): string {
  const labels: Record<string, string> = EVENT_CATEGORY_LABELS;
  return labels[category] ?? category;
}
