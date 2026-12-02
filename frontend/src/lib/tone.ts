/**
 * Fallback look for a club or event that has no image: one of six flat tones, chosen the same way
 * every time from a stable key (the club name or the event id), and the initials a club shows in
 * place of a logo.
 *
 * The tones are the `--color-tone-*` and `--color-on-tone-*` tokens in `index.css`. Tailwind only
 * generates classes it finds written out in full, so every class name below is spelled out.
 */

/** The fallback tones, in palette order. */
export const TONES = ["sky", "mint", "sand", "rose", "lilac", "teal"] as const;

/** One fallback tone. */
export type Tone = (typeof TONES)[number];

/** Classes for one tone: the flat fill, and the ink for text and icons drawn on it. */
export interface ToneClasses {
  /** Background class, e.g. `bg-tone-sky`. */
  fill: string;
  /** Text and icon colour for the fill, e.g. `text-on-tone-sky`. */
  ink: string;
}

const TONE_CLASSES: Record<Tone, ToneClasses> = {
  sky: { fill: "bg-tone-sky", ink: "text-on-tone-sky" },
  mint: { fill: "bg-tone-mint", ink: "text-on-tone-mint" },
  sand: { fill: "bg-tone-sand", ink: "text-on-tone-sand" },
  rose: { fill: "bg-tone-rose", ink: "text-on-tone-rose" },
  lilac: { fill: "bg-tone-lilac", ink: "text-on-tone-lilac" },
  teal: { fill: "bg-tone-teal", ink: "text-on-tone-teal" },
};

/**
 * Hashes a string to an unsigned 32-bit number (FNV-1a), so one key always gives one number.
 *
 * @param key - Any text, such as a club name or an event id.
 * @returns An integer from 0 to 2^32 - 1.
 */
export function hashKey(key: string): number {
  let hash = 0x811c9dc5;
  for (let index = 0; index < key.length; index++) {
    hash ^= key.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return hash >>> 0;
}

/**
 * Picks the fallback tone for a key. The same key always gets the same tone, so a club's logo
 * and its cover band match, and an event keeps its colour when its list and page are reloaded.
 *
 * @param key - Club name or event id.
 * @returns The tone's classes.
 */
export function toneClassesFor(key: string): ToneClasses {
  const tone = TONES[hashKey(key) % TONES.length] ?? TONES[0];
  return TONE_CLASSES[tone];
}

/**
 * The key an event's fallback tone is chosen from. Every date of a repeating series uses the
 * series id, so the dates of one series share a colour in lists and on the page. A one-off event
 * uses its own id.
 *
 * @param event - The event's id, and the series it repeats in, if any.
 * @param event.id - The event's id.
 * @param event.series - The series the event belongs to, or null or absent for a one-off event.
 * @returns The series id for a series date, otherwise the event id.
 */
export function eventToneKey(event: { id: string; series?: { id: string } | null }): string {
  return event.series?.id ?? event.id;
}

/**
 * Initials for a club with no logo: the first letter of its first two words that start with a
 * letter or digit, e.g. "Robotics & Autonomous Systems" becomes "RA". Falls back to "?".
 *
 * @param name - Club name.
 * @returns One or two uppercase characters.
 */
export function monogramFor(name: string): string {
  const letters = name
    .split(/\s+/)
    .filter((word) => /^[\p{L}\p{N}]/u.test(word))
    .slice(0, 2)
    .map((word) => word.charAt(0));
  return letters.join("").toUpperCase() || "?";
}
