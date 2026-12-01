import { type ClassValue, clsx } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

/**
 * `twMerge` that knows the design-token utilities: without this, `text-small` (a size) and
 * `text-on-primary` (a colour) look like the same group and one silently drops the other.
 */
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      "font-size": [{ text: ["title", "heading", "subheading", "body", "small", "caption"] }],
      rounded: [{ rounded: ["control", "card", "badge"] }],
    },
  },
});

/**
 * Merges Tailwind and conditional class names safely without style collisions.
 *
 * @param inputs - Array of class values, objects, or conditionals.
 * @returns Combined and deduplicated className string.
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/**
 * Picks the singular or plural noun for a count using English plural rules, so that only
 * exactly one reads as singular ("1 member", "0 members", "2 members").
 *
 * @param count - Number the noun describes.
 * @param singular - Noun form used for exactly one.
 * @param plural - Noun form for every other count; defaults to the singular with an "s".
 * @returns The noun form that matches the count.
 */
export function pluralize(count: number, singular: string, plural = `${singular}s`): string {
  return new Intl.PluralRules("en-US").select(count) === "one" ? singular : plural;
}

/**
 * HTML `pattern` for a club slug typed by hand: letters, digits, hyphens and underscores. The hyphen
 * is escaped because browsers compile `pattern` with the `v` flag, where a bare hyphen in a
 * character class is a SyntaxError that silently disables the client-side check.
 */
export const CLUB_SLUG_PATTERN = "[\\-a-zA-Z0-9_]+";

/**
 * Derives a URL slug from a display name, e.g. "Robotics & Autonomous Systems" to
 * "robotics-autonomous-systems". Output matches the backend SlugField (max 120 characters).
 *
 * @param value - Display name typed by the user.
 * @returns Lowercase slug with no leading or trailing hyphen.
 */
export function slugify(value: string): string {
  return value
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .slice(0, 120)
    .replace(/^-+|-+$/g, "");
}
