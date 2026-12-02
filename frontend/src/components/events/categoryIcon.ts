/**
 * The icon that stands for each event category, drawn on an event's fallback picture when it has
 * no cover image.
 */

import {
  CalendarDays,
  type LucideIcon,
  Mic,
  PartyPopper,
  Trophy,
  Users,
  Wrench,
} from "lucide-react";
import type { EventCategory } from "../../types";

/** The icon for each category the service knows. */
const CATEGORY_ICONS: Record<EventCategory, LucideIcon> = {
  workshop: Wrench,
  social: PartyPopper,
  speaker: Mic,
  competition: Trophy,
  meeting: Users,
};

/**
 * Picks the icon for an event's category. A category the client does not know gets a calendar.
 *
 * @param category - The event's category value.
 * @returns The icon component to draw.
 */
export function eventCategoryIcon(category: string): LucideIcon {
  // Own keys only: a name such as "toString" must not reach the prototype.
  if (!Object.hasOwn(CATEGORY_ICONS, category)) return CalendarDays;
  return CATEGORY_ICONS[category as EventCategory];
}
